"""Доступ к PostgreSQL через asyncpg (пул соединений)."""

from __future__ import annotations

import logging
from typing import Any, Optional

import asyncpg

from app.config import Settings

logger = logging.getLogger("guardianbot.database")


class Database:
    """Пул соединений PostgreSQL с прикладной ролью guardianbot."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: Optional[asyncpg.Pool] = None

    async def connect(self) -> None:
        if self._pool is not None:
            return
        self._pool = await asyncpg.create_pool(
            dsn=self._settings.database.dsn,
            min_size=1,
            max_size=4,
            command_timeout=10,
            server_settings={"application_name": "guardianbot"},
        )
        logger.info(
            "PostgreSQL connection pool created: %s",
            self._settings.database.safe_dsn,
        )

    async def apply_migrations(self):  # type: ignore[no-untyped-def]
        """Применяет неприменённые SQL-миграции (см. app/database/migrations.py)."""
        from app.database.migrations import apply_migrations

        applied = await apply_migrations(self._require_pool())
        if applied:
            logger.info("Database migrations applied: %s", ", ".join(applied))
        return applied

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            logger.info("PostgreSQL connection pool closed")

    def _require_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database is not connected")
        return self._pool

    @property
    def pool(self) -> asyncpg.Pool:
        return self._require_pool()

    async def fetchval(self, query: str, *args: Any) -> Any:
        async with self._require_pool().acquire() as conn:
            return await conn.fetchval(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> Optional[asyncpg.Record]:
        async with self._require_pool().acquire() as conn:
            return await conn.fetchrow(query, *args)

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        async with self._require_pool().acquire() as conn:
            return list(await conn.fetch(query, *args))

    async def execute(self, query: str, *args: Any) -> str:
        async with self._require_pool().acquire() as conn:
            return await conn.execute(query, *args)

    async def ping(self) -> bool:
        try:
            return (await self.fetchval("SELECT 1")) == 1
        except Exception:  # noqa: BLE001
            logger.exception("PostgreSQL ping failed")
            return False

    async def info(self) -> dict[str, Any]:
        """Сведения о соединении и роли для /status (без секретов)."""
        row = await self.fetchrow(
            "SELECT current_user AS role, current_database() AS database, "
            "  (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS is_super, "
            "  version() AS version, "
            "  (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS connections"
        )
        return dict(row) if row is not None else {}

"""Простой механизм миграций PostgreSQL (SQL-файлы с учётом в schema_migrations)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable

logger = logging.getLogger("guardianbot.migrations")

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "docker" / "postgres-init" / "migrations"


async def apply_migrations(pool, migrations_dir: Path | None = None) -> list[str]:
    """Применяет неприменённые миграции по порядку имён файлов.

    Возвращает список применённых версий. Каждая миграция выполняется в
    отдельной транзакции; при ошибке транзакция откатывается.
    """
    directory = migrations_dir or DEFAULT_MIGRATIONS_DIR
    files = sorted(directory.glob("*.sql")) if directory.is_dir() else []
    applied_now: list[str] = []

    async with pool.acquire() as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version TEXT PRIMARY KEY,"
            " applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        existing = {row["version"] for row in await conn.fetch("SELECT version FROM schema_migrations")}

        for path in files:
            version = path.stem
            if version in existing:
                continue
            sql = path.read_text(encoding="utf-8")
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES ($1) ON CONFLICT (version) DO NOTHING",
                    version,
                )
            applied_now.append(version)
            logger.info("Applied migration %s", version)

    return applied_now


def migration_files(migrations_dir: Path | None = None) -> Iterable[Path]:
    directory = migrations_dir or DEFAULT_MIGRATIONS_DIR
    return sorted(directory.glob("*.sql")) if directory.is_dir() else []

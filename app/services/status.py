"""Сервис сбора статуса для административной команды /status."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app import __version__


@dataclass
class StatusReport:
    db_ok: bool
    db_info: dict[str, Any]


class StatusService:
    """Собирает статус для административной команды /status.

    Принимает database как зависимость, чтобы не импортировать asyncpg на уровне модуля.
    """

    def __init__(self, database: Any) -> None:
        self._db = database

    async def collect(self) -> StatusReport:
        db_ok = await self._db.ping()
        db_info: dict[str, Any] = {}
        if db_ok:
            try:
                db_info = await self._db.info()
            except Exception:  # noqa: BLE001
                db_info = {}
        return StatusReport(db_ok=db_ok, db_info=db_info)

    def render(self, report: StatusReport, app_env: str = "production") -> str:
        lines = [
            "🤖 <b>GuardianBot — статус</b>",
            f"Версия: {__version__}",
            f"Окружение: {app_env}",
            f"PostgreSQL: {'✅ доступна' if report.db_ok else '❌ недоступна'}",
        ]
        if report.db_info:
            info = report.db_info
            lines.append(f"Роль приложения: {info.get('role', '?')}")
            lines.append(f"Суперпользователь: {'да' if info.get('is_super') else 'нет'}")
            lines.append(f"База данных: {info.get('database', '?')}")
            lines.append(f"Активных соединений: {info.get('connections', '?')}")
            version = str(info.get("version", ""))
            lines.append(f"Сервер: {version.split(' on ')[0]}")
        return "\n".join(lines)

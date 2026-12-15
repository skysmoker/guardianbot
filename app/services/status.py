"""Статус GuardianBot: сбор данных о процессе и PostgreSQL."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app import __version__


@dataclass
class StatusReport:
    db_ok: bool
    db_info: dict[str, Any]
    uptime_seconds: float
    started_at: datetime


class StatusService:
    """Собирает статус для административной команды /status.

    database - объект с методами ping() и info() (см. app.database.Database).
    Принимается как зависимость, чтобы не импортировать asyncpg на уровне модуля.
    """

    def __init__(self, database: Any) -> None:
        self._db = database
        self._started_monotonic = time.monotonic()
        self._started_at = datetime.now(timezone.utc)

    async def collect(self) -> StatusReport:
        db_ok = await self._db.ping()
        db_info: dict[str, Any] = {}
        if db_ok:
            try:
                db_info = await self._db.info()
            except Exception:  # noqa: BLE001
                db_info = {}
        return StatusReport(
            db_ok=db_ok,
            db_info=db_info,
            uptime_seconds=time.monotonic() - self._started_monotonic,
            started_at=self._started_at,
        )

    @staticmethod
    def format_uptime(seconds: float) -> str:
        total = int(seconds)
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        if hours:
            return f"{hours}ч {minutes}м {secs}с"
        if minutes:
            return f"{minutes}м {secs}с"
        return f"{secs}с"

    def render(self, report: StatusReport, app_env: str = "production") -> str:
        lines = [
            "🤖 <b>GuardianBot — статус</b>",
            f"Версия: {__version__}",
            f"Окружение: {app_env}",
            f"Аптайм процесса: {self.format_uptime(report.uptime_seconds)}",
            f"Запуск (UTC): {report.started_at.strftime('%Y-%m-%d %H:%M:%S')}",
            "",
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

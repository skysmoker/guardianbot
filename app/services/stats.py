"""Сервис статистики для административной команды /stats."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class StatsReport:
    members: int
    messages: int
    messages_24h: int
    active_members_24h: int
    new_members_24h: int
    last_message_at: datetime | None


def _fmt_dt(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class StatsService:
    """Собирает статистику по участникам и сообщениям."""

    def __init__(self, database: Any) -> None:
        self._db = database

    async def collect(self) -> StatsReport:
        members = int(await self._db.fetchval("SELECT count(*) FROM members"))
        messages = int(await self._db.fetchval("SELECT count(*) FROM messages"))
        messages_24h = int(
            await self._db.fetchval(
                "SELECT count(*) FROM messages WHERE date >= now() - interval '24 hours'"
            )
        )
        active_members_24h = int(
            await self._db.fetchval(
                "SELECT count(*) FROM members WHERE last_activity_at >= now() - interval '24 hours'"
            )
        )
        new_members_24h = int(
            await self._db.fetchval(
                "SELECT count(*) FROM members WHERE first_seen_at >= now() - interval '24 hours'"
            )
        )
        last_message_at = await self._db.fetchval("SELECT max(date) FROM messages")
        return StatsReport(
            members=members,
            messages=messages,
            messages_24h=messages_24h,
            active_members_24h=active_members_24h,
            new_members_24h=new_members_24h,
            last_message_at=last_message_at,
        )

    def render(self, report: StatsReport) -> str:
        return "\n".join(
            [
                "📊 <b>GuardianBot — статистика</b>",
                "",
                f"Зарегистрированных участников: {report.members}",
                f"Обработано сообщений: {report.messages}",
                f"Сообщений за 24 часа: {report.messages_24h}",
                f"Активных участников за 24 часа: {report.active_members_24h}",
                f"Новых участников за 24 часа: {report.new_members_24h}",
                f"Последнее обработанное сообщение: {_fmt_dt(report.last_message_at)}",
            ]
        )

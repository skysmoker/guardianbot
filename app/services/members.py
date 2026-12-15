"""Учёт участников Telegram (таблица members)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger("guardianbot.members")

# Статусы участника. Меняются ТОЛЬКО событиями Telegram (chat_member) или
# явными административными действиями (set_status); обычная активность их не трогает.
MEMBER_STATUSES = ("active", "restricted", "banned", "kicked", "left")

# Статусы Telegram ChatMember -> статус в members (для chat_member-апдейтов)
TELEGRAM_STATUS_MAP = {
    "creator": "active",
    "administrator": "active",
    "member": "active",
    "restricted": "restricted",
    "left": "left",
    "kicked": "kicked",
}


@dataclass(frozen=True)
class Member:
    user_id: int
    username: Optional[str]
    first_name: Optional[str]
    last_name: Optional[str]
    first_seen_at: Any
    last_activity_at: Any
    message_count: int
    status: str


class MemberRepository:
    """Регистрация и обновление участников.

    При повторном появлении пользователя обновляются username, имя, фамилия,
    дата последней активности и счётчик сообщений (только при is_message=True).
    first_seen_at не меняется. Статус существующего участника активностью не
    меняется: только событиями Telegram или явными административными действиями.
    """

    def __init__(self, database: Any) -> None:
        self._db = database

    async def upsert_activity(
        self,
        user_id: int,
        username: Optional[str],
        first_name: Optional[str],
        last_name: Optional[str],
        is_message: bool = True,
    ) -> None:
        """Создаёт участника или обновляет его сведения при активности.

        is_message=True увеличивает message_count (обычное сообщение);
        для команд/service-событий передаётся False — активность и username
        обновляются, счётчик сообщений не меняется.
        Новый участник создаётся со статусом 'active'; статус существующего
        (restricted, banned, kicked, left) НЕ изменяется.
        """
        query = (
            "INSERT INTO members (user_id, username, first_name, last_name, "
            "    first_seen_at, last_activity_at, message_count, status) "
            "VALUES ($1, $2, $3, $4, now(), now(), $5, 'active') "
            "ON CONFLICT (user_id) DO UPDATE SET "
            "    username = EXCLUDED.username, "
            "    first_name = EXCLUDED.first_name, "
            "    last_name = EXCLUDED.last_name, "
            "    last_activity_at = now(), "
            "    message_count = members.message_count + $5"
        )
        await self._db.execute(query, user_id, username, first_name, last_name, 1 if is_message else 0)
        logger.debug(
            "Member activity recorded: user_id=%s username=%s message=%s",
            user_id, username, is_message,
        )

    # alias: unit tests / callers may pass is_message=True
    async def touch(self, user_id: int, username: Optional[str], first_name: Optional[str], last_name: Optional[str]) -> None:
        await self.upsert_activity(user_id, username, first_name, last_name, is_message=False)

    async def set_status(self, user_id: int, status: str) -> None:
        """Обновляет статус участника (active/restricted/banned/kicked/left).

        Вызывается только из обработчика chat_member или явных админ-действий.
        """
        if status not in MEMBER_STATUSES:
            raise ValueError(f"invalid member status: {status}")
        await self._db.execute(
            "UPDATE members SET status = $1 WHERE user_id = $2", status, user_id,
        )

    async def record_member_event(
        self, chat_id: int, user_id: Optional[int], event_type: str, event_date: Any,
    ) -> None:
        """Фиксирует событие участия (join/leave/kicked/...) для аудита статусов."""
        query = (
            "INSERT INTO member_events (chat_id, user_id, event_type, event_date) "
            "VALUES ($1, $2, $3, $4) "
            "ON CONFLICT (chat_id, user_id, event_type, event_date) DO NOTHING"
        )
        await self._db.execute(query, chat_id, user_id, event_type, event_date)

    async def get(self, user_id: int) -> Optional[Member]:
        row = await self._db.fetchrow(
            "SELECT user_id, username, first_name, last_name, first_seen_at, "
            "last_activity_at, message_count, status FROM members WHERE user_id = $1",
            user_id,
        )
        if row is None:
            return None
        return Member(
            user_id=row["user_id"],
            username=row["username"],
            first_name=row["first_name"],
            last_name=row["last_name"],
            first_seen_at=row["first_seen_at"],
            last_activity_at=row["last_activity_at"],
            message_count=row["message_count"],
            status=row["status"],
        )

    async def count(self) -> int:
        return int(await self._db.fetchval("SELECT count(*) FROM members"))

    async def count_new_since(self, interval: str) -> int:
        # interval передаётся только из доверенного кода (фиксированные строки)
        return int(
            await self._db.fetchval(
                f"SELECT count(*) FROM members WHERE first_seen_at >= now() - interval '{interval}'"
            )
        )

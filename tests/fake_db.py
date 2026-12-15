"""Простые in-memory заглушки БД для юнит-тестов (без asyncpg)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


class FakeDB:
    """Минимальная реализация Database-подобного интерфейса для тестов."""

    def __init__(self, now: datetime | None = None) -> None:
        self.members: dict[int, dict[str, Any]] = {}
        self.messages: dict[tuple[int, int], dict[str, Any]] = {}
        self.message_hashes: dict[tuple[int, int, str], dict[str, Any]] = {}
        self.service_events: dict[tuple, dict[str, Any]] = {}
        self.member_events: dict[tuple, bool] = {}
        self._next_id = 1
        self.now = now or datetime.now(timezone.utc)

    def _normalize(self, query: str) -> str:
        return " ".join(query.split())

    async def fetchval(self, query: str, *args: Any) -> Any:
        q = self._normalize(query)

        # служебные события (new_chat_members / chat_member) пишутся в messages
        if q.startswith("INSERT INTO service_events"):
            key = (args[0], args[1], " ".join(str(a) for a in args[2:]))
            if key in self.service_events:
                return None
            self._next_id += 1
            self.service_events[key] = {"id": self._next_id}
            return self._next_id

        # --- members: выборка
        if q.startswith("SELECT user_id, username, first_name, last_name"):
            m = self.members.get(args[0])
            return dict(m) if m else None
        if q.startswith("SELECT count(*) FROM members WHERE last_activity_at >="):
            cutoff = self.now - timedelta(hours=24)
            return sum(1 for m in self.members.values() if m["last_activity_at"] >= cutoff)
        if q.startswith("SELECT count(*) FROM members WHERE first_seen_at >="):
            cutoff = self.now - timedelta(hours=24)
            return sum(1 for m in self.members.values() if m["first_seen_at"] >= cutoff)
        if q.startswith("SELECT count(*) FROM members"):
            return len(self.members)

        # --- messages: выборка
        if q.startswith("SELECT count(*) FROM messages WHERE date >= now() - interval"):
            cutoff = self.now - timedelta(hours=24)
            return sum(1 for m in self.messages.values() if m["date"] >= cutoff)
        if q.startswith("SELECT count(*) FROM messages"):
            return len(self.messages)
        if q.startswith("SELECT max(date) FROM messages"):
            return max((m["date"] for m in self.messages.values()), default=None)

        # --- messages: вставка
        if q.startswith("INSERT INTO messages"):
            message_id, chat_id = args[0], args[1]
            key = (chat_id, message_id)
            if key in self.messages:
                return None
            record = {
                "id": self._next_id,
                "message_id": message_id,
                "chat_id": chat_id,
                "user_id": args[2],
                "date": args[3],
                "message_type": args[4],
                "has_links": args[5],
                "has_mentions": args[6],
                "has_forward": args[7],
                "text_length": args[8],
                "text_sha256": args[9],
                "link_count": args[10] if len(args) > 10 else 0,
                "mention_count": args[11] if len(args) > 11 else 0,
                "links_preview": args[12] if len(args) > 12 else None,
                "mentions_preview": args[13] if len(args) > 13 else None,
                "media_file_id": args[14] if len(args) > 14 else None,
                "is_duplicate": False,
                "duplicate_of": None,
            }
            self._next_id += 1
            self.messages[key] = record
            return record["id"]

        # --- message_hashes: upsert
        if q.startswith("INSERT INTO message_hashes"):
            chat_id, user_id, sha, msg_id = args[0], args[1], args[2], args[3]
            key = (chat_id, user_id, sha)
            if key in self.message_hashes:
                h = self.message_hashes[key]
                h["repeat_count"] += 1
                h["last_message_id"] = msg_id
                h["last_seen_at"] = self.now
            else:
                self.message_hashes[key] = {
                    "chat_id": chat_id,
                    "user_id": user_id,
                    "text_sha256": sha,
                    "repeat_count": 1,
                    "first_message_id": msg_id,
                    "last_message_id": msg_id,
                    "first_seen_at": self.now,
                    "last_seen_at": self.now,
                }
            return self.message_hashes[key]["repeat_count"]

        raise NotImplementedError(q)

    async def fetchrow(self, query: str, *args: Any) -> Any:
        value = await self.fetchval(query, *args)
        if "repeat_count" in query and isinstance(value, int):
            # Возвращаем и first_message_id (нужно для duplicate_of)
            chat_id, user_id, sha = args[0], args[1], args[2]
            h = self.message_hashes.get((chat_id, user_id, sha), {})
            return {"repeat_count": value, "first_message_id": h.get("first_message_id")}
        return value

    async def execute(self, query: str, *args: Any) -> str:
        q = self._normalize(query)
        if q.startswith("UPDATE messages SET is_duplicate"):
            if len(args) == 1:
                msg_id = args[0]
                for m in self.messages.values():
                    if m["id"] == msg_id:
                        m["is_duplicate"] = True
                return "UPDATE 1"
            # UPDATE ... SET is_duplicate = TRUE, duplicate_of = (SELECT ... message_id = $2) WHERE id = $3
            chat_id, first_msg_id, new_id = args[0], args[1], args[2]
            first = self.messages.get((chat_id, first_msg_id))
            for m in self.messages.values():
                if m["id"] == new_id:
                    m["is_duplicate"] = True
                    m["duplicate_of"] = first["id"] if first else None
            return "UPDATE 1"
        if q.startswith("INSERT INTO members"):
            user_id = args[0]
            if user_id in self.members:
                m = self.members[user_id]
                m["username"] = args[1]
                m["first_name"] = args[2]
                m["last_name"] = args[3]
                m["last_activity_at"] = self.now
                m["message_count"] += args[4]
                if m["status"] != "banned":
                    m["status"] = "active"
            else:
                self.members[user_id] = {
                    "user_id": user_id,
                    "username": args[1],
                    "first_name": args[2],
                    "last_name": args[3],
                    "first_seen_at": self.now,
                    "last_activity_at": self.now,
                    "message_count": args[4],
                    "status": "active",
                }
            return "OK"
        if q.startswith("UPDATE members SET status"):
            m = self.members.get(args[1])
            if m:
                m["status"] = args[0]
            return "OK"
        if q.startswith("INSERT INTO member_events"):
            key = (args[0], args[1], args[2], args[3])
            self.member_events[key] = True
            return "OK"
        return "OK"

    async def ping(self) -> bool:
        return True

    async def info(self) -> dict[str, Any]:
        return {"role": "guardianbot", "is_super": False, "database": "guardianbot",
                "version": "PostgreSQL 17.6", "connections": 1}


class FakeMessage:
    """Лёгкий объект, имитирующий aiogram.types.Message для extract_features."""

    def __init__(self, text=None, caption=None, photo=None, video=None, document=None,
                 entities=None, forward_origin=None):
        self.text = text
        self.caption = caption
        self.photo = photo
        self.video = video
        self.document = document
        self.entities = entities
        self.forward_origin = forward_origin

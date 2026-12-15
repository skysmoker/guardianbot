"""Простые in-memory заглушки БД для юнит-тестов (без asyncpg)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


class FakeDB:
    """Минимальная реализация Database-подобного интерфейса для тестов.

    Эмулирует SQL-функцию record_message() атомарно: запись сообщения,
    участника (message_count) и сводки повторов происходит целиком или никак.
    """

    def __init__(self, now: datetime | None = None) -> None:
        self.members: dict[int, dict[str, Any]] = {}
        self.messages: dict[tuple[int, int], dict[str, Any]] = {}
        self.message_hashes: dict[tuple[int, int, str], dict[str, Any]] = {}
        self.member_events: dict[tuple, dict[str, Any]] = {}
        self._next_id = 1
        self.now = now or datetime.now(timezone.utc)
        # Для тестов ошибок: если задано, record_message падает после вставки сообщения
        # (эмуляция сбоя БД -> транзакция должна откатиться целиком).
        self.fail_member_update = False
        self.record_message_available = True
        # Этап 4: результаты модерации и переопределения правил
        self.moderation_results: dict[tuple[int, int], dict[str, Any]] = {}
        self.moderation_overrides: dict[str, bool] = {}
        self.fail_moderation_save = False

    def _normalize(self, query: str) -> str:
        return " ".join(query.split())

    # --- атомарная эмуляция record_message ---
    async def _record_message(self, *args: Any) -> dict[str, Any]:
        if not self.record_message_available:
            raise RuntimeError("function record_message does not exist")
        (message_id, chat_id, user_id, date, message_type, has_links, has_mentions, has_forward,
         text_length, text_sha256, link_count, mention_count, links_hosts,
         username, first_name, last_name) = args
        key = (chat_id, message_id)
        # Снимок для отката при ошибке
        snapshot = (dict(self.members), {k: dict(v) for k, v in self.messages.items()},
                    {k: dict(v) for k, v in self.message_hashes.items()})
        try:
            if key in self.messages:
                return {"new_message": False, "was_duplicate": False}
            record = {
                "id": self._next_id,
                "message_id": message_id,
                "chat_id": chat_id,
                "user_id": user_id,
                "date": date,
                "message_type": message_type,
                "has_links": has_links,
                "has_mentions": has_mentions,
                "has_forward": has_forward,
                "text_length": text_length,
                "text_sha256": text_sha256,
                "link_count": link_count,
                "mention_count": mention_count,
                "links_hosts": links_hosts,
                "is_duplicate": False,
                "duplicate_of": None,
                "created_at": self.now,
            }
            self._next_id += 1
            self.messages[key] = record

            if user_id is not None:
                if self.fail_member_update:
                    raise RuntimeError("simulated failure while updating members")
                if user_id in self.members:
                    m = self.members[user_id]
                    m["username"] = username
                    m["first_name"] = first_name
                    m["last_name"] = last_name
                    m["last_activity_at"] = self.now
                    m["message_count"] += 1
                    # статус НЕ меняется активностью
                else:
                    self.members[user_id] = {
                        "user_id": user_id,
                        "username": username,
                        "first_name": first_name,
                        "last_name": last_name,
                        "first_seen_at": self.now,
                        "last_activity_at": self.now,
                        "message_count": 1,
                        "status": "active",
                    }

            was_duplicate = False
            if text_sha256 and user_id is not None:
                hkey = (chat_id, user_id, text_sha256)
                if hkey in self.message_hashes:
                    h = self.message_hashes[hkey]
                    h["repeat_count"] += 1
                    h["last_message_id"] = message_id
                    h["first_message_id"] = min(h["first_message_id"], message_id)
                    h["last_seen_at"] = self.now
                else:
                    h = {
                        "chat_id": chat_id,
                        "user_id": user_id,
                        "text_sha256": text_sha256,
                        "repeat_count": 1,
                        "first_message_id": message_id,
                        "last_message_id": message_id,
                        "first_seen_at": self.now,
                        "last_seen_at": self.now,
                    }
                    self.message_hashes[hkey] = h
                if h["repeat_count"] > 1:
                    was_duplicate = True
                    first = self.messages.get((chat_id, h["first_message_id"]))
                    record["is_duplicate"] = True
                    record["duplicate_of"] = first["id"] if first else None
            return {"new_message": True, "was_duplicate": was_duplicate}
        except Exception:
            # откат всей "транзакции"
            self.members, self.messages, self.message_hashes = snapshot
            raise

    async def fetchval(self, query: str, *args: Any) -> Any:
        q = self._normalize(query)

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
        if q.startswith("SELECT count(*) FROM members WHERE status"):
            # count активных (не используется StatsService, но пусть будет)
            return sum(1 for m in self.members.values() if m["status"] == "active")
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
        if q.startswith("SELECT count(*) FROM message_hashes"):
            return len(self.message_hashes)
        if q.startswith("SELECT count(*) FROM member_events"):
            return len(self.member_events)
        if q.startswith("SELECT repeat_count FROM message_hashes"):
            h = self.message_hashes.get((args[0], args[1], args[2]))
            return h["repeat_count"] if h else None

        # --- этап 4: модерация
        if q.startswith("SELECT rule_id, enabled FROM moderation_rule_overrides"):
            return [{"rule_id": k, "enabled": v} for k, v in self.moderation_overrides.items()]
        if q.startswith("SELECT count(*) AS total") and "moderation_results" in q:
            chat_id, user_id = args[0], args[1]
            cutoff = self.now - timedelta(days=30)
            rows = [r for r in self.moderation_results.values()
                    if r["chat_id"] == chat_id and r["user_id"] == user_id and r["analyzed_at"] >= cutoff]
            return {"total": len(rows), "medium": sum(1 for r in rows if r["risk_level"] == "medium"),
                    "high": sum(1 for r in rows if r["risk_level"] == "high")}
        if q.startswith("SELECT max(analyzed_at) FROM moderation_results"):
            return max((r["analyzed_at"] for r in self.moderation_results.values()), default=None)
        if q.startswith("SELECT count(*) FROM moderation_results WHERE risk_level IN ('medium','high') AND analyzed_at >= now() - interval '24 hours'"):
            cutoff = self.now - timedelta(hours=24)
            return sum(1 for r in self.moderation_results.values()
                       if r["risk_level"] in ("medium", "high") and r["analyzed_at"] >= cutoff)
        if q.startswith("SELECT count(*) FROM moderation_results WHERE risk_level IN ('medium','high') AND analyzed_at >= now() - interval"):
            days = int(q.split("interval '")[1].split(" days")[0])
            cutoff = self.now - timedelta(days=days)
            return sum(1 for r in self.moderation_results.values()
                       if r["risk_level"] in ("medium", "high") and r["analyzed_at"] >= cutoff)
        if q.startswith("SELECT count(*) FROM moderation_results WHERE risk_level IN ('medium','high')"):
            cutoff = self.now - timedelta(days=30)  # previous_risk: за 30 дней
            return sum(1 for r in self.moderation_results.values()
                       if r["risk_level"] in ("medium", "high") and r["analyzed_at"] >= cutoff)
        if q.startswith("SELECT count(*) FROM moderation_results WHERE risk_level = '"):
            level = q.split("risk_level = '")[1].split("'")[0]
            return sum(1 for r in self.moderation_results.values() if r["risk_level"] == level)
            level = q.split("risk_level = '")[1].split("'")[0]
            return sum(1 for r in self.moderation_results.values() if r["risk_level"] == level)
        if q.startswith("SELECT count(*) FROM moderation_results WHERE coalesce(array_length(matched_rules"):
            return sum(1 for r in self.moderation_results.values() if r.get("matched_rules"))
        if q.startswith("SELECT count(*) FROM moderation_results"):
            return len(self.moderation_results)

        # --- вставка сообщений напрямую (устаревший путь; не используется хендлерами)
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
                "links_hosts": args[12] if len(args) > 12 else None,
                "is_duplicate": False,
                "duplicate_of": None,
                "created_at": self.now,
            }
            self._next_id += 1
            self.messages[key] = record
            return record["id"]

        # --- message_hashes: upsert (устаревший путь)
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

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        q = self._normalize(query)
        if q.startswith("SELECT rule_id, enabled FROM moderation_rule_overrides"):
            return [{"rule_id": k, "enabled": v} for k, v in self.moderation_overrides.items()]
        if q.startswith("SELECT unnest(matched_rules) AS rule_id"):
            days = int(q.split("interval '")[1].split(" days")[0])
            cutoff = self.now - timedelta(days=days)
            counts: dict[str, int] = {}
            for r in self.moderation_results.values():
                if r["analyzed_at"] < cutoff:
                    continue
                for rid in r.get("matched_rules") or []:
                    counts[rid] = counts.get(rid, 0) + 1
            return [{"rule_id": k, "cnt": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        if q.startswith("SELECT risk_level, count(*) AS cnt FROM moderation_results"):
            days = int(q.split("interval '")[1].split(" days")[0])
            cutoff = self.now - timedelta(days=days)
            counts: dict[str, int] = {}
            for r in self.moderation_results.values():
                if r["analyzed_at"] >= cutoff:
                    counts[r["risk_level"]] = counts.get(r["risk_level"], 0) + 1
            return [{"risk_level": k, "cnt": v} for k, v in counts.items()]
        # Прочие SELECT для тестов
        if "FROM members WHERE user_id" in q:
            m = self.members.get(args[0])
            return [dict(m)] if m else []
        if q.startswith("SELECT column_name FROM information_schema.columns"):
            return [{"column_name": c} for c in ("links_hosts",)]
        raise NotImplementedError(q)

    async def fetchrow(self, query: str, *args: Any) -> Any:
        q = self._normalize(query)
        if "record_message(" in q:
            return await self._record_message(*args)
        if q.startswith("SELECT * FROM purge_old_data"):
            return await self._purge_old_data(*args)
        if q.startswith("SELECT count(*) AS total") and "moderation_results" in q:
            return await self.fetchval(query, *args)
        value = await self.fetchval(query, *args)
        if "repeat_count" in query and isinstance(value, int):
            chat_id, user_id, sha = args[0], args[1], args[2]
            h = self.message_hashes.get((chat_id, user_id, sha), {})
            return {"repeat_count": value, "first_message_id": h.get("first_message_id")}
        return value

    async def _purge_old_data(self, *args: Any) -> dict[str, int]:
        days = args[0] if len(args) > 0 else 30
        event_days = args[1] if len(args) > 1 else 90
        msg_cutoff = self.now - timedelta(days=days)
        ev_cutoff = self.now - timedelta(days=event_days)
        dm = len([k for k, m in self.messages.items() if m.get("created_at", self.now) < msg_cutoff])
        for k in [k for k, m in self.messages.items() if m.get("created_at", self.now) < msg_cutoff]:
            del self.messages[k]
        dh = len([k for k, h in self.message_hashes.items() if h.get("last_seen_at", self.now) < msg_cutoff])
        for k in [k for k, h in self.message_hashes.items() if h.get("last_seen_at", self.now) < msg_cutoff]:
            del self.message_hashes[k]
        de = len([k for k, e in self.member_events.items() if e.get("created_at", self.now) < ev_cutoff])
        for k in [k for k, e in self.member_events.items() if e.get("created_at", self.now) < ev_cutoff]:
            del self.member_events[k]
        dmr = len([k for k, r in self.moderation_results.items() if r.get("analyzed_at", self.now) < msg_cutoff])
        for k in [k for k, r in self.moderation_results.items() if r.get("analyzed_at", self.now) < msg_cutoff]:
            del self.moderation_results[k]
        return {"deleted_messages": dm, "deleted_hashes": dh, "deleted_member_events": de,
                "deleted_moderation_results": dmr}

    async def execute(self, query: str, *args: Any) -> str:
        q = self._normalize(query)
        # --- этап 4: модерация
        if q.startswith("INSERT INTO moderation_results"):
            if self.fail_moderation_save:
                raise RuntimeError("simulated moderation_results write failure")
            import json
            chat_id, message_id = args[0], args[1]
            key = (chat_id, message_id)
            if key in self.moderation_results:
                return "INSERT 0 0"
            self.moderation_results[key] = {
                "id": len(self.moderation_results) + 1,
                "chat_id": chat_id,
                "message_id": message_id,
                "user_id": args[2],
                "message_db_id": args[3],
                "risk_score": args[4],
                "risk_level": args[5],
                "matched_rules": list(args[6] or []),
                "signals": json.loads(args[7]) if isinstance(args[7], str) else args[7],
                "explanation": args[8],
                "action": "none",
                "mode": "shadow",
                "signal_sha256": args[9],
                "analyzed_at": args[10],
            }
            return "INSERT 0 1"
        if q.startswith("INSERT INTO moderation_rule_overrides"):
            self.moderation_overrides[args[0]] = bool(args[1])
            return "OK"
        if q.startswith("UPDATE messages SET is_duplicate"):
            if len(args) == 1:
                msg_id = args[0]
                for m in self.messages.values():
                    if m["id"] == msg_id:
                        m["is_duplicate"] = True
                return "UPDATE 1"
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
                # статус НЕ меняется активностью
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
            # created_at — момент фактической записи в БД (now()), event_date — дата события Telegram
            self.member_events[key] = {"chat_id": args[0], "user_id": args[1], "event_type": args[2],
                                       "event_date": args[3], "created_at": self.now}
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

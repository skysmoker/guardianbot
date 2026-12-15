"""Учёт сообщений из групп: метаданные, признаки ссылок, повторы."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

logger = logging.getLogger("guardianbot.messages")

URL_RE = re.compile(r"(https?://|www\.|t\.me/|telegram\.me/)", re.IGNORECASE)
MENTION_RE = re.compile(r"(^|\s)@[A-Za-z0-9_]{3,}")
MAX_TEXT_FOR_HASH = 4096
MAX_LINKS_PER_MESSAGE = 10
MAX_MENTIONS_PER_MESSAGE = 10


@dataclass(frozen=True)
class MessageFeatures:
    message_type: str
    text_length: int
    has_links: bool
    has_mentions: bool
    has_forward: bool
    text_sha256: Optional[str]
    link_count: int = 0
    mention_count: int = 0
    links_preview: str = ""
    mentions_preview: str = ""
    media_file_id: Optional[str] = None


def normalize_text(text: Optional[str]) -> str:
    if not text:
        return ""
    compact = re.sub(r"\s+", " ", text.strip().lower())
    return compact[:MAX_TEXT_FOR_HASH]


def text_hash(text: Optional[str]) -> Optional[str]:
    normalized = normalize_text(text)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def detect_message_type(message: Any) -> str:
    """Определяет тип сообщения по вложениям (Telegram Message)."""
    if getattr(message, "text", None):
        return "text"
    for attr, kind in (
        ("photo", "photo"),
        ("video", "video"),
        ("animation", "animation"),
        ("document", "document"),
        ("audio", "audio"),
        ("voice", "voice"),
        ("sticker", "sticker"),
        ("location", "location"),
        ("contact", "contact"),
        ("poll", "poll"),
    ):
        if getattr(message, attr, None):
            return kind
    return "other"


def extract_text(message: Any) -> Optional[str]:
    return getattr(message, "text", None) or getattr(message, "caption", None)


def extract_features(message: Any) -> MessageFeatures:
    text = extract_text(message)
    message_type = detect_message_type(message)
    # Ссылки могут быть в text, caption или сущностях text_link/url
    entities = list(getattr(message, "entities", None) or []) + list(getattr(message, "caption_entities", None) or [])
    entity_links: list[str] = []
    entity_url = False
    for e in entities:
        etype = getattr(e, "type", None)
        if etype == "url":
            entity_url = True
        elif etype == "text_link":
            entity_url = True
            url = getattr(e, "url", None)
            if url:
                entity_links.append(str(url))
    text_links: list[str] = []
    if text:
        for m in re.finditer(r"https?://[^\s<>\"]+|www\.[^\s<>\"]+|(?:t|telegram)\.me/[^\s<>\"]+", text, re.IGNORECASE):
            text_links.append(m.group(0))
    mention_names: list[str] = []
    if text:
        mention_names.extend(
            m.group(0).lstrip("@").lower()
            for m in re.finditer(r"(?<!\w)@[A-Za-z][A-Za-z0-9_]{2,}", text)
        )
    mention_entities = [e for e in entities if getattr(e, "type", None) == "mention"]
    for e in mention_entities:
        offset = getattr(e, "offset", None)
        length = getattr(e, "length", None)
        if isinstance(offset, int) and isinstance(length, int) and text:
            mention_names.append(text[offset:offset + length].lstrip("@").lower())
    all_links = text_links + entity_links
    has_links = bool(URL_RE.search(text or "")) or entity_url
    has_mentions = bool(mention_names) or any(getattr(e, "type", None) == "mention" for e in entities)
    has_forward = bool(
        getattr(message, "forward_origin", None)
        or getattr(message, "forward_from", None)
        or getattr(message, "forward_from_chat", None)
    )
    # Для будущей модерации: только уникальные ссылки/упоминания в ограниченном объёме,
    # а не полный текст сообщения.
    # Лимиты на случай спам-сообщений с большим числом ссылок/упоминаний
    uniq_links = list(dict.fromkeys(l.strip() for l in all_links if l.strip()))[:MAX_LINKS_PER_MESSAGE]
    uniq_mentions = list(dict.fromkeys(m.strip().lower() for m in mention_names if m.strip()))[:MAX_MENTIONS_PER_MESSAGE]
    media_file_id = None
    for attr in ("photo", "video", "animation", "document", "audio", "voice", "sticker"):
        value = getattr(message, attr, None)
        if not value:
            continue
        if isinstance(value, (list, tuple)):
            item = value[-1] if value else None
            media_file_id = getattr(item, "file_id", None)
        else:
            media_file_id = getattr(value, "file_id", None)
        if media_file_id:
            break
    return MessageFeatures(
        message_type=message_type,
        text_length=len(text or ""),
        has_links=has_links,
        has_mentions=has_mentions,
        has_forward=has_forward,
        text_sha256=text_hash(text),
        link_count=len(list(dict.fromkeys(l.strip() for l in all_links if l.strip()))),
        mention_count=len(list(dict.fromkeys(m.strip().lower() for m in mention_names if m.strip()))),
        links_preview=",".join(uniq_links)[:500],
        mentions_preview=",".join(uniq_mentions)[:300],
        media_file_id=media_file_id,
    )


class MessageRepository:
    """Сохраняет метаданные сообщений и признаки повторов.

    Дублирование обрабатывается на уровне БД: UNIQUE (chat_id, message_id)
    защищает от повторной обработки одного и того же сообщения при повторной
    доставке апдейта. Повторы текста отслеживаются в message_hashes.
    """

    def __init__(self, database: Any) -> None:
        self._db = database

    async def record(
        self,
        message_id: int,
        chat_id: int,
        user_id: Optional[int],
        date: datetime,
        features: MessageFeatures,
    ) -> bool:
        """Записывает сообщение. Возвращает True, если сообщение новое.

        При повторной доставке (тот же chat_id+message_id) запись не создаётся
        и счётчики не увеличиваются.
        """
        query = (
            "INSERT INTO messages (message_id, chat_id, user_id, date, message_type, "
            "    has_links, has_mentions, has_forward, text_length, text_sha256, "
            "    link_count, mention_count, links_preview, mentions_preview, media_file_id, "
            "    is_duplicate, duplicate_of) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, FALSE, NULL) "
            "ON CONFLICT (chat_id, message_id) DO NOTHING "
            "RETURNING id"
        )
        new_id = await self._db.fetchval(
            query,
            message_id, chat_id, user_id, date, features.message_type,
            features.has_links, features.has_mentions, features.has_forward,
            features.text_length, features.text_sha256,
            features.link_count, features.mention_count,
            features.links_preview or None, features.mentions_preview or None,
            features.media_file_id,
        )
        if new_id is None:
            logger.debug("Duplicate update ignored: chat_id=%s message_id=%s", chat_id, message_id)
            return False

        # Признак повтора: уже встречался тот же хеш в этом чате от этого пользователя
        if features.text_sha256 and user_id is not None:
            summary = await self._db.fetchrow(
                "INSERT INTO message_hashes (chat_id, user_id, text_sha256, repeat_count, "
                "    first_message_id, last_message_id, first_seen_at, last_seen_at) "
                "VALUES ($1, $2, $3, 1, $4, $4, now(), now()) "
                "ON CONFLICT (chat_id, user_id, text_sha256) DO UPDATE SET "
                "    repeat_count = message_hashes.repeat_count + 1, "
                "    last_message_id = EXCLUDED.last_message_id, "
                "    last_seen_at = now() "
                "RETURNING repeat_count, first_message_id",
                chat_id, user_id, features.text_sha256, message_id,
            )
            if summary is not None and int(summary["repeat_count"]) > 1:
                first_msg_id = summary.get("first_message_id")
                await self._db.execute(
                    "UPDATE messages SET is_duplicate = TRUE, duplicate_of = "
                    "  (SELECT id FROM messages WHERE chat_id = $1 AND message_id = $2) "
                    "WHERE id = $3",
                    chat_id, first_msg_id, new_id,
                )
        return True

    async def count(self) -> int:
        return int(await self._db.fetchval("SELECT count(*) FROM messages"))

    async def count_since(self, interval: str) -> int:
        return int(
            await self._db.fetchval(
                f"SELECT count(*) FROM messages WHERE date >= now() - interval '{interval}'"
            )
        )

    async def last_message_date(self) -> Optional[datetime]:
        return await self._db.fetchval("SELECT max(date) FROM messages")

    async def purge_old(self, retention_days: int = 30) -> tuple[int, int]:
        """Удаляет метаданные сообщений старше retention_days и устаревшую сводку повторов.

        Вызывает SQL-функцию purge_old_data() из миграции 003 (атомарно в одном запросе).
        Возвращает (удалено сообщений, удалено записей повторов).
        """
        days = max(1, int(retention_days))
        try:
            row = await self._db.fetchrow("SELECT * FROM purge_old_data($1)", days)
            if row is not None:
                return int(row["deleted_messages"]), int(row["deleted_hashes"])
        except Exception:  # noqa: BLE001 - fallback, если функция недоступна
            logger.warning("purge_old_data() unavailable, using direct DELETE", exc_info=True)
        cutoff_sql = "now() - make_interval(days => $1)"
        deleted_messages = int(await self._db.fetchval(
            f"WITH del AS (DELETE FROM messages WHERE created_at < {cutoff_sql} RETURNING 1) "
            "SELECT count(*) FROM del", days,
        ) or 0)
        deleted_hashes = int(await self._db.fetchval(
            f"WITH del AS (DELETE FROM message_hashes WHERE last_seen_at < {cutoff_sql} RETURNING 1) "
            "SELECT count(*) FROM del", days,
        ) or 0)
        return deleted_messages, deleted_hashes

"""Учёт сообщений из групп: метаданные, признаки ссылок, повторы.

Персональные данные: полный текст сообщений, полные URL (путь/query) и
media_file_id не хранятся. Вместо ссылок сохраняется только хост (links_hosts),
вместо упоминаний — только количество (mention_count).
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlparse

from app.moderation.links import (
    _partial_entity_spans,
    _text_url_spans,
    _url_entity_span,
    decode_obfuscated_url,
    link_host as _links_link_host,
    normalise_url,
    scan_text_urls,
    strip_url_punctuation,
    text_link_url,
    url_entity_fragment,
)


def _is_index(value: Any) -> bool:
    """Целое (не bool) значение — offset/length/user.id Telegram entity."""
    return isinstance(value, int) and not isinstance(value, bool)


logger = logging.getLogger("guardianbot.messages")

URL_RE = re.compile(
    r"(https?://|www\.|(?<![a-zA-Z0-9.-])(?:t|telegram)\.me/|hxxps?://)",
    re.IGNORECASE,
)
MAX_TEXT_FOR_HASH = 4096
MAX_LINKS_PER_MESSAGE = 10
MAX_HOSTS_PER_MESSAGE = 10
# Хранится до 10 хостов; каждый хост — до 120 символов; запас на разделители.
MAX_LINKS_HOSTS_STORAGE = 1000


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
    links_hosts: str = ""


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


def link_host(url: str) -> Optional[str]:
    """Хост ссылки без схемы, пути, query и fragment (единый с moderation, без www.);
    None если не разобрать."""
    return _links_link_host(url)


def _dedup_urls(urls: list[str]) -> list[str]:
    """Дедупликация по normalise_url (Stage 6.4): пунктуация срезается, схема и
    authority — нижний регистр; первое вхождение сохраняется как есть."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in urls:
        key = normalise_url(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(strip_url_punctuation(raw))
    return out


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
    # Ссылки могут быть в text, caption или сущностях url/text_link.
    # Этап 6.4: единые с moderation правила (см. app/moderation/links.py):
    #   - entity url — фрагмент text по offset/length (а не просто флаг);
    #   - entity text_link — entity.url, только поддерживаемые схемы/домены;
    #   - хвостовая пунктуация срезается; дедупликация — по normalise_url.
    # Этап 6.4.1: offset/length entity — в UTF-16 code units (utf16_slice);
    #   неполный фрагмент entity url внутри уже найденного текстом URL
    #   (см. _partial_entity_spans) отдельную ссылку не добавляет; entity с URL,
    #   не входящим в текстовый URL (другой адрес / отдельный домен),
    #   учитывается как самостоятельная ссылка.
    entities = list(getattr(message, "entities", None) or []) + list(getattr(message, "caption_entities", None) or [])
    text_spans = _text_url_spans(text)
    partial_entity_spans = _partial_entity_spans(entities, text, text_spans)
    entity_links: list[str] = []
    entity_url = False
    for e in entities:
        etype = getattr(e, "type", None)
        if etype == "url":
            if partial_entity_spans:
                span = _url_entity_span(text, e)
                if span is not None and span in partial_entity_spans:
                    continue
            u = url_entity_fragment(e, text)
            if u:
                entity_url = True
                entity_links.append(u)
        elif etype == "text_link":
            u = text_link_url(e)
            if u:
                entity_url = True
                entity_links.append(u)
    text_links: list[str] = []
    has_links_from_text = False
    if text:
        for _s, _e, raw, kind, _scheme in scan_text_urls(text):
            if kind == "invalid_scheme":
                continue
            u = strip_url_punctuation(raw)
            if u:
                text_links.append(u)
                has_links_from_text = True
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
    # text_mention: упоминание пользователя без публичного username.
    # Уникальность — по user.id; при отсутствии id (тестовый/некорректный
    # объект) — безопасный fallback по offset/length entity. Префикс "tm:"
    # исключает пересечение ключей с именами @username и флагом "tm" (см. has_mentions).
    has_text_mention = False
    for e in entities:
        if getattr(e, "type", None) != "text_mention":
            continue
        offset = getattr(e, "offset", None)
        length = getattr(e, "length", None)
        if not _is_index(offset) or offset < 0 or not _is_index(length) or length <= 0:
            # некорректная сущность — пропускаем
            continue
        user = getattr(e, "user", None)
        uid = getattr(user, "id", None)
        if _is_index(uid):
            # user.id — основной ключ уникальности
            mention_names.append(f"tm:{uid}")
        elif text and offset < len(text):
            # fallback: нет валидного user.id — ключ по offset/length и срезу
            # текста (разные смещения одного и того же display-name не склеиваются)
            mention_names.append(f"tm:{offset}:{length}:{text[offset:offset + length].lower()}")
        has_text_mention = True
    has_links = has_links_from_text or entity_url
    has_mentions = bool(mention_names) or has_text_mention or any(getattr(e, "type", None) == "mention" for e in entities)
    has_forward = bool(
        getattr(message, "forward_origin", None)
        or getattr(message, "forward_from", None)
        or getattr(message, "forward_from_chat", None)
    )
    # Для будущей модерации достаточно количества и хостов ссылок (без пути/query)
    # и количества упоминаний (без имён). Лимит хостов — MAX_HOSTS_PER_MESSAGE.
    # Дедупликация — по normalise_url; хост — единый link_host. Обфусцированные
    # hxxp(s):// считаются ссылками, но хост берётся из декодированного варианта
    # (исходная строка остаётся обфусцированной).
    uniq_links = _dedup_urls(text_links + entity_links)
    hosts: list[str] = []
    for raw in uniq_links:
        # tg:// — Telegram deep link: канонический хост t.me (как в analyze_links);
        # хост из tg://resolve?domain=… («resolve») не является доменом.
        if raw.lower().startswith("tg://"):
            host: Optional[str] = "t.me"
        else:
            host = link_host(decode_obfuscated_url(raw) if raw.lower().startswith("hxxp") else raw)
        if host:
            hosts.append(host)
    uniq_hosts = list(dict.fromkeys(hosts))[:MAX_HOSTS_PER_MESSAGE]
    uniq_mentions = list(dict.fromkeys(m for m in mention_names if m))
    return MessageFeatures(
        message_type=message_type,
        text_length=len(text or ""),
        has_links=has_links,
        has_mentions=has_mentions,
        has_forward=has_forward,
        text_sha256=text_hash(text),
        link_count=len(uniq_links),
        mention_count=len(uniq_mentions),
        links_hosts=",".join(uniq_hosts)[:MAX_LINKS_HOSTS_STORAGE],
    )


class MessageRepository:
    """Сохраняет метаданные сообщений и признаки повторов.

    Запись сообщения, участника (message_count) и сводки повторов выполняется
    ОДНОЙ транзакцией через SQL-функцию record_message() (миграция 005):
      - повторная доставка (chat_id, message_id уже есть) ничего не меняет;
      - message_count увеличивается только при фактической регистрации нового
        сообщения;
      - статус участника активностью не меняется;
      - при ошибке любая часть откатывается целиком.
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
        username: Optional[str] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
    ) -> bool:
        """Атомарно записывает сообщение. Возвращает True, если сообщение новое.

        При повторной доставке (тот же chat_id+message_id) запись не создаётся,
        счётчики участника и сводка повторов не меняются.
        """
        query = (
            "SELECT new_message, was_duplicate FROM record_message("
            " $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)"
        )
        try:
            row = await self._db.fetchrow(
                query,
                message_id, chat_id, user_id, date, features.message_type,
                features.has_links, features.has_mentions, features.has_forward,
                features.text_length, features.text_sha256,
                features.link_count, features.mention_count,
                features.links_hosts or None,
                username, first_name, last_name,
            )
        except Exception as exc:  # noqa: BLE001
            # Функция недоступна (БД ещё не мигрирована) — не рискуем согласованностью
            # и не пишем частично: ошибка пробрасывается, aiogram повторит апдейт.
            logger.error(
                "record_message() failed for chat_id=%s message_id=%s: %s",
                chat_id, message_id, exc,
            )
            raise
        if row is None:
            logger.debug("Duplicate update ignored: chat_id=%s message_id=%s", chat_id, message_id)
            return False
        is_new = bool(row["new_message"])
        if not is_new:
            logger.debug("Duplicate update ignored: chat_id=%s message_id=%s", chat_id, message_id)
        return is_new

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

    async def purge_old(
        self, retention_days: int = 30, event_retention_days: int = 90,
    ) -> tuple[int, int, int, int]:
        """Удаляет устаревшие метаданные сообщений, сводку повторов, member_events и результаты модерации.

        Сроки (политика хранения):
          - messages (created_at) — retention_days (по умолчанию 30);
          - message_hashes (last_seen_at) — retention_days (по умолчанию 30);
          - member_events (created_at) — event_retention_days (по умолчанию 90);
          - moderation_results (analyzed_at) — retention_days (по умолчанию 30).
        members не очищается автоматически.
        Вызывает SQL-функцию purge_old_data() (один запрос, одна транзакция).
        Возвращает (удалено сообщений, удалено записей повторов, удалено событий, удалено результатов модерации).
        """
        days = max(1, int(retention_days))
        event_days = max(1, int(event_retention_days))
        try:
            row = await self._db.fetchrow("SELECT * FROM purge_old_data($1, $2)", days, event_days)
            if row is not None:
                keys = row.keys() if hasattr(row, "keys") else row
                deleted_events = int(row["deleted_member_events"]) if "deleted_member_events" in keys else 0
                deleted_moderation = (
                    int(row["deleted_moderation_results"]) if "deleted_moderation_results" in keys else 0
                )
                return int(row["deleted_messages"]), int(row["deleted_hashes"]), deleted_events, deleted_moderation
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
        deleted_events = int(await self._db.fetchval(
            f"WITH del AS (DELETE FROM member_events WHERE created_at < {cutoff_sql} RETURNING 1) "
            "SELECT count(*) FROM del", event_days,
        ) or 0)
        try:
            deleted_moderation = int(await self._db.fetchval(
                f"WITH del AS (DELETE FROM moderation_results WHERE analyzed_at < {cutoff_sql} RETURNING 1) "
                "SELECT count(*) FROM del", days,
            ) or 0)
        except Exception:  # noqa: BLE001 — таблица модерации может ещё не существовать
            deleted_moderation = 0
        return deleted_messages, deleted_hashes, deleted_events, deleted_moderation

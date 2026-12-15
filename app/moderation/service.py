"""Связка учёта сообщений и движка модерации (этап 4, shadow mode).

ModerationService читает уже записанное сообщение (метаданные: repeat_count из
message_hashes, ссылки/упоминания) и передаёт его в ModerationEngine. Ничего в
таблицах учёта не изменяет: движок только сохраняет вердикт в moderation_results.

Ошибки модерации перехватываются и логируются: учёт сообщений от них не зависит.
"""

from __future__ import annotations

import logging
from datetime import timezone
from typing import Any, Optional

from app.moderation.engine import MessageInput, ModerationEngine, ModerationResult
from app.services.messages import MessageFeatures, extract_text, normalize_text, text_hash

logger = logging.getLogger("guardianbot.moderation.service")


class ModerationService:
    def __init__(self, database: Any, engine: ModerationEngine) -> None:
        self._db = database
        self._engine = engine

    @property
    def engine(self) -> ModerationEngine:
        return self._engine

    async def repeat_count(self, chat_id: int, user_id: int, text_sha256: Optional[str]) -> int:
        if not text_sha256:
            return 1
        try:
            value = await self._db.fetchval(
                "SELECT repeat_count FROM message_hashes "
                "WHERE chat_id = $1 AND user_id = $2 AND text_sha256 = $3",
                chat_id, user_id, text_sha256,
            )
            return int(value or 1)
        except Exception:  # noqa: BLE001 — при ошибке чтения считаем первым сообщением
            logger.warning("repeat_count lookup failed: chat_id=%s user_id=%s", chat_id, user_id, exc_info=True)
            return 1

    async def analyze_message(
        self, message: Any, features: MessageFeatures, *, is_new: bool = True,
    ) -> Optional[ModerationResult]:
        """Анализирует новое групповое сообщение и сохраняет вердикт (shadow)."""
        if not is_new:
            return None
        user = getattr(message, "from_user", None)
        chat = getattr(message, "chat", None)
        if user is None or chat is None or getattr(user, "is_bot", False):
            return None
        text = extract_text(message)
        date = getattr(message, "date", None)
        if date is not None and date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        text_sha = features.text_sha256 or text_hash(text)
        repeat = await self.repeat_count(chat.id, user.id, text_sha)
        storage = getattr(self._engine, "_storage", None)
        history: dict[str, int] | None = None
        if storage is not None and hasattr(storage, "get_user_history"):
            try:
                history = await storage.get_user_history(chat.id, user.id)
            except Exception:  # noqa: BLE001 — история необязательна
                history = None
        msg = MessageInput(
            chat_id=chat.id,
            message_id=message.message_id,
            user_id=user.id,
            text=text,
            date=date,
            link_count=features.link_count,
            mention_count=features.mention_count,
            has_links=features.has_links,
            has_mentions=features.has_mentions,
            has_forward=features.has_forward,
            message_type=features.message_type,
            text_sha256=text_sha,
            entities=list(getattr(message, "entities", None) or []) + list(getattr(message, "caption_entities", None) or []),
        )
        result = await self._engine.analyze(
            msg,
            repeat_count=repeat,
            is_duplicate=repeat > 1,
            user_history=history,
        )
        logger.info(
            "Moderation (shadow): chat_id=%s message_id=%s user_id=%s risk=%s level=%s rules=%s",
            chat.id, message.message_id, user.id, result.risk_score, result.risk_level,
            ",".join(result.matched_rules) or "-",
        )
        return result

"""Проверка прав администратора по ADMIN_IDS и middleware для админ-команд."""

from __future__ import annotations

import os

try:  # aiogram нужен только в контейнере; is_admin используется в юнит-тестах без него
    from aiogram import BaseMiddleware
    from aiogram.types import Message, TelegramObject
except ImportError:  # pragma: no cover
    BaseMiddleware = object  # type: ignore[assignment,misc]
    Message = TelegramObject = object  # type: ignore[assignment,misc]

from app.config import parse_admin_ids


def get_admin_ids() -> frozenset[int]:
    return parse_admin_ids(os.getenv("ADMIN_IDS"))


def is_admin(user_id: int | None) -> bool:
    if user_id is None:
        return False
    return user_id in get_admin_ids()


class AdminOnlyMiddleware(BaseMiddleware):
    """Пропускает к обработчику только пользователей из ADMIN_IDS."""

    async def __call__(self, handler, event, data):
        if isinstance(event, Message):
            user_id = event.from_user.id if event.from_user else None
            if not is_admin(user_id):
                await event.answer("⛔ Команда доступна только администраторам.")
                return None
        return await handler(event, data)

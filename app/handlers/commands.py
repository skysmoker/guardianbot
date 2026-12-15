"""Обработчики Telegram-команд GuardianBot (этап 2: /start, /help, /status)."""

from __future__ import annotations

import logging
import os

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app import __version__
from app.services.status import StatusService

logger = logging.getLogger("guardianbot.handlers")

router = Router(name="guardianbot")


def _admin_ids() -> frozenset[int]:
    raw = os.getenv("ADMIN_IDS", "")
    ids: set[int] = set()
    for item in raw.replace(";", ",").split(","):
        item = item.strip()
        if item.isdigit():
            ids.add(int(item))
    return frozenset(ids)


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    user = message.from_user
    logger.info("Command /start from user_id=%s chat_id=%s", user.id if user else "?", message.chat.id)
    await message.answer(
        "👋 Привет! Я <b>GuardianBot</b> — Telegram-бот-модератор.\n\n"
        "Доступные команды:\n"
        "/help — справка\n"
        "/status — статус бота (для администраторов)",
        parse_mode="HTML",
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    user = message.from_user
    logger.info("Command /help from user_id=%s chat_id=%s", user.id if user else "?", message.chat.id)
    await message.answer(
        "🆘 <b>Справка GuardianBot</b>\n\n"
        "/start — приветствие и список команд\n"
        "/help — эта справка\n"
        "/status — состояние бота и подключения к PostgreSQL (только для администраторов)\n\n"
        f"Версия: {__version__}",
        parse_mode="HTML",
    )


@router.message(Command("status"))
async def cmd_status(message: Message, status_service: StatusService) -> None:
    user = message.from_user
    user_id = user.id if user else 0
    if user_id not in _admin_ids():
        logger.warning("Denied /status for user_id=%s", user_id)
        await message.answer("⛔ Команда /status доступна только администраторам.")
        return
    logger.info("Command /status from admin user_id=%s", user_id)
    report = await status_service.collect()
    await message.answer(status_service.render(report), parse_mode="HTML")


@router.message()
async def on_text_message(message: Message) -> None:
    """Получение текстовых сообщений: фиксируем в журнале, без модерации (этап 2)."""
    user = message.from_user
    text = message.text or ""
    preview = text[:80].replace("\n", " ")
    logger.info(
        "Message from user_id=%s chat_id=%s chat_type=%s len=%s text=%r",
        user.id if user else "?",
        message.chat.id,
        message.chat.type,
        len(text),
        preview,
    )

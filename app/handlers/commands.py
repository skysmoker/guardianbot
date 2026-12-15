"""Обработчики Telegram-команд GuardianBot (этап 3: /start, /help, /status, /stats)."""

from __future__ import annotations

import logging
import os
from datetime import timezone

try:  # aiogram нужен в контейнере; логика доступа тестируется и без него
    from aiogram import Router
    from aiogram.filters import Command
    from aiogram.types import ChatMemberUpdated, Message
except ImportError:  # pragma: no cover

    class _StubRouter:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def message(self, *args, **kwargs):  # noqa: D401
            def decorator(func):
                return func

            return decorator

        def chat_member(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

        def include_router(self, *args, **kwargs) -> None:
            return None

    def Command(*args, **kwargs):  # noqa: N802
        return None

    Message = object  # type: ignore[assignment,misc]
    ChatMemberUpdated = object  # type: ignore[assignment,misc]
    Router = _StubRouter  # type: ignore[assignment,misc]

from app import __version__
from app.middlewares.admin import is_admin
from app.services.messages import extract_features
from app.services.status import StatusService

logger = logging.getLogger("guardianbot.handlers")

router = Router(name="guardianbot")

# Служебные сообщения Telegram, которые не являются контентом участника
_SERVICE_CONTENT = {
    "new_chat_members",
    "left_chat_member",
    "new_chat_title",
    "new_chat_photo",
    "delete_chat_photo",
    "group_chat_created",
    "supergroup_chat_created",
    "channel_chat_created",
    "migrate_to_chat_id",
    "migrate_from_chat_id",
    "pinned_message",
    "chat_shared",
    "users_shared",
}


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    user = message.from_user
    logger.info("Command /start from user_id=%s chat_id=%s", user.id if user else "?", message.chat.id)
    await message.answer(
        "👋 Привет! Я <b>GuardianBot</b> — Telegram-бот-модератор.\n\n"
        "Доступные команды:\n"
        "/help — справка\n"
        "/status — статус бота (для администраторов)\n"
        "/stats — статистика (для администраторов)",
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
        "/status — состояние бота и подключения к PostgreSQL (только администраторы)\n"
        "/stats — статистика участников и сообщений (только администраторы)\n\n"
        f"Версия: {__version__}",
        parse_mode="HTML",
    )


@router.message(Command("status"))
async def cmd_status(message: Message, status_service: StatusService) -> None:
    user = message.from_user
    user_id = user.id if user else 0
    if not is_admin(user_id):
        logger.warning("Denied /status for user_id=%s", user_id)
        await message.answer("⛔ Команда /status доступна только администраторам.")
        return
    logger.info("Command /status from admin user_id=%s", user_id)
    report = await status_service.collect()
    await message.answer(status_service.render(report, app_env=os.getenv("APP_ENV", "production")), parse_mode="HTML")


@router.message(Command("stats"))
async def cmd_stats(message: Message, stats_service) -> None:
    user = message.from_user
    user_id = user.id if user else 0
    if not is_admin(user_id):
        logger.warning("Denied /stats for user_id=%s", user_id)
        await message.answer("⛔ Команда /stats доступна только администраторам.")
        return
    logger.info("Command /stats from admin user_id=%s", user_id)
    stats = await stats_service.collect()
    await message.answer(stats_service.render(stats), parse_mode="HTML")


@router.message(Command("purge"))
async def cmd_purge(message: Message, message_service) -> None:
    """Ручная очистка устаревших метаданных (администратор).

    /purge [дней] — удаляет метаданные сообщений старше N дней (по умолчанию 30)
    и сводку повторов с последнего появления. Полный текст сообщений не хранится.
    """
    user = message.from_user
    user_id = user.id if user else 0
    if not is_admin(user_id):
        logger.warning("Denied /purge for user_id=%s", user_id)
        await message.answer("⛔ Команда /purge доступна только администраторам.")
        return
    days = 30
    parts = (message.text or "").split()
    if len(parts) > 1:
        try:
            days = max(1, min(int(parts[1]), 3650))
        except ValueError:
            await message.answer("Использование: /purge [дней] (целое число)")
            return
    logger.info("Command /purge days=%s from admin user_id=%s", days, user_id)
    deleted_messages, deleted_hashes = await message_service.purge_old(days)
    await message.answer(
        f"🧹 Очистка завершена (старше {days} дн.):\n"
        f"Удалено сообщений (метаданных): {deleted_messages}\n"
        f"Удалено записей повторов: {deleted_hashes}"
    )


@router.message()
async def on_group_message(message: Message) -> None:
    """Учёт сообщений и участников из групп и личных диалогов (без модерации, этап 3).

    - обновляет сведения об отправителе (members);
    - сохраняет метаданные сообщения и признаки (messages, message_hashes);
    - защита от повторной обработки одного и того же сообщения — на уровне БД.

    Сервисы хранятся на объекте бота (bot._gb_member_service / bot._gb_message_service),
    чтобы не конфликтовать с именованными параметрами aiogram-фильтров.
    """
    user = message.from_user
    chat = message.chat
    bot = message.bot

    # Служебные сообщения Telegram (вход/выход участников, закреп, смена названия и т.п.)
    # не являются контентом участника. Вход участников обрабатывается отдельно; полный
    # текст сообщений в БД не сохраняется (только метаданные и признаки).
    content = getattr(message, "content_type", None)
    if content in _SERVICE_CONTENT:
        if content == "new_chat_members":
            await on_new_chat_members(message)
        return

    text = message.text or ""
    member_service = getattr(bot, "_gb_member_service", None) if bot else None
    message_service = getattr(bot, "_gb_message_service", None) if bot else None

    if user is not None and not user.is_bot and member_service is not None:
        await member_service.upsert_activity(
            user_id=user.id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
            is_message=True,
        )

    features = extract_features(message)
    is_new = None
    if message_service is not None:
        date = message.date
        if date is not None and date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        is_new = await message_service.record(
            message_id=message.message_id,
            chat_id=chat.id,
            user_id=user.id if user else None,
            date=date,
            features=features,
        )
    logger.info(
        "Message from user_id=%s chat_id=%s chat_type=%s message_id=%s type=%s links=%s is_new=%s len=%s",
        user.id if user else "?",
        chat.id,
        chat.type,
        message.message_id,
        features.message_type,
        features.has_links,
        is_new,
        len(text),
    )


def _status_value(member_obj) -> str | None:
    """Статус участника из объекта ChatMember (строка или enum — приводится к строке)."""
    status = getattr(member_obj, "status", None)
    if status is None:
        return None
    return str(getattr(status, "value", status)).lower()


async def on_new_chat_members(message: Message) -> None:
    """Новые участники группы: регистрируем в members и фиксируем событие join."""
    members = getattr(message, "new_chat_members", None) or []
    if not members:
        return
    bot = message.bot
    member_service = getattr(bot, "_gb_member_service", None) if bot else None
    if member_service is None:
        return
    date = message.date
    if date is not None and date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    for user in members:
        if getattr(user, "is_bot", False):
            continue
        await member_service.upsert_activity(
            user_id=user.id,
            username=getattr(user, "username", None),
            first_name=getattr(user, "first_name", None),
            last_name=getattr(user, "last_name", None),
            is_message=False,
        )
        await member_service.record_member_event(message.chat.id, user.id, "join", date)
        logger.info("Member joined: user_id=%s chat_id=%s", user.id, message.chat.id)


@router.chat_member()
async def on_chat_member_updated(event: ChatMemberUpdated) -> None:
    """Изменение статуса участника в группе (уход -> status='left', возврат -> 'active')."""
    new_status = (
        _status_value(getattr(event, "new_chat_member", None))
        or str(getattr(getattr(event, "new_chat_member", None), "status", None) or "").lower()
        or _status_value(getattr(event, "old_chat_member", None))
    )
    by_user = getattr(event, "from_user", None)
    target = getattr(getattr(event, "new_chat_member", None), "user", None) or getattr(getattr(event, "old_chat_member", None), "user", None)
    bot = event.bot
    member_service = getattr(bot, "_gb_member_service", None) if bot else None
    if member_service is None or target is None:
        return
    date = getattr(event, "date", None)
    if date is not None and getattr(date, "tzinfo", None) is None:
        date = date.replace(tzinfo=timezone.utc)
    if new_status == "left":
        await member_service.set_status(target.id, "left")
        await member_service.record_member_event(event.chat.id, target.id, "leave", date)
    elif new_status == "member":
        await member_service.set_status(target.id, "active")
    logger.info(
        "Chat member updated: chat_id=%s user_id=%s new_status=%s by_user_id=%s",
        event.chat.id,
        target.id,
        new_status,
        getattr(by_user, "id", "?"),
    )

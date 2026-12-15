"""Обработчики Telegram-команд GuardianBot (этап 3: /start, /help, /status, /stats, /purge)."""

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
from app.services.members import TELEGRAM_STATUS_MAP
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

# Типы чатов, которые учитываются: только группы и супергруппы.
# Личные диалоги, каналы и прочее в members/messages НЕ попадают.
_GROUP_CHAT_TYPES = {"group", "supergroup"}


def _is_group_chat(chat) -> bool:
    return getattr(chat, "type", None) in _GROUP_CHAT_TYPES


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    user = message.from_user
    logger.info("Command /start from user_id=%s chat_id=%s", user.id if user else "?", message.chat.id)
    await message.answer(
        "👋 Привет! Я <b>GuardianBot</b> — Telegram-бот-модератор.\n\n"
        "Доступные команды:\n"
        "/help — справка\n"
        "/status — статус бота (для администраторов)\n"
        "/stats — статистика (для администраторов)\n"
        "/moderation — состояние движка модерации (для администраторов)",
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
        "/stats — статистика участников и сообщений (только администраторы)\n"
        "/purge [дней] — очистка устаревших метаданных (только администраторы)\n"
        "/moderation — состояние движка модерации (только администраторы)\n"
        "/moderation_stats [дней] — статистика обнаружений (только администраторы)\n"
        "/moderation_rules — активные правила модерации (только администраторы)\n\n"
        f"Режим модерации: shadow (только наблюдение, без автоматических санкций).\n"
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

    /purge [дней] — удаляет метаданные сообщений и сводку повторов старше N дней
    (по умолчанию 30), а также member_events старше 90 дней (политика хранения).
    Полный текст сообщений не хранится.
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
    logger.info(
        "Command /purge days=%s from admin user_id=%s", days, user_id)
    result = await message_service.purge_old(days)
    deleted_messages, deleted_hashes = result[0], result[1]
    deleted_events = result[2] if len(result) > 2 else 0
    deleted_moderation = result[3] if len(result) > 3 else 0
    await message.answer(
        f"🧹 Очистка завершена (сообщения/повторы/модерация старше {days} дн., события старше 90 дн.):\n"
        f"Удалено сообщений (метаданных): {deleted_messages}\n"
        f"Удалено записей повторов: {deleted_hashes}\n"
        f"Удалено событий участников: {deleted_events}\n"
        f"Удалено результатов модерации: {deleted_moderation}"
    )


@router.message(Command("moderation"))
async def cmd_moderation(message: Message, moderation_admin) -> None:
    """Состояние движка модерации (только ADMIN_IDS). Только просмотр, без санкций."""
    user = message.from_user
    user_id = user.id if user else 0
    if not is_admin(user_id):
        logger.warning("Denied /moderation for user_id=%s", user_id)
        await message.answer("⛔ Команда /moderation доступна только администраторам.")
        return
    logger.info("Command /moderation from admin user_id=%s", user_id)
    await message.answer(await moderation_admin.render_status(), parse_mode="HTML")


@router.message(Command("moderation_stats"))
async def cmd_moderation_stats(message: Message, moderation_admin) -> None:
    """Статистика обнаружений движка модерации (только ADMIN_IDS)."""
    user = message.from_user
    user_id = user.id if user else 0
    if not is_admin(user_id):
        logger.warning("Denied /moderation_stats for user_id=%s", user_id)
        await message.answer("⛔ Команда /moderation_stats доступна только администраторам.")
        return
    days = 7
    parts = (message.text or "").split()
    if len(parts) > 1:
        try:
            days = max(1, min(int(parts[1]), 365))
        except ValueError:
            await message.answer("Использование: /moderation_stats [дней] (целое число)")
            return
    logger.info("Command /moderation_stats days=%s from admin user_id=%s", days, user_id)
    await message.answer(await moderation_admin.render_stats(days), parse_mode="HTML")


@router.message(Command("moderation_rules"))
async def cmd_moderation_rules(message: Message, moderation_admin) -> None:
    """Активные правила модерации (только ADMIN_IDS)."""
    user = message.from_user
    user_id = user.id if user else 0
    if not is_admin(user_id):
        logger.warning("Denied /moderation_rules for user_id=%s", user_id)
        await message.answer("⛔ Команда /moderation_rules доступна только администраторам.")
        return
    logger.info("Command /moderation_rules from admin user_id=%s", user_id)
    await message.answer(await moderation_admin.render_rules(), parse_mode="HTML")


@router.message()
async def on_group_message(message: Message) -> None:
    """Учёт сообщений и участников ТОЛЬКО из групп и супергрупп (без модерации, этап 3).

    - личные сообщения (chat.type = private), каналы и прочие чаты не учитываются;
    - запись сообщения, участника (message_count) и сводки повторов выполняется
      атомарно в MessageRepository.record() (SQL-функция record_message);
    - повторная доставка одного и того же сообщения ничего не меняет;
    - статус участника активностью не меняется;
    - служебные сообщения Telegram не пишутся в messages (вход участника
      обрабатывается отдельно: members + member_events).

    Сервисы хранятся на объекте бота (bot._gb_member_service / bot._gb_message_service),
    чтобы не конфликтовать с именованными параметрами aiogram-фильтров.
    """
    user = message.from_user
    chat = message.chat
    bot = message.bot
    moderation_service = getattr(bot, "_gb_moderation_service", None) if bot else None

    if not _is_group_chat(chat):
        logger.debug(
            "Non-group message ignored: chat_id=%s chat_type=%s user_id=%s",
            getattr(chat, "id", "?"), getattr(chat, "type", "?"), getattr(user, "id", "?"),
        )
        return

    # Боты-отправители не регистрируются в members и не учитываются в messages.
    if user is not None and getattr(user, "is_bot", False):
        logger.debug("Bot message ignored: chat_id=%s user_id=%s", chat.id, user.id)
        return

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
    user_id = user.id if user is not None else None
    features = extract_features(message)
    is_new = None
    if message_service is not None:
        date = message.date
        if date is not None and date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        is_new = await message_service.record(
            message_id=message.message_id,
            chat_id=chat.id,
            user_id=user_id,
            date=date,
            features=features,
            username=user.username if user is not None else None,
            first_name=user.first_name if user is not None else None,
            last_name=user.last_name if user is not None else None,
        )
    elif user is not None and member_service is not None:
        # Резервный режим без сервиса сообщений (не используется в рабочем боте):
        # учитываем только активность без счётчика сообщений.
        await member_service.upsert_activity(
            user_id=user.id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
            is_message=False,
        )
    # --- Движок модерации (этап 4, shadow mode): только анализ и запись вердикта.
    #     Никаких санкций/удалений/изменений статусов и счётчиков. Повторная доставка
    #     (is_new=False) не анализируется повторно. Ошибка модерации не ломает учёт.
    if moderation_service is not None and is_new is True and user_id is not None:
        try:
            await moderation_service.analyze_message(message, features, is_new=is_new)
        except Exception:  # noqa: BLE001 — движок наблюдения не должен влиять на учёт
            logger.error(
                "Moderation analysis skipped (error, no action): chat_id=%s message_id=%s",
                chat.id, message.message_id, exc_info=True,
            )
    logger.info(
        "Message from user_id=%s chat_id=%s chat_type=%s message_id=%s type=%s links=%s is_new=%s len=%s",
        user_id if user_id is not None else "?",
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
    if member_obj is None:
        return None
    status = getattr(member_obj, "status", None)
    if status is None:
        return None
    return str(getattr(status, "value", status)).lower()


async def on_new_chat_members(message: Message) -> None:
    """Новые участники группы: регистрируем в members и фиксируем событие join."""
    if not _is_group_chat(message.chat):
        return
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
    """Изменение статуса участника в группе по событиям Telegram (chat_member).

    Соответствие статусов Telegram -> members:
      creator / administrator / member -> active
      restricted -> restricted
      left       -> left
      kicked     -> kicked (бан/исключение)
    Событие member_events фиксируется при входе (join), уходе (leave) и кике (kicked).
    """
    chat = getattr(event, "chat", None)
    if chat is not None and not _is_group_chat(chat):
        return
    new_member = getattr(event, "new_chat_member", None)
    old_member = getattr(event, "old_chat_member", None)
    old_status = _status_value(old_member)
    new_status = _status_value(new_member)
    if new_status is None:
        return
    mapped = TELEGRAM_STATUS_MAP.get(new_status)
    if mapped is None:
        logger.debug("Unknown Telegram member status ignored: %s", new_status)
        return
    by_user = getattr(event, "from_user", None)
    target = getattr(new_member, "user", None) or getattr(old_member, "user", None)
    bot = event.bot
    member_service = getattr(bot, "_gb_member_service", None) if bot else None
    if member_service is None or target is None:
        return
    date = getattr(event, "date", None)
    if date is not None and getattr(date, "tzinfo", None) is None:
        date = date.replace(tzinfo=timezone.utc)
    await member_service.set_status(target.id, mapped)
    if new_status == "kicked":
        await member_service.record_member_event(chat.id, target.id, "kicked", date)
    elif new_status == "left" and old_status != "left":
        await member_service.record_member_event(chat.id, target.id, "leave", date)
    elif new_status in ("member", "restricted", "creator", "administrator") and old_status in ("left", "kicked"):
        await member_service.record_member_event(chat.id, target.id, "join", date)
    logger.info(
        "Chat member updated: chat_id=%s user_id=%s old_status=%s new_status=%s mapped=%s by_user_id=%s",
        getattr(chat, "id", "?"),
        target.id,
        old_status,
        new_status,
        mapped,
        getattr(by_user, "id", "?"),
    )

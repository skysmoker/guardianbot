"""Точка входа GuardianBot: миграции, PostgreSQL, Telegram Long Polling."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app import __version__
from app.config import Settings, load_settings, validate_bot_token
from app.database import Database
from app.handlers import setup_routers
from app.logging_setup import setup_logging
from app.moderation import (
    ModerationAdmin,
    ModerationEngine,
    ModerationStorage,
    load_moderation_config,
)
from app.moderation.service import ModerationService
from app.services.members import MemberRepository
from app.services.messages import MessageRepository
from app.services.stats import StatsService
from app.services.status import StatusService

MODERATION_CLEANUP_INTERVAL = 3600  # секунд: раз в час чистим неактивное состояние в памяти


async def _moderation_state_cleanup(engine: ModerationEngine) -> None:
    """Периодическая очистка состояния модерации в памяти (1 CPU / ~2 GB RAM)."""
    try:
        while True:
            await asyncio.sleep(MODERATION_CLEANUP_INTERVAL)
            removed = engine.cleanup_states(older_than_seconds=86400)
            if removed:
                log.info("Moderation state cleanup: removed=%s", removed)
    except asyncio.CancelledError:
        pass

logger = logging.getLogger("guardianbot")


async def main() -> None:
    settings: Settings = load_settings()
    log = setup_logging(settings.log_level)
    # Без реального токена бот не запускается (фиктивные токены не используются)
    validate_bot_token(settings.bot_token)
    log.info(
        "Starting GuardianBot %s (env=%s, db=%s)",
        __version__,
        settings.app_env,
        settings.database.safe_dsn,
    )

    database = Database(settings)
    await database.connect()
    applied = await database.apply_migrations()
    if applied:
        log.info("Database migrations applied: %s", ", ".join(applied))

    member_service = MemberRepository(database)
    message_service = MessageRepository(database)
    status_service = StatusService(database)
    stats_service = StatsService(database)
    # Движок модерации (этап 4): shadow mode, только анализ и запись вердиктов
    moderation_storage = ModerationStorage(database)
    moderation_config = load_moderation_config()
    moderation_engine = ModerationEngine(config=moderation_config, storage=moderation_storage)
    moderation_service = ModerationService(database, moderation_engine)
    moderation_admin = ModerationAdmin(moderation_engine, moderation_storage)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # Сервисы учёта и модерации доступны хендлеру сообщений через объект бота
    bot._gb_member_service = member_service  # type: ignore[attr-defined]
    bot._gb_message_service = message_service  # type: ignore[attr-defined]
    bot._gb_moderation_service = moderation_service  # type: ignore[attr-defined]
    # Регистрируем сервисы как зависимости диспетчера (передаются в хендлеры по имени)
    dispatcher = Dispatcher(
        status_service=status_service,
        stats_service=stats_service,
        member_service=member_service,
        message_service=message_service,
        moderation_admin=moderation_admin,
    )
    dispatcher.include_router(setup_routers())
    cleanup_task = asyncio.create_task(_moderation_state_cleanup(moderation_engine))

    try:
        me = await bot.get_me()
        log.info("Telegram API connected: @%s (id=%s)", me.username, me.id)
        await bot.delete_webhook(drop_pending_updates=False)
        log.info(
            "Moderation engine: mode=shadow, rules=%s, medium>=%s, high>=%s",
            len(moderation_engine.enabled_rules()), moderation_config.medium_threshold, moderation_config.high_threshold,
        )
        log.info("Starting Long Polling")
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        cleanup_task.cancel()
        await bot.session.close()
        await database.close()
        log.info("GuardianBot stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass

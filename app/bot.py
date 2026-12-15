"""Точка входа GuardianBot: подключение к PostgreSQL и запуск Telegram Long Polling."""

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
from app.services import StatusService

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

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher(status_service=StatusService(database))
    dispatcher.include_router(setup_routers())

    try:
        me = await bot.get_me()
        log.info("Telegram API connected: @%s (id=%s)", me.username, me.id)
        await bot.delete_webhook(drop_pending_updates=False)
        log.info("Starting Long Polling")
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        await bot.session.close()
        await database.close()
        log.info("GuardianBot stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass

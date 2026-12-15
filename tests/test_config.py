"""Юнит-тесты конфигурации GuardianBot (этап 2).

Запуск: python -m pytest tests/ -q  (или python -m unittest discover -s tests)
Зависимости: только стандартная библиотека + python-dotenv (опционально).
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ParseAdminIdsTest(unittest.TestCase):
    def test_empty_and_invalid(self) -> None:
        from app.config import parse_admin_ids

        self.assertEqual(parse_admin_ids(None), frozenset())
        self.assertEqual(parse_admin_ids(""), frozenset())
        self.assertEqual(parse_admin_ids("abc, ,"), frozenset())

    def test_commas_and_semicolons(self) -> None:
        from app.config import parse_admin_ids

        self.assertEqual(parse_admin_ids("1, 2;3"), frozenset({1, 2, 3}))
        self.assertEqual(parse_admin_ids("42"), frozenset({42}))


class StatusUptimeTest(unittest.TestCase):
    def test_status_render(self) -> None:
        from app.services.status import StatusReport, StatusService

        class FakeDb:
            async def ping(self):
                return True

            async def info(self):
                return {"role": "guardianbot", "is_super": False, "database": "guardianbot",
                        "connections": 1, "version": "PostgreSQL 17.6 on x86_64"}

        svc = StatusService(FakeDb())
        report = svc.collect()
        import asyncio

        rep = asyncio.run(report)
        text = svc.render(rep, app_env="production")
        self.assertIn("PostgreSQL: ✅ доступна", text)
        self.assertIn("Роль приложения: guardianbot", text)
        self.assertIn("Суперпользователь: нет", text)


class SettingsTest(unittest.TestCase):
    def _set_env(self, **values: str) -> None:
        for key, value in values.items():
            os.environ[key] = value

    def tearDown(self) -> None:
        for key in (
            "TELEGRAM_BOT_TOKEN",
            "POSTGRES_PASSWORD",
            "ADMIN_IDS",
            "APP_ENV",
            "LOG_LEVEL",
        ):
            os.environ.pop(key, None)

    def test_missing_password_raises(self) -> None:
        from app.config import load_settings

        self.tearDown()
        with self.assertRaises(RuntimeError):
            load_settings()

    def test_placeholder_token_raises(self) -> None:
        from app.config import load_settings, validate_bot_token

        self._set_env(
            TELEGRAM_BOT_TOKEN="change-me-telegram-bot-token",
            POSTGRES_PASSWORD="secret",
        )
        settings = load_settings()
        with self.assertRaises(RuntimeError):
            validate_bot_token(settings.bot_token)

    def test_valid_settings_and_safe_dsn(self) -> None:
        from app.config import load_settings, validate_bot_token

        self.tearDown()
        self._set_env(
            TELEGRAM_BOT_TOKEN="",
            POSTGRES_PASSWORD="app-secret",
            POSTGRES_USER="guardianbot",
            POSTGRES_DB="guardianbot",
            POSTGRES_HOST="guardianbot-postgres",
            POSTGRES_PORT="5432",
            ADMIN_IDS="100,200",
            APP_ENV="production",
            LOG_LEVEL="info",
        )
        settings = load_settings()
        self.assertEqual(settings.admin_ids, frozenset({100, 200}))
        self.assertEqual(settings.app_env, "production")
        self.assertEqual(settings.log_level, "INFO")
        self.assertEqual(settings.database.user, "guardianbot")
        self.assertNotIn("app-secret", settings.database.safe_dsn)
        self.assertIn("app-secret", settings.database.dsn)
        self.assertNotIn("app-secret", repr(settings))
        # Без токена конфигурация загружается (для тестов/подключения к БД), но запуск запрещён
        with self.assertRaises(RuntimeError):
            validate_bot_token(settings.bot_token)

    def test_validate_bot_token(self) -> None:
        from app.config import validate_bot_token

        self.assertEqual(validate_bot_token("123456:abc"), "123456:abc")
        for bad in ("", "   ", "change-me-telegram-bot-token"):
            with self.assertRaises(RuntimeError):
                validate_bot_token(bad)


if __name__ == "__main__":
    unittest.main()

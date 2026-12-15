"""Конфигурация GuardianBot: переменные окружения из .env и их разбор."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:  # python-dotenv опционален для юнит-тестов: в контейнере переменные приходят из env_file
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover

    def load_dotenv(*_args: object, **_kwargs: object) -> bool:
        return False


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return int(value)


@dataclass(frozen=True)
class DatabaseConfig:
    """Параметры подключения к PostgreSQL.

    Приложение использует только прикладную роль (POSTGRES_*),
    а не административную (POSTGRES_ADMIN_*).
    """

    host: str
    port: int
    name: str
    user: str
    password: str = field(repr=False)

    @property
    def dsn(self) -> str:
        return (
            f"postgresql://{self.user}:{self.password}"
            f"@{self.host}:{self.port}/{self.name}"
        )

    @property
    def safe_dsn(self) -> str:
        return f"postgresql://{self.user}:***@{self.host}:{self.port}/{self.name}"


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(repr=False)
    app_env: str
    log_level: str
    admin_ids: frozenset[int]
    database: DatabaseConfig


def parse_admin_ids(raw: str | None) -> frozenset[int]:
    if not raw:
        return frozenset()
    ids: set[int] = set()
    for item in raw.replace(";", ",").split(","):
        item = item.strip()
        if item.isdigit():
            ids.add(int(item))
    return frozenset(ids)


def load_settings() -> Settings:
    # .env лежит в корне проекта; в контейнере он передаётся как env_file
    load_dotenv(override=False)

    database = DatabaseConfig(
        host=os.getenv("POSTGRES_HOST", "guardianbot-postgres"),
        port=_env_int("POSTGRES_PORT", 5432),
        name=os.getenv("POSTGRES_DB", "guardianbot"),
        user=os.getenv("POSTGRES_USER", "guardianbot"),
        password=os.getenv("POSTGRES_PASSWORD", ""),
    )
    if not database.password or "change-me" in database.password:
        raise RuntimeError("POSTGRES_PASSWORD is not set properly")

    return Settings(
        bot_token=(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip(),
        app_env=os.getenv("APP_ENV", "production"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        admin_ids=parse_admin_ids(os.getenv("ADMIN_IDS")),
        database=database,
    )


def validate_bot_token(token: str) -> str:
    """Проверяет, что токен Telegram задан и не является заглушкой."""
    value = (token or "").strip()
    if not value:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    if "change-me" in value:
        raise RuntimeError("TELEGRAM_BOT_TOKEN still has the placeholder value")
    return value

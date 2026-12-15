"""Регистрация обработчиков GuardianBot."""

from aiogram import Router

from app.handlers.commands import router as commands_router


def setup_routers() -> Router:
    root = Router(name="root")
    root.include_router(commands_router)
    return root


__all__ = ["setup_routers"]

"""Регистрация обработчиков GuardianBot."""

try:
    from aiogram import Router

    from app.handlers.commands import router as commands_router
except ImportError:  # pragma: no cover - юнит-тесты без aiogram

    def setup_routers():  # type: ignore[misc]
        raise RuntimeError("aiogram is not installed")


    __all__ = ["setup_routers"]
else:

    def setup_routers() -> Router:
        root = Router(name="root")
        root.include_router(commands_router)
        return root


    __all__ = ["setup_routers"]

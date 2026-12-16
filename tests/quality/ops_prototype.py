"""Небольшой изолированный прототип операционного контура модерации (направление C).

Только память процесса и Fake Bot API (outbox); никаких реальных вызовов Telegram,
никаких изменений БД/схемы/прав. Служит проверкой идей дизайна (docs/moderation_ops_design.md):
  * уведомления админов о medium/high-событиях (с порогом/батчингом);
  * ручное подтверждение (confirm) / отклонение (dismiss) с журналом действий;
  * идемпотентность по ключу (chat_id, message_id, action);
  * kill-switch (глобальный и на чат);
  * обработка ошибок Telegram API (403/400/429/5xx) с классификацией.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class OpsConfig:
    notify_levels: tuple[str, ...] = ("high",)          # medium можно включить после пилота
    notify_dedupe_seconds: int = 3600                   # не чаще одного уведомления по (chat,msg)
    kill_switch_global: bool = False
    kill_switch_chats: frozenset[int] = frozenset()
    restrict_hours: int = 24                            # срок ограничения участника по умолчанию


@dataclass
class ActionRecord:
    key: str
    chat_id: int
    message_id: int
    action: str
    actor_id: int
    created_at: datetime
    result: str
    detail: str = ""


@dataclass
class TelegramError(Exception):
    code: int
    retry_after: Optional[int] = None
    description: str = ""

    def __str__(self) -> str:
        return f"TelegramError({self.code}: {self.description})"

    @property
    def kind(self) -> str:
        if self.code == 429:
            return "rate_limited"
        if self.code == 403:
            return "forbidden"
        if self.code == 400:
            return "bad_request"
        if self.code >= 500:
            return "server_error"
        return "other"


class FakeBotAPI:
    """Фейковый Telegram Bot API: записывает вызовы и позволяет задать ошибку."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_next: dict[str, TelegramError] = {}
        self.deleted: set[tuple[int, int]] = set()

    def _maybe_fail(self, method: str) -> None:
        err = self.fail_next.pop(method, None)
        if err is not None:
            raise err

    def send_message(self, chat_id: int, text: str, **kw: Any) -> dict[str, Any]:
        self.calls.append(("send_message", {"chat_id": chat_id, "text": text, **kw}))
        self._maybe_fail("send_message")
        return {"message_id": 700000 + len(self.calls)}

    def delete_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        self.calls.append(("delete_message", {"chat_id": chat_id, "message_id": message_id}))
        self._maybe_fail("delete_message")
        self.deleted.add((chat_id, message_id))
        return {"ok": True}

    def restrict_chat_member(self, chat_id: int, user_id: int, until: datetime, **kw: Any) -> dict[str, Any]:
        self.calls.append(("restrict_chat_member", {"chat_id": chat_id, "user_id": user_id, "until": until, **kw}))
        self._maybe_fail("restrict_chat_member")
        return {"ok": True}


class ModerationOps:
    def __init__(self, api: FakeBotAPI, config: OpsConfig, *, admin_ids: frozenset[int],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.api = api
        self.config = config
        self.admin_ids = admin_ids
        self._clock = clock
        self.journal: list[ActionRecord] = []
        self._by_key: dict[str, ActionRecord] = {}
        self._notified: dict[tuple[int, int], datetime] = {}

    # ------------------------------------------------------------ kill-switch
    def kill_switch_active(self, chat_id: int) -> bool:
        return self.config.kill_switch_global or chat_id in self.config.kill_switch_chats

    # ------------------------------------------------------------ notify
    def on_moderation_event(self, chat_id: int, message_id: int, user_id: int, risk_level: str,
                            risk_score: int, matched_rules: list[str]) -> bool:
        """Уведомить админов. Возвращает True, если уведомление отправлено."""
        if risk_level not in self.config.notify_levels:
            return False
        now = self._clock()
        last = self._notified.get((chat_id, message_id))
        if last is not None and (now - last).total_seconds() < self.config.notify_dedupe_seconds:
            return False
        text = (f"🛡 Модерация: {risk_level} (риск {risk_score})\n"
                f"Чат {chat_id}, сообщение {message_id}, участник {user_id}\n"
                f"Правила: {', '.join(matched_rules) or '—'}\n"
                f"Действия: /confirm {chat_id}:{message_id} — удалить и ограничить; "
                f"/dismiss {chat_id}:{message_id} — отклонить")
        for admin_id in sorted(self.admin_ids):
            try:
                self.api.send_message(admin_id, text)
            except TelegramError as exc:
                self._record(chat_id, message_id, "notify", admin_id, f"error:{exc.kind}", str(exc.description))
        self._notified[(chat_id, message_id)] = now
        return True

    # ------------------------------------------------------------ actions
    def _record(self, chat_id: int, message_id: int, action: str, actor_id: int, result: str, detail: str = "") -> ActionRecord:
        key = f"{chat_id}:{message_id}:{action}"
        rec = ActionRecord(key=key, chat_id=chat_id, message_id=message_id, action=action,
                           actor_id=actor_id, created_at=self._clock(), result=result, detail=detail)
        self.journal.append(rec)
        return rec

    def confirm(self, actor_id: int, chat_id: int, message_id: int, user_id: int) -> ActionRecord:
        """Ручное подтверждение: удалить очевидный спам и ограничить участника."""
        key = f"{chat_id}:{message_id}:confirm"
        if actor_id not in self.admin_ids:
            return self._record(chat_id, message_id, "confirm", actor_id, "denied:not_admin")
        if self.kill_switch_active(chat_id):
            return self._record(chat_id, message_id, "confirm", actor_id, "denied:kill_switch")
        if key in self._by_key:
            return self._by_key[key]  # идемпотентность: повторный вызов не дублирует действия
        result = "ok"
        details: list[str] = []
        try:
            self.api.delete_message(chat_id, message_id)
            details.append("deleted")
        except TelegramError as exc:
            result = f"error:delete:{exc.kind}"
            details.append(f"delete={exc.code}")
        try:
            until = self._clock() + timedelta(hours=self.config.restrict_hours)
            self.api.restrict_chat_member(chat_id, user_id, until=until)
            details.append("restricted")
        except TelegramError as exc:
            result = result if result != "ok" else f"error:restrict:{exc.kind}"
            details.append(f"restrict={exc.code}")
        rec = self._record(chat_id, message_id, "confirm", actor_id, result, "; ".join(details))
        self._by_key[key] = rec
        return rec

    def dismiss(self, actor_id: int, chat_id: int, message_id: int) -> ActionRecord:
        key = f"{chat_id}:{message_id}:dismiss"
        if actor_id not in self.admin_ids:
            return self._record(chat_id, message_id, "dismiss", actor_id, "denied:not_admin")
        if key in self._by_key:
            return self._by_key[key]
        rec = self._record(chat_id, message_id, "dismiss", actor_id, "ok")
        self._by_key[key] = rec
        return rec

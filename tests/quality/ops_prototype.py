"""Изолированный прототип операционного контура модерации (направление C, v2).

Только память процесса / локальный JSONL-журнал и Fake Bot API (outbox); никаких
реальных вызовов Telegram, никаких изменений БД/схемы/прав. Проверка идей дизайна
(docs/moderation_ops_design.md):
  * уведомления админов о high/medium-событиях (фильтр уровня, дедупликация, батч);
  * независимые операции подтверждения: удаление сообщения (confirm_delete) и
    ограничение участника (confirm_restrict) — каждая со своим подтверждением,
    своим идемпотентным ключом и своей записью в журнале;
  * совместимый составной confirm (оба действия, как в v1);
  * идемпотентность по ключу (chat_id, message_id, action);
  * kill-switch (глобальный и на чат), в т.ч. переключение на лету;
  * классификация ошибок Telegram API (400/403/429/5xx/сеть), ретраи 429/5xx/сеть;
  * частичное выполнение фиксируется отдельно по каждой операции;
  * журнал действий с персистентностью (JSONL-файл) — идемпотентность и
    дедупликация уведомлений переживают перезапуск процесса.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# ------------------------------------------------------------------ конфигурация


@dataclass(frozen=True)
class OpsConfig:
    notify_levels: tuple[str, ...] = ("high",)          # medium можно включить после пилота
    notify_dedupe_seconds: int = 3600                   # не чаще одного уведомления по (chat,msg)
    kill_switch_global: bool = False
    kill_switch_chats: frozenset[int] = frozenset()
    restrict_hours: int = 24                            # срок ограничения участника по умолчанию
    max_retries: int = 3                                # попыток всего для 429/5xx/сети (включая первую)
    retry_base_seconds: float = 0.5                     # базовая пауза backoff для 5xx/сети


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
    user_id: Optional[int] = None
    attempts: int = 1
    updated_at: Optional[datetime] = None

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["created_at"] = self.created_at.isoformat()
        d["updated_at"] = self.updated_at.isoformat() if self.updated_at else None
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "ActionRecord":
        return cls(
            key=d["key"], chat_id=int(d["chat_id"]), message_id=int(d["message_id"]), action=d["action"],
            actor_id=int(d.get("actor_id", 0)),
            created_at=datetime.fromisoformat(d["created_at"]), result=d["result"],
            detail=d.get("detail", ""), user_id=d.get("user_id"), attempts=int(d.get("attempts", 1)),
            updated_at=datetime.fromisoformat(d["updated_at"]) if d.get("updated_at") else None,
        )


# ------------------------------------------------------------------ ошибки Telegram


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
        if self.code == 0:
            return "network"
        return "other"

    @property
    def retryable(self) -> bool:
        return self.code == 429 or self.code >= 500 or self.code == 0


class NetworkError(TelegramError):
    """Сетевая ошибка/таймаут вызова Telegram API (code=0, kind='network')."""

    def __init__(self, description: str = "network error") -> None:
        super().__init__(code=0, description=description)


class FakeBotAPI:
    """Фейковый Telegram Bot API: записывает вызовы, позволяет задать ошибки и перехват."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_next: dict[str, TelegramError] = {}
        self.fail_sequence: dict[str, list[TelegramError]] = {}
        self.deleted: set[tuple[int, int]] = set()
        self.restricted: dict[tuple[int, int], datetime] = {}
        self.on_call: Optional[Callable[[str, dict[str, Any]], None]] = None
        self.sent_texts: list[tuple[int, str]] = []

    def _maybe_fail(self, method: str) -> None:
        seq = self.fail_sequence.get(method)
        if seq:
            err = seq.pop(0)
            if err is not None:
                raise err
        err = self.fail_next.pop(method, None)
        if err is not None:
            raise err

    def send_message(self, chat_id: int, text: str, **kw: Any) -> dict[str, Any]:
        self.calls.append(("send_message", {"chat_id": chat_id, "text": text, **kw}))
        self._maybe_fail("send_message")
        self.sent_texts.append((chat_id, text))
        return {"message_id": 700000 + len(self.calls)}

    def delete_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        self.calls.append(("delete_message", {"chat_id": chat_id, "message_id": message_id}))
        if self.on_call:
            self.on_call("delete_message", {"chat_id": chat_id, "message_id": message_id})
        self._maybe_fail("delete_message")
        self.deleted.add((chat_id, message_id))
        return {"ok": True}

    def restrict_chat_member(self, chat_id: int, user_id: int, until: datetime, **kw: Any) -> dict[str, Any]:
        self.calls.append(("restrict_chat_member", {"chat_id": chat_id, "user_id": user_id, "until": until, **kw}))
        if self.on_call:
            self.on_call("restrict_chat_member", {"chat_id": chat_id, "user_id": user_id, "until": until})
        self._maybe_fail("restrict_chat_member")
        self.restricted[(chat_id, user_id)] = until
        return {"ok": True}


# ------------------------------------------------------------------ журнал (JSONL)


class JsonlJournal:
    """Персистентный журнал действий: одна JSON-запись на строку, append + fsync.

    Формат строки: {"type": "action", "record": {...}} | {"type": "notify", "chat_id", "message_id", "at"}.
    Восстановление при старте: последняя запись по каждому key; повреждённые строки
    (например, из-за обрыва записи) пропускаются и считаются в corrupted_lines.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.corrupted_lines = 0

    def append(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def load(self) -> tuple[dict[str, ActionRecord], dict[tuple[int, int], datetime]]:
        by_key: dict[str, ActionRecord] = {}
        notified: dict[tuple[int, int], datetime] = {}
        if not self.path.exists():
            return by_key, notified
        with open(self.path, "r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                    kind = obj.get("type")
                    if kind == "action":
                        rec = ActionRecord.from_json(obj["record"])
                        by_key[rec.key] = rec
                    elif kind == "notify":
                        key = (int(obj["chat_id"]), int(obj["message_id"]))
                        notified[key] = datetime.fromisoformat(obj["at"])
                except Exception:  # noqa: BLE001 — повреждённая строка журнала не должна ронять старт
                    self.corrupted_lines += 1
        return by_key, notified


# ------------------------------------------------------------------ оркестратор


class ModerationOps:
    """Оркестратор операций модерации. Без сети: только переданный API (FakeBotAPI в тестах)."""

    def __init__(self, api: FakeBotAPI, config: OpsConfig, *, admin_ids: frozenset[int],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 journal_path: Optional[str | os.PathLike[str]] = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.api = api
        self.config = config
        self.admin_ids = admin_ids
        self._clock = clock
        self._sleep = sleep
        self._journal_file = JsonlJournal(journal_path) if journal_path is not None else None
        self.journal: list[ActionRecord] = []
        self._by_key: dict[str, ActionRecord] = {}
        self._notified: dict[tuple[int, int], datetime] = {}
        self._kill_global = config.kill_switch_global
        self._kill_chats: set[int] = set(config.kill_switch_chats)
        self.retry_log: list[tuple[str, int, float]] = []
        if self._journal_file is not None:
            by_key, notified = self._journal_file.load()
            self._by_key.update(by_key)
            self.journal.extend(by_key.values())
            self._notified.update(notified)

    # ------------------------------------------------------------ kill-switch
    def kill_switch_active(self, chat_id: int) -> bool:
        return self._kill_global or chat_id in self._kill_chats

    def set_kill_switch(self, *, global_: Optional[bool] = None, chat_id: Optional[int] = None,
                        active: Optional[bool] = None) -> None:
        """Переключение на лету (в production — команда /modops kill)."""
        if global_ is not None:
            self._kill_global = bool(global_)
        if chat_id is not None and active is not None:
            if active:
                self._kill_chats.add(int(chat_id))
            else:
                self._kill_chats.discard(int(chat_id))

    # ------------------------------------------------------------ журнал
    def _persist(self, obj: dict[str, Any]) -> None:
        if self._journal_file is not None:
            self._journal_file.append(obj)

    def _record(self, chat_id: int, message_id: int, action: str, actor_id: int, result: str, detail: str = "",
                *, user_id: Optional[int] = None, attempts: int = 1, dedupe_suffix: str = "") -> ActionRecord:
        key = f"{chat_id}:{message_id}:{action}"
        if dedupe_suffix:
            key = f"{key}:{dedupe_suffix}"
        now = self._clock()
        rec = ActionRecord(key=key, chat_id=chat_id, message_id=message_id, action=action,
                           actor_id=actor_id, created_at=now, result=result, detail=detail,
                           user_id=user_id, attempts=attempts, updated_at=now)
        self.journal.append(rec)
        self._by_key[key] = rec
        self._persist({"type": "action", "record": rec.to_json()})
        return rec

    # ------------------------------------------------------------ notify
    def on_moderation_event(self, chat_id: int, message_id: int, user_id: int, risk_level: str,
                            risk_score: int, matched_rules: Iterable[str]) -> bool:
        """Уведомить админов. Возвращает True, если уведомление отправлено (хотя бы одному)."""
        if risk_level not in self.config.notify_levels:
            return False
        if self.kill_switch_active(chat_id):
            return False  # kill-switch: уведомления тоже не отправляются
        now = self._clock()
        last = self._notified.get((chat_id, message_id))
        if last is not None and (now - last).total_seconds() < self.config.notify_dedupe_seconds:
            return False
        rules = ", ".join(list(matched_rules)) or "—"
        text = (f"🛡 Модерация: {risk_level} (риск {risk_score})\n"
                f"Чат {chat_id}, сообщение {message_id}, участник {user_id}\n"
                f"Правила: {rules}\n"
                f"Действия (независимые): /confirm_delete {chat_id}:{message_id} — удалить сообщение; "
                f"/confirm_restrict {chat_id}:{message_id} — ограничить участника; "
                f"/dismiss {chat_id}:{message_id} — отклонить")
        sent_any = False
        for admin_id in sorted(self.admin_ids):
            try:
                self.api.send_message(admin_id, text)
                sent_any = True
            except TelegramError as exc:
                self._record(chat_id, message_id, "notify", admin_id, f"error:{exc.kind}", str(exc.description),
                             user_id=user_id)
        if sent_any:
            self._notified[(chat_id, message_id)] = now
            self._persist({"type": "notify", "chat_id": chat_id, "message_id": message_id, "at": now.isoformat()})
        return sent_any

    # ------------------------------------------------------------ вызов API с ретраями
    def _call_with_retry(self, method: str, fn: Callable[[], Any]) -> tuple[bool, str, int]:
        """Возвращает (ok, error_kind_or_'', attempts). Ретраит только 429/5xx/сеть."""
        attempts = 0
        last_kind = ""
        while attempts < max(1, self.config.max_retries):
            attempts += 1
            try:
                fn()
                return True, "", attempts
            except TelegramError as exc:
                last_kind = exc.kind
                if not exc.retryable or attempts >= self.config.max_retries:
                    return False, last_kind, attempts
                if exc.code == 429:
                    delay = float(exc.retry_after if exc.retry_after is not None else 1)
                else:
                    delay = self.config.retry_base_seconds * (2 ** (attempts - 1))
                self.retry_log.append((method, attempts, delay))
                self._sleep(delay)
        return False, last_kind or "other", attempts

    def _deny_or_replay(self, action: str, actor_id: int, chat_id: int, message_id: int,
                        user_id: Optional[int]) -> Optional[ActionRecord]:
        # Порядок проверок: не-админ -> kill-switch -> идемпотентность. denied-записи храним
        # с суффиксом причины (key:denied:...), чтобы запреты не конфликтовали с ключом действия.
        key = f"{chat_id}:{message_id}:{action}"
        if actor_id not in self.admin_ids:
            return self._record(chat_id, message_id, action, actor_id, "denied:not_admin", user_id=user_id,
                                dedupe_suffix="denied:not_admin")
        if self.kill_switch_active(chat_id):
            return self._record(chat_id, message_id, action, actor_id, "denied:kill_switch", user_id=user_id,
                                dedupe_suffix="denied:kill_switch")
        if key in self._by_key:
            return self._by_key[key]  # идемпотентность: повторный вызов не дублирует действия
        return None

    # ------------------------------------------------------------ операции (независимые)
    def confirm_delete(self, actor_id: int, chat_id: int, message_id: int, user_id: Optional[int] = None) -> ActionRecord:
        """Подтверждение операции «удалить сообщение». Не затрагивает ограничение участника."""
        action = "confirm_delete"
        early = self._deny_or_replay(action, actor_id, chat_id, message_id, user_id)
        if early is not None:
            return early
        ok, kind, attempts = self._call_with_retry("delete_message", lambda: self.api.delete_message(chat_id, message_id))
        if ok:
            return self._record(chat_id, message_id, action, actor_id, "ok", "deleted", user_id=user_id, attempts=attempts)
        return self._record(chat_id, message_id, action, actor_id, f"error:delete:{kind}",
                            f"delete={kind}, attempts={attempts}", user_id=user_id, attempts=attempts)

    def confirm_restrict(self, actor_id: int, chat_id: int, message_id: int, user_id: int,
                         hours: Optional[int] = None) -> ActionRecord:
        """Подтверждение операции «ограничить участника». Не затрагивает удаление сообщения."""
        action = "confirm_restrict"
        early = self._deny_or_replay(action, actor_id, chat_id, message_id, user_id)
        if early is not None:
            return early
        until = self._clock() + timedelta(hours=self.config.restrict_hours if hours is None else hours)
        ok, kind, attempts = self._call_with_retry(
            "restrict_chat_member", lambda: self.api.restrict_chat_member(chat_id, user_id, until=until))
        if ok:
            return self._record(chat_id, message_id, action, actor_id, "ok", f"restricted until {until.isoformat()}",
                                user_id=user_id, attempts=attempts)
        return self._record(chat_id, message_id, action, actor_id, f"error:restrict:{kind}",
                            f"restrict={kind}, attempts={attempts}", user_id=user_id, attempts=attempts)

    def confirm(self, actor_id: int, chat_id: int, message_id: int, user_id: int) -> ActionRecord:
        """Составное подтверждение (совместимость с v1): удалить и ограничить как ОДНУ запись.

        Для раздельного подтверждения используйте confirm_delete() и confirm_restrict().
        При частичном выполнении результат: 'partial:delete=<kind>;restrict=<kind>' или
        'partial:delete=ok;restrict=<kind>' / 'partial:delete=<kind>;restrict=ok'.
        """
        key = f"{chat_id}:{message_id}:confirm"
        if actor_id not in self.admin_ids:
            return self._record(chat_id, message_id, "confirm", actor_id, "denied:not_admin", user_id=user_id,
                                dedupe_suffix="denied:not_admin")
        if self.kill_switch_active(chat_id):
            return self._record(chat_id, message_id, "confirm", actor_id, "denied:kill_switch", user_id=user_id,
                                dedupe_suffix="denied:kill_switch")
        if key in self._by_key:
            return self._by_key[key]
        ok_d, kind_d, att_d = self._call_with_retry("delete_message", lambda: self.api.delete_message(chat_id, message_id))
        until = self._clock() + timedelta(hours=self.config.restrict_hours)
        ok_r, kind_r, att_r = self._call_with_retry(
            "restrict_chat_member", lambda: self.api.restrict_chat_member(chat_id, user_id, until=until))
        details = [f"delete={'ok' if ok_d else kind_d}", f"restrict={'ok' if ok_r else kind_r}"]
        if ok_d and ok_r:
            result = "ok"
        elif not ok_d and not ok_r:
            result = f"error:delete:{kind_d};restrict:{kind_r}"
        else:
            result = "partial:" + ";".join(details)
        return self._record(chat_id, message_id, "confirm", actor_id, result, "; ".join(details),
                            user_id=user_id, attempts=max(att_d, att_r))

    def dismiss(self, actor_id: int, chat_id: int, message_id: int, user_id: Optional[int] = None) -> ActionRecord:
        key = f"{chat_id}:{message_id}:dismiss"
        if actor_id not in self.admin_ids:
            return self._record(chat_id, message_id, "dismiss", actor_id, "denied:not_admin", user_id=user_id,
                                dedupe_suffix="denied:not_admin")
        if key in self._by_key:
            return self._by_key[key]
        return self._record(chat_id, message_id, "dismiss", actor_id, "ok", user_id=user_id)

    # ------------------------------------------------------------ диагностика
    def journal_view(self) -> list[dict[str, Any]]:
        return [r.to_json() for r in self.journal]

"""Операционный контур модерации — Этап 1 (пилот): ТОЛЬКО уведомления об уровне `high` (P1-G).

Реализация Stage 1 по согласованному дизайну (docs/moderation_ops_design.md, раздел
«минимальный пилот»):

  * уведомления админам ТОЛЬКО об уровне `high` (medium OFF обязательным значением по
    умолчанию; включение medium — только изменением политики владельцем, не этим классом);
  * никаких авто-действий: auto-delete OFF, restrict OFF, bans OFF; класс вообще не
    содержит кода удаления/ограничения/бана, он умеет вызывать ТОЛЬКО `send_message`;
  * никаких запросов прав `can_delete_messages` / `can_restrict_members` / прочих — работает
    только в личных сообщениях администраторам (chat_id = admin_id), поэтому для пилота не
    требуется менять права бота в Telegram;
  * доставка: каждому админу из `admin_ids` (сортированно), ошибка одному не мешает другим;
  * обработка ошибок отправки: 400/403/прочие неретраибл — одна попытка; 429 (retry_after),
    5xx и сетевые (code=0) — ретраи с backoff до `max_retries` попыток;
  * защита от дублей: по ключу (chat_id, message_id) в окне `notify_dedupe_seconds`,
    сохраняется в JSONL-журнале и переживает перезапуск;
  * JSONL-журнал: каждая попытка/результат доставки — строка JSON (append+fsync), без текста
    сообщений пользователей; успешная доставка — строка `delivered`, ошибки — `delivery_error`;
  * kill-switch глобальный и на чат: блокирует отправку уведомлений, переключение на лету
    (`set_kill_switch`), состояние и события переживают перезапуск (persisted в JSONL-журнале);
  * перезапуск: новый экземпляр с тем же `journal_path` восстанавливает состояние уведомлений
    (дедупликацию), kill-switch и журнал; тест «два экземпляра» это подтверждает.

Класс не импортируется приложением и не подключается к боту; в тестах используется только
FakeBotAPI (никаких реальных вызовов Telegram).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

try:  # пакетный импорт (тесты/как модуль tests.quality)
    from .ops_prototype import FakeBotAPI, JsonlJournal, NetworkError, OpsConfig, TelegramError
except ImportError:  # прямой импорт отдельного файла
    from ops_prototype import FakeBotAPI, JsonlJournal, NetworkError, OpsConfig, TelegramError  # type: ignore[no-redef]  # noqa: F401

# Политика Stage 1 (фиксированная на время пилота; не расширяется кодом без решения владельца).
STAGE1_NOTIFY_LEVELS: tuple[str, ...] = ("high",)   # medium OFF
STAGE1_AUTO_DELETE = False                          # auto-delete OFF
STAGE1_RESTRICT = False                             # restrict OFF
STAGE1_BANS = False                                 # bans OFF
# Единственный метод Bot API, который классу разрешено вызывать (тест проверяет это по FakeBotAPI.calls).
ALLOWED_API_METHODS: frozenset[str] = frozenset({"send_message"})


@dataclass(frozen=True)
class Stage1Policy:
    """Политика Stage 1. Любое отличие от пилотной конфигурации требует решения владельца."""

    notify_levels: tuple[str, ...] = STAGE1_NOTIFY_LEVELS
    auto_delete: bool = STAGE1_AUTO_DELETE
    restrict: bool = STAGE1_RESTRICT
    bans: bool = STAGE1_BANS

    @property
    def is_pilot_default(self) -> bool:
        return (self.notify_levels == STAGE1_NOTIFY_LEVELS and self.auto_delete is STAGE1_AUTO_DELETE
                and self.restrict is STAGE1_RESTRICT and self.bans is STAGE1_BANS)


class Stage1ConfigError(ValueError):
    """Попытка включить то, что на Stage 1 запрещено (medium, auto-delete, restrict, bans)."""


def stage1_config(**overrides: Any) -> OpsConfig:
    """Возвращает OpsConfig, принудительно ограниченный политикой Stage 1.

    Разрешено переопределять только нейтральные параметры доставки/журнала/ретраев
    (notify_dedupe_seconds, kill_switch_global, kill_switch_chats, max_retries, retry_base_seconds,
    restrict_hours — последний не используется). Попытка передать notify_levels != ('high',)
    или включить auto_delete/restrict/bans — Stage1ConfigError.
    """
    forbidden_flags = {"auto_delete": "auto-delete", "restrict": "restrict", "bans": "bans"}
    for flag, label in forbidden_flags.items():
        if overrides.get(flag):
            raise Stage1ConfigError(f"Stage 1: {label} is OFF; enabling it requires owner approval")
        overrides.pop(flag, None)
    levels = overrides.pop("notify_levels", STAGE1_NOTIFY_LEVELS)
    levels_t = tuple(levels)
    if levels_t != STAGE1_NOTIFY_LEVELS:
        raise Stage1ConfigError(
            f"Stage 1: notify_levels must be {STAGE1_NOTIFY_LEVELS!r} (medium OFF); got {levels_t!r}")
    return OpsConfig(notify_levels=STAGE1_NOTIFY_LEVELS, **overrides)


class Stage1Notifier:
    """Уведомления админам о `high`-событиях (Fake Bot API в тестах). Только `send_message`."""

    def __init__(self, api: FakeBotAPI, config: Optional[OpsConfig] = None, *,
                 admin_ids: frozenset[int] | Iterable[int],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 journal_path: Optional[str | os.PathLike[str]] = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        cfg = config or stage1_config()
        if tuple(cfg.notify_levels) != STAGE1_NOTIFY_LEVELS:
            raise Stage1ConfigError(
                f"Stage 1: notify_levels must be {STAGE1_NOTIFY_LEVELS!r} (medium OFF); got {cfg.notify_levels!r}")
        self.api = api
        self.config = cfg
        self.admin_ids: frozenset[int] = frozenset(int(x) for x in admin_ids)
        self._clock = clock
        self._sleep = sleep
        self._journal_file = JsonlJournal(journal_path) if journal_path is not None else None
        self.retry_log: list[tuple[str, int, float]] = []
        # --- состояние, восстанавливаемое из JSONL
        self._notified: dict[tuple[int, int], datetime] = {}
        self._kill_global: bool = bool(cfg.kill_switch_global)
        self._kill_chats: set[int] = {int(c) for c in cfg.kill_switch_chats}
        self.journal: list[dict[str, Any]] = []
        self.corrupted_lines: int = 0
        if self._journal_file is not None:
            self._restore()

    # ------------------------------------------------------------ восстановление из JSONL
    def _restore(self) -> None:
        """Читает журнал (построчно, терпимо к обрыву) и восстанавливает состояние."""
        assert self._journal_file is not None
        path: Path = self._journal_file.path
        if not path.exists():
            return
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:  # noqa: BLE001 — обрыв записи не должен ронять перезапуск
                    self.corrupted_lines += 1
                    continue
                kind = obj.get("type")
                try:
                    if kind == "delivered":
                        self._notified[(int(obj["chat_id"]), int(obj["message_id"]))] = datetime.fromisoformat(obj["at"])
                    elif kind == "kill_switch":
                        if obj.get("scope") == "global":
                            self._kill_global = bool(obj.get("active"))
                        elif obj.get("scope") == "chat":
                            cid = int(obj["chat_id"])
                            if obj.get("active"):
                                self._kill_chats.add(cid)
                            else:
                                self._kill_chats.discard(cid)
                except Exception:  # noqa: BLE001
                    self.corrupted_lines += 1
                    continue
                self.journal.append(obj)

    # ------------------------------------------------------------ kill-switch
    def kill_switch_active(self, chat_id: int) -> bool:
        return self._kill_global or int(chat_id) in self._kill_chats

    def set_kill_switch(self, *, global_: Optional[bool] = None, chat_id: Optional[int] = None,
                        active: Optional[bool] = None, persist: bool = True) -> None:
        """Переключает kill-switch на лету и (по умолчанию) пишет событие в JSONL (переживает перезапуск)."""
        if global_ is not None:
            self._kill_global = bool(global_)
            if persist:
                self._append({"type": "kill_switch", "scope": "global", "active": self._kill_global,
                              "at": self._clock().isoformat()})
        if chat_id is not None and active is not None:
            cid = int(chat_id)
            if active:
                self._kill_chats.add(cid)
            else:
                self._kill_chats.discard(cid)
            if persist:
                self._append({"type": "kill_switch", "scope": "chat", "chat_id": cid, "active": bool(active),
                              "at": self._clock().isoformat()})

    # ------------------------------------------------------------ журнал
    def _append(self, obj: dict[str, Any]) -> None:
        self.journal.append(obj)
        if self._journal_file is not None:
            self._journal_file.append(obj)

    # ------------------------------------------------------------ ретраи
    def _send_with_retry(self, admin_id: int, text: str) -> tuple[bool, str, int, str]:
        """Отправка одному админу. Возвращает (ok, error_kind, attempts, detail)."""
        attempts = 0
        last_kind = ""
        last_detail = ""
        max_attempts = max(1, int(self.config.max_retries))
        while attempts < max_attempts:
            attempts += 1
            try:
                self.api.send_message(admin_id, text)
                return True, "", attempts, ""
            except TelegramError as exc:
                last_kind, last_detail = exc.kind, str(exc.description or "")
                if not exc.retryable or attempts >= max_attempts:
                    return False, last_kind, attempts, last_detail
                if exc.code == 429:
                    delay = float(exc.retry_after if exc.retry_after is not None else 1)
                else:
                    delay = self.config.retry_base_seconds * (2 ** (attempts - 1))
                self.retry_log.append(("send_message", attempts, delay))
                self._sleep(delay)
        return False, last_kind or "other", attempts, last_detail

    # ------------------------------------------------------------ уведомление
    @staticmethod
    def _text(chat_id: int, message_id: int, user_id: int, risk_level: str, risk_score: int,
              matched_rules: Iterable[str]) -> str:
        rules = ", ".join(str(r) for r in matched_rules) or "—"
        return (f"🛡 Модерация (high, риск {risk_score})\n"
                f"Чат {chat_id}, сообщение {message_id}, участник {user_id}\n"
                f"Правила: {rules}\n"
                f"Пилот Stage 1: автоматических действий нет; ответьте администратору вручную при необходимости.")

    def notify(self, chat_id: int, message_id: int, user_id: int, risk_level: str,
               risk_score: int, matched_rules: Iterable[str] = ()) -> dict[str, Any]:
        """Уведомить админов о событии. Возвращает сводку попытки.

        Условия отправки: risk_level == 'high' (medium OFF), kill-switch не активен,
        по (chat_id, message_id) не было успешной доставки в окне notify_dedupe_seconds.
        """
        chat_id, message_id, user_id = int(chat_id), int(message_id), int(user_id)
        matched = list(matched_rules)
        summary: dict[str, Any] = {"sent": False, "reason": "", "delivered_to": [], "errors": []}
        if risk_level != "high" or risk_level not in self.config.notify_levels:
            summary["reason"] = f"level_filtered:{risk_level}"
            return summary
        if self.kill_switch_active(chat_id):
            summary["reason"] = "kill_switch"
            self._append({"type": "notify_blocked", "chat_id": chat_id, "message_id": message_id,
                          "reason": "kill_switch", "at": self._clock().isoformat()})
            return summary
        now = self._clock()
        last = self._notified.get((chat_id, message_id))
        if last is not None and (now - last).total_seconds() < self.config.notify_dedupe_seconds:
            summary["reason"] = "duplicate"
            return summary
        rules = matched
        text = self._text(chat_id, message_id, user_id, risk_level, risk_score, rules)
        delivered: list[int] = []
        for admin_id in sorted(self.admin_ids):
            ok, kind, attempts, detail = self._send_with_retry(admin_id, text)
            if ok:
                delivered.append(admin_id)
                self._append({"type": "delivered", "chat_id": chat_id, "message_id": message_id,
                              "user_id": user_id, "admin_id": admin_id, "risk_level": risk_level,
                              "risk_score": risk_score, "matched_rules": rules, "attempts": attempts,
                              "at": self._clock().isoformat()})
            else:
                summary["errors"].append({"admin_id": admin_id, "error": kind, "attempts": attempts})
                self._append({"type": "delivery_error", "chat_id": chat_id, "message_id": message_id,
                              "user_id": user_id, "admin_id": admin_id, "error": kind,
                              "attempts": attempts, "detail": detail[:200],
                              "at": self._clock().isoformat()})
        if delivered:
            # Момент успешной доставки — clock() уже после ретраев; окно дедупликации отсчитывается от него.
            self._notified[(chat_id, message_id)] = self._clock()
            summary["sent"] = True
            summary["reason"] = "sent"
            summary["delivered_to"] = delivered
        else:
            summary["reason"] = "all_failed" if self.admin_ids else "no_admins"
        return summary

    # ------------------------------------------------------------ диагностика
    def state_view(self) -> dict[str, Any]:
        return {
            "kill_switch_global": self._kill_global,
            "kill_switch_chats": sorted(self._kill_chats),
            "notified": len(self._notified),
            "journal_entries": len(self.journal),
            "corrupted_lines": self.corrupted_lines,
            "policy": {"notify_levels": list(self.config.notify_levels), "auto_delete": STAGE1_AUTO_DELETE,
                       "restrict": STAGE1_RESTRICT, "bans": STAGE1_BANS},
        }

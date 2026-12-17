"""Тесты операционного контура Этапа 1 (только уведомления `high`) — Fake Bot API, без сети/БД.

Проверяется: доставка только high (medium OFF), обработка ошибок отправки (400/403 — одна
попытка, 429/5xx/сеть — ретраи с backoff), дубли при повторном событии и после перезапуска,
JSONL-журнал (append, без текста сообщений), kill-switch глобальный и на чат (на лету и после
перезапуска), политика Stage 1 (auto-delete/restrict/bans OFF), и что вызывается ТОЛЬКО
`send_message` — никаких delete/restrict/ban и запросов прав.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.quality.ops_prototype import FakeBotAPI, NetworkError, TelegramError  # noqa: E402
from tests.quality.ops_stage1 import (  # noqa: E402
    ALLOWED_API_METHODS, STAGE1_AUTO_DELETE, STAGE1_BANS, STAGE1_NOTIFY_LEVELS, STAGE1_RESTRICT,
    Stage1ConfigError, Stage1Notifier, Stage1Policy, stage1_config,
)

ADMIN = 900000777
ADMIN2 = 900000779
CHAT = -1009000000001
MSG = 4242
USER = 900000001


def _clock_box(start: datetime | None = None):
    box = [start or datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)]
    return box, (lambda: box[0])


class Stage1NotifierTest(unittest.TestCase):
    def _notifier(self, api=None, admin_ids=(ADMIN,), **cfg_kw):
        api = api or FakeBotAPI()
        cfg = stage1_config(**cfg_kw)
        n = Stage1Notifier(api, cfg, admin_ids=frozenset(admin_ids), sleep=lambda s: None)
        return api, n

    # ------------------------------------------------------------ политика
    def test_policy_defaults_are_pilot(self) -> None:
        self.assertEqual(STAGE1_NOTIFY_LEVELS, ("high",))
        self.assertFalse(STAGE1_AUTO_DELETE)
        self.assertFalse(STAGE1_RESTRICT)
        self.assertFalse(STAGE1_BANS)
        self.assertTrue(Stage1Policy().is_pilot_default)
        cfg = stage1_config()
        self.assertEqual(tuple(cfg.notify_levels), ("high",))

    def test_policy_rejects_enabling_forbidden(self) -> None:
        with self.assertRaises(Stage1ConfigError):
            stage1_config(notify_levels=("high", "medium"))
        with self.assertRaises(Stage1ConfigError):
            stage1_config(notify_levels=("medium",))
        with self.assertRaises(Stage1ConfigError):
            stage1_config(auto_delete=True)
        with self.assertRaises(Stage1ConfigError):
            stage1_config(restrict=True)
        with self.assertRaises(Stage1ConfigError):
            stage1_config(bans=True)
        # прямое создание с medium-конфигом также запрещено
        from tests.quality.ops_prototype import OpsConfig
        with self.assertRaises(Stage1ConfigError):
            Stage1Notifier(FakeBotAPI(), OpsConfig(notify_levels=("high", "medium")),
                           admin_ids=frozenset({ADMIN}), sleep=lambda s: None)

    # ------------------------------------------------------------ отправка только high
    def test_high_delivered_once_to_all_admins(self) -> None:
        api, n = self._notifier(admin_ids=(ADMIN, ADMIN2))
        r = n.notify(CHAT, MSG, USER, "high", 20, ["self_promo", "suspicious_domain"])
        self.assertTrue(r["sent"])
        self.assertEqual(r["delivered_to"], [ADMIN, ADMIN2])
        self.assertEqual([c[0] for c in api.calls], ["send_message", "send_message"])
        self.assertEqual([c[1]["chat_id"] for c in api.calls], [ADMIN, ADMIN2])
        # в личку админам, а не в чат
        self.assertNotIn(CHAT, [c[1]["chat_id"] for c in api.calls])
        self.assertTrue(all(m in ALLOWED_API_METHODS for m, _ in api.calls))

    def test_medium_and_low_not_notified(self) -> None:
        api, n = self._notifier()
        r_m = n.notify(CHAT, MSG, USER, "medium", 8, ["suspicious_domain"])
        r_l = n.notify(CHAT, MSG + 1, USER, "low", 2, [])
        self.assertFalse(r_m["sent"])
        self.assertEqual(r_m["reason"], "level_filtered:medium")
        self.assertFalse(r_l["sent"])
        self.assertEqual(api.calls, [])

    def test_only_send_message_ever_called(self) -> None:
        api, n = self._notifier(admin_ids=(ADMIN, ADMIN2))
        for lvl, msg in (("high", 1), ("medium", 2), ("low", 3), ("high", 4)):
            n.notify(CHAT, msg, USER, lvl, 20 if lvl == "high" else 9, ["self_promo"])
        n.set_kill_switch(global_=True)
        n.notify(CHAT, 5, USER, "high", 20, [])
        self.assertEqual(set(m for m, _ in api.calls), {"send_message"})
        self.assertEqual(api.deleted, set())
        self.assertEqual(api.restricted, {})
        # в вызовах нет запросов прав/параметров про delete/restrict/ban
        blob = json.dumps(api.calls, ensure_ascii=False, default=str).lower()
        for forbidden in ("can_delete_messages", "can_restrict_members", "delete_message", "restrict_chat_member",
                          "ban_chat_member", "auto_delete", "enforced"):
            self.assertNotIn(forbidden, blob)

    def test_no_auto_actions_methods_exist(self) -> None:
        n = Stage1Notifier(FakeBotAPI(), admin_ids=frozenset({ADMIN}), sleep=lambda s: None)
        for name in ("confirm_delete", "confirm_restrict", "confirm", "ban", "delete_message",
                     "restrict_chat_member"):
            self.assertFalse(hasattr(n, name), name)

    # ------------------------------------------------------------ ошибки и ретраи
    def test_403_not_retried_and_other_admin_still_notified(self) -> None:
        api, n = self._notifier(admin_ids=(ADMIN, ADMIN2))
        api.fail_sequence["send_message"] = [TelegramError(403, description="bot was blocked by the user")]
        r = n.notify(CHAT, MSG, USER, "high", 20, ["self_promo"])
        self.assertTrue(r["sent"])
        self.assertEqual(r["delivered_to"], [ADMIN2])
        self.assertEqual(r["errors"], [{"admin_id": ADMIN, "error": "forbidden", "attempts": 1}])
        # 403 не ретраился: на ADMIN — 1 попытка, на ADMIN2 — 1
        self.assertEqual(len(api.calls), 2)
        self.assertEqual(n.retry_log, [])
        errs = [e for e in n.journal if e["type"] == "delivery_error"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["error"], "forbidden")
        self.assertEqual(errs[0]["admin_id"], ADMIN)

    def test_400_not_retried(self) -> None:
        api, n = self._notifier()
        api.fail_next["send_message"] = TelegramError(400, description="chat not found")
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertFalse(r["sent"])
        self.assertEqual(r["errors"], [{"admin_id": ADMIN, "error": "bad_request", "attempts": 1}])
        self.assertEqual(len(api.calls), 1)
        self.assertEqual(n.retry_log, [])

    def test_429_retry_after_then_success(self) -> None:
        box, clock = _clock_box()
        api = FakeBotAPI()
        n = Stage1Notifier(api, stage1_config(), admin_ids=frozenset({ADMIN}), clock=clock, sleep=lambda s: None)
        api.fail_sequence["send_message"] = [TelegramError(429, retry_after=7), None]
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertTrue(r["sent"])
        self.assertEqual(len(api.calls), 2)
        self.assertEqual(n.retry_log, [("send_message", 1, 7.0)])
        delivered = [e for e in n.journal if e["type"] == "delivered"]
        self.assertEqual(delivered[0]["attempts"], 2)

    def test_5xx_backoff_then_success(self) -> None:
        api, n = self._notifier(retry_base_seconds=0.5)
        api.fail_sequence["send_message"] = [TelegramError(502), TelegramError(503), None]
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertTrue(r["sent"])
        self.assertEqual([d for _, _, d in n.retry_log], [0.5, 1.0])
        self.assertEqual(len(api.calls), 3)

    def test_5xx_exhausts_retries_then_error(self) -> None:
        api, n = self._notifier(retry_base_seconds=0.5, max_retries=3)
        api.fail_sequence["send_message"] = [TelegramError(500)] * 3
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertFalse(r["sent"])
        self.assertEqual(r["reason"], "all_failed")
        self.assertEqual(r["errors"], [{"admin_id": ADMIN, "error": "server_error", "attempts": 3}])
        self.assertEqual(len(api.calls), 3)
        self.assertEqual([d for _, _, d in n.retry_log], [0.5, 1.0])

    def test_network_error_retried_then_success(self) -> None:
        api, n = self._notifier()
        api.fail_sequence["send_message"] = [NetworkError("timeout"), None]
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertTrue(r["sent"])
        self.assertEqual(len(api.calls), 2)
        self.assertEqual(n.retry_log, [("send_message", 1, 0.5)])

    def test_network_error_exhausted(self) -> None:
        api, n = self._notifier(max_retries=2)
        api.fail_sequence["send_message"] = [NetworkError(), NetworkError(), None]
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertFalse(r["sent"])
        self.assertEqual(r["errors"][0]["error"], "network")
        self.assertEqual(r["errors"][0]["attempts"], 2)
        self.assertEqual(len(api.calls), 2)

    # ------------------------------------------------------------ дубли
    def test_duplicate_event_within_window_not_resent(self) -> None:
        box, clock = _clock_box()
        api = FakeBotAPI()
        n = Stage1Notifier(api, stage1_config(notify_dedupe_seconds=3600), admin_ids=frozenset({ADMIN}),
                           clock=clock, sleep=lambda s: None)
        self.assertTrue(n.notify(CHAT, MSG, USER, "high", 20, [])["sent"])
        box[0] += timedelta(seconds=3599)
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertFalse(r["sent"])
        self.assertEqual(r["reason"], "duplicate")
        self.assertEqual(len(api.calls), 1)
        # по истечении окна — снова можно
        box[0] += timedelta(seconds=2)
        self.assertTrue(n.notify(CHAT, MSG, USER, "high", 20, [])["sent"])
        self.assertEqual(len(api.calls), 2)
        # другое сообщение того же пользователя — не дубль
        self.assertTrue(n.notify(CHAT, MSG + 1, USER, "high", 20, [])["sent"])
        self.assertEqual(len(api.calls), 3)

    def test_failed_delivery_not_marked_delivered_retry_possible(self) -> None:
        api, n = self._notifier()
        api.fail_next["send_message"] = TelegramError(403, description="blocked")
        r1 = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertFalse(r1["sent"])
        r2 = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertTrue(r2["sent"])
        self.assertEqual(len(api.calls), 2)

    # ------------------------------------------------------------ kill-switch
    def test_kill_switch_global_and_chat_initial(self) -> None:
        api, n = self._notifier(kill_switch_global=True)
        r = n.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertFalse(r["sent"])
        self.assertEqual(r["reason"], "kill_switch")
        self.assertEqual(api.calls, [])
        api2, n2 = self._notifier(kill_switch_chats=frozenset({CHAT}))
        r2 = n2.notify(CHAT, MSG, USER, "high", 20, [])
        self.assertEqual(r2["reason"], "kill_switch")
        self.assertEqual(api2.calls, [])
        # другой чат не заблокирован
        self.assertTrue(n2.notify(CHAT + 1, MSG, USER, "high", 20, [])["sent"])

    def test_kill_switch_toggled_at_runtime(self) -> None:
        api, n = self._notifier()
        self.assertTrue(n.notify(CHAT, MSG, USER, "high", 20, [])["sent"])
        n.set_kill_switch(global_=True)
        r = n.notify(CHAT, MSG + 1, USER, "high", 20, [])
        self.assertEqual(r["reason"], "kill_switch")
        self.assertEqual(len(api.calls), 1)
        n.set_kill_switch(global_=False)
        self.assertTrue(n.notify(CHAT, MSG + 2, USER, "high", 20, [])["sent"])
        n.set_kill_switch(chat_id=CHAT, active=True)
        r = n.notify(CHAT, MSG + 3, USER, "high", 20, [])
        self.assertEqual(r["reason"], "kill_switch")
        self.assertTrue(n.notify(CHAT + 1, MSG + 3, USER, "high", 20, [])["sent"])
        n.set_kill_switch(chat_id=CHAT, active=False)
        self.assertTrue(n.notify(CHAT, MSG + 4, USER, "high", 20, [])["sent"])

    # ------------------------------------------------------------ JSONL и перезапуск
    def test_jsonl_journal_format_append_and_no_user_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "stage1_journal.jsonl"
            api = FakeBotAPI()
            n = Stage1Notifier(api, stage1_config(), admin_ids=frozenset({ADMIN, ADMIN2}), journal_path=jp,
                               sleep=lambda s: None)
            api.fail_sequence["send_message"] = [TelegramError(502), None]
            r = n.notify(CHAT, MSG, USER, "high", 20, ["self_promo"])
            self.assertTrue(r["sent"])
            lines = [json.loads(x) for x in jp.read_text(encoding="utf-8").splitlines() if x.strip()]
            self.assertTrue(all(isinstance(x, dict) and "type" in x for x in lines))
            types = [x["type"] for x in lines]
            # ADMIN: 502 -> ретрай ok (attempts=2); ADMIN2: ok (attempts=1) — 3 вызова API,
            # 2 записи delivered в журнале (по одной на админа; attempts фиксирует число попыток).
            self.assertEqual(types, ["delivered", "delivered"])
            self.assertEqual([x["admin_id"] for x in lines], [ADMIN, ADMIN2])
            self.assertEqual([x["attempts"] for x in lines], [2, 1])
            self.assertEqual(len(api.calls), 3)
            self.assertEqual(n.retry_log, [("send_message", 1, 0.5)])
            self.assertEqual(lines[0]["risk_level"], "high")
            self.assertEqual(lines[0]["matched_rules"], ["self_promo"])
            blob = json.dumps(lines, ensure_ascii=False).lower()
            self.assertNotIn("text", blob)
            self.assertNotIn("🛡", blob)
            # каждая запись — отдельная строка (append), файл не перезаписывается
            before = jp.read_text(encoding="utf-8")
            n.notify(CHAT, MSG + 1, USER, "high", 18, [])
            after = jp.read_text(encoding="utf-8")
            self.assertTrue(after.startswith(before))
            self.assertEqual(len([x for x in after.splitlines() if x.strip()]), 4)

    def test_restart_restores_dedupe_and_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "stage1_journal.jsonl"
            api1 = FakeBotAPI()
            n1 = Stage1Notifier(api1, stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            self.assertTrue(n1.notify(CHAT, MSG, USER, "high", 20, ["self_promo"])["sent"])
            n1.set_kill_switch(chat_id=CHAT, active=True)  # persisted

            # перезапуск: новый экземпляр, тот же файл, новый API
            api2 = FakeBotAPI()
            n2 = Stage1Notifier(api2, stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            # kill-switch на чат сохранился после перезапуска
            r_ks = n2.notify(CHAT, MSG + 1, USER, "high", 20, [])
            self.assertEqual(r_ks["reason"], "kill_switch")
            self.assertEqual(api2.calls, [])
            # снимаем kill-switch, снова перезапуск — дубль не отправляется и после перезапуска
            n2.set_kill_switch(chat_id=CHAT, active=False)
            n3 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            r_dup = n3.notify(CHAT, MSG, USER, "high", 20, [])
            self.assertEqual(r_dup["reason"], "duplicate")
            # другое сообщение — доставляется
            self.assertTrue(n2.notify(CHAT + 1, MSG, USER, "high", 20, [])["sent"])
            self.assertEqual(len(api2.calls), 1)
            st = n2.state_view()
            self.assertEqual(st["kill_switch_chats"], [])
            self.assertEqual(st["notified"], 2)
            self.assertEqual(st["corrupted_lines"], 0)
            self.assertFalse(n2.kill_switch_active(CHAT))

    def test_restart_restores_global_kill_switch_and_unlock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "stage1_journal.jsonl"
            n1 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            n1.set_kill_switch(global_=True)
            n2 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            self.assertTrue(n2.kill_switch_active(CHAT))
            n2.set_kill_switch(global_=False)
            n3 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            self.assertFalse(n3.kill_switch_active(CHAT))
            self.assertTrue(n3.notify(CHAT, MSG, USER, "high", 20, [])["sent"])

    def test_config_kill_switch_wins_over_journal_unless_overridden(self) -> None:
        # Явный запрет в конфиге (kill_switch_global=True) действует при старте, даже если журнал пуст.
        api, n = self._notifier(kill_switch_global=True)
        self.assertEqual(n.notify(CHAT, MSG, USER, "high", 20, [])["reason"], "kill_switch")
        self.assertEqual(api.calls, [])
        # Журнал с активным kill-switch перекрывает конфиг по умолчанию (False) — состояние переживает перезапуск.
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "j.jsonl"
            n1 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            n1.set_kill_switch(global_=True)
            n2 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            self.assertEqual(n2.notify(CHAT, MSG, USER, "high", 20, [])["reason"], "kill_switch")

    def test_corrupted_journal_line_tolerated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "j.jsonl"
            n1 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            n1.notify(CHAT, MSG, USER, "high", 20, [])
            with open(jp, "a", encoding="utf-8") as fh:
                fh.write('{"type": "delivered", "chat_id": -100')  # обрыв записи
            n2 = Stage1Notifier(FakeBotAPI(), stage1_config(), admin_ids=frozenset({ADMIN}), journal_path=jp,
                                sleep=lambda s: None)
            self.assertEqual(n2.corrupted_lines, 1)
            self.assertEqual(n2.notify(CHAT, MSG, USER, "high", 20, [])["reason"], "duplicate")
            self.assertTrue(n2.notify(CHAT, MSG + 1, USER, "high", 20, [])["sent"])

    def test_medium_event_notification_impossible_even_if_config_says_high_only(self) -> None:
        # Дополнительная страховка: даже прямой вызов с risk_level='medium' при notify_levels=('high',)
        # фильтруется, и journal не получает записей delivered.
        api, n = self._notifier()
        r = n.notify(CHAT, MSG, USER, "medium", 12, ["self_promo"])
        self.assertFalse(r["sent"])
        self.assertEqual(api.calls, [])
        self.assertEqual([e for e in n.journal if e["type"] == "delivered"], [])


if __name__ == "__main__":
    unittest.main()

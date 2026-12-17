"""Тесты изолированного прототипа операционного контура (C, v2) — Fake Bot API, без сети/БД."""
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

from tests.quality.ops_prototype import (  # noqa: E402
    FakeBotAPI, ModerationOps, NetworkError, OpsConfig, TelegramError,
)

ADMIN = 900000777
ADMIN2 = 900000779
OTHER = 900000778
CHAT = -1009000000001
MSG = 4242
USER = 900000001


def _clock_box(start: datetime | None = None):
    box = [start or datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)]
    return box, (lambda: box[0])


class OpsPrototypeTest(unittest.TestCase):
    def _ops(self, **cfg_kw):
        api = FakeBotAPI()
        cfg = OpsConfig(**cfg_kw)
        ops = ModerationOps(api, cfg, admin_ids=frozenset({ADMIN}), sleep=lambda s: None)
        return api, ops

    # ------------------------------------------------------------ v1-совместимые проверки
    def test_high_event_notifies_admins_once(self) -> None:
        api, ops = self._ops()
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, ["self_promo", "suspicious_domain"]))
        self.assertFalse(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, ["self_promo"]))  # дедупликация
        self.assertEqual(len(api.calls), 1)
        self.assertEqual(api.calls[0][0], "send_message")
        self.assertEqual(api.calls[0][1]["chat_id"], ADMIN)

    def test_medium_not_notified_by_default(self) -> None:
        api, ops = self._ops()
        self.assertFalse(ops.on_moderation_event(CHAT, MSG, USER, "medium", 8, ["suspicious_domain"]))
        self.assertEqual(api.calls, [])

    def test_confirm_deletes_and_restricts_and_is_idempotent(self) -> None:
        api, ops = self._ops()
        rec1 = ops.confirm(ADMIN, CHAT, MSG, USER)
        rec2 = ops.confirm(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec1.result, "ok")
        self.assertIs(rec1, rec2)
        methods = [c[0] for c in api.calls]
        self.assertEqual(methods, ["delete_message", "restrict_chat_member"])
        self.assertIn((CHAT, MSG), api.deleted)
        self.assertEqual(len(ops.journal), 1)

    def test_non_admin_denied(self) -> None:
        api, ops = self._ops()
        rec = ops.confirm(OTHER, CHAT, MSG, USER)
        self.assertEqual(rec.result, "denied:not_admin")
        self.assertEqual(api.calls, [])

    def test_kill_switch_global_and_chat(self) -> None:
        api, ops = self._ops(kill_switch_global=True)
        self.assertEqual(ops.confirm(ADMIN, CHAT, MSG, USER).result, "denied:kill_switch")
        self.assertEqual(api.calls, [])
        api2, ops2 = self._ops(kill_switch_chats=frozenset({CHAT}))
        self.assertEqual(ops2.confirm(ADMIN, CHAT, MSG, USER).result, "denied:kill_switch")
        self.assertEqual(api2.calls, [])

    def test_dismiss_is_journaled_and_idempotent(self) -> None:
        api, ops = self._ops()
        r1 = ops.dismiss(ADMIN, CHAT, MSG)
        r2 = ops.dismiss(ADMIN, CHAT, MSG)
        self.assertEqual(r1.result, "ok")
        self.assertIs(r1, r2)
        self.assertEqual(api.calls, [])
        self.assertEqual(len(ops.journal), 1)

    def test_telegram_errors_are_classified(self) -> None:
        api, ops = self._ops()
        api.fail_next["delete_message"] = TelegramError(403, description="not enough rights")
        # 429 с retry_after=0 -> пауза 0 с, но 3 попытки подряд завершаются ошибкой
        api.fail_sequence["restrict_chat_member"] = [TelegramError(429, retry_after=0)] * 3
        rec = ops.confirm(ADMIN, CHAT, MSG, USER)
        # 403 не ретраится, 429 ретраится до max_retries (3) и затем ошибка; оба действия не выполнены.
        self.assertEqual(rec.result, "error:delete:forbidden;restrict:rate_limited")
        self.assertEqual(rec.attempts, 3)
        self.assertEqual([c[0] for c in api.calls].count("delete_message"), 1)
        self.assertEqual([c[0] for c in api.calls].count("restrict_chat_member"), 3)

    def test_notify_error_does_not_raise(self) -> None:
        api, ops = self._ops()
        # 403 (бот заблокирован админом) — не ретраится, не роняет обработчик
        api.fail_next["send_message"] = TelegramError(403, description="bot was blocked by the user")
        self.assertFalse(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))
        self.assertEqual(ops.journal[-1].result, "error:forbidden")
        # после неудачной отправки уведомление не «съедено» дедупликацией — повтор возможен
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))

    def test_clock_injection(self) -> None:
        t = [datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)]
        api = FakeBotAPI()
        ops = ModerationOps(api, OpsConfig(), admin_ids=frozenset({ADMIN}), clock=lambda: t[0], sleep=lambda s: None)
        ops.confirm(ADMIN, CHAT, MSG, USER)
        restrict_call = [c for c in api.calls if c[0] == "restrict_chat_member"][0]
        self.assertEqual(restrict_call[1]["until"], datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc))

    # ------------------------------------------------------------ v2: независимые операции
    def test_split_delete_only_does_not_restrict(self) -> None:
        api, ops = self._ops()
        rec = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "ok")
        self.assertEqual(rec.key, f"{CHAT}:{MSG}:confirm_delete")
        self.assertEqual([c[0] for c in api.calls], ["delete_message"])
        self.assertEqual(api.restricted, {})

    def test_split_restrict_only_does_not_delete(self) -> None:
        api, ops = self._ops()
        rec = ops.confirm_restrict(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "ok")
        self.assertEqual(rec.key, f"{CHAT}:{MSG}:confirm_restrict")
        self.assertEqual([c[0] for c in api.calls], ["restrict_chat_member"])
        self.assertEqual(api.deleted, set())

    def test_split_operations_have_independent_confirmations_and_keys(self) -> None:
        api, ops = self._ops()
        r_d = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        r_r = ops.confirm_restrict(ADMIN, CHAT, MSG, USER)
        self.assertIsNot(r_d, r_r)
        self.assertEqual(len(ops.journal), 2)
        # повтор каждой операции идемпотентен и не вызывает API
        calls = len(api.calls)
        self.assertIs(ops.confirm_delete(ADMIN, CHAT, MSG, USER), r_d)
        self.assertIs(ops.confirm_restrict(ADMIN, CHAT, MSG, USER), r_r)
        self.assertEqual(len(api.calls), calls)

    def test_split_delete_failure_does_not_block_restrict(self) -> None:
        api, ops = self._ops()
        api.fail_next["delete_message"] = TelegramError(400, description="message to delete not found")
        r_d = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        self.assertEqual(r_d.result, "error:delete:bad_request")
        self.assertEqual(r_d.attempts, 1)  # 400 не ретраится
        r_r = ops.confirm_restrict(ADMIN, CHAT, MSG, USER)
        self.assertEqual(r_r.result, "ok")
        self.assertIn((CHAT, USER), api.restricted)

    def test_split_restrict_failure_does_not_block_delete(self) -> None:
        api, ops = self._ops()
        api.fail_next["restrict_chat_member"] = TelegramError(403, description="not enough rights")
        r_r = ops.confirm_restrict(ADMIN, CHAT, MSG, USER)
        self.assertEqual(r_r.result, "error:restrict:forbidden")
        self.assertEqual(r_r.attempts, 1)
        r_d = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        self.assertEqual(r_d.result, "ok")
        self.assertIn((CHAT, MSG), api.deleted)

    def test_split_non_admin_and_kill_switch(self) -> None:
        api, ops = self._ops()
        self.assertEqual(ops.confirm_delete(OTHER, CHAT, MSG, USER).result, "denied:not_admin")
        self.assertEqual(ops.confirm_restrict(OTHER, CHAT, MSG, USER).result, "denied:not_admin")
        self.assertEqual(api.calls, [])
        ops.set_kill_switch(chat_id=CHAT, active=True)
        self.assertEqual(ops.confirm_delete(ADMIN, CHAT, MSG, USER).result, "denied:kill_switch")
        self.assertEqual(ops.confirm_restrict(ADMIN, CHAT, MSG, USER).result, "denied:kill_switch")
        self.assertEqual(api.calls, [])
        # kill-switch по другому чату не мешает
        self.assertEqual(ops.confirm_delete(ADMIN, CHAT + 1, MSG, USER).result, "ok")

    def test_kill_switch_toggled_between_operations(self) -> None:
        api, ops = self._ops()
        self.assertEqual(ops.confirm_delete(ADMIN, CHAT, MSG, USER).result, "ok")
        ops.set_kill_switch(global_=True)
        self.assertEqual(ops.confirm_restrict(ADMIN, CHAT, MSG, USER).result, "denied:kill_switch")
        self.assertEqual([c[0] for c in api.calls], ["delete_message"])
        ops.set_kill_switch(global_=False)
        self.assertEqual(ops.confirm_restrict(ADMIN, CHAT, MSG, USER).result, "ok")

    def test_kill_switch_blocks_notifications(self) -> None:
        api, ops = self._ops(kill_switch_global=True)
        self.assertFalse(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))
        self.assertEqual(api.calls, [])

    def test_notify_one_admin_failure_does_not_block_other(self) -> None:
        api = FakeBotAPI()
        ops = ModerationOps(api, OpsConfig(), admin_ids=frozenset({ADMIN, ADMIN2}), sleep=lambda s: None)
        api.fail_sequence["send_message"] = [TelegramError(403, description="bot was blocked by the user")]
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, ["self_promo"]))
        recipients = [c[1]["chat_id"] for c in api.calls]
        self.assertEqual(recipients, [ADMIN, ADMIN2])
        self.assertEqual([r.result for r in ops.journal], ["error:forbidden"])

    def test_notify_dedupe_expires_after_window(self) -> None:
        box, clock = _clock_box()
        api = FakeBotAPI()
        ops = ModerationOps(api, OpsConfig(notify_dedupe_seconds=3600), admin_ids=frozenset({ADMIN}),
                            clock=clock, sleep=lambda s: None)
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))
        box[0] += timedelta(seconds=3599)
        self.assertFalse(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))
        box[0] += timedelta(seconds=2)
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))

    def test_medium_notified_when_enabled(self) -> None:
        api, ops = self._ops(notify_levels=("high", "medium"))
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "medium", 8, ["self_promo"]))
        self.assertEqual(len(api.calls), 1)

    def test_retry_429_then_success(self) -> None:
        api, ops = self._ops()
        api.fail_sequence["delete_message"] = [TelegramError(429, retry_after=7), None]
        rec = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "ok")
        self.assertEqual(rec.attempts, 2)
        self.assertEqual(ops.retry_log, [("delete_message", 1, 7.0)])

    def test_retry_5xx_backoff_then_failure(self) -> None:
        api, ops = self._ops(retry_base_seconds=0.5)
        api.fail_next["restrict_chat_member"] = TelegramError(502, description="bad gateway")
        # fail_next срабатывает один раз; добавим ещё две ошибки подряд
        api.fail_sequence["restrict_chat_member"] = [TelegramError(502), TelegramError(503)]
        rec = ops.confirm_restrict(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "error:restrict:server_error")
        self.assertEqual(rec.attempts, 3)
        self.assertEqual([d for _, _, d in ops.retry_log], [0.5, 1.0])

    def test_network_error_retried_then_classified(self) -> None:
        api, ops = self._ops()
        api.fail_sequence["delete_message"] = [NetworkError(), NetworkError(), NetworkError()]
        rec = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "error:delete:network")
        self.assertEqual(rec.attempts, 3)

    def test_bad_request_not_retried(self) -> None:
        api, ops = self._ops()
        api.fail_next["delete_message"] = TelegramError(400, description="message can't be deleted")
        rec = ops.confirm_delete(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "error:delete:bad_request")
        self.assertEqual(rec.attempts, 1)
        self.assertEqual(ops.retry_log, [])

    def test_partial_execution_in_combined_confirm(self) -> None:
        api, ops = self._ops()
        api.fail_next["restrict_chat_member"] = TelegramError(403, description="not enough rights")
        rec = ops.confirm(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "partial:delete=ok;restrict=forbidden")
        self.assertIn((CHAT, MSG), api.deleted)
        self.assertEqual(api.restricted, {})

    def test_combined_confirm_retries_only_retryable_side(self) -> None:
        api, ops = self._ops()
        api.fail_sequence["delete_message"] = [TelegramError(429, retry_after=1), None]
        api.fail_next["restrict_chat_member"] = TelegramError(400, description="bad user")
        rec = ops.confirm(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "partial:delete=ok;restrict=bad_request")
        self.assertEqual([c[0] for c in api.calls].count("delete_message"), 2)
        self.assertEqual([c[0] for c in api.calls].count("restrict_chat_member"), 1)

    # ------------------------------------------------------------ v2: персистентность журнала
    def test_journal_persists_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "journal.jsonl"
            api1 = FakeBotAPI()
            ops1 = ModerationOps(api1, OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            r1 = ops1.confirm_delete(ADMIN, CHAT, MSG, USER)
            self.assertTrue(ops1.on_moderation_event(CHAT, MSG, USER, "high", 20, ["self_promo"]))
            self.assertEqual(len(ops1.journal), 1)  # confirm_delete (успешное уведомление пишется только в файл дедупликации)
            self.assertEqual(r1.result, "ok")
            self.assertTrue(jp.exists())

            # «перезапуск процесса»: новый экземпляр с тем же файлом и новым FakeBotAPI
            api2 = FakeBotAPI()
            ops2 = ModerationOps(api2, OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            self.assertEqual(len(ops2.journal), 1)  # confirm_delete восстановлена; дедупликация уведомлений тоже
            rec = ops2.confirm_delete(ADMIN, CHAT, MSG, USER)
            self.assertEqual(rec.key, r1.key)
            self.assertEqual(rec.result, "ok")
            self.assertEqual(api2.calls, [])  # идемпотентность пережила перезапуск
            # дедупликация уведомлений пережила перезапуск
            self.assertFalse(ops2.on_moderation_event(CHAT, MSG, USER, "high", 20, []))
            self.assertEqual(api2.calls, [])
            # остальные операции по тому же сообщению независимы
            self.assertEqual(ops2.confirm_restrict(ADMIN, CHAT, MSG, USER).result, "ok")
            self.assertEqual([c[0] for c in api2.calls], ["restrict_chat_member"])

    def test_journal_denied_persists(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "journal.jsonl"
            api1 = FakeBotAPI()
            ops1 = ModerationOps(api1, OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            ops1.confirm_restrict(OTHER, CHAT, MSG, USER)
            ops2 = ModerationOps(FakeBotAPI(), OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            self.assertEqual(len(ops2.journal), 1)
            self.assertEqual(ops2.journal[0].result, "denied:not_admin")

    def test_journal_tolerates_corrupted_line(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "journal.jsonl"
            api1 = FakeBotAPI()
            ops1 = ModerationOps(api1, OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            ops1.confirm_delete(ADMIN, CHAT, MSG, USER)
            with open(jp, "a", encoding="utf-8") as fh:
                fh.write('{"type": "action", "record": {"key": "broken"')  # обрыв записи
            ops2 = ModerationOps(FakeBotAPI(), OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            self.assertEqual(ops2._journal_file.corrupted_lines, 1)
            self.assertEqual(len(ops2.journal), 1)
            self.assertEqual(ops2.confirm_delete(ADMIN, CHAT, MSG, USER).result, "ok")

    def test_journal_file_format_is_jsonl_without_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "journal.jsonl"
            ops = ModerationOps(FakeBotAPI(), OpsConfig(), admin_ids=frozenset({ADMIN}), journal_path=jp, sleep=lambda s: None)
            ops.confirm_restrict(ADMIN, CHAT, MSG, USER)
            lines = [json.loads(x) for x in jp.read_text(encoding="utf-8").splitlines() if x.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["type"], "action")
            rec = lines[0]["record"]
            self.assertEqual(rec["key"], f"{CHAT}:{MSG}:confirm_restrict")
            self.assertEqual(rec["action"], "confirm_restrict")
            self.assertNotIn("text", rec)


if __name__ == "__main__":
    unittest.main()

"""Тесты изолированного прототипа операционного контура (C) — Fake Bot API, без сети/БД."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.quality.ops_prototype import FakeBotAPI, ModerationOps, OpsConfig, TelegramError  # noqa: E402

ADMIN = 900000777
OTHER = 900000778
CHAT = -1009000000001
MSG = 4242
USER = 900000001


class OpsPrototypeTest(unittest.TestCase):
    def _ops(self, **cfg_kw):
        api = FakeBotAPI()
        cfg = OpsConfig(**cfg_kw)
        ops = ModerationOps(api, cfg, admin_ids=frozenset({ADMIN}))
        return api, ops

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
        api.fail_next["restrict_chat_member"] = TelegramError(429, retry_after=5, description="too many requests")
        rec = ops.confirm(ADMIN, CHAT, MSG, USER)
        self.assertEqual(rec.result, "error:delete:forbidden")
        self.assertIn("delete=403", rec.detail)
        self.assertIn("restrict=429", rec.detail)

    def test_notify_error_does_not_raise(self) -> None:
        api, ops = self._ops()
        api.fail_next["send_message"] = TelegramError(429, retry_after=1, description="flood")
        self.assertTrue(ops.on_moderation_event(CHAT, MSG, USER, "high", 20, []))
        self.assertEqual(ops.journal[-1].result, "error:rate_limited")

    def test_clock_injection(self) -> None:
        t = [datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)]
        api = FakeBotAPI()
        ops = ModerationOps(api, OpsConfig(), admin_ids=frozenset({ADMIN}), clock=lambda: t[0])
        ops.confirm(ADMIN, CHAT, MSG, USER)
        restrict_call = [c for c in api.calls if c[0] == "restrict_chat_member"][0]
        self.assertEqual(restrict_call[1]["until"], datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()

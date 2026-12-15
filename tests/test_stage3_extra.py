"""Юнит-тесты этапа 3 (дополнительно): /stats для админа, /purge, feature-детали."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.members import MemberRepository  # noqa: E402
from app.services.messages import MessageRepository, extract_features  # noqa: E402
from app.services.stats import StatsService  # noqa: E402
from fake_db import FakeDB, FakeMessage  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class AdminCommandsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getenv("ADMIN_IDS")
        os.environ["ADMIN_IDS"] = "100"

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("ADMIN_IDS", None)
        else:
            os.environ["ADMIN_IDS"] = self._old

    def test_stats_admin_gets_rendered_report(self) -> None:
        from app.handlers.commands import cmd_stats

        db = FakeDB(now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc))
        now = db.now
        run(MemberRepository(db).upsert_activity(1, "a", "A", None))
        run(MessageRepository(db).record(1, -5, 1, now, extract_features(FakeMessage(text="hello"))))
        svc = StatsService(db)

        class U:
            id = 100

        class M:
            from_user = U()
            text = "/stats"
            answers: list[str] = []

            async def answer(self, text, **kw):
                M.answers.append(text)

        run(cmd_stats(M(), svc))
        self.assertEqual(len(M.answers), 1)
        for needle in ("Зарегистрированных участников: 1", "Обработано сообщений: 1",
                       "за 24 часа", "Новых участников", "Последнее обработанное сообщение"):
            self.assertIn(needle, M.answers[0])

    def test_purge_admin_runs_and_regular_denied(self) -> None:
        from app.handlers.commands import cmd_purge

        class U:
            id = 100

        class M:
            from_user = U()
            text = "/purge 7"
            answers: list[str] = []

            async def answer(self, text, **kw):
                M.answers.append(text)

        class MsgSvc:
            called = None

            async def purge_old(self, days):
                MsgSvc.called = days
                return (3, 2)

        run(cmd_purge(M(), MsgSvc()))
        self.assertEqual(MsgSvc.called, 7)
        self.assertIn("Удалено сообщений (метаданных): 3", M.answers[0])

        class U2:
            id = 999

        class M2:
            from_user = U2()
            text = "/purge"
            answers: list[str] = []

            async def answer(self, text, **kw):
                M2.answers.append(text)

        MsgSvc.called = None
        run(cmd_purge(M2(), MsgSvc()))
        self.assertIsNone(MsgSvc.called)
        self.assertIn("только администраторам", M2.answers[0])


class FeaturesDetailTest(unittest.TestCase):
    def test_text_link_entity(self) -> None:
        class Ent:
            type = "text_link"
            url = "https://t.me/channel"

        f = extract_features(FakeMessage(text="жми сюда", entities=[Ent()]))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_preview, "https://t.me/channel")

    def test_media_file_id(self) -> None:
        class Doc:
            file_id = "BQACAgIAAxkBAA"

        f = extract_features(FakeMessage(document=Doc(), caption="файл"))
        self.assertEqual(f.message_type, "document")
        self.assertEqual(f.media_file_id, "BQACAgIAAxkBAA")

    def test_many_links_capped(self) -> None:
        text = " ".join(f"https://example.com/{i}" for i in range(25))
        f = extract_features(FakeMessage(text=text))
        self.assertEqual(f.link_count, 25)
        self.assertLessEqual(len(f.links_preview), 500)
        self.assertEqual(len(f.links_preview.split(",")), 10)


if __name__ == "__main__":
    unittest.main()

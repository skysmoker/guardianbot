"""Тесты этапа 3 (базовые): участники, сообщения, дублирование, статистика, доступ."""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.middlewares.admin import is_admin  # noqa: E402
from app.services.members import MemberRepository  # noqa: E402
from app.services.messages import (  # noqa: E402
    MessageRepository,
    extract_features,
    normalize_text,
    text_hash,
)
from app.services.stats import StatsService  # noqa: E402
from fake_db import FakeDB, FakeMessage  # noqa: E402

DAY = timedelta(days=1)


def run(coro):
    return asyncio.run(coro)


class MemberRepositoryTest(unittest.TestCase):
    def test_register_new_member(self) -> None:
        db = FakeDB()
        repo = MemberRepository(db)
        run(repo.upsert_activity(101, "alice", "Alice", "Smith"))
        member = run(repo.get(101))
        self.assertIsNotNone(member)
        self.assertEqual(member.user_id, 101)
        self.assertEqual(member.username, "alice")
        self.assertEqual(member.first_name, "Alice")
        self.assertEqual(member.last_name, "Smith")
        self.assertEqual(member.message_count, 1)
        self.assertEqual(member.status, "active")
        self.assertEqual(member.first_seen_at, member.last_activity_at)

    def test_update_existing_member_keep_first_seen(self) -> None:
        db = FakeDB()
        repo = MemberRepository(db)
        run(repo.upsert_activity(102, "oldname", "Old", "Name"))
        first_seen = run(repo.get(102)).first_seen_at
        run(repo.upsert_activity(102, "newname", "New", "Person"))
        member = run(repo.get(102))
        self.assertEqual(member.username, "newname")
        self.assertEqual(member.first_name, "New")
        self.assertEqual(member.last_name, "Person")
        self.assertEqual(member.first_seen_at, first_seen)
        self.assertEqual(member.message_count, 2)
        self.assertEqual(member.status, "active")

    def test_touch_does_not_increment_messages(self) -> None:
        db = FakeDB()
        repo = MemberRepository(db)
        run(repo.touch(103, "u", "U", None))
        run(repo.touch(103, "u2", "U2", None))
        member = run(repo.get(103))
        self.assertEqual(member.message_count, 0)
        self.assertEqual(member.username, "u2")
        self.assertEqual(member.status, "active")

    def test_bot_not_registered(self) -> None:
        db = FakeDB()
        repo = MemberRepository(db)
        self.assertEqual(run(repo.count()), 0)


class MessageRepositoryTest(unittest.TestCase):
    def test_new_message_and_features(self) -> None:
        db = FakeDB()
        repo = MessageRepository(db)
        features = extract_features(FakeMessage(text="Привет https://example.com @user"))
        self.assertEqual(features.message_type, "text")
        self.assertTrue(features.has_links)
        self.assertTrue(features.has_mentions)
        self.assertFalse(features.has_forward)
        new = run(repo.record(1, -100, 101, datetime.now(timezone.utc), features))
        self.assertTrue(new)
        self.assertEqual(run(repo.count()), 1)

    def test_duplicate_message_not_recorded_twice(self) -> None:
        db = FakeDB()
        repo = MessageRepository(db)
        features = extract_features(FakeMessage(text="same text"))
        now = datetime.now(timezone.utc)
        self.assertTrue(run(repo.record(5, -100, 101, now, features, username="u", first_name="U")))
        self.assertFalse(run(repo.record(5, -100, 101, now, features, username="u", first_name="U")))
        self.assertEqual(run(repo.count()), 1)
        # message_count не увеличился при повторной доставке
        self.assertEqual(db.members[101]["message_count"], 1)

    def test_repeated_text_marks_duplicate(self) -> None:
        db = FakeDB()
        repo = MessageRepository(db)
        now = datetime.now(timezone.utc)
        self.assertTrue(run(repo.record(10, -100, 101, now, extract_features(FakeMessage(text="RepEat  me")))))
        self.assertTrue(run(repo.record(11, -100, 101, now, extract_features(FakeMessage(text="repeat me")))))
        self.assertFalse(db.messages[(-100, 10)]["is_duplicate"])
        self.assertTrue(db.messages[(-100, 11)]["is_duplicate"])
        self.assertEqual(db.message_hashes[(-100, 101, text_hash("repeat me"))]["repeat_count"], 2)

    def test_message_types(self) -> None:
        self.assertEqual(extract_features(FakeMessage(photo=[1])).message_type, "photo")
        self.assertEqual(extract_features(FakeMessage(video=1)).message_type, "video")
        self.assertEqual(extract_features(FakeMessage(document=1)).message_type, "document")
        self.assertEqual(extract_features(FakeMessage(document=1, caption="документ")).message_type, "document")
        self.assertEqual(extract_features(FakeMessage()).message_type, "other")
        self.assertEqual(extract_features(FakeMessage(forward_origin=object(), text="x")).has_forward, True)

    def test_normalize_text(self) -> None:
        self.assertEqual(normalize_text("  Hello   World \n"), "hello world")
        self.assertIsNone(text_hash("   "))

    def test_stats_counts(self) -> None:
        db = FakeDB(now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc))
        now = db.now
        # Старый участник (48 часов назад) — не новый за сутки
        db.members[3] = {"user_id": 3, "username": "c", "first_name": "C", "last_name": None,
                         "first_seen_at": now - 2 * DAY, "last_activity_at": now - 2 * DAY,
                         "message_count": 1, "status": "active"}
        # Участники создаются при фактической регистрации сообщений
        run(MessageRepository(db).record(1, -1, 1, now - timedelta(hours=1), extract_features(FakeMessage(text="hi")),
                                         username="a", first_name="A"))
        run(MessageRepository(db).record(1, -1, 1, now - timedelta(hours=1), extract_features(FakeMessage(text="hi")),
                                         username="a", first_name="A"))
        run(MessageRepository(db).record(2, -1, 1, now - 2 * DAY, extract_features(FakeMessage(text="old")),
                                         username="a", first_name="A"))
        run(MessageRepository(db).record(3, -1, 2, now, extract_features(FakeMessage(text="b")),
                                         username="b", first_name="B"))
        stats = run(StatsService(db).collect())
        self.assertEqual(stats.members, 3)
        self.assertEqual(stats.messages, 3)
        self.assertEqual(stats.messages_24h, 2)
        self.assertEqual(stats.new_members_24h, 2)
        self.assertEqual(stats.active_members_24h, 2)
        text = StatsService(db).render(stats)
        self.assertIn("Зарегистрированных участников: 3", text)
        self.assertIn("Обработано сообщений: 3", text)
        self.assertIn("активных", text.lower())


class AdminAccessTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old = os.getenv("ADMIN_IDS")
        os.environ["ADMIN_IDS"] = "100,200"

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("ADMIN_IDS", None)
        else:
            os.environ["ADMIN_IDS"] = self._old

    def test_admin_allowed(self) -> None:
        self.assertTrue(is_admin(100))
        self.assertTrue(is_admin(200))

    def test_regular_user_denied(self) -> None:
        self.assertFalse(is_admin(101))
        self.assertFalse(is_admin(None))

    def test_empty_admin_ids_denies_all(self) -> None:
        os.environ["ADMIN_IDS"] = ""
        self.assertFalse(is_admin(100))

    def test_cmd_stats_denies_regular_user(self) -> None:
        from app.handlers.commands import cmd_stats

        class FakeUser:
            id = 101

        class FakeMessageObj:
            from_user = FakeUser()
            answers: list[str] = []

            async def answer(self, text: str, **kwargs) -> None:
                FakeMessageObj.answers.append(text)

        class FakeStatsService:
            called = False

            async def collect(self):  # pragma: no cover
                FakeStatsService.called = True
                raise AssertionError("should not be called for non-admin")

        msg = FakeMessageObj()
        run(cmd_stats(msg, FakeStatsService()))
        self.assertTrue(FakeMessageObj.answers)
        self.assertIn("только администраторам", FakeMessageObj.answers[-1])
        self.assertFalse(FakeStatsService.called)

    def test_cmd_stats_allows_admin(self) -> None:
        from app.handlers.commands import cmd_stats

        class FakeUser:
            id = 100

        class FakeMessageObj:
            from_user = FakeUser()
            answers: list[str] = []

            async def answer(self, text: str, **kwargs) -> None:
                FakeMessageObj.answers.append(text)

        class FakeStatsService:
            async def collect(self):
                return "report"

            def render(self, report) -> str:
                return f"STATS:{report}"

        FakeMessageObj.answers = []
        run(cmd_stats(FakeMessageObj(), FakeStatsService()))
        self.assertEqual(FakeMessageObj.answers, ["STATS:report"])


class GroupMessageHandlerTest(unittest.TestCase):
    def test_handler_updates_member_and_message(self) -> None:
        from app.handlers.commands import on_group_message

        db = FakeDB()
        members = MemberRepository(db)
        messages = MessageRepository(db)

        class FakeUser:
            id = 555
            username = "user555"
            first_name = "Five"
            last_name = "Five"
            is_bot = False

        class FakeChat:
            id = -100123
            type = "supergroup"

        class FakeBotObj:
            _gb_member_service = members
            _gb_message_service = messages

        class FakeMsg:
            from_user = FakeUser()
            chat = FakeChat()
            bot = FakeBotObj()
            message_id = 77
            text = "Привет, https://example.com"
            caption = None
            date = datetime.now(timezone.utc)
            document = video = photo = None
            entities = None
            caption_entities = None
            forward_origin = None
            content_type = "text"

        run(on_group_message(FakeMsg()))
        member = run(members.get(555))
        self.assertEqual(member.message_count, 1)
        self.assertEqual(run(messages.count()), 1)
        self.assertTrue(db.messages[(-100123, 77)]["has_links"])
        # Повторная доставка того же апдейта не создаёт дубль и не увеличивает message_count
        run(on_group_message(FakeMsg()))
        self.assertEqual(run(messages.count()), 1)
        self.assertEqual(run(members.get(555)).message_count, 1)

    def test_group_join_event_and_leave_status(self) -> None:
        from app.handlers.commands import on_chat_member_updated, on_group_message

        db = FakeDB()
        members = MemberRepository(db)
        messages = MessageRepository(db)

        class FakeBotObj:
            _gb_member_service = members
            _gb_message_service = messages

        class FakeUser:
            id = 777
            username = "joiner"
            first_name = "Join"
            last_name = None
            is_bot = False

        class FakeChat:
            id = -100500
            type = "supergroup"

        now = datetime.now(timezone.utc)

        class JoinMsg:
            from_user = None
            chat = FakeChat()
            bot = FakeBotObj()
            message_id = 1
            text = None
            caption = None
            date = now
            content_type = "new_chat_members"
            new_chat_members = [FakeUser()]
            document = video = photo = None
            entities = None
            caption_entities = None
            forward_origin = None

        run(on_group_message(JoinMsg()))
        member = run(members.get(777))
        self.assertIsNotNone(member)
        self.assertEqual(member.message_count, 0)  # вход не считается сообщением
        self.assertEqual(run(messages.count()), 0)  # service-сообщение не пишется в messages
        self.assertTrue(db.member_events)

        class MemberObj:
            user = FakeUser()
            status = "left"

        class ChatMemberEvent:
            from_user = FakeUser()
            new_chat_member = MemberObj()
            chat = FakeChat()
            bot = FakeBotObj()
            date = now

        run(on_chat_member_updated(ChatMemberEvent()))
        member = run(members.get(777))
        self.assertEqual(member.status, "left")

    def test_duplicate_of_points_to_first_message(self) -> None:
        db = FakeDB()
        repo = MessageRepository(db)
        now = datetime.now(timezone.utc)
        f = extract_features(FakeMessage(text="Spam spam"))
        run(repo.record(1, -7, 1, now, f))
        run(repo.record(2, -7, 1, now, f))
        first = db.messages[(-7, 1)]
        second = db.messages[(-7, 2)]
        self.assertTrue(second["is_duplicate"])
        self.assertEqual(second["duplicate_of"], first["id"])

    def test_link_and_mention_details_stored(self) -> None:
        db = FakeDB()
        repo = MessageRepository(db)
        now = datetime.now(timezone.utc)
        f = extract_features(FakeMessage(text="Смотри https://example.com/path?x=1 и @alice @Bob"))
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.mention_count, 2)
        self.assertEqual(f.links_hosts, "example.com")  # только хост, без пути/query
        run(repo.record(10, -7, 1, now, f))
        m = db.messages[(-7, 10)]
        self.assertEqual(m["link_count"], 1)
        self.assertEqual(m["mention_count"], 2)
        self.assertEqual(m["links_hosts"], "example.com")
        # полные URL/упоминания/media_file_id не хранятся
        self.assertNotIn("links_preview", m)
        self.assertNotIn("mentions_preview", m)
        self.assertNotIn("media_file_id", m)


if __name__ == "__main__":
    unittest.main()

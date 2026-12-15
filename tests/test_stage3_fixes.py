"""Юнит-тесты этапа 3 (корректировка): согласованность счётчиков, статусы, группы, retention, PD.

Проверяемые требования:
1. Повторная доставка сообщения не увеличивает message_count.
2. Обычное сообщение не меняет статус restricted -> active.
3. Обычное сообщение не меняет статус left -> active без события возвращения.
4. kicked корректно отражается в статусе (и в статусах Telegram: creator/administrator/member/restricted/left/kicked).
5. Личные сообщения не учитываются (members/messages пусты).
6. member_events удаляются согласно политике хранения (90 дней), сообщения/повторы — 30 дней.
7. Ошибка записи не оставляет несогласованных счётчиков и записей (атомарность).
8. Персональные данные: только хост ссылки, без полных URL и media_file_id.
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.handlers import commands as cmd  # noqa: E402
from app.services.members import MemberRepository, TELEGRAM_STATUS_MAP  # noqa: E402
from app.services.messages import MessageRepository, extract_features, link_host  # noqa: E402
from fake_db import FakeDB, FakeMessage  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class FakeUser:
    def __init__(self, uid=555, username="user555", is_bot=False):
        self.id = uid
        self.username = username
        self.first_name = "Имя"
        self.last_name = "Фамилия"
        self.is_bot = is_bot


class FakeChat:
    def __init__(self, cid=-100123, ctype="supergroup"):
        self.id = cid
        self.type = ctype


class FakeBotObj:
    def __init__(self, members, messages):
        self._gb_member_service = members
        self._gb_message_service = messages


class FakeMsg:
    def __init__(self, user=None, chat=None, bot=None, message_id=77, text="Привет, https://example.com/path?x=1",
                 content_type="text", date=None):
        self.from_user = user if user is not None else FakeUser()
        self.chat = chat if chat is not None else FakeChat()
        self.bot = bot
        self.message_id = message_id
        self.text = text
        self.caption = None
        self.date = date or datetime.now(timezone.utc)
        self.document = self.video = self.photo = None
        self.entities = None
        self.caption_entities = None
        self.forward_origin = None
        self.content_type = content_type


class FakeMemberObj:
    def __init__(self, user, status):
        self.user = user
        self.status = status


class FakeChatMemberEvent:
    def __init__(self, bot, old_status, new_status, user=None, chat=None, date=None):
        self.bot = bot
        self.chat = chat if chat is not None else FakeChat()
        self.from_user = FakeUser(999)
        self.old_chat_member = FakeMemberObj(user or FakeUser(), old_status)
        self.new_chat_member = FakeMemberObj(user or FakeUser(), new_status)
        self.date = date or datetime.now(timezone.utc)


def make_env():
    db = FakeDB()
    members = MemberRepository(db)
    messages = MessageRepository(db)
    bot = FakeBotObj(members, messages)
    return db, members, messages, bot


class DuplicateDeliveryTest(unittest.TestCase):
    def test_redelivery_does_not_increment_message_count(self) -> None:
        db, members, messages, bot = make_env()
        msg = FakeMsg(bot=bot)
        run(cmd.on_group_message(msg))
        self.assertEqual(run(members.get(555)).message_count, 1)
        self.assertEqual(run(messages.count()), 1)
        # Та же доставка апдейта 3 раза
        for _ in range(3):
            run(cmd.on_group_message(msg))
        self.assertEqual(run(members.get(555)).message_count, 1)
        self.assertEqual(run(messages.count()), 1)
        self.assertEqual(len(db.message_hashes), 1)
        self.assertEqual(next(iter(db.message_hashes.values()))["repeat_count"], 1)

    def test_redelivery_does_not_touch_activity_or_hashes(self) -> None:
        db, members, messages, bot = make_env()
        msg = FakeMsg(bot=bot, message_id=10, text="one")
        run(cmd.on_group_message(msg))
        before = dict(db.members[555])
        run(cmd.on_group_message(msg))
        self.assertEqual(db.members[555]["message_count"], before["message_count"])
        self.assertEqual(db.members[555]["last_activity_at"], before["last_activity_at"])
        self.assertEqual(len(db.message_hashes), 1)

    def test_two_different_messages_increment_count(self) -> None:
        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1, text="a")))
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=2, text="b")))
        self.assertEqual(run(members.get(555)).message_count, 2)
        self.assertEqual(run(messages.count()), 2)


class StatusPreservationTest(unittest.TestCase):
    def _user_with_status(self, status: str):
        db, members, messages, bot = make_env()
        run(members.upsert_activity(555, "user555", "Имя", "Фамилия", is_message=False))
        run(members.set_status(555, status))
        self.assertEqual(run(members.get(555)).status, status)
        return db, members, messages, bot

    def test_restricted_stays_restricted_on_regular_message(self) -> None:
        db, members, messages, bot = self._user_with_status("restricted")
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        m = run(members.get(555))
        self.assertEqual(m.status, "restricted")
        self.assertEqual(m.message_count, 1)

    def test_left_stays_left_on_regular_message(self) -> None:
        db, members, messages, bot = self._user_with_status("left")
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        m = run(members.get(555))
        self.assertEqual(m.status, "left")
        self.assertEqual(m.message_count, 1)

    def test_kicked_stays_kicked_on_regular_message(self) -> None:
        db, members, messages, bot = self._user_with_status("kicked")
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        self.assertEqual(run(members.get(555)).status, "kicked")

    def test_banned_stays_banned_on_regular_message(self) -> None:
        db, members, messages, bot = self._user_with_status("banned")
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        self.assertEqual(run(members.get(555)).status, "banned")

    def test_touch_does_not_change_status(self) -> None:
        db, members, messages, bot = self._user_with_status("restricted")
        run(members.touch(555, "user555", "Имя", "Фамилия"))
        self.assertEqual(run(members.get(555)).status, "restricted")

    def test_restricted_can_return_to_active_by_event(self) -> None:
        db, members, messages, bot = self._user_with_status("restricted")
        run(cmd.on_chat_member_updated(FakeChatMemberEvent(bot, "restricted", "member")))
        self.assertEqual(run(members.get(555)).status, "active")

    def test_leave_event_sets_left_and_records_event(self) -> None:
        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        run(cmd.on_chat_member_updated(FakeChatMemberEvent(bot, "member", "left")))
        self.assertEqual(run(members.get(555)).status, "left")
        event_types = [e["event_type"] for e in db.member_events.values()]
        self.assertIn("leave", event_types)

    def test_kicked_event_sets_kicked_and_records_event(self) -> None:
        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        run(cmd.on_chat_member_updated(FakeChatMemberEvent(bot, "member", "kicked")))
        self.assertEqual(run(members.get(555)).status, "kicked")
        event_types = [e["event_type"] for e in db.member_events.values()]
        self.assertIn("kicked", event_types)

    def test_return_after_left_sets_active_and_records_join(self) -> None:
        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        run(cmd.on_chat_member_updated(FakeChatMemberEvent(bot, "member", "left")))
        run(cmd.on_chat_member_updated(FakeChatMemberEvent(bot, "left", "member")))
        self.assertEqual(run(members.get(555)).status, "active")
        event_types = [e["event_type"] for e in db.member_events.values()]
        self.assertIn("join", event_types)

    def test_telegram_status_mapping(self) -> None:
        self.assertEqual(TELEGRAM_STATUS_MAP["creator"], "active")
        self.assertEqual(TELEGRAM_STATUS_MAP["administrator"], "active")
        self.assertEqual(TELEGRAM_STATUS_MAP["member"], "active")
        self.assertEqual(TELEGRAM_STATUS_MAP["restricted"], "restricted")
        self.assertEqual(TELEGRAM_STATUS_MAP["left"], "left")
        self.assertEqual(TELEGRAM_STATUS_MAP["kicked"], "kicked")

    def test_enum_like_status_values(self) -> None:
        class EnumStatus:
            def __init__(self, value):
                self.value = value

        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1)))
        # enum-подобный статус "kicked" (aiogram 3 может отдавать enum)
        run(cmd.on_chat_member_updated(FakeChatMemberEvent(bot, EnumStatus("member"), EnumStatus("kicked"))))
        self.assertEqual(run(members.get(555)).status, "kicked")

    def test_set_status_validates(self) -> None:
        db, members, messages, bot = make_env()
        run(members.upsert_activity(1, "a", "A", None, is_message=False))
        for st in ("active", "restricted", "banned", "kicked", "left"):
            run(members.set_status(1, st))
            self.assertEqual(run(members.get(1)).status, st)
        with self.assertRaises(ValueError):
            run(members.set_status(1, "unknown"))


class PrivateChatIgnoredTest(unittest.TestCase):
    def test_private_message_not_accounted(self) -> None:
        db, members, messages, bot = make_env()
        private = FakeChat(cid=555, ctype="private")
        run(cmd.on_group_message(FakeMsg(user=FakeUser(555), chat=private, bot=bot, message_id=1)))
        self.assertEqual(run(members.count()), 0)
        self.assertEqual(run(messages.count()), 0)
        self.assertEqual(len(db.message_hashes), 0)
        self.assertEqual(len(db.member_events), 0)

    def test_group_and_supergroup_accounted(self) -> None:
        for ctype, cid in (("group", -100), ("supergroup", -100123)):
            db, members, messages, bot = make_env()
            run(cmd.on_group_message(FakeMsg(chat=FakeChat(cid=cid, ctype=ctype), bot=bot, message_id=1)))
            self.assertEqual(run(members.count()), 1, ctype)
            self.assertEqual(run(messages.count()), 1, ctype)

    def test_channel_and_service_not_accounted(self) -> None:
        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(chat=FakeChat(cid=-1009, ctype="channel"), bot=bot, message_id=1)))
        self.assertEqual(run(members.count()), 0)
        self.assertEqual(run(messages.count()), 0)

    def test_private_join_not_accounted(self) -> None:
        db, members, messages, bot = make_env()
        user = FakeUser(888)
        msg = FakeMsg(user=None, chat=FakeChat(cid=888, ctype="private"), bot=bot, message_id=1,
                      content_type="new_chat_members", text=None)
        msg.new_chat_members = [user]
        run(cmd.on_group_message(msg))
        self.assertEqual(run(members.count()), 0)
        self.assertEqual(len(db.member_events), 0)

    def test_bot_author_ignored(self) -> None:
        db, members, messages, bot = make_env()
        run(cmd.on_group_message(FakeMsg(user=FakeUser(777, is_bot=True), bot=bot, message_id=1)))
        self.assertEqual(run(members.count()), 0)
        self.assertEqual(run(messages.count()), 0)

    def test_chat_member_update_in_private_ignored(self) -> None:
        db, members, messages, bot = make_env()
        run(members.upsert_activity(555, "u", "U", None, is_message=False))
        event = FakeChatMemberEvent(bot, "member", "kicked", chat=FakeChat(cid=555, ctype="private"))
        run(cmd.on_chat_member_updated(event))
        self.assertEqual(run(members.get(555)).status, "active")


class RetentionPolicyTest(unittest.TestCase):
    def test_purge_removes_old_events_and_keeps_fresh(self) -> None:
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        db = FakeDB(now=now)
        members = MemberRepository(db)
        messages = MessageRepository(db)
        run(messages.record(1, -100, 1, now, extract_features(FakeMessage(text="fresh")), username="u"))
        run(messages.record(2, -100, 1, now - timedelta(days=45), extract_features(FakeMessage(text="old")), username="u"))
        # старые метаданные: created_at 45 дней назад; сводка повторов old -> last_seen 45 дней назад
        db.messages[(-100, 2)]["created_at"] = now - timedelta(days=45)
        for h in db.message_hashes.values():
            if h["first_message_id"] == 2:
                h["last_seen_at"] = now - timedelta(days=45)
        # события: old (120 дней) и fresh (10 дней)
        run(members.record_member_event(-100, 1, "join", now - timedelta(days=120)))
        run(members.record_member_event(-100, 1, "leave", now - timedelta(days=10)))
        # created_at — момент записи; эмулируем, что событие join записано 120 дней назад
        for e in db.member_events.values():
            if e["event_type"] == "join":
                e["created_at"] = now - timedelta(days=120)
            else:
                e["created_at"] = now - timedelta(days=10)
        dm, dh, de, *_ = run(messages.purge_old(30))
        self.assertEqual((dm, dh, de), (1, 1, 1))
        remaining_types = sorted(e["event_type"] for e in db.member_events.values())
        self.assertEqual(remaining_types, ["leave"])  # осталось только свежее событие
        self.assertEqual(run(messages.count()), 1)
        self.assertEqual(run(members.count()), 1)  # members не очищается автоматически

    def test_purge_custom_event_retention(self) -> None:
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        db = FakeDB(now=now)
        repo = MessageRepository(db)
        members = MemberRepository(db)
        run(members.record_member_event(-100, 1, "leave", now - timedelta(days=20)))
        for e in db.member_events.values():
            e["created_at"] = now - timedelta(days=20)
        dm, dh, de, *_ = run(repo.purge_old(30, 10))
        self.assertEqual(de, 1)
        run(members.record_member_event(-100, 1, "join", now - timedelta(days=20)))
        for e in db.member_events.values():
            e["created_at"] = now - timedelta(days=20)
        dm, dh, de, *_ = run(repo.purge_old(30, 90))
        self.assertEqual(de, 0)

    def test_link_host_extraction(self) -> None:
        self.assertEqual(link_host("https://example.com/a/b?token=secret#x"), "example.com")
        self.assertEqual(link_host("http://sub.Example.COM:8080/path"), "sub.example.com")
        self.assertEqual(link_host("www.site.ru/page?q=1"), "www.site.ru")
        self.assertEqual(link_host("t.me/channel/123"), "t.me")
        self.assertEqual(link_host("telegram.me/chat"), "telegram.me")
        self.assertIsNone(link_host(""))

    def test_no_full_urls_or_media_file_id_stored(self) -> None:
        db, members, messages, bot = make_env()
        class Doc:
            file_id = "SECRET_FILE_ID_123"

        msg = FakeMsg(bot=bot, text="ссылка https://evil.example.com/phish?token=SECRET_TOKEN и @secretuser")
        msg.document = Doc()
        f = extract_features(msg)
        self.assertEqual(f.links_hosts, "evil.example.com")
        self.assertEqual(f.mention_count, 1)
        self.assertNotIn("SECRET_TOKEN", f.links_hosts)
        self.assertNotIn("secretuser", f.links_hosts)
        record = {
            "message_type": f.message_type, "has_links": f.has_links, "has_mentions": f.has_mentions,
            "link_count": f.link_count, "mention_count": f.mention_count, "links_hosts": f.links_hosts,
            "text_length": f.text_length, "text_sha256": f.text_sha256, "has_forward": f.has_forward,
        }
        run(messages.record(1, -100, 1, msg.date, f, username="u", first_name="U"))
        stored = db.messages[(-100, 1)]
        for key, value in record.items():
            self.assertEqual(stored[key], value)
        self.assertNotIn("links_preview", stored)
        self.assertNotIn("mentions_preview", stored)
        self.assertNotIn("media_file_id", stored)
        self.assertNotIn("SECRET_FILE_ID_123", str(stored))


class AtomicityTest(unittest.TestCase):
    def test_error_during_record_leaves_no_partial_state(self) -> None:
        db, members, messages, bot = make_env()
        # первый участник уже есть
        run(messages.record(1, -100, 555, datetime.now(timezone.utc),
                            extract_features(FakeMessage(text="first")), username="u"))
        self.assertEqual(db.members[555]["message_count"], 1)
        self.assertEqual(len(db.messages), 1)
        # эмулируем сбой при обновлении участника
        db.fail_member_update = True
        with self.assertRaises(RuntimeError):
            run(cmd.on_group_message(FakeMsg(bot=bot, message_id=2, text="second")))
        db.fail_member_update = False
        # ничего не записано: ни сообщение, ни счётчик, ни сводка
        self.assertEqual(db.members[555]["message_count"], 1)
        self.assertEqual(len(db.messages), 1)
        self.assertEqual(len(db.message_hashes), 1)
        # повторная попытка после устранения ошибки проходит успешно
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=2, text="second")))
        self.assertEqual(db.members[555]["message_count"], 2)
        self.assertEqual(len(db.messages), 2)
        self.assertEqual(len(db.message_hashes), 2)

    def test_error_for_new_user_leaves_no_member(self) -> None:
        db, members, messages, bot = make_env()
        db.fail_member_update = True
        with self.assertRaises(RuntimeError):
            run(cmd.on_group_message(FakeMsg(user=FakeUser(999), bot=bot, message_id=1, text="x")))
        db.fail_member_update = False
        self.assertIsNone(run(members.get(999)))
        self.assertEqual(len(db.messages), 0)
        self.assertEqual(len(db.message_hashes), 0)

    def test_record_message_unavailable_raises_and_does_not_write(self) -> None:
        db, members, messages, bot = make_env()
        db.record_message_available = False
        with self.assertRaises(RuntimeError):
            run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1, text="x")))
        self.assertEqual(run(members.count()), 0)
        self.assertEqual(run(messages.count()), 0)
        # После восстановления функции повторная попытка (retry) обрабатывает сообщение
        db.record_message_available = True
        run(cmd.on_group_message(FakeMsg(bot=bot, message_id=1, text="x")))
        self.assertEqual(run(members.count()), 1)
        self.assertEqual(run(messages.count()), 1)
        self.assertEqual(run(members.get(555)).message_count, 1)

    def test_direct_repository_double_record_count(self) -> None:
        db = FakeDB()
        repo = MessageRepository(db)
        f = extract_features(FakeMessage(text="hello"))
        now = datetime.now(timezone.utc)
        self.assertTrue(run(repo.record(1, -100, 42, now, f, username="u", first_name="U")))
        self.assertFalse(run(repo.record(1, -100, 42, now, f, username="u", first_name="U")))
        self.assertFalse(run(repo.record(1, -100, 42, now, f, username="u", first_name="U")))
        self.assertEqual(db.members[42]["message_count"], 1)


if __name__ == "__main__":
    unittest.main()

"""Интеграционные тесты этапа 3 на реальном PostgreSQL (через Database/asyncpg).

Запуск внутри образа бота с доступом к сети guardianbot-network и env из .env:
  python /tests/integration_check.py
Скрипт использует временные данные с уникальными id и удаляет ИХ в конце;
рабочие таблицы/данные (members, messages) не пересоздаются. Миграции
применяются идемпотентно.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/app")

from app.config import load_settings  # noqa: E402
from app.database import Database  # noqa: E402
from app.services.members import MemberRepository  # noqa: E402
from app.services.messages import MessageRepository, extract_features  # noqa: E402
from app.services.stats import StatsService  # noqa: E402

CHAT_ID = -900000000123  # тестовый чат-идентификатор (не реальный чат Telegram)
OLD_CHAT_ID = -900000000124  # для проверки retention


class Msg:
    def __init__(self, text=None, document=None):
        self.text = text
        self.caption = None
        self.document = document
        self.photo = self.video = None
        self.entities = self.caption_entities = None
        self.forward_origin = None


async def main() -> int:
    settings = load_settings()
    db = Database(settings)
    await db.connect()
    applied = await db.apply_migrations()
    print("migrations applied:", applied or "(none new)")

    # Для чистого прогона: если прошлый запуск был прерван, удалим только тестовый chat
    await db.execute("DELETE FROM messages WHERE chat_id IN ($1, $2)", CHAT_ID, OLD_CHAT_ID)
    await db.execute("DELETE FROM message_hashes WHERE chat_id IN ($1, $2)", CHAT_ID, OLD_CHAT_ID)
    await db.execute("DELETE FROM member_events WHERE user_id = $1", 900000001)
    await db.execute("DELETE FROM members WHERE user_id = $1", 900000001)

    members = MemberRepository(db)
    messages = MessageRepository(db)
    stats_service = StatsService(db)

    uid = 900000001
    now = datetime.now(timezone.utc)

    # --- 1. регистрация нового участника
    await members.upsert_activity(uid, "new_user", "Иван", "Иванов", is_message=True)
    m1 = await members.get(uid)
    assert m1 is not None and m1.message_count == 1 and m1.username == "new_user" and m1.status == "active"
    print("1. new member: user_id=%s username=%s name=%s %s count=%s status=%s first_seen=%s" % (
        m1.user_id, m1.username, m1.first_name, m1.last_name, m1.message_count, m1.status, m1.first_seen_at))

    # --- 2. обновление существующего (смена username/имени), first_seen не меняется
    first_seen = m1.first_seen_at
    await members.upsert_activity(uid, "renamed_user", "Пётр", "Петров", is_message=True)
    m2 = await members.get(uid)
    assert m2.first_seen_at == first_seen, "first_seen_at changed!"
    assert m2.username == "renamed_user" and m2.first_name == "Пётр" and m2.message_count == 2
    print("2. updated member: username=%s name=%s %s count=%s first_seen unchanged=%s" % (
        m2.username, m2.first_name, m2.last_name, m2.message_count, m2.first_seen_at == first_seen))

    # --- 3. новое сообщение с ссылкой и упоминанием
    f1 = extract_features(Msg(text="Смотри https://example.com и @someone"))
    new1 = await messages.record(7001, CHAT_ID, uid, now, f1)
    assert new1 is True and f1.has_links and f1.has_mentions and f1.message_type == "text"
    print("3. new message recorded: type=%s links=%s mentions=%s link_count=%s mention_count=%s len=%s" % (
        f1.message_type, f1.has_links, f1.has_mentions, f1.link_count, f1.mention_count, f1.text_length))

    # --- 4. дубль доставки того же сообщения (тот же chat_id+message_id)
    dup_delivery = await messages.record(7001, CHAT_ID, uid, now, f1)
    assert dup_delivery is False
    print("4. duplicate delivery ignored:", dup_delivery)

    # --- 5. повтор текста в новом сообщении -> is_duplicate + duplicate_of
    f_same = extract_features(Msg(text="Смотри https://example.com и @someone"))
    new2 = await messages.record(7002, CHAT_ID, uid, now, f_same)
    assert new2 is True
    row = await db.fetchrow("SELECT id, is_duplicate, duplicate_of FROM messages WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 7002)
    assert row["is_duplicate"] is True, "repeat not marked duplicate"
    assert row["duplicate_of"] is not None, "duplicate_of not set"
    hashes = await db.fetchrow(
        "SELECT repeat_count FROM message_hashes WHERE chat_id=$1 AND user_id=$2 AND text_sha256=$3",
        CHAT_ID, uid, f_same.text_sha256,
    )
    assert hashes["repeat_count"] == 2
    print("5. repeated text marked is_duplicate=True, duplicate_of=%s, repeat_count=2" % row["duplicate_of"])

    # --- 6. статистика
    st = await stats_service.collect()
    print("6. stats: members=%s messages=%s messages_24h=%s active_members_24h=%s new_members_24h=%s last_message_at=%s" % (
        st.members, st.messages, st.messages_24h, st.active_members_24h, st.new_members_24h, st.last_message_at))
    assert st.members >= 1 and st.messages >= 2 and st.messages_24h >= 2
    print("   render:")
    print("   " + stats_service.render(st).replace("\n", "\n   "))

    # --- 7. retention: вставка старой записи и purge_old(30)
    old_date = now - timedelta(days=45)
    await messages.record(7003, OLD_CHAT_ID, uid, old_date, extract_features(Msg(text="old message")))
    await db.execute(
        "UPDATE messages SET created_at = now() - interval '45 days' WHERE chat_id=$1 AND message_id=$2",
        OLD_CHAT_ID, 7003,
    )
    deleted_messages, deleted_hashes = await messages.purge_old(30)
    still_old = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", OLD_CHAT_ID)
    fresh = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID)
    assert still_old == 0, "old message not purged"
    assert fresh == 2, "fresh messages were purged!"
    print("7. purge_old(30): deleted_messages=%s deleted_hashes=%s; old row left=%s; fresh rows kept=%s" % (
        deleted_messages, deleted_hashes, still_old, fresh))

    # --- 8. очистка ТОЛЬКО тестовых данных
    await db.execute("DELETE FROM messages WHERE chat_id IN ($1, $2)", CHAT_ID, OLD_CHAT_ID)
    await db.execute("DELETE FROM message_hashes WHERE chat_id IN ($1, $2)", CHAT_ID, OLD_CHAT_ID)
    await db.execute("DELETE FROM member_events WHERE user_id = $1", uid)
    await db.execute("DELETE FROM members WHERE user_id = $1", uid)
    print("8. test data cleaned up (test chat/member rows removed)")

    # --- 9. таблицы, миграции, индексы
    tabs = [r["tablename"] for r in await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1")]
    migs = [r["version"] for r in await db.fetch("SELECT version FROM schema_migrations ORDER BY 1")]
    idx = [r["indexname"] for r in await db.fetch(
        "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename IN ('members','messages','message_hashes','member_events') ORDER BY 1")]
    print("9. tables:", tabs)
    print("   migrations:", migs)
    print("   indexes:", idx)

    await db.close()
    print("ALL INTEGRATION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

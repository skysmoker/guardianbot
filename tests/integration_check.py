"""Интеграционные тесты этапа 3 на реальном PostgreSQL (через Database/asyncpg).

Запуск внутри образа бота с доступом к сети guardianbot-network и env из .env:
  python /tmp/integration_check.py
Скрипт использует временные данные с уникальными id и удаляет ИХ в конце;
рабочие таблицы/данные (members, messages) не пересоздаются. Миграции
применяются идемпотентно.

Проверяется: атомарная запись сообщения, отсутствие роста message_count при
повторной доставке, сохранение статусов (restricted/left/kicked), отдельный
учёт событий участия, retention (messages 30 дн., message_hashes 30 дн.,
member_events 90 дн.), отсутствие полных URL/media_file_id.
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
EVENT_CHAT_ID = -900000000125
TEST_USERS = [900000001, 900000002, 900000003, 900000004]


class Msg:
    def __init__(self, text=None, document=None):
        self.text = text
        self.caption = None
        self.document = document
        self.photo = self.video = None
        self.entities = self.caption_entities = None
        self.forward_origin = None


async def cleanup(db) -> None:
    """Удаляет ТОЛЬКО тестовые данные (тестовые chat_id/пользователи)."""
    await db.execute("DELETE FROM messages WHERE chat_id IN ($1, $2, $3)", CHAT_ID, OLD_CHAT_ID, EVENT_CHAT_ID)
    await db.execute("DELETE FROM message_hashes WHERE chat_id IN ($1, $2, $3)", CHAT_ID, OLD_CHAT_ID, EVENT_CHAT_ID)
    for uid in TEST_USERS:
        await db.execute("DELETE FROM member_events WHERE user_id = $1", uid)
        await db.execute("DELETE FROM members WHERE user_id = $1", uid)


async def main() -> int:
    settings = load_settings()
    db = Database(settings)
    await db.connect()
    applied = await db.apply_migrations()
    print("migrations applied:", applied or "(none new)")
    await cleanup(db)

    members = MemberRepository(db)
    messages = MessageRepository(db)
    stats_service = StatsService(db)

    uid = 900000001
    now = datetime.now(timezone.utc)

    # --- 1. новое сообщение: регистрируются и участник (count=1), и сообщение
    f1 = extract_features(Msg(text="Смотри https://example.com/path?secret=1 и @someone"))
    new1 = await messages.record(7001, CHAT_ID, uid, now, f1, username="new_user", first_name="Иван", last_name="Иванов")
    m1 = await members.get(uid)
    assert new1 is True and m1 is not None and m1.message_count == 1 and m1.status == "active"
    assert m1.username == "new_user" and m1.first_name == "Иван"
    print("1. new message+member: count=%s status=%s links_hosts=%s" % (m1.message_count, m1.status, f1.links_hosts))

    # --- 2. повторная доставка того же сообщения: count не растёт, записей не прибавляется
    for _ in range(3):
        dup = await messages.record(7001, CHAT_ID, uid, now, f1, username="renamed_user", first_name="Пётр", last_name="Петров")
        assert dup is False
    m_after = await members.get(uid)
    msg_count = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID)
    assert m_after.message_count == 1 and msg_count == 1
    print("2. redelivery x3: count still=%s messages=%s username unchanged? %s" % (
        m_after.message_count, msg_count, m_after.username == "new_user"))

    # --- 3. новое сообщение с тем же текстом: count=2, is_duplicate=True, duplicate_of=1
    f_same = extract_features(Msg(text="Смотри https://example.com/path?secret=1 и @someone"))
    new2 = await messages.record(7002, CHAT_ID, uid, now, f_same, username="renamed_user", first_name="Пётр", last_name="Петров")
    assert new2 is True
    m3 = await members.get(uid)
    assert m3.message_count == 2 and m3.first_seen_at == m1.first_seen_at
    row = await db.fetchrow("SELECT id, is_duplicate, duplicate_of, links_hosts FROM messages WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 7002)
    assert row["is_duplicate"] is True and row["duplicate_of"] is not None
    assert row["links_hosts"] == "example.com", row["links_hosts"]
    hashes = await db.fetchrow(
        "SELECT repeat_count FROM message_hashes WHERE chat_id=$1 AND user_id=$2 AND text_sha256=$3",
        CHAT_ID, uid, f_same.text_sha256,
    )
    assert hashes["repeat_count"] == 2
    cols = [r["column_name"] for r in await db.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name='messages'")]
    assert "links_preview" not in cols and "mentions_preview" not in cols and "media_file_id" not in cols, cols
    assert "links_hosts" in cols
    print("3. repeated text: is_duplicate=True duplicate_of=%s repeat_count=2; count=%s; columns ok (%s)" % (
        row["duplicate_of"], m3.message_count, len(cols)))

    # --- 4. статус restricted/left/kicked не меняется обычным сообщением
    status_uid = 900000002
    await members.upsert_activity(status_uid, "st_user", "Статус", None, is_message=False)
    for st in ("restricted", "left", "kicked"):
        await members.set_status(status_uid, st)
        await messages.record(7100 + TEST_USERS.index(status_uid), CHAT_ID, status_uid, now, extract_features(Msg(text="hi")),
                              username="st_user", first_name="Статус")
        st_m = await members.get(status_uid)
        assert st_m.status == st, f"{st} -> {st_m.status}"
    print("4. statuses preserved on regular message: restricted/left/kicked OK (count=%s)" % st_m.message_count)

    # --- 5. события участия: join/leave/kicked + retention по member_events (90 дн.)
    ev_uid = 900000003
    await members.upsert_activity(ev_uid, "ev_user", "Событие", None, is_message=False)
    await members.record_member_event(EVENT_CHAT_ID, ev_uid, "join", now - timedelta(days=120))
    await members.record_member_event(EVENT_CHAT_ID, ev_uid, "leave", now - timedelta(days=10))
    # created_at — момент фактической записи; эмулируем, что join записан 120 дней назад
    await db.execute(
        "UPDATE member_events SET created_at = now() - interval '120 days' WHERE user_id=$1 AND event_type='join'",
        ev_uid,
    )
    old_msg_date = now - timedelta(days=45)
    await messages.record(7201, OLD_CHAT_ID, ev_uid, old_msg_date, extract_features(Msg(text="old message")),
                          username="ev_user", first_name="Событие")
    await db.execute("UPDATE messages SET created_at = now() - interval '45 days' WHERE chat_id=$1 AND message_id=$2", OLD_CHAT_ID, 7201)
    await db.execute("UPDATE message_hashes SET last_seen_at = now() - interval '45 days' WHERE chat_id=$1", OLD_CHAT_ID)
    dm, dh, de, dmr = await messages.purge_old(30)
    old_left = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", OLD_CHAT_ID)
    fresh = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID)
    ev_left = await db.fetchval("SELECT count(*) FROM member_events WHERE user_id=$1", ev_uid)
    ev_types = [r["event_type"] for r in await db.fetch("SELECT event_type FROM member_events WHERE user_id=$1", ev_uid)]
    print("   after purge: deleted_messages=%s deleted_hashes=%s deleted_member_events=%s; old_rows_left=%s fresh_kept=%s events_left=%s" % (
        dm, dh, de, old_left, fresh, ev_types))
    assert old_left == 0 and fresh == 3, (old_left, fresh)
    assert ev_left == 1 and ev_types == ["leave"], (ev_left, ev_types)
    assert de >= 1 and dm >= 1, (dm, de)
    assert await members.get(ev_uid) is not None, "members must not be purged"
    print("5. retention OK: messages/hashes/events purged per policy, members kept")

    # --- 6. статистика
    st = await stats_service.collect()
    print("6. stats: members=%s messages=%s messages_24h=%s active_members_24h=%s new_members_24h=%s last_message_at=%s" % (
        st.members, st.messages, st.messages_24h, st.active_members_24h, st.new_members_24h, st.last_message_at))
    assert st.members >= 3 and st.messages >= 3
    print("   render:")
    print("   " + stats_service.render(st).replace("\n", "\n   "))

    # --- 7. очистка ТОЛЬКО тестовых данных
    await cleanup(db)
    left_counts = {}
    for t in ("messages", "message_hashes", "member_events"):
        left_counts[t] = await db.fetchval(f"SELECT count(*) FROM {t} WHERE chat_id IN ($1, $2, $3)", CHAT_ID, OLD_CHAT_ID, EVENT_CHAT_ID)
    left_members = await db.fetchval("SELECT count(*) FROM members WHERE user_id = ANY($1::bigint[])", TEST_USERS)
    assert all(v == 0 for v in left_counts.values()) and left_members == 0, (left_counts, left_members)
    print("7. test data cleaned up:", left_counts, "members_left=%s" % left_members)

    # --- 8. таблицы, миграции, индексы
    tabs = [r["tablename"] for r in await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1")]
    migs = [r["version"] for r in await db.fetch("SELECT version FROM schema_migrations ORDER BY 1")]
    idx = [r["indexname"] for r in await db.fetch(
        "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename IN ('members','messages','message_hashes','member_events') ORDER BY 1")]
    print("8. tables:", tabs)
    print("   migrations:", migs)
    print("   indexes:", idx)
    expected_migs = ["001_members_messages", "002_retention_indexes", "003_moderation_metadata", "004_member_events", "005_atomic_accounting"]
    assert migs[:5] == expected_migs and set(migs[5:]) <= {"006_moderation_shadow"}, migs

    await db.close()
    print("ALL INTEGRATION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    async def _run() -> int:
        try:
            return await main()
        finally:
            try:
                _db = Database(load_settings())
                await _db.connect()
                await cleanup(_db)
                await _db.close()
            except Exception:  # noqa: BLE001
                pass

    raise SystemExit(asyncio.run(_run()))

"""Интеграционные тесты GuardianBot на РЕАЛЬНОЙ PostgreSQL (P1-B).

Работают только с тестовой БД gb_test через asyncpg (реальные Database, репозитории,
SQL-функции, ограничения, индексы, транзакции). FakeDB/StandDB не используются:
каждый тест обращается к PostgreSQL через Database/asyncpg и проверяет фактические
результаты запросов.

Правила подключения (db_guard):
  * DSN только из GB_TEST_PG_DSN (роль gb_test_app — приложение/тесты) и
    GB_TEST_PG_ADMIN_DSN (роль gb_test_admin — администрирование/проверка прав);
  * host 127.0.0.1/localhost/::1, порт 55432, БД gb_test (либо guardianbot-test-postgres:5432
    в режиме docker-exec); после подключения проверяется current_database()/current_user;
  * app.config.load_settings() НЕ используется; production .env не читается.

Тестовые идентификаторы (не пересекаются с реальными пользователями Telegram и с
tests/integration_check.py / moderation_integration_check.py):
  CHAT_ID = -900000007700, OLD_CHAT_ID = -900000007701, EVENT_CHAT_ID = -900000007702
  USER_1 = 9000007701, USER_2 = 9000007702, USER_3 = 9000007703

Запуск: bash scripts/run_db_integration.sh (или python scripts/integration_runner.py).
Без GB_TEST_PG_DSN/GB_TEST_PG_ADMIN_DSN каждый тест падает (fail-closed), без fallback.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

TESTING_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = TESTING_ROOT / "scripts"
for _p in (str(TESTING_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db_guard  # noqa: E402

CHAT_ID = -900000007700
OLD_CHAT_ID = -900000007701
EVENT_CHAT_ID = -900000007702
USER_1 = 9000007701
USER_2 = 9000007702
USER_3 = 9000007703
TEST_USERS = (USER_1, USER_2, USER_3)
TEST_CHATS = (CHAT_ID, OLD_CHAT_ID, EVENT_CHAT_ID)

MIGRATION_VERSIONS = [
    "001_members_messages", "002_retention_indexes", "003_moderation_metadata",
    "004_member_events", "005_atomic_accounting", "006_moderation_shadow",
]
EXPECTED_TABLES = [
    "member_events", "members", "message_hashes", "messages",
    "moderation_results", "moderation_rule_overrides", "schema_migrations",
]
EXPECTED_FUNCTIONS = [
    "purge_moderation_data(integer)",
    "purge_old_data(integer,integer)",
    "record_message(bigint,bigint,bigint,timestamp with time zone,text,boolean,boolean,boolean,"
    "integer,character,integer,integer,text,text,text,text)",
]
EXPECTED_INDEXES = {
    "members": {"idx_members_last_activity_at", "idx_members_first_seen_at"},
    "messages": {
        "idx_messages_chat_date", "idx_messages_user_date", "idx_messages_date",
        "idx_messages_text_sha256", "idx_messages_created_at", "idx_messages_has_links",
        "idx_messages_is_duplicate", "idx_messages_chat_user_date",
    },
    "message_hashes": {"idx_message_hashes_last_seen_at"},
    "member_events": {"idx_member_events_user_date", "idx_member_events_created_at"},
    "moderation_results": {
        "idx_moderation_results_analyzed_at", "idx_moderation_results_risk_level",
        "idx_moderation_results_user_date", "idx_moderation_results_chat_date",
        "idx_moderation_results_medium_high",
    },
}


def _dsn_mode() -> str:
    """Режим подключения: docker-exec (хост guardianbot-test-postgres:5432) или loopback.

    GB_TEST_PG_MODE (если задан) — приоритет; иначе режим выводится из DSN, чтобы
    verify_connection_identity не требовал server_port=5432 от loopback-подключения.
    """
    env_mode = os.environ.get("GB_TEST_PG_MODE", "").strip()
    if env_mode:
        return env_mode
    try:
        raw = os.environ.get(db_guard.ENV_DSN, "").strip()
        if raw:
            host = (db_guard.parse_dsn(raw).get("host") or "").lower()
            if host == db_guard.CONTAINER_HOST:
                return "docker-exec"
    except db_guard.TestDsnError:
        pass
    return "loopback"


def _verify(conn, dsn: db_guard.TestDsn):
    """verify_connection_identity с учётом режима (server_port=5432 только в docker-exec)."""
    return db_guard.verify_connection_identity(conn, dsn, check_server_port=(_dsn_mode() == "docker-exec"))


def _app_dsn() -> db_guard.TestDsn:
    return db_guard.require_test_dsn("test", mode=_dsn_mode())


def _admin_dsn() -> db_guard.TestDsn:
    return db_guard.require_test_dsn("admin", mode=_dsn_mode())


def _settings_from(dsn: db_guard.TestDsn):
    from app.config import DatabaseConfig, Settings

    return Settings(
        bot_token="",
        app_env="testing",
        log_level="WARNING",
        admin_ids=frozenset(),
        database=DatabaseConfig(host=dsn.host, port=dsn.port, name=dsn.database, user=dsn.user, password=dsn.password),
    )


class Msg:
    """Минимальный объект сообщения для extract_features()."""

    def __init__(self, text=None, entities=None):
        self.text = text
        self.caption = None
        self.document = self.photo = self.video = None
        self.entities = entities
        self.caption_entities = None
        self.forward_origin = None


async def cleanup(db) -> None:
    """Удаляет только тестовые строки (тестовые chat_id/user_id)."""
    for chat in TEST_CHATS:
        await db.execute("DELETE FROM moderation_results WHERE chat_id = $1", chat)
        await db.execute("DELETE FROM messages WHERE chat_id = $1", chat)
        await db.execute("DELETE FROM message_hashes WHERE chat_id = $1", chat)
        await db.execute("DELETE FROM member_events WHERE chat_id = $1", chat)
    for uid in TEST_USERS:
        await db.execute("DELETE FROM member_events WHERE user_id = $1", uid)
        await db.execute("DELETE FROM members WHERE user_id = $1", uid)


class _FailingDB:
    """Обёртка для проверки обработки ошибки сохранения (shadow, без падения)."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def execute(self, query, *args):
        if "INSERT INTO moderation_results" in query:
            raise RuntimeError("simulated moderation_results write failure")
        return await self._inner.execute(query, *args)


def _run(coro):
    return asyncio.run(coro)


class _RealDbCase(unittest.TestCase):
    """Базовый класс: реальное подключение asyncpg к gb_test + проверка идентичности."""

    @classmethod
    def setUpClass(cls) -> None:
        # Никаких production-переменных в тестовом процессе.
        db_guard.ensure_no_production_env()
        cls.app_dsn = _app_dsn()
        cls.admin_dsn = _admin_dsn()

    def _with_db(self, fn):
        async def scenario():
            import asyncpg

            conn = await asyncpg.connect(dsn=self.app_dsn.raw, command_timeout=10,
                                         server_settings={"application_name": "guardianbot-test"})
            try:
                ident = await _verify(conn, self.app_dsn)
                self.assertEqual(ident["database"], "gb_test")
                self.assertEqual(ident["role"], "gb_test_app")
                return await fn(conn)
            finally:
                await conn.close()

        return _run(scenario())


class SchemaAndMigrationsTest(_RealDbCase):
    """Схема: миграции 001–006, таблицы, индексы, функции, CHECK-ограничения, повторный запуск."""

    def test_migrations_and_schema(self) -> None:
        async def scenario(conn):
            migs = [r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations ORDER BY 1")]
            self.assertEqual(migs, MIGRATION_VERSIONS)
            tables = [r["tablename"] for r in await conn.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1")]
            self.assertEqual(tables, EXPECTED_TABLES)
            funcs = [r["sig"] for r in await conn.fetch(
                "SELECT p.oid::regprocedure::text AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='public' ORDER BY 1")]
            self.assertEqual(funcs, EXPECTED_FUNCTIONS)
            # Колонки messages: links_hosts есть, устаревшие preview/media_file_id удалены (005).
            cols = {r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name='messages'")}
            self.assertIn("links_hosts", cols)
            for dropped in ("links_preview", "mentions_preview", "media_file_id"):
                self.assertNotIn(dropped, cols)
            # Колонки members/messages/moderation_results по миграциям.
            for table, col in (("messages", "link_count"), ("messages", "mention_count"),
                               ("messages", "is_duplicate"), ("messages", "duplicate_of"),
                               ("messages", "text_sha256"), ("members", "message_count"),
                               ("moderation_results", "matched_rules"), ("moderation_results", "signals"),
                               ("moderation_rule_overrides", "enabled")):
                present = await conn.fetchval(
                    "SELECT count(*) FROM information_schema.columns WHERE table_name=$1 AND column_name=$2",
                    table, col)
                self.assertEqual(present, 1, f"{table}.{col} missing")

        self._with_db(scenario)

    def test_indexes_exist(self) -> None:
        async def scenario(conn):
            for table, expected in EXPECTED_INDEXES.items():
                rows = await conn.fetch(
                    "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename=$1", table)
                names = {r["indexname"] for r in rows}
                missing = expected - names
                self.assertFalse(missing, f"{table}: missing indexes {sorted(missing)}")
            # Частичные индексы (003, 006) действительно частичные.
            for index, predicate in (("idx_messages_has_links", "has_links"),
                                     ("idx_messages_is_duplicate", "is_duplicate"),
                                     ("idx_moderation_results_medium_high", "risk_level")):
                defn = await conn.fetchval(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname='public' AND indexname=$1", index)
                self.assertIsNotNone(defn, index)
                self.assertIn("WHERE", defn.upper(), index)
                self.assertIn(predicate, defn, index)

        self._with_db(scenario)

    def test_check_constraints(self) -> None:
        async def scenario(conn):
            defs = {(r["tbl"], r["conname"]): r["def"] for r in await conn.fetch(
                "SELECT conrelid::regclass::text AS tbl, conname, pg_get_constraintdef(oid) AS def "
                "FROM pg_constraint WHERE connamespace='public'::regnamespace AND contype='c'")}
            self.assertIn(("members", "members_status_check"), defs)
            for st in ("active", "restricted", "banned", "kicked", "left"):
                self.assertIn(f"'{st}'", defs[("members", "members_status_check")])
            msg_check = defs[("messages", "messages_message_type_check")]
            for mt in ("text", "photo", "video", "document", "audio", "voice", "sticker",
                       "animation", "location", "contact", "poll", "other"):
                self.assertIn(f"'{mt}'", msg_check)
            self.assertIn(("moderation_results", "moderation_results_risk_level_check"), defs)
            self.assertIn("'low'", defs[("moderation_results", "moderation_results_risk_level_check")])
            self.assertIn("'medium'", defs[("moderation_results", "moderation_results_risk_level_check")])
            self.assertIn("'high'", defs[("moderation_results", "moderation_results_risk_level_check")])
            # D1 (аудит 6.1): миграция 006 создаёт CHECK action='none' и mode='shadow'
            # (в production-БД их нет — расхождение схемы, решение D1 за владельцем).
            # На gb_test фиксируем фактическое состояние схемы по 006.
            self.assertIn(("moderation_results", "moderation_results_action_check"), defs)
            self.assertIn(("moderation_results", "moderation_results_mode_check"), defs)
            self.assertIn("'none'", defs[("moderation_results", "moderation_results_action_check")])
            self.assertIn("'shadow'", defs[("moderation_results", "moderation_results_mode_check")])
            self.assertIn("'none'::text", await conn.fetchval(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name='moderation_results' AND column_name='action'"))
            self.assertIn("'shadow'::text", await conn.fetchval(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name='moderation_results' AND column_name='mode'"))
            # UNIQUE-ограничения.
            uniques = {(r["tbl"], r["conname"]) for r in await conn.fetch(
                "SELECT conrelid::regclass::text AS tbl, conname FROM pg_constraint "
                "WHERE connamespace='public'::regnamespace AND contype='u'")}
            self.assertIn(("messages", "messages_chat_id_message_id_key"), uniques)
            self.assertIn(("moderation_results", "moderation_results_chat_id_message_id_key"), uniques)
            self.assertIn(("member_events", "member_events_chat_id_user_id_event_type_event_date_key"), uniques)

        self._with_db(scenario)

    def test_check_constraints_reject_invalid_values(self) -> None:
        async def scenario(conn):
            import asyncpg

            await cleanup(self._db(conn))
            try:
                with self.assertRaises(asyncpg.CheckViolationError):
                    await conn.execute(
                        "INSERT INTO members (user_id, status) VALUES ($1, 'unknown_status')", USER_1)
                with self.assertRaises(asyncpg.CheckViolationError):
                    await conn.execute(
                        "INSERT INTO messages (message_id, chat_id, user_id, date, message_type) "
                        "VALUES (990001, $1, $2, now(), 'hologram')", CHAT_ID, USER_1)
                with self.assertRaises(asyncpg.CheckViolationError):
                    await conn.execute(
                        "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level) "
                        "VALUES ($1, 990002, $2, 'critical')", CHAT_ID, USER_1)
                with self.assertRaises(asyncpg.CheckViolationError):
                    await conn.execute(
                        "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level, action) "
                        "VALUES ($1, 990003, $2, 'low', 'ban')", CHAT_ID, USER_1)
                with self.assertRaises(asyncpg.CheckViolationError):
                    await conn.execute(
                        "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level, mode) "
                        "VALUES ($1, 990004, $2, 'low', 'active')", CHAT_ID, USER_1)
            finally:
                await cleanup(self._db(conn))

        self._with_db(scenario)

    def test_unique_constraints(self) -> None:
        async def scenario(conn):
            import asyncpg

            db = self._db(conn)
            await cleanup(db)
            try:
                await conn.execute(
                    "INSERT INTO messages (message_id, chat_id, user_id, date) VALUES (990010, $1, $2, now())",
                    CHAT_ID, USER_1)
                with self.assertRaises(asyncpg.UniqueViolationError):
                    await conn.execute(
                        "INSERT INTO messages (message_id, chat_id, user_id, date) VALUES (990010, $1, $2, now())",
                        CHAT_ID, USER_1)
                await conn.execute(
                    "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level) "
                    "VALUES ($1, 990010, $2, 'low')", CHAT_ID, USER_1)
                with self.assertRaises(asyncpg.UniqueViolationError):
                    await conn.execute(
                        "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level) "
                        "VALUES ($1, 990010, $2, 'low')", CHAT_ID, USER_1)
                ev_date = datetime(2026, 1, 1, tzinfo=timezone.utc)
                await conn.execute(
                    "INSERT INTO member_events (chat_id, user_id, event_type, event_date) "
                    "VALUES ($1, $2, 'join', $3)", EVENT_CHAT_ID, USER_1, ev_date)
                with self.assertRaises(asyncpg.UniqueViolationError):
                    await conn.execute(
                        "INSERT INTO member_events (chat_id, user_id, event_type, event_date) "
                        "VALUES ($1, $2, 'join', $3)", EVENT_CHAT_ID, USER_1, ev_date)
            finally:
                await cleanup(db)

        self._with_db(scenario)

    def test_rerun_migrations_is_idempotent(self) -> None:
        async def scenario():
            import asyncpg
            from app.database.migrations import apply_migrations, migration_files

            mdir = Path("/opt/guardianbot/docker/postgres-init/migrations")
            self.assertTrue(mdir.is_dir())
            files = [p.stem for p in migration_files(mdir)]
            self.assertEqual(files, MIGRATION_VERSIONS)
            aconn = await asyncpg.connect(dsn=self.admin_dsn.raw, command_timeout=30)
            try:
                await _verify(aconn, self.admin_dsn)
                applied = await apply_migrations(_SingleConnPool(aconn), mdir)
                self.assertEqual(applied, [], "re-run migrations must apply nothing")
                count = await aconn.fetchval("SELECT count(*) FROM schema_migrations")
                self.assertEqual(int(count), 6)
                # Повторный вызов под прикладной ролью тоже ничего не применяет.
                conn = await asyncpg.connect(dsn=self.app_dsn.raw, command_timeout=10)
                try:
                    await _verify(conn, self.app_dsn)
                    applied2 = await apply_migrations(_SingleConnPool(conn), mdir)
                    self.assertEqual(applied2, [])
                finally:
                    await conn.close()
            finally:
                await aconn.close()

        _run(scenario())

    @staticmethod
    def _db(conn):
        """Минимальный адаптер Connection -> интерфейс Database (fetch/execute)."""
        return _ConnAdapter(conn)


class _ConnAdapter:
    def __init__(self, conn):
        self._conn = conn

    async def fetch(self, q, *a):
        return list(await self._conn.fetch(q, *a))

    async def fetchrow(self, q, *a):
        return await self._conn.fetchrow(q, *a)

    async def fetchval(self, q, *a):
        return await self._conn.fetchval(q, *a)

    async def execute(self, q, *a):
        return await self._conn.execute(q, *a)


class _SingleConnPool:
    def __init__(self, conn):
        self._conn = conn

    def acquire(self):
        conn = self._conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


class AccountingAndRepositoriesTest(_RealDbCase):
    """Учёт сообщений: record_message(), MemberRepository, MessageRepository, StatsService."""

    def test_record_message_accounting(self) -> None:
        async def scenario():
            from app.database import Database
            from app.services.members import MemberRepository
            from app.services.messages import MessageRepository, extract_features
            from app.services.stats import StatsService

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                ident = await db.info()
                self.assertEqual(ident["role"], "gb_test_app")
                self.assertEqual(ident["database"], "gb_test")
                self.assertFalse(ident["is_super"])
                self.assertTrue(await db.ping())
                self.assertIn("PostgreSQL 17", ident["version"])
                self.assertNotIn(self.app_dsn.password, db._settings.database.safe_dsn)

                await cleanup(db)
                members = MemberRepository(db)
                messages = MessageRepository(db)
                stats_service = StatsService(db)
                now = datetime.now(timezone.utc)
                f1 = extract_features(Msg(text="Тест https://example.com/path?secret=1 и @someone"))

                # 1. Новое сообщение: запись в messages + members + message_hashes, count=1.
                new1 = await messages.record(7001, CHAT_ID, USER_1, now, f1,
                                             username="new_user", first_name="Иван", last_name="Тестов")
                m1 = await members.get(USER_1)
                self.assertTrue(new1)
                self.assertIsNotNone(m1)
                self.assertEqual(m1.message_count, 1)
                self.assertEqual(m1.status, "active")
                self.assertEqual(m1.username, "new_user")
                self.assertEqual(f1.links_hosts, "example.com")
                row = await db.fetchrow("SELECT id, links_hosts, text_sha256, is_duplicate FROM messages "
                                        "WHERE chat_id=$1 AND message_id=7001", CHAT_ID)
                self.assertIsNotNone(row)
                self.assertEqual(row["links_hosts"], "example.com")
                self.assertEqual(str(row["text_sha256"]).strip(), f1.text_sha256)
                self.assertFalse(row["is_duplicate"])

                # 2. Повторная доставка того же (chat_id, message_id): count не растёт.
                for _ in range(3):
                    dup = await messages.record(7001, CHAT_ID, USER_1, now, f1,
                                                username="renamed_user", first_name="Иван", last_name="Другой")
                    self.assertFalse(dup)
                m_after = await members.get(USER_1)
                msg_count = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID)
                self.assertEqual(m_after.message_count, 1)
                self.assertEqual(msg_count, 1)
                self.assertEqual(m_after.username, "new_user")

                # 3. Новое сообщение с тем же текстом: count=2, is_duplicate=True, duplicate_of.
                new2 = await messages.record(7002, CHAT_ID, USER_1, now, f1,
                                             username="renamed_user", first_name="Иван", last_name="Другой")
                self.assertTrue(new2)
                m3 = await members.get(USER_1)
                self.assertEqual(m3.message_count, 2)
                self.assertEqual(m3.first_seen_at, m1.first_seen_at)
                row2 = await db.fetchrow("SELECT id, is_duplicate, duplicate_of FROM messages "
                                         "WHERE chat_id=$1 AND message_id=7002", CHAT_ID)
                self.assertTrue(row2["is_duplicate"])
                self.assertEqual(row2["duplicate_of"], row["id"])
                hashes = await db.fetchrow(
                    "SELECT repeat_count, first_message_id, last_message_id FROM message_hashes "
                    "WHERE chat_id=$1 AND user_id=$2 AND text_sha256=$3", CHAT_ID, USER_1, f1.text_sha256)
                self.assertEqual(hashes["repeat_count"], 2)
                self.assertEqual(hashes["first_message_id"], 7001)
                self.assertEqual(hashes["last_message_id"], 7002)

                # 4. Сообщение без user_id: участник и хэш не создаются.
                f_anon = extract_features(Msg(text="Анонимное сообщение"))
                anon = await messages.record(7003, CHAT_ID, None, now, f_anon)
                self.assertTrue(anon)
                self.assertEqual(await db.fetchval("SELECT count(*) FROM members WHERE user_id IS NULL"), 0)

                # 5. Статусы restricted/left/kicked сохраняются при обычном сообщении.
                status_uid = USER_2
                await members.upsert_activity(status_uid, "st_user", "Статус", None, is_message=False)
                st_m = None
                for i, st in enumerate(("restricted", "left", "kicked")):
                    await members.set_status(status_uid, st)
                    await messages.record(7100 + i, CHAT_ID, status_uid, now,
                                          extract_features(Msg(text=f"hi {i}")),
                                          username="st_user", first_name="Статус")
                    st_m = await members.get(status_uid)
                    self.assertEqual(st_m.status, st)
                self.assertIsNotNone(st_m)

                # 6. События участника: дедупликация по (chat_id, user_id, event_type, event_date).
                ev_uid = USER_3
                await members.upsert_activity(ev_uid, "ev_user", "Событие", None, is_message=False)
                join_date = now - timedelta(days=120)
                await members.record_member_event(EVENT_CHAT_ID, ev_uid, "join", join_date)
                await members.record_member_event(EVENT_CHAT_ID, ev_uid, "join", join_date)
                await members.record_member_event(EVENT_CHAT_ID, ev_uid, "leave", now - timedelta(days=10))
                ev_count = await db.fetchval("SELECT count(*) FROM member_events WHERE user_id=$1", ev_uid)
                self.assertEqual(ev_count, 2)

                # 7. Retention: purge_old_data(30, 90) удаляет старое, свежее оставляет, members не трогает.
                old_msg_date = now - timedelta(days=45)
                await messages.record(7201, OLD_CHAT_ID, ev_uid, old_msg_date,
                                      extract_features(Msg(text="old message")),
                                      username="ev_user", first_name="Событие")
                await db.execute("UPDATE messages SET created_at = now() - interval '45 days' "
                                 "WHERE chat_id=$1 AND message_id=$2", OLD_CHAT_ID, 7201)
                await db.execute("UPDATE message_hashes SET last_seen_at = now() - interval '45 days' "
                                 "WHERE chat_id=$1", OLD_CHAT_ID)
                await db.execute("UPDATE member_events SET created_at = now() - interval '120 days' "
                                 "WHERE user_id=$1 AND event_type='join'", ev_uid)
                fresh_before = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID)
                dm, dh, de, dmr = await messages.purge_old(30)
                old_left = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", OLD_CHAT_ID)
                fresh_after = await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID)
                ev_types = [r["event_type"] for r in await db.fetch(
                    "SELECT event_type FROM member_events WHERE user_id=$1", ev_uid)]
                self.assertEqual(old_left, 0)
                self.assertEqual(fresh_after, fresh_before)
                self.assertEqual(ev_types, ["leave"])
                self.assertGreaterEqual(de, 1)
                self.assertGreaterEqual(dm, 1)
                self.assertGreaterEqual(dh, 1)
                self.assertGreaterEqual(dmr, 0)
                self.assertIsNotNone(await members.get(ev_uid), "members must not be purged")

                # 8. Статистика по учётным таблицам.
                st = await stats_service.collect()
                self.assertGreaterEqual(st.members, 2)
                self.assertGreaterEqual(st.messages, 3)
                self.assertIn("GuardianBot", stats_service.render(st))

                # 9. Очистка тестовых строк.
                await cleanup(db)
                left_members = await db.fetchval("SELECT count(*) FROM members WHERE user_id = ANY($1::bigint[])",
                                                 list(TEST_USERS))
                self.assertEqual(left_members, 0)
            finally:
                await db.close()

        _run(scenario())

    def test_upsert_activity_and_set_status_semantics(self) -> None:
        """Проверка фактического поведения MemberRepository на реальной PostgreSQL."""
        async def scenario():
            from app.database import Database
            from app.services.members import MemberRepository

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                members = MemberRepository(db)
                await members.upsert_activity(USER_1, "u1", "Имя", None, is_message=False)
                m = await members.get(USER_1)
                self.assertEqual((m.message_count, m.status), (0, "active"))
                await members.upsert_activity(USER_1, "u1", "Имя", None, is_message=True)
                m = await members.get(USER_1)
                self.assertEqual(m.message_count, 1)
                # set_status для несуществующего участника: UPDATE без upsert (0 строк) —
                # фиксируем фактическое поведение (аудит 6.1, D2): запись не создаётся.
                await members.set_status(USER_2, "restricted")
                self.assertIsNone(await members.get(USER_2))
                # для существующего — обновляет статус.
                await members.set_status(USER_1, "banned")
                self.assertEqual((await members.get(USER_1)).status, "banned")
                # недопустимый статус отклоняется на уровне приложения.
                with self.assertRaises(ValueError):
                    await members.set_status(USER_1, "zombie")
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())


class FunctionsTest(_RealDbCase):
    """SQL-функции: record_message(), purge_old_data(), purge_moderation_data()."""

    def test_purge_functions_direct(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                # purge_old_data(30, 90): 4 столбца результата; GREATEST(days, 1); members не чистятся.
                row = await db.fetchrow("SELECT * FROM purge_old_data(30, 90)")
                self.assertEqual(set(row.keys()), {"deleted_messages", "deleted_hashes",
                                                   "deleted_member_events", "deleted_moderation_results"})
                # purge_moderation_data(30): BIGINT.
                await db.execute(
                    "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level, analyzed_at) "
                    "VALUES ($1, 7301, $2, 'low', now() - interval '45 days')", CHAT_ID, USER_1)
                await db.execute(
                    "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level, analyzed_at) "
                    "VALUES ($1, 7302, $2, 'low', now())", CHAT_ID, USER_1)
                deleted = await db.fetchval("SELECT purge_moderation_data(30)")
                self.assertEqual(int(deleted), 1)
                left = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1", CHAT_ID)
                self.assertEqual(left, 1)
                # GREATEST(days, 1): 0 и отрицательное не удаляют свежие строки.
                deleted0 = await db.fetchval("SELECT purge_moderation_data(0)")
                self.assertEqual(int(deleted0), 0)
                # Ограничения параметров: неизвестный тип аргумента -> ошибка.
                with self.assertRaises(asyncpg.PostgresError):
                    await db.execute("SELECT * FROM purge_old_data('not-an-int')")
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())

    def test_record_message_invalid_type_raises(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                now = datetime.now(timezone.utc)
                sha = "a" * 64
                with self.assertRaises(asyncpg.CheckViolationError):
                    await db.fetchrow(
                        "SELECT new_message, was_duplicate FROM record_message("
                        " $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)",
                        7303, CHAT_ID, USER_1, now, "hologram", False, False, False, 0, sha, 0, 0,
                        None, None, None, None)
                # после ошибки CHECK ничего не записано (атомарность функции).
                self.assertEqual(await db.fetchval("SELECT count(*) FROM messages WHERE chat_id=$1", CHAT_ID), 0)
                self.assertEqual(await db.fetchval("SELECT count(*) FROM members WHERE user_id=$1", USER_1), 0)
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())

    def test_record_message_direct_and_duplicate_semantics(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                now = datetime.now(timezone.utc)
                sha = "b" * 64

                async def call(msg_id, user_id, text_sha, mtype="text"):
                    return await db.fetchrow(
                        "SELECT new_message, was_duplicate FROM record_message("
                        " $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)",
                        msg_id, CHAT_ID, user_id, now, mtype, False, False, False, 5, text_sha, 0, 0,
                        None, "u", "f", None)

                r1 = await call(7401, USER_1, sha)
                self.assertEqual((r1["new_message"], r1["was_duplicate"]), (True, False))
                r2 = await call(7401, USER_1, sha)
                self.assertEqual((r2["new_message"], r2["was_duplicate"]), (False, False))
                r3 = await call(7402, USER_1, sha)
                self.assertEqual((r3["new_message"], r3["was_duplicate"]), (True, True))
                # пользователь без текста (sha NULL): сообщение есть, хэш не создаётся.
                r4 = await call(7403, USER_1, None)
                self.assertEqual((r4["new_message"], r4["was_duplicate"]), (True, False))
                hashes = await db.fetchval("SELECT count(*) FROM message_hashes WHERE chat_id=$1 AND user_id=$2",
                                           CHAT_ID, USER_1)
                self.assertEqual(hashes, 1)
                m = await db.fetchrow("SELECT message_count FROM members WHERE user_id=$1", USER_1)
                self.assertEqual(m["message_count"], 3)
                # Ошибка CHECK типа сообщения: атомарно откатывается (ничего не записано).
                with self.assertRaises(asyncpg.CheckViolationError):
                    await call(7404, USER_2, "c" * 64, mtype="hologram")
                self.assertEqual(await db.fetchval("SELECT count(*) FROM messages WHERE message_id=7404"), 0)
                self.assertEqual(await db.fetchval("SELECT count(*) FROM members WHERE user_id=$1", USER_2), 0)
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())


class ModerationStorageTest(_RealDbCase):
    """moderation_results / moderation_rule_overrides: shadow, идемпотентность, override, статистика."""

    def test_moderation_storage_and_engine_on_postgres(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database
            from app.moderation import ModerationAdmin, ModerationEngine, ModerationStorage, load_moderation_config
            from app.moderation.engine import MessageInput
            from app.services.messages import MessageRepository, extract_features

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id LIKE 'test_%'")
                storage = ModerationStorage(db)
                cfg = load_moderation_config()
                engine = ModerationEngine(config=cfg, storage=storage)
                msg_repo = MessageRepository(db)
                admin = ModerationAdmin(engine, storage)
                now = datetime.now(timezone.utc)

                def make_input(text, message_id, at, user_id=USER_1):
                    f = extract_features(Msg(text=text))
                    return MessageInput(
                        chat_id=CHAT_ID, message_id=message_id, user_id=user_id, text=text, date=at,
                        link_count=f.link_count, mention_count=f.mention_count, has_links=f.has_links,
                        has_mentions=f.has_mentions, has_forward=f.has_forward, message_type=f.message_type,
                        text_sha256=f.text_sha256, entities=[],
                    )

                # 1. Обычное сообщение: low, shadow, action=none.
                mi = make_input("Обычное сообщение: привет всем, как дела?", 8801, now)
                res = await engine.analyze(mi, persist=True)
                row = await db.fetchrow("SELECT * FROM moderation_results WHERE chat_id=$1 AND message_id=$2",
                                        CHAT_ID, 8801)
                self.assertIsNotNone(row)
                self.assertEqual(row["risk_score"], 0)
                self.assertEqual(row["risk_level"], "low")
                self.assertEqual(row["action"], "none")
                self.assertEqual(row["mode"], "shadow")
                self.assertEqual(list(row["matched_rules"]), [])
                self.assertIsInstance(row["signals"], dict)
                self.assertEqual(res.risk_level, "low")

                # 2. Подозрительное сообщение: matched_rules TEXT[], signals JSONB.
                bad_text = ("Срочно пиши на почту https://bit.ly/x https://shorturl.at/z https://spam-evil.top/y "
                            "@alpha @bravo @charlie @delta @echo")
                mi2 = make_input(bad_text, 8802, now + timedelta(seconds=5))
                res2 = await engine.analyze(mi2, persist=True)
                row2 = await db.fetchrow("SELECT * FROM moderation_results WHERE chat_id=$1 AND message_id=$2",
                                         CHAT_ID, 8802)
                self.assertIsNotNone(row2)
                self.assertGreaterEqual(res2.risk_score, 8)
                self.assertIn(res2.risk_level, ("medium", "high"))
                for rule in ("suspicious_domain", "self_promo", "mentions_mass"):
                    self.assertIn(rule, res2.matched_rules)
                self.assertEqual(sorted(row2["matched_rules"]), sorted(res2.matched_rules))
                self.assertIsInstance(row2["signals"], dict)
                self.assertNotIn(bad_text, json.dumps(row2["signals"], ensure_ascii=False))
                self.assertNotIn(bad_text, row2["explanation"])
                self.assertEqual(row2["action"], "none")
                self.assertEqual(row2["mode"], "shadow")
                self.assertEqual(str(row2["signal_sha256"]).strip(), res2.signal_sha256)

                # 3. Идемпотентность: повторный анализ не создаёт вторую строку (ON CONFLICT DO NOTHING).
                await engine.analyze(mi2, persist=True)
                cnt = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1 AND message_id=$2",
                                        CHAT_ID, 8802)
                self.assertEqual(cnt, 1)

                # 4. Override через moderation_rule_overrides: отключение suspicious_domain.
                await storage.set_rule_override("suspicious_domain", False)
                try:
                    await engine.refresh_overrides()
                    self.assertIn("suspicious_domain", engine.disabled_rules())
                    self.assertEqual((await storage.load_rule_overrides()).get("suspicious_domain"), False)
                    mi3 = make_input("Ссылка https://bit.ly/onlylink", 8803, now + timedelta(seconds=10),
                                        user_id=USER_2)
                    res3 = await engine.analyze(mi3, persist=True)
                    self.assertNotIn("suspicious_domain", res3.matched_rules)
                    self.assertEqual(res3.risk_score, 0)
                finally:
                    await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id = 'suspicious_domain'")
                    await engine.refresh_overrides()
                self.assertNotIn("suspicious_domain", engine.disabled_rules())

                # 5. collect_stats: unnest(TEXT[]), FILTER, array_length, interval.
                stats = await storage.collect_stats(7)
                self.assertGreaterEqual(stats.total, 3)
                self.assertGreaterEqual(stats.low, 2)
                self.assertGreaterEqual(stats.medium + stats.high, 1)
                self.assertGreaterEqual(stats.with_signals, 1)
                self.assertIn("suspicious_domain", stats.by_rule)
                self.assertGreaterEqual(stats.by_rule["suspicious_domain"], 1)
                self.assertIn("low", stats.by_level)
                self.assertIsNotNone(stats.last_analyzed_at)
                self.assertEqual(stats.flagged_period, stats.medium + stats.high)
                text = await admin.render_stats(7)
                self.assertIn("suspicious_domain", text)
                self.assertIn("shadow", await admin.render_status())
                rules_text = await admin.render_rules()
                self.assertIn("repeat_message", rules_text)
                self.assertIn("suspicious_domain", rules_text)

                # 6. previous_risk / get_user_history (FILTER + interval '30 days').
                # В состоянии движка: 8801 (low), 8802 (medium/high), 8803 (low), 8804 (low).
                self.assertEqual(await storage.previous_risk(CHAT_ID, USER_1), 1)
                self.assertEqual(await storage.previous_risk(CHAT_ID, None), 0)
                history = await storage.get_user_history(CHAT_ID, USER_1)
                self.assertEqual(history["total"], 3)
                self.assertEqual(history["medium"] + history["high"], 1)
                self.assertEqual(await storage.get_user_history(CHAT_ID, None), {})

                # 7. Учётные таблицы движком модерации не меняются.
                before = {t: await db.fetchval(f"SELECT count(*) FROM {t}") for t in
                          ("members", "messages", "message_hashes", "member_events")}
                mi4 = make_input("Ещё одно обычное сообщение без ссылок", 8804, now + timedelta(seconds=15))
                await engine.analyze(mi4, persist=True)
                after = {t: await db.fetchval(f"SELECT count(*) FROM {t}") for t in before}
                self.assertEqual(before, after)

                # 8. purge_old_data(30) удаляет старые moderation_results, свежие остаются.
                # (Строка 8801 уже вне 30-дневного окна — анализатор ставит analyzed_at = now().)
                await db.execute("UPDATE moderation_results SET analyzed_at = now() - interval '45 days' "
                                 "WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 8801)
                dm, dh, de, dmr = await msg_repo.purge_old(30)
                self.assertGreaterEqual(dmr, 1)
                old_left = await db.fetchval("SELECT count(*) FROM moderation_results "
                                             "WHERE chat_id=$1 AND message_id=8801", CHAT_ID)
                left = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1", CHAT_ID)
                self.assertEqual(old_left, 0)
                self.assertGreaterEqual(left, 1)

                # 9. Ошибка сохранения результата не роняет анализ (shadow, без действий).
                bad_storage = ModerationStorage(_FailingDB(db))
                eng2 = ModerationEngine(config=cfg, storage=bad_storage)
                mi5 = make_input("Проверка ошибки сохранения https://bit.ly/err", 8805,
                                    now + timedelta(seconds=20))
                res5 = await eng2.analyze(mi5, persist=True)
                self.assertIsNotNone(res5)
                self.assertIn("suspicious_domain", res5.matched_rules)
                self.assertEqual(res5.action, "none")

                # 10. save_result для уже существующего (chat_id, message_id) возвращает True без исключения.
                self.assertTrue(await storage.save_result(res2))

                await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id LIKE 'test_%'")
                await cleanup(db)
                left_mod = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1", CHAT_ID)
                self.assertEqual(left_mod, 0)
            finally:
                await db.close()

        _run(scenario())

    def test_moderation_constraints_and_check_failure_isolation(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database
            from app.moderation import ModerationStorage

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                storage = ModerationStorage(db)
                now = datetime.now(timezone.utc)
                # Проверка минимальных прав прикладной роли: CHECK-ошибка, а не InsufficientPrivilege.
                with self.assertRaises(asyncpg.CheckViolationError):
                    await db.execute(
                        "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level) "
                        "VALUES ($1, 8901, $2, 'critical')", CHAT_ID, USER_1)
                # D1 (аудит 6.1): миграция 006 создаёт CHECK action='none' и mode='shadow'
                # (в production-БД CHECK отсутствуют — расхождение схемы). На gb_test
                # аномальные значения ('ban', 'active') должны отклоняться CHECK-ом.
                with self.assertRaises(asyncpg.CheckViolationError):
                    await db.execute(
                        "INSERT INTO moderation_results (chat_id, message_id, user_id, risk_level, action, mode) "
                        "VALUES ($1, 8902, $2, 'low', 'ban', 'active')", CHAT_ID, USER_1)
                self.assertEqual(await db.fetchval(
                    "SELECT count(*) FROM moderation_results WHERE chat_id=$1 AND message_id=8902", CHAT_ID), 0)
                # set_rule_override: upsert (ON CONFLICT DO UPDATE) меняет enabled.
                await storage.set_rule_override("test_rule_a", False)
                await storage.set_rule_override("test_rule_a", True)
                self.assertEqual((await storage.load_rule_overrides()).get("test_rule_a"), True)
                await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id LIKE 'test_%'")
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())


class TransactionTest(_RealDbCase):
    """Транзакции: атомарность record_message(), откат, фиксация, изоляция (pool/connection)."""

    def test_record_message_is_atomic_on_error(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                now = datetime.now(timezone.utc)
                # Недопустимый тип сообщения: функция падает на INSERT в messages (CHECK) —
                # ни messages, ни members, ни message_hashes не должны получить строки.
                with self.assertRaises(asyncpg.CheckViolationError):
                    await db.fetchrow(
                        "SELECT * FROM record_message($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)",
                        7501, CHAT_ID, USER_1, now, "hologram", False, False, False, 1, "d" * 64, 0, 0,
                        None, "u", "f", None)
                for table in ("messages", "message_hashes"):
                    n = await db.fetchval(f"SELECT count(*) FROM {table} WHERE chat_id=$1", CHAT_ID)
                    self.assertEqual(n, 0, f"{table} must be empty after failed record_message")
                self.assertEqual(await db.fetchval("SELECT count(*) FROM members WHERE user_id=$1", USER_1), 0)
                # Транзакция с ошибкой в середине полностью откатывается (ROLLBACK).
                # CHECK members.status (после 005: active/restricted/banned/kicked/left)
                # отклоняет 'not-a-status' -> транзакция прерывается и откатывается.
                async with db.pool.acquire() as conn:
                    tx = conn.transaction()
                    await tx.start()
                    try:
                        await conn.execute(
                            "INSERT INTO messages (message_id, chat_id, user_id, date) VALUES (7502, $1, $2, now())",
                            CHAT_ID, USER_1)
                        with self.assertRaises(asyncpg.CheckViolationError):
                            await conn.execute(
                                "INSERT INTO members (user_id, status) VALUES ($1, 'not-a-status')", USER_2)
                    finally:
                        await tx.rollback()
                self.assertEqual(await db.fetchval("SELECT count(*) FROM messages WHERE message_id=7502"), 0)
                self.assertEqual(await db.fetchval("SELECT count(*) FROM members WHERE user_id=$1", USER_2), 0)
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())

    def test_transaction_commit_and_isolation_between_connections(self) -> None:
        async def scenario():
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                # Незафиксированная транзакция не видна другому соединению пула.
                async with db.pool.acquire() as writer:
                    tx = writer.transaction()
                    await tx.start()
                    await writer.execute(
                        "INSERT INTO messages (message_id, chat_id, user_id, date) VALUES (7503, $1, $2, now())",
                        CHAT_ID, USER_1)
                    visible_inside = await writer.fetchval("SELECT count(*) FROM messages WHERE message_id=7503")
                    visible_outside = await db.fetchval("SELECT count(*) FROM messages WHERE message_id=7503")
                    self.assertEqual(visible_inside, 1)
                    self.assertEqual(visible_outside, 0)
                    await tx.commit()
                self.assertEqual(await db.fetchval("SELECT count(*) FROM messages WHERE message_id=7503"), 1)
                # ROLLBACK отменяет изменения.
                async with db.pool.acquire() as conn:
                    tx = conn.transaction()
                    await tx.start()
                    await conn.execute(
                        "INSERT INTO members (user_id, status) VALUES ($1, 'active')", USER_3)
                    await tx.rollback()
                self.assertEqual(await db.fetchval("SELECT count(*) FROM members WHERE user_id=$1", USER_3), 0)
                await cleanup(db)
            finally:
                await db.close()

        _run(scenario())


class IsolationAndGuardTest(_RealDbCase):
    """Изоляция тестовой БД от production и защита DSN."""

    def test_connection_identity_mismatch_rejected(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database
            from app.database.migrations import apply_migrations

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                async with db.pool.acquire() as conn:
                    ident = await _verify(conn, self.app_dsn)
                    self.assertEqual(ident["database"], "gb_test")
                    self.assertEqual(ident["role"], "gb_test_app")
                    self.assertFalse(ident["is_super"])
                    # Несовпадение ожидаемой БД/роли -> TestDbIdentityError.
                    wrong_db = db_guard.TestDsn(
                        raw=self.app_dsn.raw, scheme="postgresql", user="gb_test_app",
                        password=self.app_dsn.password, host=self.app_dsn.host,
                        port=self.app_dsn.port, database="guardianbot", purpose="test")
                    with self.assertRaises(db_guard.TestDbIdentityError):
                        await _verify(conn, wrong_db)
                    wrong_role = db_guard.TestDsn(
                        raw=self.app_dsn.raw, scheme="postgresql", user="gb_test_admin",
                        password=self.app_dsn.password, host=self.app_dsn.host,
                        port=self.app_dsn.port, database="gb_test", purpose="admin")
                    with self.assertRaises(db_guard.TestDbIdentityError):
                        await _verify(conn, wrong_role)
                    # Миграции под прикладной ролью: если всё применено — [] (идемпотентно).
                    applied = await apply_migrations(db.pool, Path("/opt/guardianbot/docker/postgres-init/migrations"))
                    self.assertEqual(applied, [])
            finally:
                await db.close()

        _run(scenario())

    def test_app_role_has_no_admin_privileges(self) -> None:
        async def scenario():
            import asyncpg
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                info = await db.info()
                self.assertFalse(info["is_super"])
                # gb_test_app не может создать роль/БД (минимальные права).
                with self.assertRaises(asyncpg.InsufficientPrivilegeError):
                    await db.execute("CREATE ROLE gb_test_should_fail")
                with self.assertRaises(asyncpg.InsufficientPrivilegeError):
                    await db.execute("CREATE DATABASE gb_test_should_fail")
                # ... но прикладная роль — владелец схемы public и может создавать таблицы.
                async with db.pool.acquire() as conn:
                    tx = conn.transaction()
                    await tx.start()
                    await conn.execute("CREATE TABLE _gb_tmp_owner_check (id int)")
                    await tx.rollback()
            finally:
                await db.close()

        _run(scenario())

    def test_test_db_has_no_production_roles_or_data(self) -> None:
        async def scenario():
            import asyncpg

            aconn = await asyncpg.connect(dsn=self.admin_dsn.raw, command_timeout=10)
            try:
                await _verify(aconn, self.admin_dsn)
                roles = {r["rolname"] for r in await aconn.fetch(
                    "SELECT rolname FROM pg_roles WHERE rolname NOT LIKE 'pg_%'")}
                self.assertIn("gb_test_admin", roles)
                self.assertIn("gb_test_app", roles)
                self.assertNotIn("guardianbot", roles)
                self.assertNotIn("guardianbot_admin", roles)
                dbs = {r["datname"] for r in await aconn.fetch("SELECT datname FROM pg_database")}
                self.assertIn("gb_test", dbs)
                self.assertNotIn("guardianbot", dbs)
                # production-таблицы/роли недоступны: в gb_test нет чужих схем с данными.
                schemas = {r["nspname"] for r in await aconn.fetch(
                    "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema'")}
                self.assertEqual(schemas, {"public"})
                # В gb_test нет данных с production-подобными id (после очистки).
                for table in ("messages", "moderation_results"):
                    n = await aconn.fetchval(
                        f"SELECT count(*) FROM {table} WHERE chat_id IN (-900000000123, -900000000777, -1001234567890)")
                    self.assertEqual(int(n), 0, f"unexpected production-like rows in {table}")
            finally:
                await aconn.close()

        _run(scenario())

    def test_dsn_guard_rejects_production_like_dsns(self) -> None:
        # Без подключения: guard обязан отклонить production-подобные DSN.
        bad = [
            "postgresql://gb_test_app:x@guardianbot-postgres:5432/gb_test",
            "postgresql://gb_test_app:x@172.30.11.2:5432/gb_test",
            "postgresql://gb_test_app:x@127.0.0.1:55432/guardianbot",
            "postgresql://guardianbot:x@127.0.0.1:55432/gb_test",
            "postgresql://guardianbot_admin:x@127.0.0.1:55432/gb_test",
            "postgresql://gb_test_app:x@127.0.0.1:5432/gb_test",
            "postgresql://gb_test_app:x@100.70.196.84:55432/gb_test",
        ]
        for dsn in bad:
            with self.assertRaises(db_guard.TestDsnError, msg=dsn):
                db_guard.validate_test_dsn(dsn, purpose="test", mode="loopback")
        # Роль не по назначению.
        with self.assertRaises(db_guard.TestDsnError):
            db_guard.validate_test_dsn("postgresql://gb_test_admin:x@127.0.0.1:55432/gb_test",
                                       purpose="test", mode="loopback")
        with self.assertRaises(db_guard.TestDsnError):
            db_guard.validate_test_dsn("postgresql://gb_test_app:x@127.0.0.1:55432/gb_test",
                                       purpose="admin", mode="loopback")
        # Нет GB_TEST_PG_DSN -> NO_DSN (без fallback на production).
        with self.assertRaises(db_guard.TestDsnError) as ctx:
            db_guard.require_test_dsn("test", environ={})
        self.assertEqual(ctx.exception.code, "NO_DSN")
        # Production-переменные в окружении -> PROD_ENV.
        with self.assertRaises(db_guard.TestDsnError) as ctx:
            db_guard.require_test_dsn("test", environ={"POSTGRES_PASSWORD": "x", "GB_TEST_PG_DSN": bad[2]})
        self.assertEqual(ctx.exception.code, "PROD_ENV")
        # В процессе тестов production-переменных нет.
        self.assertEqual(db_guard.production_env_present(), [])

    def test_test_data_cleaned_up(self) -> None:
        async def scenario():
            from app.database import Database

            db = Database(_settings_from(self.app_dsn))
            await db.connect()
            try:
                await cleanup(db)
                for table in ("messages", "message_hashes", "moderation_results"):
                    n = await db.fetchval(f"SELECT count(*) FROM {table} WHERE chat_id = ANY($1::bigint[])",
                                          list(TEST_CHATS))
                    self.assertEqual(n, 0, table)
                n = await db.fetchval("SELECT count(*) FROM members WHERE user_id = ANY($1::bigint[])",
                                      list(TEST_USERS))
                self.assertEqual(n, 0)
                n = await db.fetchval("SELECT count(*) FROM member_events WHERE user_id = ANY($1::bigint[])",
                                      list(TEST_USERS))
                self.assertEqual(n, 0)
            finally:
                await db.close()

        _run(scenario())


if __name__ == "__main__":
    unittest.main(verbosity=2)

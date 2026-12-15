"""Интеграционные тесты этапа 4 (движок модерации, shadow mode) на реальном PostgreSQL.

Запуск внутри образа бота с доступом к сети guardianbot-network и env из .env:
  python /tmp/moderation_integration_check.py
Скрипт использует тестовые chat_id/пользователей, удаляет СВОИ тестовые строки
(moderation_results, moderation_rule_overrides, messages/участники с тестовыми id)
в конце и при ошибке. Рабочие таблицы не пересоздаются, миграции идемпотентны.

Проверяется: миграция 006, сохранение вердиктов в moderation_results,
идемпотентность (повторная запись), shadow (action=none, mode=shadow),
отключение правил через moderation_rule_overrides, статистика, purge_old_data
чистит moderation_results, учётные таблицы движком не изменяются.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/app")

from app.config import load_settings  # noqa: E402
from app.database import Database  # noqa: E402
from app.moderation import (  # noqa: E402
    ModerationAdmin,
    ModerationEngine,
    ModerationStorage,
    load_moderation_config,
)
from app.moderation.engine import MessageInput  # noqa: E402
from app.services.messages import MessageRepository, extract_features  # noqa: E402

CHAT_ID = -900000000777
USER_ID = 900000777
TEST_USER_2 = 900000778


class Msg:
    def __init__(self, text=None, entities=None):
        self.text = text
        self.caption = None
        self.document = self.photo = self.video = None
        self.entities = entities
        self.caption_entities = None
        self.forward_origin = None


async def cleanup(db) -> None:
    for chat in (CHAT_ID,):
        await db.execute("DELETE FROM moderation_results WHERE chat_id = $1", chat)
        await db.execute("DELETE FROM messages WHERE chat_id = $1", chat)
        await db.execute("DELETE FROM message_hashes WHERE chat_id = $1", chat)
    await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id LIKE 'test_%'")
    for uid in (USER_ID, TEST_USER_2):
        await db.execute("DELETE FROM member_events WHERE user_id = $1", uid)
        await db.execute("DELETE FROM members WHERE user_id = $1", uid)


def make_input(text: str, message_id: int, at: datetime, user_id: int = USER_ID) -> tuple[MessageInput, object]:
    f = extract_features(Msg(text=text))
    mi = MessageInput(
        chat_id=CHAT_ID, message_id=message_id, user_id=user_id, text=text, date=at,
        link_count=f.link_count, mention_count=f.mention_count, has_links=f.has_links,
        has_mentions=f.has_mentions, has_forward=f.has_forward, message_type=f.message_type,
        text_sha256=f.text_sha256, entities=[],
    )
    return mi, f


async def main() -> int:
    settings = load_settings()
    db = Database(settings)
    await db.connect()
    applied = await db.apply_migrations()
    print("migrations applied:", applied or "(none new)")
    await cleanup(db)

    storage = ModerationStorage(db)
    cfg = load_moderation_config()
    engine = ModerationEngine(config=cfg, storage=storage)
    msg_repo = MessageRepository(db)
    admin = ModerationAdmin(engine, storage)
    now = datetime.now(timezone.utc)

    # --- 1. обычное сообщение: низкий риск, запись сохранена в moderation_results
    mi, f = make_input("Добрый вечер! Сегодня хорошая погода, кто идёт в парк?", 8801, now)
    res = await engine.analyze(mi, persist=True)
    row = await db.fetchrow("SELECT * FROM moderation_results WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 8801)
    assert row is not None and row["risk_score"] == 0 and row["risk_level"] == "low" and row["action"] == "none" and row["mode"] == "shadow"
    assert row["matched_rules"] == [] and "Признаков не обнаружено" in row["explanation"]
    print("1. ordinary message: risk=%s level=%s saved=yes" % (res.risk_score, res.risk_level))

    # --- 2. подозрительное сообщение: комбинация признаков, medium/high
    bad_text = "Подпишись на канал https://bit.ly/x https://shorturl.at/z https://spam-evil.top/y @alpha @bravo @charlie @delta @echo"
    mi2, _ = make_input(bad_text, 8802, now + timedelta(seconds=5))
    res2 = await engine.analyze(mi2, persist=True)
    row2 = await db.fetchrow("SELECT * FROM moderation_results WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 8802)
    assert row2 is not None and res2.risk_score >= 8 and res2.risk_level in ("medium", "high"), (res2.risk_score, res2.risk_level)
    assert "suspicious_domain" in res2.matched_rules and "self_promo" in res2.matched_rules and "mentions_mass" in res2.matched_rules
    assert sorted(row2["matched_rules"]) == sorted(res2.matched_rules)
    assert row2["action"] == "none" and row2["mode"] == "shadow"
    assert bad_text not in json.dumps(row2["signals"], ensure_ascii=False) and bad_text not in row2["explanation"]
    print("2. suspicious message: risk=%s level=%s rules=%s" % (res2.risk_score, res2.risk_level, list(res2.matched_rules)))

    # --- 3. повторная запись вердикта по тому же сообщению не дублируется
    await engine.analyze(mi2, persist=True)
    cnt = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 8802)
    assert cnt == 1, cnt
    print("3. duplicate result ignored: count=%s" % cnt)

    # --- 4. отключение правила через moderation_rule_overrides (без изменения кода)
    await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id = 'suspicious_domain'")
    await storage.set_rule_override("suspicious_domain", False)
    try:
        await engine.refresh_overrides()
        assert "suspicious_domain" in engine.disabled_rules()
        mi3, _ = make_input("Смотри https://bit.ly/onlylink", 8803, now + timedelta(seconds=10), user_id=TEST_USER_2)
        res3 = await engine.analyze(mi3, persist=True)
        assert "suspicious_domain" not in res3.matched_rules and res3.risk_score == 0, res3.matched_rules
        print("4. rule disabled via DB override: suspicious_domain skipped (risk=%s)" % res3.risk_score)
    finally:
        await db.execute("DELETE FROM moderation_rule_overrides WHERE rule_id = 'suspicious_domain'")
        await engine.refresh_overrides()

    # --- 5. статистика модерации
    stats = await storage.collect_stats(7)
    assert stats.total >= 3 and stats.low >= 2 and (stats.medium + stats.high) >= 1, stats
    text = await admin.render_stats(7)
    assert "Всего проанализировано" in text and "suspicious_domain" in text
    status_text = await admin.render_status()
    assert "shadow" in status_text and "санкции отключены" in status_text
    rules_text = await admin.render_rules()
    assert "repeat_message" in rules_text and "suspicious_domain" in rules_text
    print("5. stats: total=%s low=%s medium=%s high=%s by_rule=%s" % (stats.total, stats.low, stats.medium, stats.high, stats.by_rule))

    # --- 6. движок не изменяет учётные таблицы и счётчики
    before_members = await db.fetchval("SELECT count(*) FROM members")
    before_messages = await db.fetchval("SELECT count(*) FROM messages")
    before_hashes = await db.fetchval("SELECT count(*) FROM message_hashes")
    before_events = await db.fetchval("SELECT count(*) FROM member_events")
    mi4, f4 = make_input("Ещё одно обычное сообщение от участника", 8804, now + timedelta(seconds=15))
    await engine.analyze(mi4, persist=True)
    assert await db.fetchval("SELECT count(*) FROM members") == before_members
    assert await db.fetchval("SELECT count(*) FROM messages") == before_messages
    assert await db.fetchval("SELECT count(*) FROM message_hashes") == before_hashes
    assert await db.fetchval("SELECT count(*) FROM member_events") == before_events
    print("6. accounting tables untouched by moderation engine")

    # --- 7. purge_old_data удаляет устаревшие moderation_results, свежие остаются
    await db.execute("UPDATE moderation_results SET analyzed_at = now() - interval '45 days' WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 8801)
    dm, dh, de, dmr = await msg_repo.purge_old(30)
    left = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1", CHAT_ID)
    old_left = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1 AND message_id=$2", CHAT_ID, 8801)
    assert dmr >= 1 and old_left == 0 and left >= 1, (dmr, old_left, left)
    print("7. purge_old(30): deleted_moderation_results=%s, old_left=%s, fresh_left=%s" % (dmr, old_left, left))

    # --- 8. ошибка БД при сохранении не ломает движок (shadow, без санкций)
    bad_storage = ModerationStorage(_FailingDB(db))
    eng2 = ModerationEngine(config=cfg, storage=bad_storage)
    mi5, _ = make_input("Проверка ошибки записи https://bit.ly/err", 8805, now + timedelta(seconds=20))
    res5 = await eng2.analyze(mi5, persist=True)
    assert res5 is not None and "suspicious_domain" in res5.matched_rules and res5.action == "none"
    print("8. DB save error handled: risk=%s rules=%s (no exception)" % (res5.risk_score, list(res5.matched_rules)))

    # --- 9. схема
    tabs = [r["tablename"] for r in await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1")]
    migs = [r["version"] for r in await db.fetch("SELECT version FROM schema_migrations ORDER BY 1")]
    funcs = [r["sig"] for r in await db.fetch(
        "SELECT p.oid::regprocedure::text AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' ORDER BY 1")]
    idx = [r["indexname"] for r in await db.fetch(
        "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename IN ('moderation_results','moderation_rule_overrides') ORDER BY 1")]
    print("9. tables:", tabs)
    print("   migrations:", migs)
    print("   functions:", funcs)
    print("   moderation indexes:", idx)
    assert "moderation_results" in tabs and "moderation_rule_overrides" in tabs
    assert migs == ["001_members_messages", "002_retention_indexes", "003_moderation_metadata", "004_member_events",
                    "005_atomic_accounting", "006_moderation_shadow"], migs
    assert any("purge_old_data(integer,integer)" in f for f in funcs), funcs
    assert any("purge_moderation_data" in f for f in funcs), funcs

    await cleanup(db)
    left_mod = await db.fetchval("SELECT count(*) FROM moderation_results WHERE chat_id=$1", CHAT_ID)
    left_members = await db.fetchval("SELECT count(*) FROM members WHERE user_id = ANY($1::bigint[])", [USER_ID, TEST_USER_2])
    assert left_mod == 0 and left_members == 0, (left_mod, left_members)
    print("10. test data cleaned up")
    await db.close()
    print("ALL MODERATION INTEGRATION CHECKS PASSED")
    return 0


class _FailingDB:
    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def execute(self, query, *args):
        if "INSERT INTO moderation_results" in query:
            raise RuntimeError("simulated moderation_results write failure")
        return await self._inner.execute(query, *args)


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

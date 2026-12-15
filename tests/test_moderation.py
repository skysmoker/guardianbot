"""Юнит-тесты движка модерации (этап 4, shadow mode).

Проверяется:
  - каждое правило отдельно;
  - сочетания нескольких признаков;
  - отсутствие ложных срабатываний на обычных сообщениях;
  - корректность оценки риска (пороги, уровни);
  - сохранение результатов (FakeDB эмулирует moderation_results);
  - работа при ошибках БД (ошибка сохранения не ломает анализ и учёт);
  - отсутствие влияния на учёт participants/messages (members/messages/message_hashes);
  - отключение правил через env и через moderation_rule_overrides;
  - админ-команды /moderation, /moderation_stats, /moderation_rules (только ADMIN_IDS);
  - движок не вызывает никаких санкций (action='none', mode='shadow').
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.moderation import (  # noqa: E402
    ModerationAdmin,
    ModerationConfig,
    ModerationEngine,
    ModerationStorage,
    RULES_BY_ID,
    classify_host,
    host_of,
    is_near_duplicate,
    load_moderation_config,
    promo_hits,
    risk_level,
    similarity,
)
from app.moderation.engine import MessageInput  # noqa: E402
from app.moderation.service import ModerationService  # noqa: E402
from app.services.messages import extract_features  # noqa: E402
from tests.fake_db import FakeDB, FakeMessage  # noqa: E402

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


def msg(text: str = "Привет", *, chat_id: int = -100, message_id: int = 1, user_id: int = 10,
        at: datetime = NOW, link_count: int | None = None, mention_count: int | None = None,
        has_links: bool | None = None, has_mentions: bool | None = None, entities=None) -> MessageInput:
    fm = FakeMessage(text=text, entities=entities)
    f = extract_features(fm)
    return MessageInput(
        chat_id=chat_id, message_id=message_id, user_id=user_id, text=text, date=at,
        link_count=f.link_count if link_count is None else link_count,
        mention_count=f.mention_count if mention_count is None else mention_count,
        has_links=f.has_links if has_links is None else has_links,
        has_mentions=f.has_mentions if has_mentions is None else has_mentions,
        has_forward=f.has_forward, message_type=f.message_type,
        text_sha256=f.text_sha256, entities=list(entities or []),
    )


def analyze(text: str = "Привет", *, engine: ModerationEngine | None = None, persist: bool = False,
            repeat_count: int = 1, user_history=None, **kw):
    eng = engine or ModerationEngine()
    return run(eng.analyze(msg(text, **kw), persist=persist, repeat_count=repeat_count, user_history=user_history))


class LinkAnalysisTest(unittest.TestCase):
    def test_host_of(self) -> None:
        self.assertEqual(host_of("https://Example.COM/path?x=1#f"), "example.com")
        self.assertEqual(host_of("www.site.ru/a"), "site.ru")
        self.assertEqual(host_of("t.me/channel"), "t.me")
        self.assertEqual(host_of(""), "")

    def test_classify_host(self) -> None:
        self.assertFalse(classify_host("example.com")[0])
        self.assertFalse(classify_host("github.com")[0])
        self.assertFalse(classify_host("youtube.com")[0])
        self.assertFalse(classify_host("habr.com")[0])
        self.assertTrue(classify_host("bit.ly")[0])
        self.assertTrue(classify_host("free-promo.top")[0])
        self.assertTrue(classify_host("telegram-premium.online")[0])
        self.assertTrue(classify_host("promo.xyz")[0])
        self.assertTrue(classify_host("a-b-c-d-e-f.com")[0])
        self.assertTrue(classify_host("user@evil.com")[0])  # @-обфускация
        self.assertTrue(classify_host("sub.t.me-x.ru")[0])


class RiskSchemeTest(unittest.TestCase):
    def test_levels(self) -> None:
        cfg = ModerationConfig()
        self.assertEqual(risk_level(0, cfg), "low")
        self.assertEqual(risk_level(cfg.medium_threshold - 1, cfg), "low")
        self.assertEqual(risk_level(cfg.medium_threshold, cfg), "medium")
        self.assertEqual(risk_level(cfg.high_threshold - 1, cfg), "medium")
        self.assertEqual(risk_level(cfg.high_threshold, cfg), "high")

    def test_rules_have_conditions_points_explanations(self) -> None:
        for rid, r in RULES_BY_ID.items():
            self.assertTrue(r.condition, rid)
            self.assertGreater(r.points, 0, rid)
            self.assertTrue(r.description, rid)
        # 13 правил из ТЗ
        self.assertEqual(len(RULES_BY_ID), 13)

    def test_custom_threshold_config(self) -> None:
        cfg = ModerationConfig(medium_threshold=3, high_threshold=6)
        eng = ModerationEngine(cfg)
        res = run(eng.analyze(msg("Купи https://a.com и https://b.com"), persist=False))
        # links_multi_in_message = 3 -> medium при пороге 3
        self.assertEqual(res.risk_score, 3)
        self.assertEqual(res.risk_level, "medium")


class IndividualRulesTest(unittest.TestCase):
    def test_ordinary_message_low_risk_no_hits(self) -> None:
        res = analyze("Привет, ребята! Как дела? Сегодня хорошая погода.")
        self.assertEqual(res.risk_score, 0)
        self.assertEqual(res.risk_level, "low")
        self.assertEqual(res.matched_rules, ())
        self.assertIn("Признаков не обнаружено", res.explanation)

    def test_ordinary_link_not_violation(self) -> None:
        res = analyze("Вот полезная статья: https://habr.com/ru/articles/123/")
        self.assertEqual(res.matched_rules, ())
        self.assertEqual(res.risk_score, 0)

    def test_single_word_not_enough(self) -> None:
        # рекламный маркер без ссылки/упоминания не даёт self_promo
        res = analyze("Подпишись на новости, скоро розыгрыш и канал обновят")
        self.assertNotIn("self_promo", res.matched_rules)
        self.assertEqual(res.risk_score, 0)

    def test_repeat_rule(self) -> None:
        eng = ModerationEngine()
        res = run(eng.analyze(msg("Купи слона"), repeat_count=2, persist=False))
        self.assertIn("repeat_message", res.matched_rules)
        self.assertEqual(res.risk_score, 2)
        self.assertEqual(res.risk_level, "low")

    def test_repeat_series(self) -> None:
        eng = ModerationEngine()
        res = run(eng.analyze(msg("Купи слона"), repeat_count=4, persist=False))
        self.assertIn("repeat_message", res.matched_rules)
        self.assertIn("repeat_message_series", res.matched_rules)
        self.assertEqual(res.risk_score, 7)

    def test_flood(self) -> None:
        eng = ModerationEngine()
        res = None
        for i in range(8):
            res = run(eng.analyze(msg(f"Сообщение номер {i}", message_id=i, at=NOW + timedelta(seconds=i * 2)), persist=False))
        self.assertIn("flood", res.matched_rules)
        flood_rule = next(h for h in res.signals["rule_points"] if h == "flood")
        self.assertEqual(flood_rule, "flood")
        self.assertIn("Флуд", res.explanation)
        self.assertGreaterEqual(res.risk_score, 6)

    def test_flood_not_triggered_spread_out(self) -> None:
        eng = ModerationEngine()
        res = None
        for i in range(8):
            res = run(eng.analyze(msg(f"Обычное сообщение {i}", message_id=i, at=NOW + timedelta(seconds=i * 30)), persist=False))
        self.assertNotIn("flood", res.matched_rules)

    def test_links_mass(self) -> None:
        eng = ModerationEngine()
        res = None
        for i in range(5):
            res = run(eng.analyze(msg(f"look https://ok{i}.com/a", message_id=i, at=NOW + timedelta(seconds=i * 5)), persist=False))
        self.assertIn("links_mass", res.matched_rules)
        self.assertNotIn("suspicious_domain", res.matched_rules)

    def test_links_multi_and_many_in_message(self) -> None:
        res = analyze("Ссылки: https://a.com https://b.com")
        self.assertIn("links_multi_in_message", res.matched_rules)
        self.assertNotIn("links_many_in_message", res.matched_rules)
        self.assertEqual(res.risk_score, 3)
        # links_many без достижения порога links_mass: ссылки считаются по уникальным URL,
        # а links_mass — по количеству ссылок (здесь 4 онлайн-ссылки + текст с повтором не нужен)
        text5 = " ".join(f"https://s{i}.org" for i in range(5))
        res5 = analyze(text5)
        rules = set(res5.matched_rules)
        self.assertIn("links_multi_in_message", rules)
        self.assertIn("links_many_in_message", rules)
        self.assertIn("links_mass", rules)  # 5 ссылок в одном сообщении = порог links_mass (5 за 300с)
        # 5 (links_mass) + 3 (multi) + 5 (many) = 13 -> medium
        self.assertEqual(res5.risk_score, 13)
        self.assertEqual(res5.risk_level, "medium")

    def test_suspicious_domain(self) -> None:
        res = analyze("Зайди https://bit.ly/abc")
        self.assertIn("suspicious_domain", res.matched_rules)
        self.assertEqual(res.risk_score, 4)
        res2 = analyze("Зайди https://spam-shop.xyz/page")
        self.assertIn("suspicious_domain", res2.matched_rules)
        self.assertNotIn("self_promo", res2.matched_rules)
        self.assertIn("t.me", analyze("Мой канал t.me/mychannel").signals["hosts"])

    def test_mentions(self) -> None:
        res = analyze("@alpha @bravo @charlie @delta @echo")
        self.assertIn("mentions_mass", res.matched_rules)
        self.assertNotIn("mentions_many", res.matched_rules)
        res10 = analyze(" ".join(f"@user_{i}" for i in range(10)))
        self.assertIn("mentions_mass", res10.matched_rules)
        self.assertIn("mentions_many", res10.matched_rules)
        self.assertEqual(res10.risk_score, 10)

    def test_near_duplicate(self) -> None:
        eng = ModerationEngine()
        res = None
        base = "Сегодня в городском парке в 19 часов состоится открытая встреча жителей района"
        variants = [base, base + "!!!", base + "? Приходите все!"]
        for i, v in enumerate(variants):
            res = run(eng.analyze(msg(v, message_id=i, at=NOW + timedelta(seconds=i * 10)), persist=False))
        self.assertIn("near_duplicate", res.matched_rules)
        self.assertGreaterEqual(res.risk_score, 5)

    def test_near_duplicate_not_on_different_texts(self) -> None:
        eng = ModerationEngine()
        res = None
        for i, t in enumerate(["Привет всем", "Сегодня футбол в 20:00", "Кто идёт на встречу в парке"]):
            res = run(eng.analyze(msg(t, message_id=i, at=NOW + timedelta(seconds=i * 10)), persist=False))
        self.assertNotIn("near_duplicate", res.matched_rules)

    def test_self_promo(self) -> None:
        res = analyze("Подписывайся на мой канал https://ok.com/channel")
        self.assertIn("self_promo", res.matched_rules)
        res2 = analyze("Переходи @mychannel, там промокод")
        self.assertIn("self_promo", res2.matched_rules)

    def test_self_promo_repeat(self) -> None:
        eng = ModerationEngine()
        res = None
        for i in range(3):
            res = run(eng.analyze(msg(f"Подпишись на канал https://ads{i}.com", message_id=i, at=NOW + timedelta(seconds=i * 10)), persist=False))
        self.assertIn("self_promo_repeat", res.matched_rules)

    def test_user_history(self) -> None:
        eng = ModerationEngine()
        res = run(eng.analyze(msg("Обычное сообщение"), user_history={"medium": 1, "high": 0, "total": 3}, persist=False))
        self.assertIn("user_history", res.matched_rules)
        self.assertEqual(res.risk_score, 2)


class CombinationAndRiskTest(unittest.TestCase):
    def test_combination_spam_suspicious_links_promo(self) -> None:
        res = analyze("Подпишись на канал https://bit.ly/x https://spam-evil.top/y https://shorturl.at/z @alpha @bravo @charlie @delta @echo")
        rules = set(res.matched_rules)
        self.assertIn("suspicious_domain", rules)
        self.assertIn("links_multi_in_message", rules)
        self.assertIn("mentions_mass", rules)
        self.assertIn("self_promo", rules)
        # 4 + 3 + 4 + 3 = 14 -> medium (порог 8, высокий 16)
        self.assertEqual(res.risk_score, 14)
        self.assertEqual(res.risk_level, "medium")
        self.assertIn("средний", res.explanation)
        self.assertEqual(res.action, "none")
        self.assertEqual(res.mode, "shadow")

    def test_high_risk_flood_with_links_and_suspicious(self) -> None:
        eng = ModerationEngine()
        res = None
        for i in range(8):
            res = run(eng.analyze(msg(
                f"Залетай https://bit.ly/{i} https://evil{i}.top https://spam{i}.xyz {i}",
                message_id=i, at=NOW + timedelta(seconds=i * 2),
            ), persist=False))
        rules = set(res.matched_rules)
        self.assertIn("flood", rules)
        self.assertIn("links_mass", rules)
        self.assertIn("suspicious_domain", rules)
        self.assertEqual(res.risk_level, "high")
        self.assertGreaterEqual(res.risk_score, 16)

    def test_result_fields(self) -> None:
        res = analyze("Акция https://bit.ly/1 https://bit.ly/2", message_id=77, user_id=55, chat_id=-100500)
        self.assertEqual(res.chat_id, -100500)
        self.assertEqual(res.message_id, 77)
        self.assertEqual(res.user_id, 55)
        self.assertEqual(res.analyzed_at, NOW)
        self.assertTrue(res.explanation)
        self.assertIsInstance(res.risk_score, int)
        self.assertEqual(res.action, "none")
        self.assertEqual(res.mode, "shadow")
        self.assertEqual(len(res.signal_sha256), 64)
        d = res.as_dict()
        for key in ("chat_id", "message_id", "user_id", "risk_score", "matched_rules", "explanation", "analyzed_at"):
            self.assertIn(key, d)


class DisablingRulesTest(unittest.TestCase):
    def test_disabled_via_config(self) -> None:
        eng = ModerationEngine(ModerationConfig(disabled_rules=frozenset({"suspicious_domain"})))
        res = run(eng.analyze(msg("https://bit.ly/abc"), persist=False))
        self.assertNotIn("suspicious_domain", res.matched_rules)
        self.assertEqual(res.risk_score, 0)

    def test_disabled_via_env(self) -> None:
        old = os.environ.get("GUARDIANBOT_DISABLED_RULES")
        os.environ["GUARDIANBOT_DISABLED_RULES"] = "flood;near_duplicate"
        try:
            cfg = load_moderation_config()
        finally:
            if old is None:
                os.environ.pop("GUARDIANBOT_DISABLED_RULES", None)
            else:
                os.environ["GUARDIANBOT_DISABLED_RULES"] = old
        self.assertIn("flood", cfg.disabled_rules)
        self.assertIn("near_duplicate", cfg.disabled_rules)

    def test_disabled_via_db_overrides(self) -> None:
        db = FakeDB(now=NOW)
        storage = ModerationStorage(db)
        db.moderation_overrides["suspicious_domain"] = False
        eng = ModerationEngine(storage=storage)
        res = run(eng.analyze(msg("https://bit.ly/abc"), persist=False))
        self.assertNotIn("suspicious_domain", res.matched_rules)
        run(storage.set_rule_override("suspicious_domain", True))
        eng2 = ModerationEngine(storage=storage)  # новые загруженные overrides
        res2 = run(eng2.analyze(msg("https://bit.ly/abc", message_id=2), persist=False))
        self.assertIn("suspicious_domain", res2.matched_rules)

    def test_env_thresholds(self) -> None:
        old = os.environ.get("GUARDIANBOT_MEDIUM_THRESHOLD")
        os.environ["GUARDIANBOT_MEDIUM_THRESHOLD"] = "5"
        try:
            cfg = load_moderation_config()
        finally:
            if old is None:
                os.environ.pop("GUARDIANBOT_MEDIUM_THRESHOLD", None)
            else:
                os.environ["GUARDIANBOT_MEDIUM_THRESHOLD"] = old
        self.assertEqual(cfg.medium_threshold, 5)


class PersistenceTest(unittest.TestCase):
    def test_result_saved_to_moderation_results(self) -> None:
        db = FakeDB(now=NOW)
        eng = ModerationEngine(storage=ModerationStorage(db))
        res = run(eng.analyze(msg("Подпишись https://bit.ly/1 https://ok.com", message_id=5, user_id=42), persist=True))
        self.assertIn(("chat_id", -100, "message_id", 5), [("chat_id", k[0], "message_id", k[1]) for k in db.moderation_results])
        row = db.moderation_results[(-100, 5)]
        self.assertEqual(row["risk_score"], res.risk_score)
        self.assertEqual(row["risk_level"], res.risk_level)
        self.assertEqual(row["matched_rules"], list(res.matched_rules))
        self.assertEqual(row["action"], "none")
        self.assertEqual(row["mode"], "shadow")
        self.assertIn("explanation", row)
        self.assertEqual(row["analyzed_at"], NOW)
        # текст сообщения в результатах не хранится
        self.assertNotIn("Подпишись", str(row))

    def test_duplicate_result_not_duplicated(self) -> None:
        db = FakeDB(now=NOW)
        eng = ModerationEngine(storage=ModerationStorage(db))
        run(eng.analyze(msg("Текст", message_id=5), persist=True))
        run(eng.analyze(msg("Текст", message_id=5), persist=True))
        self.assertEqual(len(db.moderation_results), 1)

    def test_db_error_on_save_does_not_raise(self) -> None:
        db = FakeDB(now=NOW)
        db.fail_moderation_save = True
        eng = ModerationEngine(storage=ModerationStorage(db))
        res = run(eng.analyze(msg("https://bit.ly/1", message_id=9), persist=True))
        self.assertIsNotNone(res)
        self.assertEqual(res.matched_rules, ("suspicious_domain",))
        self.assertEqual(db.moderation_results, {})

    def test_user_history_uses_previous_results(self) -> None:
        db = FakeDB(now=NOW)
        storage = ModerationStorage(db)
        eng = ModerationEngine(storage=storage)
        run(eng.analyze(msg("Подпишись на канал https://bit.ly/x https://shorturl.at/z @alpha @bravo @charlie @delta @echo", message_id=1, user_id=42), persist=True))
        prev_risk = run(storage.previous_risk(-100, 42))
        self.assertGreaterEqual(prev_risk, 1)
        hist = run(storage.get_user_history(-100, 42))
        self.assertEqual(hist["total"], 1)
        res = run(eng.analyze(msg("Ещё сообщение", message_id=2, user_id=42, at=NOW + timedelta(minutes=1)), persist=True, user_history=hist))
        self.assertIn("user_history", res.matched_rules)

    def test_purge_old_includes_moderation_results(self) -> None:
        from app.services.messages import MessageRepository
        db = FakeDB(now=NOW)
        eng = ModerationEngine(storage=ModerationStorage(db))
        run(eng.analyze(msg("Плохо https://bit.ly/1", message_id=1, at=NOW - timedelta(days=45)), persist=True))
        run(eng.analyze(msg("Свежее", message_id=2, at=NOW), persist=True))
        repo = MessageRepository(db)
        result = run(repo.purge_old(30))
        self.assertEqual(len(result), 4)
        self.assertEqual(result[3], 1)
        self.assertEqual(len(db.moderation_results), 1)
        self.assertIn((-100, 2), db.moderation_results)


class AdminCommandsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_admin = os.environ.get("ADMIN_IDS")
        os.environ["ADMIN_IDS"] = "777"
        self.db = FakeDB(now=NOW)
        self.storage = ModerationStorage(self.db)
        self.engine = ModerationEngine(storage=self.storage)
        self.admin = ModerationAdmin(self.engine, self.storage)

    def tearDown(self) -> None:
        if self._old_admin is None:
            os.environ.pop("ADMIN_IDS", None)
        else:
            os.environ["ADMIN_IDS"] = self._old_admin

    class _Msg:
        def __init__(self, text: str, user_id: int):
            self.text = text
            self.from_user = type("U", (), {"id": user_id})()
            self.chat = type("C", (), {"id": user_id, "type": "private"})()
            self.answers: list[str] = []

        async def answer(self, text: str, **kwargs):
            self.answers.append(text)

    def _call(self, func, text: str, user_id: int, admin_obj=None, **deps):
        import app.handlers.commands as commands
        m = self._Msg(text, user_id)
        run(func(m, **deps))
        return m.answers

    def test_status_command_admin_and_non_admin(self) -> None:
        import app.handlers.commands as commands
        answ = self._call(commands.cmd_moderation, "/moderation", 777, moderation_admin=self.admin)
        self.assertIn("shadow", answ[0])
        self.assertIn("Правил активно", answ[0])
        self.assertIn("санкции отключены", answ[0])
        denied = self._call(commands.cmd_moderation, "/moderation", 999, moderation_admin=self.admin)
        self.assertIn("только администраторам", denied[0])

    def test_stats_command(self) -> None:
        import app.handlers.commands as commands
        eng = self.engine
        run(eng.analyze(msg("Подпишись https://bit.ly/1 https://shorturl.at/2 @alpha @bravo @charlie @delta @echo", message_id=1, at=NOW), persist=True))
        run(eng.analyze(msg("Обычное", message_id=2, at=NOW), persist=True))
        answ = self._call(commands.cmd_moderation_stats, "/moderation_stats 7", 777, moderation_admin=self.admin)
        self.assertIn("Всего проанализировано: 2", answ[0])
        self.assertIn("suspicious_domain", answ[0])
        denied = self._call(commands.cmd_moderation_stats, "/moderation_stats", 999, moderation_admin=self.admin)
        self.assertIn("только администраторам", denied[0])

    def test_rules_command(self) -> None:
        import app.handlers.commands as commands
        answ = self._call(commands.cmd_moderation_rules, "/moderation_rules", 777, moderation_admin=self.admin)
        self.assertIn("repeat_message", answ[0])
        self.assertIn("suspicious_domain", answ[0])
        self.assertIn("[вкл]", answ[0])
        self.db.moderation_overrides["flood"] = False
        answ2 = self._call(commands.cmd_moderation_rules, "/moderation_rules", 777, moderation_admin=self.admin)
        self.assertIn("[выкл] <b>flood</b>", answ2[0])
        denied = self._call(commands.cmd_moderation_rules, "/moderation_rules", 999, moderation_admin=self.admin)
        self.assertIn("только администраторам", denied[0])


class IsolationFromAccountingTest(unittest.TestCase):
    """Движок не меняет members/messages/message_hashes/member_events и их счётчики."""

    def test_engine_does_not_change_accounting_tables(self) -> None:
        from app.services.members import MemberRepository
        from app.services.messages import MessageRepository
        db = FakeDB(now=NOW)
        members = MemberRepository(db)
        messages = MessageRepository(db)
        storage = ModerationStorage(db)
        eng = ModerationEngine(storage=storage)
        msg_service = ModerationService(db, eng)

        features = extract_features(FakeMessage(text="Подпишись https://bit.ly/1 https://shorturl.at/2 @alpha @bravo @charlie @delta @echo"))
        run(messages.record(1, -100, 42, NOW, features, username="u", first_name="U"))
        before_members = {k: dict(v) for k, v in db.members.items()}
        before_messages = {k: dict(v) for k, v in db.messages.items()}
        before_hashes = {k: dict(v) for k, v in db.message_hashes.items()}
        before_events = dict(db.member_events)

        class FakeTgMessage:
            message_id = 1
            chat = type("C", (), {"id": -100, "type": "supergroup"})()
            from_user = type("U", (), {"id": 42, "is_bot": False})()
            text = "Подпишись https://bit.ly/1 https://shorturl.at/2 @alpha @bravo @charlie @delta @echo"
            date = NOW
            entities = None
            caption_entities = None

        res = run(msg_service.analyze_message(FakeTgMessage(), features, is_new=True))
        self.assertIsNotNone(res)
        self.assertGreater(res.risk_score, 0)
        self.assertEqual(db.members, before_members)
        self.assertEqual(db.messages, before_messages)
        self.assertEqual(db.message_hashes, before_hashes)
        self.assertEqual(db.member_events, before_events)
        self.assertEqual(len(db.moderation_results), 1)
        # учётный вердикт: action=none, mode=shadow
        row = db.moderation_results[(-100, 1)]
        self.assertEqual((row["action"], row["mode"]), ("none", "shadow"))

    def test_redelivered_update_not_reanalyzed(self) -> None:
        db = FakeDB(now=NOW)
        storage = ModerationStorage(db)
        eng = ModerationEngine(storage=storage)
        svc = ModerationService(db, eng)
        features = extract_features(FakeMessage(text="https://bit.ly/abc"))

        class M:
            message_id = 3
            chat = type("C", (), {"id": -100, "type": "group"})()
            from_user = type("U", (), {"id": 5, "is_bot": False})()
            text = "https://bit.ly/abc"
            date = NOW
            entities = None
            caption_entities = None

        self.assertIsNone(run(svc.analyze_message(M(), features, is_new=False)))
        self.assertEqual(db.moderation_results, {})

    def test_handler_calls_moderation_once_and_does_not_break_accounting(self) -> None:
        import app.handlers.commands as commands
        from app.services.messages import MessageRepository

        for fail in (False, True):
            db = FakeDB(now=NOW)
            db.fail_moderation_save = fail
            messages = MessageRepository(db)
            eng = ModerationEngine(storage=ModerationStorage(db))
            svc = ModerationService(db, eng)

            class Bot:
                _gb_message_service = messages
                _gb_moderation_service = svc

            user = type("U", (), {"id": 42, "is_bot": False, "username": "u", "first_name": "U", "last_name": None})()
            chat = type("C", (), {"id": -100, "type": "supergroup"})()
            tg = type("M", (), {
                "from_user": user, "chat": chat, "bot": Bot(), "message_id": 10,
                "date": NOW, "text": "Подпишись https://bit.ly/1 https://shorturl.at/2 @alpha @bravo @charlie @delta @echo",
                "content_type": "text", "entities": None, "caption_entities": None,
            })()
            run(commands.on_group_message(tg))
            # учёт выполнен полностью, даже если сохранение модерации упало
            self.assertEqual(db.members[42]["message_count"], 1)
            self.assertEqual(len(db.messages), 1)
            self.assertEqual(len(db.moderation_results), 0 if fail else 1)
            # повторная доставка: ни счётчик, ни результаты модерации не меняются
            run(commands.on_group_message(tg))
            self.assertEqual(db.members[42]["message_count"], 1)
            self.assertEqual(len(db.messages), 1)
            self.assertEqual(len(db.moderation_results), 0 if fail else 1)

    def test_handler_survives_moderation_exception(self) -> None:
        import app.handlers.commands as commands
        from app.services.messages import MessageRepository
        db = FakeDB(now=NOW)
        messages = MessageRepository(db)

        class BoomService:
            async def analyze_message(self, *a, **kw):
                raise RuntimeError("moderation exploded")

        class Bot:
            _gb_message_service = messages
            _gb_moderation_service = BoomService()

        user = type("U", (), {"id": 42, "is_bot": False, "username": "u", "first_name": "U", "last_name": None})()
        chat = type("C", (), {"id": -100, "type": "group"})()
        tg = type("M", (), {
            "from_user": user, "chat": chat, "bot": Bot(), "message_id": 11,
            "date": NOW, "text": "Обычное сообщение", "content_type": "text",
            "entities": None, "caption_entities": None,
        })()
        run(commands.on_group_message(tg))
        self.assertEqual(db.members[42]["message_count"], 1)
        self.assertEqual(len(db.messages), 1)

    def test_no_sanction_api_in_engine(self) -> None:
        """В движке нет вызовов санкций/удаления сообщений (только shadow)."""
        src = (ROOT / "app" / "moderation").glob("*.py")
        forbidden = ("delete_message", "ban_chat_member", "restrict_chat_member", "kick_chat_member")
        for path in src:
            text = path.read_text(encoding="utf-8")
            for word in forbidden:
                self.assertNotIn(word, text, f"{path.name} содержит {word}")


class SignalHelpersTest(unittest.TestCase):
    def test_similarity(self) -> None:
        self.assertEqual(similarity("Привет мир", "привет мир"), 1.0)
        self.assertGreater(similarity("Купи слона дешево", "Купи слона дешево!"), 0.9)
        self.assertLess(similarity("Привет", "Совершенно другой текст"), 0.3)
        self.assertTrue(is_near_duplicate("Заработай быстро без вложений", ["Заработай быстро без вложений!!"]))
        self.assertEqual(similarity("", "abc"), 0.0)

    def test_promo_hits(self) -> None:
        self.assertIn("подпишись", promo_hits("Подпишись на канал"))
        self.assertEqual(promo_hits("Обычное сообщение про погоду"), [])
        self.assertEqual(promo_hits(None), [])


if __name__ == "__main__":
    unittest.main()

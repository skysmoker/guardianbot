"""Stage 6.2: учёт Telegram entity text_mention в extract_features.

Проверяется:
  - распознавание text_mention (обычный текст, подпись фото/медиа);
  - уникальность по user.id (повторное упоминание не считается дважды);
  - fallback при отсутствии user.id — по offset/length + срезу текста;
  - has_mentions / mention_count для одиночных и смешанных случаев;
  - mentions_mass (5 разных упоминаний) и отсутствие ложного срабатывания
    при повторе одного пользователя (через ModerationService -> ModerationEngine);
  - отсутствие регрессий для mention/@username.
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.moderation import ModerationConfig, ModerationEngine, ModerationStorage  # noqa: E402
from app.moderation.service import ModerationService  # noqa: E402
from app.services.messages import extract_features  # noqa: E402
from tests.fake_db import FakeDB  # noqa: E402

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


def _entity(offset: int, length: int, user_id: int | None = None, *, kind: str = "text_mention", **extra):
    fields = {"type": kind, "offset": offset, "length": length, **extra}
    if user_id is not None:
        fields["user"] = SimpleNamespace(id=user_id, is_bot=False, first_name="U")
    return SimpleNamespace(**fields)


def _text_mentions(text: str, user_ids: list[int]) -> tuple[str, list]:
    """Строит текст 'user1 user2 ...' с entities text_mention на каждое слово."""
    parts = [f"user{uid}" for uid in user_ids]
    full = " ".join(parts)
    entities = []
    pos = 0
    for uid, part in zip(user_ids, parts):
        entities.append(_entity(pos, len(part), uid))
        pos += len(part) + 1
    return full, entities


def _message(text=None, *, caption=None, entities=None, caption_entities=None, photo=None):
    return SimpleNamespace(
        text=text,
        caption=caption,
        entities=entities,
        caption_entities=caption_entities,
        photo=photo,
    )


def _features(message):
    return extract_features(message)


def _tg_msg(message_id: int, text=None, *, caption=None, entities=None, caption_entities=None, photo=None,
            user_id: int = 42):
    class _M:
        pass

    m = _M()
    m.message_id = message_id
    m.chat = SimpleNamespace(id=-100, type="supergroup")
    m.from_user = SimpleNamespace(id=user_id, is_bot=False)
    m.text = text
    m.caption = caption
    m.photo = photo
    m.date = NOW
    m.entities = entities
    m.caption_entities = caption_entities
    return m


class ExtractTextMentionTest(unittest.TestCase):
    # 1. обычное текстовое сообщение с одним text_mention
    def test_text_message_one_text_mention(self) -> None:
        text, entities = _text_mentions("", [501])
        f = _features(_message(text, entities=entities))
        self.assertEqual((f.message_type, f.has_mentions, f.mention_count), ("text", True, 1))
        self.assertEqual(f.link_count, 0)
        self.assertFalse(f.has_links)

    # 2. фото с одним text_mention в caption_entities
    def test_photo_caption_one_text_mention(self) -> None:
        f = _features(_message(caption="user501", photo=[object()], caption_entities=[_entity(0, 7, 501)]))
        self.assertEqual((f.message_type, f.has_mentions, f.mention_count), ("photo", True, 1))

    # 3. фото с пятью различными text_mention
    def test_photo_caption_five_distinct_text_mentions(self) -> None:
        caption, entities = _text_mentions("", [501, 502, 503, 504, 505])
        f = _features(_message(caption=caption, photo=[object()], caption_entities=entities))
        self.assertEqual(f.message_type, "photo")
        self.assertTrue(f.has_mentions)
        self.assertEqual(f.mention_count, 5)

    # 4. повторное упоминание одного пользователя — без двойного подсчёта
    def test_repeated_same_user_not_double_counted(self) -> None:
        # один user.id в двух разных позициях + одна и та же сущность дважды
        entities = [_entity(0, 5, 501), _entity(6, 5, 501), _entity(0, 5, 501)]
        f = _features(_message("user1 user1", entities=entities))
        self.assertTrue(f.has_mentions)
        self.assertEqual(f.mention_count, 1)
        # Photo caption_entities: тот же пользователь в двух позициях + дубль сущности → 1
        cap = "guest1 guest1"
        cap_ents = [_entity(0, 6, 501), _entity(7, 6, 501), _entity(0, 6, 501)]
        fp = _features(_message(caption=cap, photo=[object()], caption_entities=cap_ents))
        self.assertEqual((fp.message_type, fp.has_mentions, fp.mention_count), ("photo", True, 1))
        # разные пользователи с одинаковым display-name — считаются раздельно
        f2 = _features(_message("user1 user1", entities=[_entity(0, 5, 501), _entity(6, 5, 502)]))
        self.assertEqual(f2.mention_count, 2)

    # 5. смешанное сообщение: mention + text_mention
    def test_mixed_mention_and_text_mention(self) -> None:
        text = "@alpha user502"
        entities = [_entity(0, 6, kind="mention"), _entity(7, 7, 502)]
        f = _features(_message(text, entities=entities))
        self.assertTrue(f.has_mentions)
        self.assertEqual(f.mention_count, 2)

    # 6. смешанное сообщение: обычный URL + text_mention
    def test_mixed_url_and_text_mention(self) -> None:
        text = "https://example.com/page user503"
        entities = [_entity(text.index("https://"), len("https://example.com/page"), kind="url"),
                    _entity(text.index("user503"), 7, 503)]
        f = _features(_message(text, entities=entities))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "example.com")
        self.assertTrue(f.has_mentions)
        self.assertEqual(f.mention_count, 1)

    # 7. has_mentions / mention_count: корректный/некорректный text_mention и отсутствие упоминаний
    def test_has_mentions_and_count_edge_cases(self) -> None:
        f0 = _features(_message("обычный текст без упоминаний"))
        self.assertEqual((f0.has_mentions, f0.mention_count), (False, 0))
        # некорректные сущности (нет валидных offset/length) игнорируются
        bad = [SimpleNamespace(type="text_mention"), SimpleNamespace(type="text_mention", offset=-1, length=3),
               SimpleNamespace(type="text_mention", offset=0, length=0), SimpleNamespace(type="text_mention", offset=True, length=1)]
        f_bad = _features(_message("abc", entities=bad))
        self.assertEqual((f_bad.has_mentions, f_bad.mention_count), (False, 0))
        # без user.id — fallback по offset/length + срезу текста
        no_uid = [SimpleNamespace(type="text_mention", offset=0, length=4),
                  SimpleNamespace(type="text_mention", offset=5, length=5)]
        f_fb = _features(_message("Иван Ivan", entities=no_uid))
        self.assertEqual((f_fb.has_mentions, f_fb.mention_count), (True, 2))
        # дубликат fallback-сущности не удваивает счётчик
        f_fb2 = _features(_message("Иван Ivan", entities=no_uid + no_uid))
        self.assertEqual(f_fb2.mention_count, 2)
        # корректный text_mention с user.id рядом с некорректной сущностью
        f_mix = _features(_message("abc def", entities=[SimpleNamespace(type="text_mention", offset=-5, length=1),
                                                        _entity(4, 3, 777)]))
        self.assertEqual((f_mix.has_mentions, f_mix.mention_count), (True, 1))


class EngineTextMentionTest(unittest.TestCase):
    def _analyze(self, message, message_id: int = 1, user_id: int = 42):
        db = FakeDB(now=NOW)
        storage = ModerationStorage(db)
        engine = ModerationEngine(config=ModerationConfig(), storage=storage)
        svc = ModerationService(db, engine)
        features = extract_features(message)
        res = run(svc.analyze_message(message, features, is_new=True))
        self.assertIsNotNone(res)
        self.assertEqual(db.moderation_results[(-100, message_id)]["mode"], "shadow")
        self.assertEqual(db.moderation_results[(-100, message_id)]["action"], "none")
        return features, res, db

    # 8. mentions_mass при пяти различных text_mention (фото, caption_entities)
    def test_mentions_mass_triggers_with_five_distinct_text_mentions(self) -> None:
        caption, entities = _text_mentions("", [601, 602, 603, 604, 605])
        m = _tg_msg(10, caption=caption, caption_entities=entities, photo=[object()])
        features, res, db = self._analyze(m, message_id=10)
        self.assertEqual((features.has_mentions, features.mention_count), (True, 5))
        self.assertIn("mentions_mass", res.matched_rules)
        self.assertNotIn("mentions_many", res.matched_rules)
        self.assertEqual(res.risk_score, 4)
        self.assertEqual(res.risk_level, "low")
        self.assertEqual(db.moderation_results[(-100, 10)]["signals"]["mention_count"], 5)
        self.assertEqual(db.moderation_results[(-100, 10)]["matched_rules"], ["mentions_mass"])

    # 9. нет ложного срабатывания при повторе одного пользователя
    def test_no_false_mentions_mass_when_one_user_repeated(self) -> None:
        text = "user1 user1 user1 user1 user1"
        entities = [_entity(i * 6, 5, 601) for i in range(5)]
        m = _tg_msg(11, text=text, entities=entities)
        features, res, db = self._analyze(m, message_id=11)
        self.assertEqual((features.has_mentions, features.mention_count), (True, 1))
        self.assertNotIn("mentions_mass", res.matched_rules)
        self.assertNotIn("mentions_many", res.matched_rules)
        self.assertEqual(res.risk_score, 0)
        self.assertEqual(res.risk_level, "low")
        self.assertEqual(db.moderation_results[(-100, 11)]["signals"]["mention_count"], 1)

    # 10. отсутствие регрессий для существующих mention и @username (regex/entity)
    def test_no_regressions_for_mention_and_at_username(self) -> None:
        # entity mention без regex-совпадения (текст «@ab» короче 3 символов — regex не ловит)
        f_entity = _features(_message("@ab", entities=[_entity(0, 3, kind="mention")]))
        self.assertEqual((f_entity.has_mentions, f_entity.mention_count), (True, 1))
        # regex @username без entities
        f_regex = _features(_message("@alpha @alpha @bravo"))
        self.assertEqual((f_regex.has_mentions, f_regex.mention_count), (True, 2))
        # regex + entity mention того же имени — не удваивается
        f_both = _features(_message("@alpha @bravo", entities=[_entity(0, 6, kind="mention")]))
        self.assertEqual(f_both.mention_count, 2)
        # смесь @username, mention-entity и text_mention
        text = "@alpha @beta user9"
        ents = [_entity(0, 6, kind="mention"), _entity(7, 5, kind="mention"), _entity(13, 6, 900)]
        f_mix = _features(_message(text, entities=ents))
        self.assertEqual((f_mix.has_mentions, f_mix.mention_count), (True, 3))
        # 5 разных @username по-прежнему дают mentions_mass
        m = _tg_msg(12, text="@a100 @b200 @c300 @d400 @e500")
        features, res, _ = self._analyze(m, message_id=12)
        self.assertEqual(features.mention_count, 5)
        self.assertIn("mentions_mass", res.matched_rules)
        # 4 text_mention + 1 @username = 5 → mentions_mass
        text = "@alpha user1 user2 user3 user4"
        ents = [_entity(0, 6, kind="mention")] + [_entity(text.index(f"user{i}"), 5, 700 + i) for i in range(1, 5)]
        f_5 = _features(_message(text, entities=ents))
        self.assertEqual(f_5.mention_count, 5)
        m5 = _tg_msg(13, text=text, entities=ents)
        _, res5, _ = self._analyze(m5, message_id=13)
        self.assertIn("mentions_mass", res5.matched_rules)


if __name__ == "__main__":
    unittest.main()

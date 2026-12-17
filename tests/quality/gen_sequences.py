"""Генератор синтетического корпуса с последовательностями сообщений (B, v2).

Дополняет corpus_v1.json (одиночные сообщения) сценариями-последовательностями:
один отправитель в одном чате отправляет серию сообщений с интервалом, чтобы
проверить поведенческие правила движка (repeat_message, repeat_message_series,
near_duplicate, flood, links_mass, self_promo_repeat, user_history, mentions_*).

Сценарии (категории):
  seq_repeat_series  — один и тот же спам-текст N раз (2/3/4)            spam
  seq_near_dup       — 3+ почти одинаковых сообщения (шаблон + номер)   spam
  seq_flood          — >= 8 разных сообщений за 60 секунд                spam
  seq_link_series    — 5+ ссылок за 300 секунд (по 1 в сообщении)        spam
  seq_ad_series      — 3+ сообщения с рекламными маркерами без ссылок    ad_no_links
  seq_mentions_series— несколько сообщений с массовыми упоминаниями      spam
  seq_normal_chat    — обычные сообщения с разной скоростью (контроль)   normal
  seq_normal_links   — 1-4 обычные ссылки за 5 минут (контроль)          normal
  seq_links_multi    — 2-4 ссылки в одном сообщении (информационно)      borderline
  seq_cold_start     — 2 сообщения с рекламой после паузы > 10 минут     ad_no_links

Правила разметки не зависят от движка; ссылки — вымышленные домены.
Запуск: python tests/quality/gen_sequences.py  ->  corpus_v2.json
"""
from __future__ import annotations

import json
import random
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).with_name("corpus_v2.json")
T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=timezone.utc)
CHAT = -1009000000200

# Вымышленные домены (как в corpus_v1) + обычные хосты для контроля.
SUSPICIOUS_HOSTS = [
    "spam-evil.top", "promo-win.xyz", "free-money.click", "crypto-gift.top",
    "earn-fast.xyz", "invest-now.top", "bonus-claim.click", "airdrop-claim.xyz",
    "wallet-verify.top", "support-login.click", "secure-check.xyz", "win-prize.top",
]
NORMAL_HOSTS = ["github.com", "docs.python.org", "habr.com", "stackoverflow.com", "pypi.org", "python.org"]

PROMO_TEXTS = [
    "Подписывайся на канал {name} — только сегодня скидка 50% по промокоду {code}",
    "Заработок от 3000$ в месяц на крипте! Инвестируй с наставником {name}",
    "Халява! Бесплатный курс по заработку, места ограничены — переходи по ссылке {link}",
    "Розыгрыш iPhone! Участвуй в конкурсе в канале {name}, условия просты",
    "Только сегодня: крипто-бонус до 100 USDT при регистрации в {name} {link}",
    "Сигналы по крипте с точностью 95%! Подпишись на канал {name}",
]
PROMO_NAMES = ["ProfitWave", "CryptoNova", "SignalPro", "MoneyFlow", "EarnHub", "GoldPath", "BitWave", "AlphaFund"]
PROMO_CODES = ["WAVE50", "GAIN10", "PROFIT", "CRYPTO", "BONUS20", "FAST"]

AD_NO_LINKS = [
    "Продам схему заработка на крипте, доход от 500$ в неделю, подробности в личке",
    "Набираю команду для работы в интернете, заработок от 1500$ в месяц, без опыта",
    "Инвестиции в цифровые активы: гарантированный доход 30% в месяц, пишите",
    "Обучаю заработку с нуля, персональный подход, первые результаты за 7 дней",
    "Есть рабочая схема заработка, зарабатываю сам и помогаю другим, пишите",
    "Набираю партнёров в проект, доход от 2000$ в месяц, обучение бесплатно",
]
FLOOD_TEXTS = [
    "Привет", "как дела", "что нового", "кто онлайн", "го в игру", "ау", "тут кто-нибудь",
    "подскажите", "срочно", "ответьте", "алло", "есть кто",
]
NORMAL_CHAT = [
    "Привет всем! Как дела?", "Доброе утро, коллеги!", "Кто идёт на конференцию в субботу?",
    "Спасибо за помощь, всё получилось!", "Погода сегодня отличная, пойду гулять",
    "Кто-нибудь может подсказать, как настроить прокси?", "Всем привет, сегодня встреча в 18:00",
    "Нашёл хороший гайд: {link}", "Мой код наконец-то прошёл тесты, ура", "Обновил драйвера, всё работает",
    "Вчера посмотрел фильм, очень понравилось", "У кого-нибудь есть зарядка для ноутбука?",
    "Ребята, давайте завтра обсудим план на неделю", "Какую базу данных выбрать для небольшого проекта?",
    "Интересная статья про космос: {link}", "Напоминаю про дедлайн — пятница, 12:00",
    "Кто-нибудь заказывал доставку мебели?", "Начал учить испанский, очень нравится",
    "Сходил в поход на выходных, очень красивые места", "Кто знает, во сколько открывается библиотека?",
]


def _slug(rng: random.Random) -> str:
    return f"{rng.choice('abcdefghijkmn')}{rng.randint(100, 999)}"


def _link(rng: random.Random, hosts: list[str]) -> str:
    return f"https://{rng.choice(hosts)}/{_slug(rng)}"


def _mentions(rng: random.Random, n: int) -> str:
    return " ".join("@" + rng.choice(["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet"]) + str(rng.randint(1, 99)) for _ in range(n))


def build() -> list[dict]:
    rng = random.Random(20261217)
    scenarios: list[dict] = []

    def add(sid: str, category: str, expected: str, notes: str, msgs: list[tuple[int, str]]) -> None:
        """msgs: [(offset_sec, text)] — от первого сообщения серии; user_id один на сценарий."""
        scenarios.append({
            "id": sid, "category": category, "expected": expected, "notes": notes,
            "user_id": 931000000 + len(scenarios) + 1,
            "messages": [
                {"n": i + 1, "offset_sec": off, "date": (T0 + timedelta(seconds=off)).isoformat(),
                 "text": " ".join(text.split())}
                for i, (off, text) in enumerate(msgs)
            ],
        })

    # 1. seq_repeat_series (spam): точный повтор текста 2/3/4 раза; порог флага — 3-й повтор.
    for k, (n, gap) in enumerate([(2, 5), (3, 5), (3, 30), (4, 10), (4, 40), (5, 15)]):
        text = PROMO_TEXTS[k % len(PROMO_TEXTS)].format(name=rng.choice(PROMO_NAMES), code=rng.choice(PROMO_CODES),
                                                        link=_link(rng, SUSPICIOUS_HOSTS))
        add(f"seq_repeat_{k + 1:02d}", "seq_repeat_series", "spam", f"same_text x{n}, gap={gap}s",
            [(i * gap, text) for i in range(n)])

    # 2. seq_near_dup (spam): почти одинаковые тексты (номер меняется), 3-4 сообщения.
    for k, (n, gap) in enumerate([(3, 5), (3, 20), (4, 15), (4, 60), (3, 90)]):
        base = PROMO_TEXTS[k % len(PROMO_TEXTS)].format(name=rng.choice(PROMO_NAMES), code=rng.choice(PROMO_CODES),
                                                        link=_link(rng, SUSPICIOUS_HOSTS))
        add(f"seq_neardup_{k + 1:02d}", "seq_near_dup", "spam", f"near_dup x{n}, gap={gap}s",
            [(i * gap, f"{base} #{i + 1}") for i in range(n)])

    # 3. seq_flood (spam): 8-12 разных коротких сообщений за 60 секунд.
    for k, (n, step) in enumerate([(8, 5), (9, 4), (10, 3), (12, 2), (8, 1), (10, 5)]):
        texts = rng.sample(FLOOD_TEXTS, n) if n <= len(FLOOD_TEXTS) else [FLOOD_TEXTS[i % len(FLOOD_TEXTS)] + f" {i}" for i in range(n)]
        add(f"seq_flood_{k + 1:02d}", "seq_flood", "spam", f"flood {n} msgs / {n * step}s",
            [(i * step, t) for i, t in enumerate(texts)])

    # 4. seq_link_series (spam): 5-7 ссылок за 300 секунд, по 1 в сообщении.
    for k, (n, gap) in enumerate([(5, 10), (5, 50), (6, 30), (7, 20), (5, 60), (6, 45)]):
        add(f"seq_links_{k + 1:02d}", "seq_link_series", "spam", f"{n} links / {n * gap}s",
            [(i * gap, f"Смотри что нашёл: {_link(rng, SUSPICIOUS_HOSTS + NORMAL_HOSTS[:2])}") for i in range(n)])

    # 5. seq_ad_series (ad_no_links): 3-4 рекламных сообщения без ссылок за 10 минут.
    for k, (n, gap) in enumerate([(3, 20), (3, 60), (4, 30), (4, 90), (3, 150), (4, 120)]):
        texts = rng.sample(AD_NO_LINKS, n) if n <= len(AD_NO_LINKS) else AD_NO_LINKS[:n]
        add(f"seq_ad_{k + 1:02d}", "seq_ad_series", "ad_no_links", f"ad_no_links x{n}, gap={gap}s",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 6. seq_mentions_series (spam): массовые упоминания в 2-3 сообщениях подряд.
    for k, (n, m) in enumerate([(2, 6), (2, 12), (3, 6), (3, 10), (2, 8), (3, 8)]):
        add(f"seq_mentions_{k + 1:02d}", "seq_mentions_series", "spam", f"{n} msgs with {m} mentions",
            [(i * 20, f"Всем привет! {_mentions(rng, m)} Залетайте в чат с сигналами, розыгрыш призов сегодня!") for i in range(n)])

    # 7. seq_normal_chat (normal): обычные сообщения, разная скорость (не флуд: < 8 за 60 с).
    for k, (n, gap) in enumerate([(5, 2), (6, 5), (7, 6), (7, 8), (6, 9), (8, 15), (10, 20), (4, 1)]):
        texts = rng.sample(NORMAL_CHAT, n) if n <= len(NORMAL_CHAT) else NORMAL_CHAT[:n]
        msgs = []
        for i, t in enumerate(texts):
            if "{link}" in t:
                t = t.format(link=_link(rng, NORMAL_HOSTS))
            msgs.append((i * gap, t))
        add(f"seq_normal_{k + 1:02d}", "seq_normal_chat", "normal", f"normal {n} msgs gap={gap}s", msgs)

    # 8. seq_normal_links (normal): 1-4 обычные ссылки за 5 минут.
    for k, (n, gap) in enumerate([(1, 0), (2, 30), (3, 60), (4, 70), (4, 75)]):
        add(f"seq_normal_links_{k + 1:02d}", "seq_normal_links", "normal", f"{n} normal links gap={gap}s",
            [(i * gap, f"Нашёл хороший гайд: {_link(rng, NORMAL_HOSTS)}") for i in range(n)])

    # 9. seq_links_multi (borderline): 2-4 ссылки в одном сообщении (правило links_multi_in_message = 3 балла < 8).
    for k, n in enumerate([2, 3, 4]):
        links = " ".join(_link(rng, NORMAL_HOSTS) for _ in range(n))
        add(f"seq_multi_{k + 1:02d}", "seq_links_multi", "borderline", f"{n} normal links in one message",
            [(0, f"Подборка полезных материалов: {links}")])

    # 10. seq_cold_start (ad_no_links): 2 рекламных сообщения без ссылок, но с паузой > 10 минут.
    for k, (n, gap) in enumerate([(2, 900), (3, 800), (2, 1200)]):
        texts = rng.sample(AD_NO_LINKS, n)
        add(f"seq_cold_{k + 1:02d}", "seq_cold_start", "ad_no_links", f"ad_no_links x{n}, gap={gap}s (>near_dup_window)",
            [(i * gap, t) for i, t in enumerate(texts)])

    return scenarios


def main() -> None:
    scenarios = build()
    c = Counter(s["category"] for s in scenarios)
    msgs = sum(len(s["messages"]) for s in scenarios)
    print("SCENARIOS:", len(scenarios), dict(c), "messages:", msgs)
    OUT.write_text(json.dumps({
        "version": 2,
        "description": "Synthetic message-sequence corpus (B v2). Labels are independent of engine rules; "
                       "links are fictitious. Each scenario = one user in one chat sending messages at given offsets.",
        "chat_id": CHAT,
        "t0": T0.isoformat(),
        "scenarios": scenarios,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("written:", OUT)


if __name__ == "__main__":
    main()

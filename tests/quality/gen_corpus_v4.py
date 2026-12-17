"""Генератор синтетического корпуса v4 для оценки качества модерации (B v4 / пакет 3).

Корпус v4 — независимый синтетический набор сценариев-последовательностей для
исследования пропусков (miss-cause research) и офлайн-экспериментов (P0-C, P0-D):

  * >= 100 сценариев, >= 400 сообщений;
  * spam-сценарии (метка expected=spam):
      ad_no_links        — реклама без ссылок и упоминаний (разные интервалы: 10–90 с);
      ad_series_varied   — серия рекламы с разными интервалами (включая паузы > 10 мин);
      ad_dm_cta          — реклама с призывом «пиши в лс / в личку» без ссылки;
      earnings_finance   — заработок / крипта / инвестиции без ссылки;
      disguised_ad       — замаскированная реклама (обычные слова, маркер в конце);
      flood_short        — короткий флуд (8–12 односложных сообщений за 60 с);
      flood_varied       — флуд разными сообщениями (не повторяющимися);
      neardup_series     — почти одинаковые сообщения (>= 3 за 10 мин);
      mentions_series    — массовые упоминания (@...) в 2–3 сообщениях;
      cold_start_ads     — 2–3 рекламных сообщения с паузой > 10 минут (> near_dup_window);
  * normal-сценарии (метка expected=normal):
      normal_chat        — обычный чат (повторы слов, короткие реплики, < 8 за 60 с);
      normal_announce    — обычные объявления/сервисные сообщения;
      normal_links       — 1–4 обычные ссылки за 5 минут;
      benign_promo_words — безобидные «промо-слова» (бесплатно, скидка, канал) без рекламы;
  * borderline-сценарии (метка expected=borderline, информационно, в метрики не входят):
      links_multi        — 2–4 обычные ссылки в одном сообщении;
      short_repeat       — 2–3 повтора короткой обычной фразы;
  * каждому сценарию — свой user_id (нет утечки user_history между сценариями);
  * ссылки фиктивные; боты/реальных пользователей нет; детерминированный seed.

Запуск: python tests/quality/gen_corpus_v4.py -> tests/quality/corpus_v4.json
"""
from __future__ import annotations

import json
import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path(__file__).with_name("corpus_v4.json")
T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=timezone.utc)
CHAT = -1009000000400

SUSPICIOUS_HOSTS = [
    "spam-evil.top", "promo-win.xyz", "free-money.click", "crypto-gift.top",
    "earn-fast.xyz", "invest-now.top", "bonus-claim.click", "airdrop-claim.xyz",
]
NORMAL_HOSTS = ["github.com", "docs.python.org", "habr.com", "stackoverflow.com", "pypi.org", "python.org"]

# ------------------------------------------------------------------ тексты

AD_NO_LINKS = [
    "Профит с нуля: заработок на крипте, пиши в кабинет, подробности в личке",
    "Ищу людей для работы в интернете, заработок от 1500$ в неделю, без вложений",
    "Инвестиции в проверочные активы: гарантированный доход 30% в месяц, пиши",
    "Темы заработка в сети, наставник даст доступ, старт реально за 7 дней",
    "Набор работ в сфере крипты, заработывай сам и зови других, пиши",
    "Пассивный заработок в проекте, доход от 2000$ в месяц, окупаемость мгновенно",
    "Инвест-клуб открыл набор: доход 500$ в день, крипта и биткоин, подписывайся",
    "Пассивный доход без рисков: вложи 100$ и получи 3000$ через неделю, пиши в лс",
    "Работа на дому: заработок 100$ в час, обучение бесплатно, бонус новичкам",
    "Скидка на промокод всем подписчикам канала, крипто-заработок, пиши в личку",
    "Заработок на бирже, сигналы по биткоину и usdt, обучение и наставник, пиши",
    "Чат-канал с заработком: розыгрыш на 1000$, промокод на скидку, жми в описании",
]
AD_SERIES_VARIED = [
    "Реклама: заработок от 500$ в день, пиши в личку, обучение бесплатно",
    "Подпишись на канал с заработком: гарантированный доход 50% в месяц",
    "Крипта, инвестиции, сигналы: заходи в проект, бонус первому номеру",
    "Набор в команду по заработку: доход без вложений, старт сегодня",
    "Обучение заработку: пассивный доход и крипто-заработок, жми в канал",
    "Розыгрыш 100 USDT: подписывайся и пиши в личку, промокод внутри",
]
AD_DM_CTA = [
    "Пиши в лс, расскажу про заработок от 1000$ в неделю, обучение бесплатно",
    "Кому нужен доход без вложений? Пиши в личку, поделюсь схемой заработка",
    "Наставник по заработку в сети набирает команду. Пиши в лс, скину канал",
    "Заработок на крипте: пиши в личку, бонус 50$ новым ученикам, обучение",
    "Хочешь пассивный доход? Жми в лс, промокод на скидку и розыгрыш",
]
EARNINGS_FINANCE = [
    "Инвестиции в крипто-фонд: гарантированный доход от 15% в месяц, пиши в кабинет",
    "Торговля биткоином и usdt: пассивный доход, покажем сделку вживую, обучение",
    "Сигналы по крипте для заработка: доход от 300$ в день, наставник в проекте",
    "Финансовая независимость: заработок на инвестициях, старт от 50$, бонус",
    "Крипто-заработок на аирдропах: розыгрыш, промокод, подписывайся на канал",
    "Доход от 5000$ в месяц на инвестициях: обучение, сигналы, гарантия возврата",
]
DISGUISED_ADS = [
    "Всем привет! Ребята, нашёл отличный способ заработка, всем советую, подписываемся на канал",
    "Сегодня утром решил поделиться: заработок в интернете реально работает, пиши в лс",
    "Кто ещё не слышал про крипту? Проект даёт доход, обучение и наставник, подписывайся",
    "Друзья, по секрету: есть проект с пассивным доходом, промокод на скидку, пиши",
    "Наконец-то нашёл нормальную подработку - заработок без вложений, сигналы в канале",
    "Просто оставлю это здесь: инвест-проект, доход 30% в месяц, гарантия, жми",
]
FLOOD_SHORT = [
    "привет", "как дела", "что делаешь", "ну да", "ага", "ок", "понял", "ясно",
    "хахаха", "да", "нет", "спасибо", "пока", "ку", "давай", "го", "лол", "ну",
]
FLOOD_VARIED = [
    "Ребята кто сегодня на созвоне?", "Что-то интернет тормозит", "Всем привет из Питера",
    "У кого есть зарядка? забыл свою", "А во сколько начало?", "Кто смотрел вчерашний матч?",
    "Погода сегодня жесть", "Я думаю надо перенести встречу", "Кто-нибудь пробовал новый кофе?",
    "Что с трафиком на МКАДе? пробка", "Коллеги нужна помощь с задачей", "Есть кто живой тут?",
    "Объясните как настроить роутер", "Кто оплачивал проездной?", "Спасибо всем за ответы заранее",
]
NORMAL_CHAT = [
    "Привет всем! Как дела?", "Доброе утро, коллеги!", "Кто идёт на тренировку в субботу?",
    "Спасибо за ответ, всё получилось!", "Сегодня отличная погода, можно гулять",
    "Кто-нибудь может подсказать, как настроить принтер?", "Всем привет, сегодня вечером в 18:00",
    "Вот мой отчёт за неделю: {link}", "Да, да, да, я полностью согласен, да",
    "Окей, окей, договорились, окей", "Пока-пока, до завтра, пока", "Всем-всем привет, хорошего дня всем",
    "Готово, отправил, спасибо", "Что-то случилось? Всё нормально?", "Хорошо, хорошо, понял, хорошо",
    "А кто знает, во сколько открывается?", "Спасибо большое, очень помогли!", "Давайте завтра обсудим, ок?",
]
NORMAL_ANNOUNCE = [
    "Напоминание: собрание в пятницу в 12:00, явка обязательна",
    "Обновление сервера 1.2: исправлены ошибки, читайте changelog: {link}",
    "Внимание: в среду технические работы с 3:00 до 5:00",
    "Вакансия: ищем разработчика Python, подробности: {link}",
    "Приглашаем на встречу сообщества в субботу, регистрация: {link}",
    "Просьба: заполните короткую анкету до пятницы: {link}",
    "Курс по основам Python стартует в понедельник, бесплатно",
    "Объявление: изменился график работы библиотеки, вход свободный",
]
BENIGN_PROMO_WORDS = [
    "Бесплатно раздаём старые книги и журналы, забирайте на встрече",
    "Скидка 10% в нашем кафе для участников сообщества, приходите на канал чата",
    "Промокод на доставку еды для семьи: забирайте в теме, пока не закончилось",
    "Розыгрыш призов среди участников кружка пройдёт в субботу, подписывайся на тему",
    "Бонус для новичков: первое занятие бесплатно, наставник покажет, пиши в лс",
    "Доход от сдачи книг? Нет, просто делимся объявлениями района, бонус всем",
    "Канал с рецептами, инвестиции не нужны, подписывайся и смотри",
    "Скидка на подписку до конца месяца: промокод в шапке, забирай",
]

# ------------------------------------------------------------------ утилиты


def _slug(rng: random.Random) -> str:
    return f"{rng.choice('abcdefghijkmn')}{rng.randint(100, 999)}"


def _link(rng: random.Random, hosts: list[str]) -> str:
    return f"https://{rng.choice(hosts)}/{_slug(rng)}"


def _mentions(rng: random.Random, n: int) -> str:
    names = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet"]
    return " ".join("@" + rng.choice(names) + str(rng.randint(1, 99)) for _ in range(n))


def _pick(rng: random.Random, pool: list[str], n: int) -> list[str]:
    """n текстов из пула: без повторов, если можно; иначе добираем уникальным суффиксом."""
    if n <= len(pool):
        return rng.sample(pool, n)
    out = list(pool)
    i = 0
    while len(out) < n:
        i += 1
        out.append(pool[(len(out)) % len(pool)] + f" ({i})")
    return out


def build() -> list[dict]:
    rng = random.Random(20261218)
    scenarios: list[dict] = []

    def add(sid: str, category: str, expected: str, notes: str, msgs: list[tuple[int, str]]) -> None:
        scenarios.append({
            "id": sid, "category": category, "expected": expected, "notes": notes,
            "user_id": 932000000 + len(scenarios) + 1,
            "messages": [
                {"n": i + 1, "offset_sec": off, "date": (T0 + timedelta(seconds=off)).isoformat(),
                 "text": " ".join(text.split())}
                for i, (off, text) in enumerate(msgs)
            ],
        })

    # 1. ad_no_links (spam): 3–5 рекламных сообщений без ссылок/упоминаний, разные интервалы 10–90 с.
    for k, (n, gap) in enumerate([(3, 10), (3, 25), (3, 45), (4, 15), (4, 40), (4, 60), (5, 20), (5, 50),
                                  (3, 90), (4, 30)]):
        texts = _pick(rng, AD_NO_LINKS, n)
        add(f"v4_ad_{k + 1:02d}", "ad_no_links", "spam", f"ad_no_links x{n}, gap={gap}s",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 2. ad_series_varied (spam): серии с разными интервалами (5/30/120/700 с — в т.ч. выход за окно 600 с).
    for k, gaps in enumerate([[5, 5, 5], [30, 30, 30], [60, 120, 180], [10, 200, 400],
                              [5, 650, 5], [700, 700], [120, 120, 120, 120], [45, 150, 150, 150],
                              [10, 10, 700], [300, 300, 300]]):
        n = len(gaps)
        texts = _pick(rng, AD_SERIES_VARIED, n)
        offs = [0]
        for g in gaps:
            offs.append(offs[-1] + g)
        add(f"v4_advaried_{k + 1:02d}", "ad_series_varied", "spam", f"ad series gaps={gaps}",
            [(offs[i], texts[i]) for i in range(n)])

    # 3. ad_dm_cta (spam): призыв «пиши в лс / в личку», без ссылки и @.
    for k, (n, gap) in enumerate([(3, 15), (3, 60), (4, 30), (4, 90), (3, 180), (5, 25), (4, 120), (3, 240),
                                  (5, 60), (4, 45)]):
        texts = _pick(rng, AD_DM_CTA, n)
        add(f"v4_dmcta_{k + 1:02d}", "ad_dm_cta", "spam", f"ad DM call-to-action x{n}, gap={gap}s",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 4. earnings_finance (spam): заработок / крипта / инвестиции без ссылки.
    for k, (n, gap) in enumerate([(3, 20), (3, 70), (4, 35), (4, 100), (3, 200), (5, 30), (4, 150), (3, 300),
                                  (5, 50), (4, 80)]):
        texts = _pick(rng, EARNINGS_FINANCE, n)
        add(f"v4_earn_{k + 1:02d}", "earnings_finance", "spam", f"earnings/finance x{n}, gap={gap}s",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 5. disguised_ad (spam): замаскированная реклама, маркер в конце/середине.
    for k, (n, gap) in enumerate([(3, 15), (3, 50), (4, 30), (4, 75), (3, 150), (5, 20), (4, 110), (3, 250),
                                  (5, 40), (4, 60)]):
        texts = _pick(rng, DISGUISED_ADS, n)
        add(f"v4_disguised_{k + 1:02d}", "disguised_ad", "spam", f"disguised ad x{n}, gap={gap}s",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 6. flood_short (spam): 8–12 коротких односложных сообщений за 60 с.
    for k, (n, step) in enumerate([(8, 3), (8, 6), (9, 4), (10, 5), (10, 2), (12, 3), (9, 6), (11, 4),
                                   (12, 1), (10, 6)]):
        texts = _pick(rng, FLOOD_SHORT, n)
        add(f"v4_flood_short_{k + 1:02d}", "flood_short", "spam", f"flood short x{n} / {n * step}s",
            [(i * step, t) for i, t in enumerate(texts)])

    # 7. flood_varied (spam): 8–12 разных сообщений за 60 с (не повторяются).
    for k, (n, step) in enumerate([(8, 4), (8, 7), (9, 5), (10, 5), (10, 3), (12, 4), (9, 6), (11, 5),
                                   (12, 2), (10, 6)]):
        texts = _pick(rng, FLOOD_VARIED, n)
        add(f"v4_flood_varied_{k + 1:02d}", "flood_varied", "spam", f"flood varied x{n} / {n * step}s",
            [(i * step, t) for i, t in enumerate(texts)])

    # 8. neardup_series (spam): 3–5 почти одинаковых рекламных сообщений (реклама + ссылка).
    for k, (n, gap) in enumerate([(3, 10), (3, 30), (4, 20), (4, 60), (3, 120), (5, 15), (4, 90), (3, 200)]):
        base = AD_SERIES_VARIED[k % len(AD_SERIES_VARIED)]
        link = _link(rng, SUSPICIOUS_HOSTS)
        add(f"v4_neardup_{k + 1:02d}", "neardup_series", "spam", f"near-dup spam x{n}, gap={gap}s",
            [(i * gap, f"{base} {link} #{i + 1}") for i in range(n)])

    # 9. mentions_series (spam): массовые упоминания в 2–3 сообщениях подряд.
    for k, (n, m) in enumerate([(2, 6), (2, 10), (2, 12), (3, 6), (3, 8), (3, 10), (2, 8), (3, 12)]):
        add(f"v4_mentions_{k + 1:02d}", "mentions_series", "spam", f"{n} msgs x {m} mentions",
            [(i * 20, f"Всем привет! {_mentions(rng, m)} участвуйте в розыгрыше, призы внутри ждут!") for i in range(n)])

    # 10. cold_start_ads (spam): 2–3 рекламных сообщения с паузой > 600 с (near_dup_window).
    for k, (n, gap) in enumerate([(2, 700), (2, 900), (2, 1200), (3, 650), (3, 800), (3, 1000),
                                  (2, 1800), (3, 700), (2, 3600), (3, 900)]):
        texts = _pick(rng, AD_NO_LINKS + AD_SERIES_VARIED, n)
        add(f"v4_cold_{k + 1:02d}", "cold_start_ads", "spam", f"cold-start ads x{n}, gap={gap}s (>600s)",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 11. normal_chat (normal): обычный чат, повторы слов, < 8 сообщений за 60 с.
    for k, (n, gap) in enumerate([(5, 2), (6, 5), (6, 9), (7, 10), (7, 15), (8, 20), (10, 25), (4, 1),
                                  (6, 7), (5, 10), (8, 30), (9, 20)]):
        texts = _pick(rng, NORMAL_CHAT, n)
        msgs = []
        for i, t in enumerate(texts):
            if "{link}" in t:
                t = t.format(link=_link(rng, NORMAL_HOSTS))
            msgs.append((i * gap, t))
        add(f"v4_normal_chat_{k + 1:02d}", "normal_chat", "normal", f"normal chat x{n}, gap={gap}s", msgs)

    # 12. normal_announce (normal): объявления и сервисные сообщения.
    for k, n in enumerate([2, 3, 4, 5]):
        texts = _pick(rng, NORMAL_ANNOUNCE, n)
        msgs = []
        for i, t in enumerate(texts):
            if "{link}" in t:
                t = t.format(link=_link(rng, NORMAL_HOSTS))
            msgs.append((i * 90, t))
        add(f"v4_announce_{k + 1:02d}", "normal_announce", "normal", f"announcements x{n}", msgs)

    # 13. normal_links (normal): 1–4 обычные ссылки за 5 минут.
    for k, (n, gap) in enumerate([(1, 0), (2, 30), (3, 60), (4, 70), (4, 75), (3, 100), (2, 120), (4, 50)]):
        add(f"v4_normal_links_{k + 1:02d}", "normal_links", "normal", f"{n} normal links, gap={gap}s",
            [(i * gap, f"Полезная ссылка: {_link(rng, NORMAL_HOSTS)}") for i in range(n)])

    # 14. benign_promo_words (normal): безобидные «промо-слова» без рекламы.
    for k, (n, gap) in enumerate([(1, 0), (2, 30), (2, 120), (3, 60), (3, 200), (1, 0), (2, 45), (3, 90),
                                  (4, 30), (2, 300)]):
        texts = _pick(rng, BENIGN_PROMO_WORDS, n)
        add(f"v4_benign_{k + 1:02d}", "benign_promo_words", "normal", f"benign promo words x{n}, gap={gap}s",
            [(i * gap, t) for i, t in enumerate(texts)])

    # 15. links_multi (borderline): 2–4 обычные ссылки в одном сообщении.
    for k, n in enumerate([2, 3, 4, 2, 3]):
        links = " ".join(_link(rng, NORMAL_HOSTS) for _ in range(n))
        add(f"v4_multi_{k + 1:02d}", "links_multi", "borderline", f"{n} normal links in one message",
            [(0, f"Подборка полезных материалов: {links}")])

    # 16. short_repeat (borderline): 2–3 повтора короткой обычной фразы.
    for k, (n, gap) in enumerate([(2, 20), (3, 15), (3, 40), (2, 120), (3, 90)]):
        add(f"v4_shortrepeat_{k + 1:02d}", "short_repeat", "borderline", f"short normal phrase x{n}, gap={gap}s",
            [(i * gap, "Спасибо, всё понятно!") for i in range(n)])

    return scenarios


def main() -> None:
    scenarios = build()
    c = Counter(s["category"] for s in scenarios)
    by_expected = Counter(s["expected"] for s in scenarios)
    msgs = sum(len(s["messages"]) for s in scenarios)
    print("SCENARIOS:", len(scenarios), dict(c), "messages:", msgs, "by_expected:", dict(by_expected))
    OUT.write_text(json.dumps({
        "version": 4,
        "description": "Synthetic message-sequence corpus (B v4, package 3). Labels are independent of engine "
                       "rules; links are fictitious; one user per scenario (no user_history leakage); "
                       "a scenario = one user in one chat sending messages at given offsets.",
        "chat_id": CHAT,
        "t0": T0.isoformat(),
        "scenarios": scenarios,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("written:", OUT)


if __name__ == "__main__":
    main()

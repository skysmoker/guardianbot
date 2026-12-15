"""Признаки/сигналы для движка модерации: сходство текстов, рекламные маркеры.

Текст сообщений в БД не хранится: для сравнения используется нормализованный
текст в памяти (один вызов анализа), в состоянии участника — только sha256.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

# Маркеры рекламы/призывов. Одно слово НЕ является нарушением: признак применяется
# только в сочетании со ссылкой/упоминанием (см. engine: self_promo).
PROMO_MARKERS: tuple[str, ...] = (
    "подписывайся", "подпишись", "подпишитесь", "подписаться", "подписывайтесь",
    "переходи", "перейдите", "переходите", "жми", "жмите", "залетай", "залетайте",
    "канал", "канале", "канала", "чате", "чату", "группе", "группу", "чат ", "группа",
    "промокод", "промо", "скидк", "розыгрыш", "конкурс", "приз", "призы", "бесплатн",
    "халяв", "заработ", "заработок", "доход", "инвест", "крипт", "bitcoin", "usdt",
    "сигнал", "сигналы", "курс", "обучени", "наставник", "реферал", "реф", "бонус",
    "только сегодня", "успей", "мест ограничен", "пиши в лс", "в лс", "в личку", "пиши",
    "ссылка в", "перейти по", "переходи по", "по ссылке", "нажми", "кликни",
    "subscribe", "follow", "join", "channel", "promo", "giveaway", "crypto", "bitcoin",
    "free", "bonus", "earn", "income", "invest",
)

PROMO_RE = re.compile(
    "|".join(re.escape(m) for m in sorted(set(PROMO_MARKERS), key=len, reverse=True)),
    re.IGNORECASE,
)


def promo_hits(text: Optional[str]) -> list[str]:
    """Найденные рекламные маркеры (уникальные, до 5)."""
    if not text:
        return []
    found: list[str] = []
    for m in PROMO_RE.finditer(text):
        token = m.group(0).lower().strip()
        if token and token not in found:
            found.append(token)
        if len(found) >= 5:
            break
    return found


def normalize_for_similarity(text: Optional[str]) -> str:
    """Нормализация для нечёткого сравнения: lower, только буквы/цифры, один пробел."""
    if not text:
        return ""
    s = re.sub(r"\s+", " ", text.strip().lower())
    s = re.sub(r"[^\w\s]", "", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()[:1024]


def _bigrams(s: str) -> set[str]:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity(a: str, b: str) -> float:
    """Похожесть двух нормализованных строк (0..1): комбинация Dice по биграммам и длины."""
    na, nb = normalize_for_similarity(a), normalize_for_similarity(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ba, bb = _bigrams(na), _bigrams(nb)
    if not ba or not bb:
        return 0.0
    dice = 2 * len(ba & bb) / (len(ba) + len(bb))
    # коэффициент длины (отсекает короткие совпадения)
    length_ratio = min(len(na), len(nb)) / max(len(na), len(nb))
    return dice * (0.5 + 0.5 * length_ratio)


def max_similarity(target: str, others: Iterable[str]) -> float:
    best = 0.0
    for o in others:
        s = similarity(target, o)
        if s > best:
            best = s
            if best >= 0.99:
                break
    return best


def is_near_duplicate(target: str, others: Iterable[str], threshold: float = 0.8) -> bool:
    return max_similarity(target, others) >= threshold

"""Анализ ссылок и доменов: извлечение хостов, список подозрительных доменов.

Важно: не считаем любую ссылку нарушением. Только домен из списка подозрительных
(сокращатели, типичные спам-зоны, фишинг-маркеры) даёт признак; обычные ссылки
на известные сайты — нет.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

# Подозрительные зоны (проверяются по суффиксу хоста).
SUSPICIOUS_ZONES: tuple[str, ...] = (
    ".zip", ".mov", ".top", ".xyz", ".tk", ".ml", ".ga", ".cf", ".gq", ".click", ".loan",
    ".buzz", ".rest", ".rup", ".icu", ".cyou", ".sbs", ".pw",
)

# Сокращатели ссылок и сервисы, часто используемые для обфускации спама
SUSPICIOUS_DOMAINS: frozenset[str] = frozenset({
    "bit.ly", "goo.gl", "tinyurl.com", "ow.ly", "is.gd", "buff.ly", "cutt.ly", "shorturl.at",
    "rb.gy", "t.co", "clck.ru", "vk.cc", "v.gd", "tiny.cc", "adf.ly", "shorte.st",
    "linkvertise.com", "surl.li", "u.to", "ulvis.net", "rebrand.ly", "bl.ink", "lnkd.in",
    "telegra.ph", "tgrm.link", "telegram.dog", "tlgrm.ru", "tlgg.ru",
})

# Подозрительные подстроки в хосте (фишинг/обман под Telegram, Steam, подарки)
SUSPICIOUS_HOST_MARKERS: tuple[str, ...] = (
    "t.me-", "-t.me", "t-me.", "tme-", "teeleg", "tegrem", "telgram", "telegramm", "telegram-",
    "telegramm-", "tg-premium", "tgpremium", "tg-bot", "tgbot-", "t-gift", "tg-gift",
    "free-gift", "bonus-", "-bonus", "crypto-gift", "airdrop", "giveaway", "claim-",
    "support-telegram", "steamcommunlty", "steamcommunitty", "steamcommunty", "gift-steam",
    "free-steam", "steamgift", "steam-gift",
)

# Зоны, для которых не флагуем обычные известные домены (чтобы не было ложных срабатываний)
_SHORT_COMMON_TLDS: frozenset[str] = frozenset({".info", ".site", ".online", ".live", ".club", ".link", ".pro", ".cc", ".rest", ".work", ".loan"})
_COMMON_DOMAINS: frozenset[str] = frozenset({
    "ok.ru", "vk.com", "yandex.ru", "google.com", "youtube.com", "github.com", "habr.com",
    "wikipedia.org", "python.org", "docker.com", "microsoft.com", "apple.com", "telegram.org",
})

URL_IN_TEXT_RE = re.compile(    r"https?://[^\s<>\"']+|www\.[^\s<>\"']+|(?<![a-zA-Z0-9.-])(?:t|telegram)\.me/[^\s<>\"']+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LinkRecord:
    url: str
    host: str
    suspicious: bool
    reason: str = ""


def extract_urls(text: Optional[str], entities: Iterable[Any] = ()) -> list[str]:
    """Извлекает URL из текста и сущностей text_link."""
    urls: list[str] = []
    if text:
        urls.extend(m.group(0).rstrip(".,;:!?)»\"'") for m in URL_IN_TEXT_RE.finditer(text))
    for e in entities or ():
        if getattr(e, "type", None) == "text_link":
            u = getattr(e, "url", None)
            if u:
                urls.append(str(u))
    return list(dict.fromkeys(u.strip() for u in urls if u and u.strip()))


def host_of(url: str) -> str:
    """Хост URL в нижнем регистре без www. (для проверок домена)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    candidate = raw if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw) else "http://" + raw.lstrip("/")
    try:
        host = urlparse(candidate).hostname or ""
    except ValueError:
        return ""
    if "@" in raw.split("://", 1)[-1].split("/", 1)[0]:
        # @-обфускация: user@host — сохраняем маркер для classify_host
        return (host + "@") if host else ""
    return host.lower().strip(".").removeprefix("www.")


def classify_host(host: str) -> tuple[bool, str]:
    """Проверяет домен по списку подозрительных. Возвращает (подозрительный, причина)."""
    h = (host or "").lower()
    if not h:
        return False, ""
    if "@" in h:
        return True, "@-обфускация"
    host_no_www = h.removeprefix("www.")
    for domain in SUSPICIOUS_DOMAINS:
        if host_no_www == domain or host_no_www.endswith("." + domain):
            return True, f"домен {domain}"
    for zone in SUSPICIOUS_ZONES:
        # корень = метка перед зоной без '.' (www, sub-домены не считаются "много меток")
        root = host_no_www[: -len(zone)]
        if host_no_www.endswith(zone) and root and "." not in root:
            # одиночные популярные домены с обычной зоной (например .info) не флагуем
            if zone in _SHORT_COMMON_TLDS and host_no_www in _COMMON_DOMAINS:
                continue
            return True, f"зона {zone}"
    for marker in SUSPICIOUS_HOST_MARKERS:
        if marker in h:
            return True, f"маркер {marker}"
    # много меток/дефисов (типично для фишинг-доменов)
    if h.count("-") >= 5 or h.count(".") >= 4:
        return True, "много меток/дефисов в домене"
    return False, ""


def analyze_links(text: Optional[str], entities: Iterable[Any] = ()) -> list[LinkRecord]:
    result: list[LinkRecord] = []
    for url in extract_urls(text, entities):
        host = host_of(url)
        suspicious, reason = classify_host(host)
        result.append(LinkRecord(url=url, host=host, suspicious=suspicious, reason=reason))
    return result

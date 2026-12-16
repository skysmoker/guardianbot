# -*- coding: utf-8 -*-
"""Анализ ссылок и доменов: извлечение хостов, список подозрительных доменов.

Важно: не считаем любую ссылку нарушением. Только домен из списка подозрительных
(сокращатели, типичные спам-зоны, фишинг-маркеры) даёт признак; обычные ссылки
на известные сайты — нет.

Этап 6.4: модуль — единый источник примитивов разбора URL для messages.py и
moderation (без полного рефакторинга в единый объект извлечения):
  - strip_url_punctuation / normalise_url — очистка хвостовой пунктуации и
    нормализованная форма для дедупликации (единая для обоих извлекателей);
  - link_host — единый хост (нижний регистр, без www., без @-обфускации, ≤120);
  - find_text_urls — ссылки из текста: http(s)/www/t.me, «голые» домены
    (консервативно, по списку зон), hxxps/hxxp-обфускация, tg://, mailto:/прочие схемы;
  - find_entity_urls — URL из entity: `url` (слайс offset/length), `text_link` (url);
  - decode_obfuscated_url — hxxps/hxxp → https/http только для анализа хоста.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

# Подозрительные зоны (проверяются по TLD хоста, включая многоуровневые поддомены).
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

# ---------------------------------------------------------------------------
# Константы разбора URL

URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})
OBFUSCATED_SCHEMES: frozenset[str] = frozenset({"hxxp", "hxxps"})
TELEGRAM_SCHEMES: frozenset[str] = frozenset({"tg"})

# Завершающая пунктуация, которая не является частью URL
_TRAILING_PUNCT: str = ".,;:!?)»\"'"

# Файловые расширения: «имя.md», «script.py», «картинка.png» — не веб-ссылки без схемы
_FILE_EXTENSIONS: frozenset[str] = frozenset({
    "md", "py", "pyc", "pyo", "js", "mjs", "cjs", "ts", "tsx", "jsx", "rb", "go", "java", "kt",
    "c", "h", "cc", "cpp", "hpp", "cs", "php", "pl", "pm", "lua", "swift", "rs", "scala", "sh",
    "bash", "zsh", "bat", "cmd", "ps1", "html", "htm", "css", "scss", "sass", "less", "xml", "xsl",
    "json", "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "log", "csv", "tsv", "txt", "rtf",
    "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "pdf", "djvu", "epub", "fb2",
    "png", "jpg", "jpeg", "gif", "bmp", "webp", "ico", "svg", "tif", "tiff", "heic", "psd", "eps",
    "mp3", "wav", "flac", "aac", "ogg", "opus", "m4a", "wma", "midi", "mkv", "avi", "webm",
    "m4v", "wmv", "flv", "3gp", "exe", "dll", "so", "dylib", "msi", "apk", "ipa", "deb",
    "rpm", "dmg", "iso", "img", "bin", "torrent", "zip", "rar", "7z", "tar", "gz", "bz2", "xz",
    "sql", "db", "sqlite", "bak", "tmp", "lock", "map", "wasm", "class", "jar", "whl", "egg",
    "pem", "key", "crt", "cer", "p12", "pfx", "asc", "sig",
})

# Сокращения, которые не являются ссылками
_NOT_A_LINK: frozenset[str] = frozenset({"т.е", "т.д", "т.п", "т.к", "и.о", "гг", "г.в", "н.э"})

# Проверяемые доменные зоны для «голого» домена без пути (без "/"):
# «example.com», «bit.ly», «vk.com» — ссылки, только если TLD в списке.
_BARE_PATH_TLDS: frozenset[str] = frozenset({
    "com", "net", "org", "edu", "gov", "mil", "int", "info", "biz", "name", "pro", "app",
    "dev", "io", "ai", "co", "me", "tv", "cc", "gg", "to", "ly", "gl", "ru", "su", "by", "ua",
    "kz", "uz", "ge", "am", "az", "md", "lt", "lv", "ee", "de", "fr", "it", "es", "pt", "nl",
    "be", "ch", "at", "pl", "cz", "sk", "hu", "ro", "bg", "gr", "tr", "uk", "eu", "us", "ca",
    "au", "nz", "br", "mx", "ar", "cl", "cn", "jp", "kr", "in", "id", "my", "sg", "hk", "tw",
    "th", "vn", "ph", "ir", "il", "sa", "ae", "za", "ng", "ke", "eg", "ma", "pk", "bd", "lk",
    "site", "online", "live", "club", "link", "work", "plus", "today", "news", "world", "space",
    "store", "shop", "tech", "cloud", "blog", "wiki", "team", "life", "fun", "host", "press",
    "icu", "pw", "top", "xyz", "tk", "ml", "ga", "cf", "gq", "click", "loan", "buzz", "rest",
    "rup", "cyou", "sbs", "zip", "mov", "page", "website", "digital", "agency", "studio",
    "design", "email", "group", "company", "solutions", "services", "social", "network",
})
# Для домена с путём (/…): тот же набор + кириллические и прочие известные зоны.
_KNOWN_PATH_TLDS: frozenset[str] = _BARE_PATH_TLDS | frozenset({
    "рф", "укр", "бел", "қаз", "срб", "мкд", "мон", "бг", "ел", "бел",
})


# ---------------------------------------------------------------------------
# Регулярные выражения (единые для messages.py и moderation)

# Веб-ссылки: http(s)://, www.*, t.me/telegram.me — t.me только как самостоятельный домен.
URL_IN_TEXT_RE = re.compile(
    r"https?://[^\s<>\"']+"
    r"|www\.[^\s<>\"']+"
    r"|(?<![a-zA-Z0-9.-])(?:t|telegram)\.me/[^\s<>\"']+",
    re.IGNORECASE,
)
# Обфусцированные ссылки: hxxp://, hxxps://
_OBFUSCATED_URL_RE = re.compile(r"hxxps?://[^\s<>\"']+", re.IGNORECASE)
# Ссылки с нестандартной схемой: scheme://...
_OTHER_SCHEME_RE = re.compile(r"(?<![A-Za-z0-9+.-])([a-zA-Z][a-zA-Z0-9+.-]{1,15})://[^\s<>\"']+")
# mailto:
_MAILTO_RE = re.compile(r"mailto:[^\s<>\"']+", re.IGNORECASE)

# Кандидат «голого» домена: метки + TLD + порт + путь/query/fragment.
# Не срабатывает на числа/даты (нет буквенного TLD) и на «т.е.», «e.g.» (TLD вне списка).
_BARE_URL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-@])"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:[A-Za-z]{2,24}|xn--[A-Za-z0-9\-]{2,})"
    r"(?::\d{1,5})?"
    r"(?:[/?#][^\s<>\"']*)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LinkRecord:
    url: str
    host: str
    suspicious: bool
    reason: str = ""


# ---------------------------------------------------------------------------
# Очистка/нормализация

def strip_url_punctuation(url: Optional[str]) -> str:
    """Убирает пробелы и завершающую пунктуацию: `https://bit.ly/abc.` → `https://bit.ly/abc`."""
    return (url or "").strip().rstrip(_TRAILING_PUNCT).strip()


def _scheme_of(url: str) -> str:
    m = re.match(r"^\s*([a-zA-Z][a-zA-Z0-9+.-]*)://", url or "")
    return m.group(1).lower() if m else ""


def normalise_url(url: Optional[str]) -> str:
    """Нормализованная форма для дедупликации/сравнения: пунктуация срезается,
    схема и хост (authority) — в нижний регистр; путь/query не меняются."""
    u = strip_url_punctuation(url)
    if not u:
        return ""
    scheme = _scheme_of(u)
    if scheme:
        rest = u.split("://", 1)[1]
        authority, sep, tail = rest.partition("/")
        return f"{scheme}://{authority.lower()}{sep}{tail}"
    authority, sep, tail = u.partition("/")
    return authority.lower() + sep + tail


def _tld_of(host: str) -> str:
    h = (host or "").lower().strip(".")
    return h.rsplit(".", 1)[-1] if "." in h else ""


def _is_file_candidate(candidate: str) -> bool:
    """`readme.md`, `script.py`, `картинка.png`, `readme.zip` — имена файлов, а не сайты.
    Ссылка с путём (`spam.top/file.zip`) файлом не считается (проверяется до /)."""
    first = re.split(r"[/?#]", candidate.strip(), 1)[0]
    host = first.split(":", 1)[0].strip(".")
    return _tld_of(host) in _FILE_EXTENSIONS


def _is_known_zone(tld: str, has_path: bool) -> bool:
    if not tld:
        return False
    if tld.startswith("xn--"):
        return True
    return tld in (_KNOWN_PATH_TLDS if has_path else _BARE_PATH_TLDS)


def is_bare_url(candidate: str) -> bool:
    """Консервативная проверка «голого» домена (без схемы): ссылка или нет.

    Ссылка, если: ≥1 метка + TLD (буквы 2–24 или xn--), нет @ (e-mail), TLD не
    файловое расширение, TLD в проверяемом списке зон (для домена с путём — шире).
    """
    raw = (candidate or "").strip()
    if not raw or "@" in raw:
        return False
    if (raw.startswith("-") or "-." in raw or ".-" in raw) and "/" not in raw:
        return False
    lower = raw.lower()
    if any(lower == s or lower.startswith(s + ".") for s in _NOT_A_LINK):
        return False
    first = re.split(r"[/?#]", raw, 1)[0]
    host = first.split(":", 1)[0].strip(".")
    if "." not in host:
        return False
    labels = [p for p in host.split(".") if p]
    if len(labels) < 2:
        return False
    tld = labels[-1].lower()
    if not re.fullmatch(r"(?:[a-z]{2,24}|xn--[a-z0-9\-]{2,})", tld, re.IGNORECASE):
        return False
    if _is_file_candidate(raw):
        return False
    if first.startswith("-") or "-." in first:
        # "bit.ly@evil.com" обрезается регуляркой до "bit.ly", затем @ → e-mail-подобное;
        # дефис в начале/перед точкой ("-site.ru") не считаем доменом.
        return False
    has_path = len(re.split(r"[/?#]", raw, 1)) > 1
    return _is_known_zone(tld, has_path)


def decode_obfuscated_url(url: str) -> str:
    """Безопасное декодирование hxxps/hxxp → https/http ТОЛЬКО для анализа хоста/правил.
    Исходная строка остаётся обфусцированной (не считается обычным проверенным URL)."""
    raw = (url or "").strip()
    m = re.match(r"(?i)^hxxp(s?)://(.*)$", raw)
    if not m:
        return ""
    return ("https" if m.group(1) else "http") + "://" + m.group(2)


# ---------------------------------------------------------------------------
# Разбор текста

def _scan_scheme_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _OTHER_SCHEME_RE.finditer(text)]


def scan_text_urls(text: Optional[str]) -> list[tuple[int, int, str, str, str]]:
    """Внутренний разбор текста → [(start, end, raw, kind, scheme)] в порядке позиций.

    kind: "web" (http(s)/www/t.me/«голый» домен), "obfuscated" (hxxp(s)://),
          "telegram" (tg://), "invalid_scheme" (mailto:, javascript:, data: и прочие).
    """
    if not text:
        return []
    found: list[tuple[int, int, str, str, str]] = []

    def overlaps(s: int, e: int) -> bool:
        return any(not (e <= a or s >= b) for a, b, *_ in found)

    def push(s: int, e: int, raw: str, kind: str, scheme: str) -> None:
        if strip_url_punctuation(raw):
            found.append((s, e, raw, kind, scheme))

    # Правка границ: если совпадение заканчивается «склеенной» последовательностью
    # латиница/цифры/точка/дефис (например "word2.t.me/x" разбивается lookbehind'ом
    # на "2.t.me/x"), «голый» кандидат отбрасывается. t.me/telegram.me/… тоже
    # проверяется на границу слева (исключает "foo.t.me/x").
    def glued_left(text: str, start: int) -> bool:
        return start > 0 and re.match(r"[A-Za-z0-9._%+\-]", text[start - 1]) is not None

    def glued_dot_left(text: str, start: int) -> bool:
        """Не начинаем «голый» домен с метки после точки/дефиса/слова (word2.example.com)."""
        return start > 0 and re.match(r"[A-Za-z0-9\-]", text[start - 1]) is not None

    # 1) http(s)/www/t.me/telegram.me
    for m in URL_IN_TEXT_RE.finditer(text):
        raw = m.group(0)
        start = m.start()
        scheme = _scheme_of(raw)
        if scheme in URL_SCHEMES:
            # http(s):// может стоять внутри/после произвольного текста (пример: "xhttps://…")
            pass
        elif raw.lower().startswith("www."):
            scheme = "www"
            # Граница слева для www.: не продолжаем www. внутри слова из букв/цифр/'_'
            # ("wwww.site.ru"), но допускаем слитный русский текст ("Смотриwww.example.com").
            if start > 0 and re.match(r"[A-Za-z0-9_]", text[start - 1]):
                continue
        else:
            scheme = "t.me"
            if glued_dot_left(text, start):
                continue
        push(start, m.end(), raw, "web", scheme)
    # 2) hxxp(s)://
    for m in _OBFUSCATED_URL_RE.finditer(text):
        if not overlaps(m.start(), m.end()) and not glued_left(text, m.start()):
            push(m.start(), m.end(), m.group(0), "obfuscated", _scheme_of(m.group(0)))
    # 3) tg://
    for m in _OTHER_SCHEME_RE.finditer(text):
        if overlaps(m.start(), m.end()) or glued_left(text, m.start()):
            continue
        scheme = m.group(1).lower()
        if scheme in TELEGRAM_SCHEMES:
            push(m.start(), m.end(), m.group(0), "telegram", scheme)
    # 4) mailto: и прочие нестандартные схемы (не веб-ссылки; в хост не идут)
    for m in _MAILTO_RE.finditer(text):
        if not overlaps(m.start(), m.end()) and not glued_left(text, m.start()):
            push(m.start(), m.end(), m.group(0), "invalid_scheme", "mailto")
    for m in _OTHER_SCHEME_RE.finditer(text):
        if overlaps(m.start(), m.end()) or glued_left(text, m.start()):
            continue
        scheme = m.group(1).lower()
        if scheme in URL_SCHEMES or scheme in OBFUSCATED_SCHEMES or scheme in TELEGRAM_SCHEMES:
            continue
        push(m.start(), m.end(), m.group(0), "invalid_scheme", scheme)
    # 5) «голые» домены (без схемы)
    for m in _BARE_URL_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        start = m.start()
        # Граница слева: «голый» домен не начинается сразу после буквы/цифры/дефиса/
        # подчёркивания (word2.t.me/x, wwww.site.ru), но может — после пробела, запятой,
        # скобки, двоеточия, начала строки. Точка слева — допустима только после
        # конца предложения с пробелом («См. example.com»: перед ним пробел).
        if start and re.match(r"[A-Za-z0-9_\-]", text[start - 1]) is not None:
            continue
        raw = m.group(0)
        # Домен внутри e-mail: user@example.com, user.name@mail.example.org и т.п.
        # (слева @, внутри @ или сразу справа @) — не ссылка.
        if "@" in raw or (start > 0 and text[start - 1] == "@"):
            continue
        tail = text[m.end():]
        sep_pos = re.search(r"[\s,;()\[\]<>\"']", tail)
        rest = tail[:sep_pos.start()] if sep_pos else tail
        if rest.startswith("@") or "." in rest and "@" in rest:
            continue
        if is_bare_url(strip_url_punctuation(raw)):
            push(start, m.end(), raw, "web", "")
    found.sort(key=lambda x: x[0])
    return found


def find_text_urls(text: Optional[str]) -> list[tuple[str, str, str]]:
    """Ссылки из текста → [(url, kind, scheme)]. Только web / obfuscated / telegram;
    invalid_scheme сюда не попадает (см. scan_text_urls)."""
    out: list[tuple[str, str, str]] = []
    for _s, _e, raw, kind, scheme in scan_text_urls(text):
        if kind == "invalid_scheme":
            continue
        out.append((strip_url_punctuation(raw), kind, scheme))
    return out


# ---------------------------------------------------------------------------
# Entities

def _is_entity_index(value: Any) -> bool:
    """Целое (не bool) значение offset/length Telegram entity."""
    return isinstance(value, int) and not isinstance(value, bool)


def utf16_slice(text: Optional[str], offset: Any, length: Any) -> str:
    """Срез текста по offset/length Telegram entity (UTF-16 code units → Python).

    Telegram Bot API передаёт offset и length текстовых entities в UTF-16
    code units (эмодзи и прочие символы вне BMP занимают 2 units). Python
    индексирует строку по кодовым точкам, поэтому прямой text[offset:offset+length]
    для строк с символами вне BMP даёт сдвиг/обрезание. Функция безопасно
    извлекает срез: некорректные типы/границы → "" (без исключений)."""
    span = _utf16_span(text, offset, length)
    if not span or not text:
        return ""
    return text[span[0]:span[1]]


def _utf16_span(text: Optional[str], offset: Any, length: Any) -> Optional[tuple[int, int]]:
    """Python-диапазон [start, end) для UTF-16 offset/length; None при
    некорректных типах/отрицательных значениях/выходе за пределы строки.

    Возможны три исхода согласования границ с UTF-16:
      - граница совпадает с началом кодовой точки → точный индекс;
      - граница внутри суррогатной пары (эмодзи) → берётся весь символ
        (offset сдвигается к началу пары, end — к концу пары), чтобы не терять
        символ и не возвращать «половинки»;
      - end за пределами строки → обрезается до конца строки; если при этом
        срез не попадает на текст — («пустой» диапазон) → None."""
    if not _is_entity_index(offset) or not _is_entity_index(length):
        return None
    if offset < 0 or length <= 0:
        return None
    if not text:
        return None
    start_u = offset
    end_u = offset + length
    total = 0
    p_start: Optional[int] = None
    p_end: Optional[int] = None
    for i, ch in enumerate(text):
        w = 2 if ord(ch) > 0xFFFF else 1
        if p_start is None and total + w > start_u:
            p_start = i  # start внутри символа → к его началу (весь символ)
        if total + w >= end_u:
            p_end = i + 1  # end внутри/на границе символа → к его концу
            break
        total += w
    if p_start is None:
        # start не найден: либо за концом строки (total < start_u), либо ровно на
        # её конце (total == start_u) — в обоих случаях диапазон пуст
        return None
    if p_end is None:
        # end за пределами строки (или на её конце): обрезаем по концу строки
        if total < end_u and total > start_u:
            p_end = len(text)
        else:
            return None
    if p_end <= p_start:
        return None
    return p_start, p_end


def _entity_slice(text: Optional[str], offset: Any, length: Any) -> str:
    """Фрагмент текста по offset/length entity (UTF-16 units, см. utf16_slice)."""
    return utf16_slice(text, offset, length)


def _is_known_scheme(fragment: str) -> bool:
    """Ссылка с известной схемой (http/https/hxxp/hxxps/tg) или www./t.me/."""
    lower = fragment.lower()
    if lower.startswith(("http://", "https://", "hxxp://", "hxxps://", "www.", "t.me/", "telegram.me/")):
        return True
    return _scheme_of(fragment) in (URL_SCHEMES | OBFUSCATED_SCHEMES | TELEGRAM_SCHEMES)


def _looks_like_url(fragment: str) -> bool:
    """Похож ли фрагмент на ссылку: известная схема/www/t.me или «голый» домен."""
    return _is_known_scheme(fragment) or is_bare_url(fragment)


def _url_entity_span(text: Optional[str], e: Any) -> Optional[tuple[int, int]]:
    """Python-диапазон entity url (UTF-16 offset/length → индексы text), если
    entity валидна и её фрагмент похож на ссылку; иначе None."""
    span = _utf16_span(text, getattr(e, "offset", None), getattr(e, "length", None))
    if not span or not text:
        return None
    fragment = strip_url_punctuation(text[span[0]:span[1]])
    if not fragment or not _looks_like_url(fragment):
        return None
    return span


def url_entity_fragment(e: Any, text: Optional[str]) -> str:
    """URL из entity `url`: UTF-16-срез text по offset/length, только если он
    похож на ссылку. Пустая/невалидная entity или фрагмент-не-ссылка → ""."""
    offset = getattr(e, "offset", None)
    length = getattr(e, "length", None)
    fragment = strip_url_punctuation(utf16_slice(text, offset, length))
    if not fragment:
        return ""
    if _looks_like_url(fragment):
        return fragment
    return ""


def _partial_entity_spans(entities: Iterable[Any], text: Optional[str], text_spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Диапазоны entity url, которые не должны давать отдельную ссылку:
    entity лежит внутри диапазона уже обнаруженного текстовым детектором URL
    и её фрагмент является частью этого URL (нормализованные формы совпадают
    или фрагмент — префикс, например «bit.ly/» внутри «bit.ly/abc»).
    Полные entity, совпадающие с текстовым URL, и самостоятельные entity
    (в т.ч. на подстроку, не являющуюся частью URL — entity.url с другим
    значением) сюда не попадают (их учитывает обычная дедупликация)."""
    spans: list[tuple[int, int]] = []
    for e in entities or ():
        if getattr(e, "type", None) != "url":
            continue
        span = _url_entity_span(text, e)
        if span is None or not text:
            continue
        frag = normalise_url(strip_url_punctuation(text[span[0]:span[1]]))
        if not frag:
            continue
        for ts, te in text_spans:
            if not (ts <= span[0] and span[1] <= te):
                continue
            full = normalise_url(strip_url_punctuation(text[ts:te]))
            if full == frag:
                # полная entity совпадает с текстовым URL — отбрасывается обычной
                # дедупликацией по normalise_url; сюда не относим
                continue
            # неполный фрагмент внутри URL (включая совпадение после нормализации)
            if full and (full.startswith(frag) or frag in full):
                spans.append(span)
                break
    return spans


def _text_url_spans(text: Optional[str]) -> list[tuple[int, int]]:
    """Диапазоны ссылок, обнаруженных текстовым детектором (без invalid_scheme)."""
    if not text:
        return []
    return [(s, e) for s, e, _raw, kind, _scheme in scan_text_urls(text) if kind != "invalid_scheme"]


def text_link_url(e: Any) -> str:
    """URL из entity `text_link` (entity.url): пустой/неподдерживаемая схема → "".
    Поддерживаются http(s)://, hxxp(s)://, tg://, «голый» домен/www/t.me.
    mailto:, javascript:, data:, ftp: и прочие схемы → "" (не веб-ссылка, в suspicious не идут)."""
    u = getattr(e, "url", None)
    raw = str(u).strip() if u else ""
    if not raw:
        return ""
    cleaned = strip_url_punctuation(raw)
    if not cleaned:
        return ""
    scheme = _scheme_of(cleaned)
    if scheme in URL_SCHEMES or scheme in OBFUSCATED_SCHEMES or scheme in TELEGRAM_SCHEMES:
        return cleaned
    if scheme:
        return ""
    lower = cleaned.lower()
    if lower.startswith("www.") or re.match(r"(?:t|telegram)\.me/", lower):
        return cleaned
    if is_bare_url(cleaned):
        return cleaned
    return ""


def find_entity_urls(
    entities: Iterable[Any],
    text: Optional[str],
    *,
    exclude_spans: Iterable[tuple[int, int]] = (),
) -> list[str]:
    """URL из entity: type="url" (UTF-16 offset/length) и type="text_link" (entity.url).

    exclude_spans — диапазоны entity url (см. _partial_entity_spans), которые
    являются частью уже обнаруженного текстовым детектором URL и не должны
    давать отдельную ссылку (Stage 6.4.1)."""
    excluded = list(exclude_spans)
    urls: list[str] = []
    for e in entities or ():
        etype = getattr(e, "type", None)
        if etype == "url":
            if excluded:
                span = _url_entity_span(text, e)
                if span is not None and span in excluded:
                    continue
            u = url_entity_fragment(e, text)
            if u:
                urls.append(u)
        elif etype == "text_link":
            u = text_link_url(e)
            if u:
                urls.append(u)
    return urls


# ---------------------------------------------------------------------------
# Хост и классификация

def link_host(url: str) -> Optional[str]:
    """Единый хост ссылки (messages и moderation): нижний регистр, без схемы/пути/query/
    fragment, без www., без @-обфускации, ≤120 символов. None если не разобрать."""
    raw = (url or "").strip()
    if not raw:
        return None
    candidate = raw if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw) else "http://" + raw.lstrip("/")
    try:
        host = urlparse(candidate).hostname or ""
    except ValueError:
        return None
    if not host:
        return None
    norm = host.lower().strip(".").removeprefix("www.")
    return norm[:120] or None


def host_of(url: str) -> str:
    """Хост URL для проверок домена (как и прежде: при @ в authority возвращает host@)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    h = link_host(raw)
    if h is None:
        return ""
    try:
        if "@" in raw.split("://", 1)[-1].split("/", 1)[0]:
            return h + "@"  # @-обфускация: user@host → маркер для classify_host
    except ValueError:
        pass
    return h


def classify_host(host: str) -> tuple[bool, str]:
    """Проверяет домен по списку подозрительных. Возвращает (подозрительный, причина)."""
    h = (host or "").lower().strip(".")
    if not h:
        return False, ""
    if "@" in h:
        return True, "@-обфускация"
    host_no_www = h.removeprefix("www.")
    for domain in SUSPICIOUS_DOMAINS:
        if host_no_www == domain or host_no_www.endswith("." + domain):
            return True, f"домен {domain}"
    # Зоны: по TLD хоста (любая глубина поддоменов: a.b.example.xyz, foo.bar.baz.top)
    tld = "." + host_no_www.rsplit(".", 1)[-1] if "." in host_no_www else ""
    if tld and tld in SUSPICIOUS_ZONES:
        if not (tld in _SHORT_COMMON_TLDS and host_no_www in _COMMON_DOMAINS):
            return True, f"зона {tld}"
    for marker in SUSPICIOUS_HOST_MARKERS:
        if marker in h:
            return True, f"маркер {marker}"
    # много меток/дефисов (типично для фишинг-доменов)
    if h.count("-") >= 5 or h.count(".") >= 4:
        return True, "много меток/дефисов в домене"
    return False, ""


# ---------------------------------------------------------------------------
# Публичные функции (совместимость)

def extract_urls(text: Optional[str], entities: Iterable[Any] = ()) -> list[str]:
    """URL из текста и entity (url, text_link): хвостовая пунктуация срезается,
    дедупликация по normalise_url, технические строки нестандартных схем не входят
    (кроме tg:// и hxxp(s):// — они остаются в списке со своей исходной формой).

    Stage 6.4.1: entity url, являющаяся частью уже найденного текстом URL
    (неполный фрагмент внутри его диапазона), отдельную ссылку не добавляет."""
    text_spans = _text_url_spans(text)
    urls: list[str] = []
    if text:
        for _s, _e, raw, kind, _scheme in scan_text_urls(text):
            if kind == "invalid_scheme":
                continue
            u = strip_url_punctuation(raw)
            if u:
                urls.append(u)
    entities = list(entities or ())
    partial = _partial_entity_spans(entities, text, text_spans)
    urls.extend(find_entity_urls(entities, text, exclude_spans=partial))
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        key = normalise_url(u)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(strip_url_punctuation(u))
    return out


def analyze_links(text: Optional[str], entities: Iterable[Any] = ()) -> list[LinkRecord]:
    result: list[LinkRecord] = []
    for url in extract_urls(text, entities):
        scheme = _scheme_of(url)
        if scheme in OBFUSCATED_SCHEMES:
            host = link_host(decode_obfuscated_url(url)) or ""
            suspicious, reason = classify_host(host)
            if not suspicious:
                suspicious, reason = True, "обфускация hxxp(s)"
            result.append(LinkRecord(url=url, host=host, suspicious=suspicious, reason=reason))
            continue
        if scheme in TELEGRAM_SCHEMES:
            result.append(LinkRecord(url=url, host="t.me", suspicious=False, reason=""))
            continue
        host = host_of(url)
        suspicious, reason = classify_host(host)
        result.append(LinkRecord(url=url, host=host, suspicious=suspicious, reason=reason))
    return result

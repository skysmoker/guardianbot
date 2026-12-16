# -*- coding: utf-8 -*-
"""Этап 6.4: модульные тесты разбора URL/доменов и признаков сообщения.

Покрывает обязательные сценарии 6.4 (URL без схемы, entity url, text_link,
дедупликация, пунктуация, нестандартные схемы, e-mail/файлы, t.me/at.me,
многоуровневые поддомены зон, hxxp(s), единый link_host) и негативные
(ложноположительные) случаи. Без aiogram/сети/БД — только чистые функции.
Поведение правил движка (links_multi_in_message, links_many_in_message,
links_mass, suspicious_domain, self_promo) проверяется функциональными
тестами стенда (tests/functional/test_url_entities_64.py).
"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace as NS

from app.moderation.links import (
    SUSPICIOUS_ZONES,
    analyze_links,
    classify_host,
    decode_obfuscated_url,
    extract_urls,
    find_entity_urls,
    find_text_urls,
    host_of,
    is_bare_url,
    link_host,
    normalise_url,
    scan_text_urls,
    strip_url_punctuation,
    text_link_url,
    url_entity_fragment,
    utf16_slice,
)
from app.services.messages import URL_RE, extract_features, link_host as messages_link_host


def ent(kind: str, offset: int, length: int, **kw):
    d = {"type": kind, "offset": offset, "length": length}
    d.update(kw)
    return NS(**d)


def msg(text=None, caption=None, entities=None, caption_entities=None, photo=None, video=None, document=None):
    return NS(
        text=text, caption=caption, entities=entities, caption_entities=caption_entities,
        photo=photo, video=video, document=document,
    )


def susp(text, entities=None):
    return [(r.host, r.reason) for r in analyze_links(text, entities or []) if r.suspicious]


class BareUrlTextTest(unittest.TestCase):
    """U1: URL без схемы в тексте и подписях."""

    CASES = [
        # (текст, has_links, link_count, links_hosts, подозрителен ли хост)
        ("example.com", True, 1, "example.com", False),
        ("example.com/page", True, 1, "example.com", False),
        ("www.example.com", True, 1, "example.com", False),
        ("t.me/channel", True, 1, "t.me", False),
        ("telegram.me/channel", True, 1, "telegram.me", False),
        ("vk.com/group", True, 1, "vk.com", False),
        ("bit.ly/example", True, 1, "bit.ly", True),
        ("sub.example.xyz", True, 1, "sub.example.xyz", True),
    ]

    def test_bare_urls_in_text(self):
        for text, has_links, count, host, is_susp in self.CASES:
            with self.subTest(text=text):
                f = extract_features(msg(text=text))
                self.assertEqual(f.has_links, has_links)
                self.assertEqual(f.link_count, count)
                self.assertEqual(f.links_hosts, host)
                got_susp = bool(susp(text))
                self.assertEqual(got_susp, is_susp)

    def test_bare_url_in_photo_caption(self):
        f = extract_features(msg(caption="Смотри bit.ly/abc", photo=[1]))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertTrue(susp("Смотри bit.ly/abc"))

    def test_bare_url_in_video_caption(self):
        f = extract_features(msg(caption="Видео: example.com/page", video=1))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "example.com")
        self.assertFalse(susp("Видео: example.com/page"))

    def test_bare_url_in_document_caption(self):
        f = extract_features(msg(caption="файл spam.top/x.zip", document=1))
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "spam.top")
        self.assertTrue(susp("файл spam.top/x.zip"))

    def test_bare_url_with_trailing_punctuation(self):
        for text in [
            "См. example.com/page.",
            "(www.example.com)!",
            "жми https://bit.ly/abc.",
            "бит: bit.ly/abc;",
            "адрес (vk.com/group)",
            "канал t.me/channel, да",
        ]:
            with self.subTest(text=text):
                urls = extract_urls(text)
                self.assertEqual(len(urls), 1, urls)
                self.assertFalse(urls[0].endswith((".", ";", "!", ")", ",")), urls)
                f = extract_features(msg(text=text))
                self.assertEqual(f.link_count, 1)

    def test_standalone_hosts_are_links(self):
        for text, host in [("example.com", "example.com"), ("bit.ly", "bit.ly"), ("ok.ru", "ok.ru"),
                           ("vk.com", "vk.com"), ("github.com", "github.com"), ("spam.top", "spam.top")]:
            with self.subTest(text=text):
                self.assertTrue(is_bare_url(text))
                f = extract_features(msg(text=text))
                self.assertTrue(f.has_links)
                self.assertEqual(f.links_hosts, host)

    def test_not_any_dotted_string(self):
        for text in ["10.5", "3.14", "1.2.3.4", "version 1.2.3.4", "см. рис. 3.2",
                     "т.е.", "т.е. это конец.", "т.д. и т.п.", "e.g.", "e.g. test", "И.О. Иванов",
                     "readme.md", "script.py", "картинка.png", "фото.jpg", "архив.zip",
                     "видео.mp4", "doc.pdf", "c:\\Users\\me\\file.txt", "/usr/local/bin/python",
                     "test@example.com", "супер@example.com", "user.name@mail.example.org",
                     "привет@site.ru", "foo@bar.ru"]:
            with self.subTest(text=text):
                f = extract_features(msg(text=text))
                self.assertFalse(f.has_links, text)
                self.assertEqual(f.link_count, 0, text)
                self.assertEqual(extract_urls(text), [], text)

    def test_negative_does_not_hide_real_link(self):
        text = "Пиши на test@example.com или заходи bit.ly/abc"
        f = extract_features(msg(text=text))
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertTrue(susp(text))

    def test_domain_boundaries(self):
        # e-mail с доменом слева/справа и домен вплотную к тексту не должны ломаться
        for text, expected in [
            ("test@bit.ly", []),
            ("bit.ly@evil.com", []),
            ("foo@bar@baz.com", []),
            ("test.example.com@evil.com", []),
            ("почта: test@example.com, а ссылка bit.ly/abc", ["bit.ly/abc"]),
            ("at.me/x", ["at.me/x"]),
            ("foo.t.me/x", ["foo.t.me/x"]),
        ]:
            with self.subTest(text=text):
                self.assertEqual(extract_urls(text), expected)

    def test_scheme_urls_unchanged(self):
        for text, host in [
            ("https://example.com", "example.com"),
            ("http://example.com", "example.com"),
            ("www.example.com", "example.com"),
            ("https://t.me/mychannel", "t.me"),
            ("https://bit.ly/abc?x=1", "bit.ly"),
        ]:
            with self.subTest(text=text):
                f = extract_features(msg(text=text))
                self.assertEqual(f.link_count, 1)
                self.assertEqual(f.links_hosts, host)

    def test_url_with_port_and_query(self):
        for text, host, kind in [
            ("example.com:8080/x", "example.com", "bare"),
            ("https://example.com:8443/a?b=1#c", "example.com", "scheme"),
            ("t.me/channel?start=1", "t.me", "tme"),
            ("bit.ly/abc?utm=1", "bit.ly", "bare"),
        ]:
            with self.subTest(text=text):
                f = extract_features(msg(text=text))
                self.assertEqual(f.link_count, 1)
                self.assertEqual(f.links_hosts, host)
                urls = extract_urls(text)
                self.assertEqual(len(urls), 1)
                if kind == "scheme":
                    self.assertEqual(urls[0], text)  # схема/порт/query сохранены
                elif kind == "bare":
                    self.assertEqual(urls[0], text)  # голый URL с портом/query сохранён
                else:
                    self.assertEqual(urls[0], "t.me/channel?start=1")
                self.assertEqual([r.host for r in analyze_links(text)], [host])
        # ссылка с явной схемой сохраняет порт; без схемы порт тоже ловится, хост — без порта
        self.assertEqual(extract_urls("https://example.com:8443/a?b=1#c"), ["https://example.com:8443/a?b=1#c"])
        self.assertEqual(extract_urls("example.com:8080/x"), ["example.com:8080/x"])
        self.assertEqual(link_host("example.com:8080/x"), "example.com")

    def test_multiple_bare_links_in_one_message(self):
        text = "bit.ly/a и example.com/page и t.me/channel"
        f = extract_features(msg(text=text))
        self.assertEqual(f.link_count, 3)
        self.assertEqual(f.links_hosts, "bit.ly,example.com,t.me")


class EntityUrlTest(unittest.TestCase):
    """U2: entity url (срез offset/length) и text_link."""

    def test_url_entity_without_scheme(self):
        t = "bit.ly/abc"
        e = [ent("url", 0, len(t))]
        f = extract_features(msg(text=t, entities=e))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertEqual(extract_urls(t, e), ["bit.ly/abc"])
        self.assertTrue(susp(t, e))

    def test_url_entity_with_scheme(self):
        t = "see https://example.com/page here"
        e = [ent("url", 4, len("https://example.com/page"))]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(f.link_count, 1)  # не задваивается с текстом
        self.assertEqual(f.links_hosts, "example.com")
        self.assertEqual(extract_urls(t, e), ["https://example.com/page"])

    def test_multiple_url_entities(self):
        links = ["bit.ly/1", "spam.top/2", "evil.xyz/3", "ok.com/4", "shorturl.at/5"]
        t = " ".join(links)
        e, pos = [], 0
        for ln in links:
            e.append(ent("url", pos, len(ln)))
            pos += len(ln) + 1
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(f.link_count, 5)
        self.assertEqual(f.links_hosts, "bit.ly,spam.top,evil.xyz,ok.com,shorturl.at")
        self.assertEqual(extract_urls(t, e), links)
        self.assertEqual(len(susp(t, e)), 4)

    def test_caption_entities(self):
        cap = "Ссылка: bit.ly/abc"
        ce = [ent("url", 8, len("bit.ly/abc"))]
        f = extract_features(msg(caption=cap, caption_entities=ce, photo=[1]))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertEqual(extract_urls(cap, ce), ["bit.ly/abc"])
        # без caption_entities текст всё равно ловится (U1)
        f2 = extract_features(msg(caption=cap, photo=[1]))
        self.assertEqual(f2.link_count, 1)

    def test_mix_url_entity_text_link_and_plain_url(self):
        t = "bit.ly/a и https://b.com/x и ссылка"
        e = [ent("url", 0, len("bit.ly/a")), ent("url", 11, len("https://b.com/x")),
             ent("text_link", 30, len("ссылка"), url="https://c.com/y")]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(f.link_count, 3)
        self.assertEqual(f.links_hosts, "bit.ly,b.com,c.com")
        self.assertEqual(extract_urls(t, e), ["bit.ly/a", "https://b.com/x", "https://c.com/y"])

    def test_url_entity_bad_bounds(self):
        for bad in [ent("url", 50, 5), ent("url", -1, 5), ent("url", 0, 0), ent("url", True, 5),
                    ent("url", 0, False), ent("url", 0, 10**6)]:
            with self.subTest(bad=bad):
                t = "привет"
                f = extract_features(msg(text=t, entities=[bad]))
                self.assertFalse(f.has_links)
                self.assertEqual(f.link_count, 0)
                self.assertEqual(url_entity_fragment(bad, t), "")

    def test_url_entity_non_url_fragment_ignored(self):
        t = "readme.md"
        f = extract_features(msg(text=t, entities=[ent("url", 0, len(t))]))
        self.assertFalse(f.has_links)
        self.assertEqual(f.link_count, 0)
        self.assertEqual(find_entity_urls([ent("url", 0, len(t))], t), [])

    def test_url_entity_partial_overlap_not_counted_twice(self):
        # Stage 6.4.1: полный URL из текста + entity url с укороченным диапазоном
        # (фрагмент — часть уже найденного URL) → одна ссылка, не две.
        t = "bit.ly/abc"
        e = [ent("url", 0, len(t))]
        self.assertEqual(extract_urls(t, e), ["bit.ly/abc"])
        e2 = [ent("url", 0, 7)]  # «bit.ly/»
        self.assertEqual(extract_urls(t, e2), ["bit.ly/abc"])
        f = extract_features(msg(text=t, entities=e2))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        # со схемой: полный URL в тексте + entity на часть «https://bit.ly/abc»
        t3 = "Смотри https://bit.ly/abc"
        e3 = [ent("url", 7, 12)]  # «https://bit.»
        self.assertEqual(extract_urls(t3, e3), ["https://bit.ly/abc"])
        f3 = extract_features(msg(text=t3, entities=e3))
        self.assertEqual(f3.link_count, 1)
        self.assertEqual(f3.links_hosts, "bit.ly")
        self.assertEqual(len(susp(t3, e3)), 1)


class TextLinkTest(unittest.TestCase):
    """U2/U4/U5: text_link (entity.url) и нестандартные схемы."""

    def test_text_link_supported(self):
        for url, host in [
            ("https://bit.ly/abc", "bit.ly"),
            ("http://example.com/x", "example.com"),
            ("bit.ly/abc", "bit.ly"),
            ("www.example.com", "example.com"),
            ("t.me/channel", "t.me"),
            ("https://example.com/page.", "example.com"),
        ]:
            with self.subTest(url=url):
                tl = [ent("text_link", 0, 5, url=url)]
                self.assertTrue(text_link_url(tl[0]))
                self.assertEqual(extract_urls("заходи сюда", tl), [strip_url_punctuation(url)])
                f = extract_features(msg(text="заходи сюда", entities=tl))
                self.assertTrue(f.has_links)
                self.assertEqual(f.link_count, 1)
                self.assertEqual(f.links_hosts, host)
                self.assertTrue(analyze_links("заходи сюда", tl)[0].host)

    def test_text_link_invalid_urls_not_suspicious(self):
        for url in ["", "   ", "javascript:alert(1)", "mailto:a@b.com", "data:text/html,<b>x</b>",
                    "ftp://example.com/x", "not a url"]:
            with self.subTest(url=url):
                tl = [ent("text_link", 0, 5, url=url)]
                self.assertEqual(text_link_url(tl[0]), "", url)
                self.assertEqual(find_entity_urls(tl, "заходи сюда"), [], url)
                self.assertEqual(extract_urls("заходи сюда", tl), [], url)
                self.assertFalse(any(r.suspicious for r in analyze_links("заходи сюда", tl)), url)
                f = extract_features(msg(text="заходи сюда", entities=tl))
                self.assertFalse(any(h.endswith("@") or h in ("javascript", "b.com", "resolve")
                                     for h in (f.links_hosts or "").split(",")), url)
        # «https://» — пустой хост: не даёт хост и не подозрителен (но остаётся в списке как есть)
        tl = [ent("text_link", 0, 5, url="https://")]
        self.assertFalse(any(r.suspicious for r in analyze_links("заходи сюда", tl)))
        self.assertEqual(analyze_links("заходи сюда", tl)[0].host, "")
        # tg:// — валидный Telegram deep link (см. отдельный тест), не «невалидная» схема

    def test_text_link_empty_url_means_no_links(self):
        f = extract_features(msg(text="заходи сюда", entities=[ent("text_link", 0, 5, url="")]))
        self.assertFalse(f.has_links)
        self.assertEqual(f.link_count, 0)
        self.assertEqual(f.links_hosts or "", "")

    def test_text_link_tg_deeplink_not_suspicious(self):
        # tg:// — Telegram deep link: сохраняется как tg://, но не становится
        # подозрительным (нет технической строки в suspicious_domain) и не
        # отбрасывается как значимый Telegram-линк.
        text = "открой tg://resolve?domain=somechat"
        recs = analyze_links(text)
        self.assertEqual([(r.url, r.host, r.suspicious) for r in recs],
                         [("tg://resolve?domain=somechat", "t.me", False)])
        f = extract_features(msg(text=text))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "t.me")
        self.assertFalse(susp(text))
        # text_link с tg:// тоже сохраняется как ссылка на t.me, не подозрительная
        tl = [ent("text_link", 0, 6, url="tg://resolve?domain=somechat")]
        self.assertEqual(text_link_url(tl[0]), "tg://resolve?domain=somechat")
        self.assertEqual([(r.host, r.suspicious) for r in analyze_links("открой", tl)], [("t.me", False)])
        self.assertFalse(any(r.suspicious for r in analyze_links("открой", tl)))

    def test_invalid_schemes_in_text(self):
        for text in ["javascript:alert(1)", "mailto:a@b.com", "data:text/html,<b>x</b>",
                     "ftp://example.com/x", "file:///etc/passwd", "vbscript:msgbox(1)"]:
            with self.subTest(text=text):
                f = extract_features(msg(text=text))
                self.assertFalse(f.has_links, text)
                self.assertEqual(f.link_count, 0, text)
                self.assertEqual(extract_urls(text), [], text)
                self.assertFalse(any(r.suspicious for r in analyze_links(text)), text)
                self.assertFalse(susp(text), text)

    def test_email_and_other_schemes_not_in_hosts(self):
        for text in ["mailto:a@b.com", "javascript:alert(1)", "data:text/html,<b>x</b>"]:
            f = extract_features(msg(text=text))
            hosts = (f.links_hosts or "").split(",") if f.links_hosts else []
            self.assertNotIn("b.com@", hosts, text)
            self.assertNotIn("b.com", hosts, text)
            self.assertNotIn("javascript", hosts, text)

    def test_text_link_kept_alongside_text_links(self):
        # text_link + обычная ссылка из текста: обе учитываются
        t = "жми https://a.com/x и сюда"
        tl = [ent("text_link", t.index("сюда"), 4, url="https://b.com/y")]
        f = extract_features(msg(text=t, entities=tl))
        self.assertEqual(f.link_count, 2)
        self.assertEqual(f.links_hosts, "a.com,b.com")


class DedupPunctuationTest(unittest.TestCase):
    """U3: единая очистка пунктуации и дедупликация."""

    def test_strip_url_punctuation(self):
        for raw, clean in [
            ("https://bit.ly/abc.", "https://bit.ly/abc"),
            ("https://bit.ly/abc,", "https://bit.ly/abc"),
            ("https://bit.ly/abc;", "https://bit.ly/abc"),
            ("https://bit.ly/abc!", "https://bit.ly/abc"),
            ("https://bit.ly/abc?", "https://bit.ly/abc"),
            ("(https://bit.ly/abc)", "(https://bit.ly/abc"),
            ("https://bit.ly/abc)", "https://bit.ly/abc"),
            ("«https://bit.ly/abc»", "«https://bit.ly/abc"),
            ("https://bit.ly/abc\"", "https://bit.ly/abc"),
            ("https://bit.ly/abc'", "https://bit.ly/abc"),
            ("  https://bit.ly/abc.  ", "https://bit.ly/abc"),
            ("", ""),
            (None, ""),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(strip_url_punctuation(raw), clean)

    def test_text_and_entity_punctuation_dedup(self):
        t = "Подписывайся https://bit.ly/abc."
        tl = [ent("text_link", t.index("https://bit.ly/abc."), len("https://bit.ly/abc."), url="https://bit.ly/abc")]
        self.assertEqual(extract_urls(t, tl), ["https://bit.ly/abc"])
        f = extract_features(msg(text=t, entities=tl))
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        # и обратный случай: точка в text_link, без точки в тексте
        tl2 = [ent("text_link", 12, len("https://bit.ly/abc."), url="https://bit.ly/abc.")]
        self.assertEqual(extract_urls(t, tl2), ["https://bit.ly/abc"])
        # entity url со срезом с точкой в конце
        t3 = "https://bit.ly/abc."
        e3 = [ent("url", 0, len(t3))]
        self.assertEqual(extract_urls(t3, e3), ["https://bit.ly/abc"])

    def test_dedup_text_and_entity_same_url(self):
        t = "https://bit.ly/abc"
        f = extract_features(msg(text=t, entities=[ent("url", 0, len(t))]))
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertEqual(extract_urls(t, [ent("url", 0, len(t))]), ["https://bit.ly/abc"])

    def test_dedup_case_insensitive_authority(self):
        t = "https://BIT.LY/abc https://bit.ly/abc"
        f = extract_features(msg(text=t))
        self.assertEqual(f.link_count, 1)
        # первое вхождение сохраняется как есть (регистр пути/authority), сравниваются нормализованные
        self.assertEqual(len(extract_urls(t)), 1)
        self.assertEqual(extract_urls(t)[0].lower(), "https://bit.ly/abc")
        self.assertEqual(normalise_url("HTTPS://Bit.LY/Abc."), normalise_url("https://bit.ly/Abc"))
        self.assertEqual(normalise_url("HTTPS://Bit.LY/Abc."), "https://bit.ly/Abc")

    def test_dedup_does_not_merge_path_case_or_www(self):
        t = "https://bit.ly/Abc https://bit.ly/abc https://www.bit.ly/abc"
        self.assertEqual(extract_features(msg(text=t)).link_count, 3)
        self.assertEqual(normalise_url("https://bit.ly/abc"), "https://bit.ly/abc")
        self.assertEqual(normalise_url("https://www.bit.ly/abc"), "https://www.bit.ly/abc")

    def test_dedup_bare_and_entity(self):
        t = "bit.ly/abc"
        e = [ent("url", 0, len(t)), ent("url", 0, len(t))]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(f.link_count, 1)
        self.assertEqual(extract_urls(t, e), ["bit.ly/abc"])

    def test_messages_and_links_use_same_cleanup(self):
        # messages.link_host — тонкая обёртка над moderation.link_host (U6): одинаковый результат
        from app.moderation import links as links_mod
        self.assertEqual(links_mod.link_host.__module__, "app.moderation.links")
        for raw in ["www.site.ru/page?q=1", "HTTPS://WWW.SITE.RU/x", "t.me/x", "user@bit.ly/y"]:
            self.assertEqual(messages_link_host(raw), link_host(raw))
        # URL_RE отражает hxxps и границу t.me
        self.assertTrue(URL_RE.search("hxxps://bit.ly/x"))
        self.assertFalse(URL_RE.search("at.me/x"))


class HostAndZonesTest(unittest.TestCase):
    """U6/U7/U9: единый link_host, t.me boundary, многоуровневые поддомены зон."""

    def test_link_host_unified(self):
        cases = [
            ("www.site.ru/page?q=1", "site.ru"),
            ("https://www.example.com/x", "example.com"),
            ("WWW.Example.COM/x", "example.com"),
            ("https://user@bit.ly/x", "bit.ly"),
            ("https://user:pass@bit.ly/x", "bit.ly"),
            ("t.me/channel", "t.me"),
            ("example.com/page", "example.com"),
            ("", None),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(link_host(raw), expected)
                self.assertEqual(messages_link_host(raw), expected)
        # длина хоста ограничена 120 символами
        long_host = "a" * 130 + ".com"
        self.assertEqual(len(link_host(long_host)), 120)

    def test_host_of_www_and_at(self):
        self.assertEqual(host_of("https://www.example.com/x"), "example.com")
        self.assertEqual(host_of("www.example.com"), "example.com")
        self.assertEqual(host_of("https://bit.ly/x"), "bit.ly")
        self.assertEqual(host_of("https://user@bit.ly/x"), "bit.ly@")
        self.assertEqual(classify_host(host_of("https://user@bit.ly/x")), (True, "@-обфускация"))

    def test_tme_boundary(self):
        self.assertEqual(extract_urls("t.me/mychannel"), ["t.me/mychannel"])
        self.assertEqual(extract_features(msg(text="t.me/mychannel")).links_hosts, "t.me")
        # at.me — самостоятельный домен, не t.me
        self.assertEqual(extract_features(msg(text="at.me/x")).links_hosts, "at.me")
        self.assertEqual(extract_urls("at.me/x"), ["at.me/x"])
        # foo.t.me/x — поддомен t.me, не «t.me/»
        self.assertEqual(extract_features(msg(text="foo.t.me/x")).links_hosts, "foo.t.me")
        self.assertEqual(extract_urls("foo.t.me/x"), ["foo.t.me/x"])
        # «at.me» как часть слова «чат» не даёт лишних ссылок: чат не латиница
        self.assertEqual(extract_urls("чат чат"), [])
        # https://t.me/ работает
        self.assertEqual(extract_urls("https://t.me/mychannel"), ["https://t.me/mychannel"])
        # «Смотриt.me/x» не t.me (lookbehind), а «Смотри t.me/x» — да
        self.assertEqual(extract_urls("Смотри t.me/x"), ["t.me/x"])

    def test_multilevel_zone_subdomains(self):
        for host in ["a.b.example.xyz", "foo.bar.baz.top", "sub.example.xyz", "a.b.c.d.top",
                     "x.y.z.zip", "q.w.e.mov", "deep.sub.icu", "evil.tk"]:
            with self.subTest(host=host):
                ok, reason = classify_host(host)
                self.assertTrue(ok, host)
                self.assertIn("зона", reason)
        for host in ["a.b.example.xyz", "foo.bar.baz.top", "sub.example.xyz"]:
            with self.subTest(host=host):
                self.assertTrue(susp(host))
                self.assertTrue(susp("https://" + host + "/x"))
                self.assertTrue(susp("www." + host + "/x"))

    def test_zone_list_not_expanded(self):
        self.assertEqual(set(SUSPICIOUS_ZONES), {
            ".zip", ".mov", ".top", ".xyz", ".tk", ".ml", ".ga", ".cf", ".gq", ".click", ".loan",
            ".buzz", ".rest", ".rup", ".icu", ".cyou", ".sbs", ".pw",
        })
        # обычные зоны не подозрительны
        for host in ["github.com", "habr.com", "example.com", "yandex.ru", "ok.ru", "vk.com",
                     "sub.example.com", "a.b.example.org", "deep.github.io"]:
            with self.subTest(host=host):
                self.assertEqual(classify_host(host), (False, ""))

    def test_short_common_zone_exemption_preserved(self):
        # .rest/.loan/.link в списке зон: одиночный «домен.rest» флагуется как зона,
        # а известные домены из _COMMON_DOMAINS не флагуются (исключение сохранено)
        self.assertEqual(classify_host("example.rest"), (True, "зона .rest"))
        self.assertEqual(classify_host("example.loan"), (True, "зона .loan"))
        # поддомен в такой зоне по-прежнему подозрителен (зона определяется по TLD)
        self.assertTrue(classify_host("a.b.example.rest")[0])
        self.assertTrue(classify_host("spam.loan")[0])
        # _COMMON_DOMAINS: ok.ru/vk.com и т.п. — не подозрительны
        for host in ["ok.ru", "vk.com", "yandex.ru", "google.com", "youtube.com", "github.com", "habr.com"]:
            self.assertEqual(classify_host(host), (False, ""), host)
        # www.-версия известного домена тоже не флагуется
        self.assertEqual(classify_host("www.vk.com"), (False, ""))

    def test_zone_subdomains_in_text(self):
        f = extract_features(msg(text="https://a.b.example.xyz/x"))
        self.assertEqual(f.links_hosts, "a.b.example.xyz")
        self.assertTrue(susp("https://a.b.example.xyz/x"))
        f = extract_features(msg(text="foo.bar.baz.top/path"))
        self.assertEqual(f.links_hosts, "foo.bar.baz.top")
        self.assertTrue(susp("foo.bar.baz.top/path"))


class ObfuscatedTest(unittest.TestCase):
    """U8: hxxps/hxxp — обнаруживаются, но не конвертируются в обычные URL."""

    def test_detect_and_keep_obfuscated(self):
        for text in ["hxxps://bit.ly/x", "hxxp://example.com", "HXXPS://Bit.LY/x",
                     "заходи hxxps://bit.ly/x"]:
            with self.subTest(text=text):
                f = extract_features(msg(text=text))
                self.assertTrue(f.has_links, text)
                self.assertEqual(f.link_count, 1, text)
                urls = extract_urls(text)
                self.assertEqual(len(urls), 1, urls)
                self.assertTrue(urls[0].lower().startswith(("hxxp://", "hxxps://")), urls)
                self.assertEqual(f.links_hosts, "bit.ly" if "bit.ly" in text.lower() else "example.com")
                self.assertTrue(susp(text), text)

    def test_hxxp_on_normal_domain_is_suspicious_by_obfuscation(self):
        self.assertEqual(susp("hxxp://example.com"), [("example.com", "обфускация hxxp(s)")])
        self.assertEqual(susp("https://example.com"), [])
        self.assertEqual(susp("hxxps://bit.ly/x"), [("bit.ly", "домен bit.ly")])
        self.assertEqual(susp("hxxps://spam.top/x"), [("spam.top", "зона .top")])

    def test_decode_only_for_host_analysis(self):
        self.assertEqual(decode_obfuscated_url("hxxps://bit.ly/x"), "https://bit.ly/x")
        self.assertEqual(decode_obfuscated_url("hxxp://example.com"), "http://example.com")
        self.assertEqual(decode_obfuscated_url("https://example.com"), "")
        self.assertEqual(decode_obfuscated_url(""), "")
        # исходная строка в extract_urls не декодируется
        self.assertEqual(extract_urls("hxxps://bit.ly/x"), ["hxxps://bit.ly/x"])

    def test_hxxps_in_text_link(self):
        tl = [ent("text_link", 0, 5, url="hxxps://bit.ly/x")]
        self.assertEqual(text_link_url(tl[0]), "hxxps://bit.ly/x")
        recs = analyze_links("заходи сюда", tl)
        self.assertEqual([(r.url, r.host, r.suspicious) for r in recs],
                         [("hxxps://bit.ly/x", "bit.ly", True)])

    def test_hxxps_not_counted_as_normal_url_dedup(self):
        t = "https://bit.ly/x hxxps://bit.ly/x"
        f = extract_features(msg(text=t))
        self.assertEqual(f.link_count, 2)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertEqual(extract_urls(t), ["https://bit.ly/x", "hxxps://bit.ly/x"])


def utf16_off(text: str, sub: str, start: int = 0) -> int:
    """UTF-16 code unit offset подстроки sub в text (как передаёт Telegram)."""
    i = text.index(sub, start)
    return len(text[:i].encode("utf-16-le")) // 2


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class Utf16OffsetsTest(unittest.TestCase):
    """Stage 6.4.1: offset/length Telegram entity url — UTF-16 code units."""

    def test_utf16_slice_basic(self):
        self.assertEqual(utf16_slice("bit.ly/abc", 0, 10), "bit.ly/abc")
        self.assertEqual(utf16_slice("Привет bit.ly/abc", 7, 10), "bit.ly/abc")
        self.assertEqual(utf16_slice("😀 bit.ly/abc", 3, 10), "bit.ly/abc")
        self.assertEqual(utf16_slice("😀🔥 bit.ly/abc", 5, 10), "bit.ly/abc")
        self.assertEqual(utf16_slice("Привет 😀😀 смотри bit.ly/abc", 19, 10), "bit.ly/abc")
        self.assertEqual(utf16_slice("😀", 0, 2), "😀")
        self.assertEqual(utf16_slice("😀", 0, 1), "😀")  # полная суррогатная пара не режется
        # комбинированные символы: «e» + U+0301 = 2 code units (как в UTF-16, так и в UTF-32)
        self.assertEqual(utf16_slice("e\u0301 bit.ly/abc", 3, 10), "bit.ly/abc")
        self.assertEqual(utf16_slice("e\u0301", 0, 1), "e")
        self.assertEqual(utf16_slice("e\u0301", 1, 1), "\u0301")

    def test_utf16_slice_bad_values_no_exception(self):
        t = "😀 bit.ly/abc"
        for off, ln in [
            (50, 5), (15, 1), (20, 5), (-1, 5), (0, 0), (0, -3), (True, 5), (0, True),
            (0, False), (None, 5), ("0", 5), (0, None), (2**40, 1), (2, True),
        ]:
            with self.subTest(off=off, length=ln):
                self.assertEqual(utf16_slice(t, off, ln), "")
        self.assertEqual(utf16_slice(None, 0, 1), "")
        self.assertEqual(utf16_slice("", 0, 1), "")
        # извлечение полного URL после эмодзи (без обрезки)
        self.assertEqual(utf16_slice(t, 3, 10), "bit.ly/abc")
        # длинный length за конец строки: без исключения, обрезается по концу строки
        self.assertEqual(utf16_slice(t, 3, 10**9), "bit.ly/abc")
        # offset внутри суррогатной пары (offset=1): без исключения; границы
        # расширяются до целого символа эмодзи (без «половинок» суррогата)
        self.assertEqual(utf16_slice(t, 1, 1), "😀")
        self.assertEqual(utf16_slice(t, 1, 2), "😀 ")
        self.assertEqual(utf16_slice(t, 0, 1), "😀")

    def _check_url(self, text, sub, *, caption=False, expected_host="bit.ly"):
        off = utf16_off(text, sub)
        ln = utf16_len(sub)
        e = [ent("url", off, ln)]
        urls = extract_urls(text, e)
        if caption:
            f = extract_features(msg(caption=text, caption_entities=e, photo=[1]))
        else:
            f = extract_features(msg(text=text, entities=e))
        self.assertEqual(urls, [sub])
        self.assertEqual(f.has_links, True)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, expected_host)
        s = susp(text, e)
        self.assertEqual([h for h, _ in s], [expected_host] if expected_host in ("bit.ly", "spam.top") else [])
        return f

    def test_url_after_plain_text(self):
        self._check_url("Смотри bit.ly/abc", "bit.ly/abc")
        self._check_url("Look bit.ly/abc", "bit.ly/abc")

    def test_url_after_cyrillic(self):
        self._check_url("Привет bit.ly/abc", "bit.ly/abc")
        self._check_url("Пиши: https://bit.ly/abc", "https://bit.ly/abc")

    def test_url_after_one_emoji(self):
        self._check_url("😀 bit.ly/abc", "bit.ly/abc")
        self._check_url("😀 https://bit.ly/abc", "https://bit.ly/abc")

    def test_url_after_several_emoji(self):
        self._check_url("😀🔥🎉 bit.ly/abc", "bit.ly/abc")

    def test_url_after_emoji_and_cyrillic(self):
        self._check_url("Привет 😀😀 смотри bit.ly/abc", "bit.ly/abc")
        self._check_url("Привет😀 bit.ly/abc", "bit.ly/abc")

    def test_url_in_caption_with_utf16_offsets(self):
        self._check_url("Фото 😀 bit.ly/abc", "bit.ly/abc", caption=True)
        self._check_url("Подпись 🎉🎉 https://bit.ly/abc", "https://bit.ly/abc", caption=True)

    def test_multiple_url_entities_with_emoji(self):
        t = "😀 bit.ly/abc и 🔥 spam.top/2"
        e = [ent("url", utf16_off(t, "bit.ly/abc"), utf16_len("bit.ly/abc")),
             ent("url", utf16_off(t, "spam.top/2"), utf16_len("spam.top/2"))]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["bit.ly/abc", "spam.top/2"])
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 2)
        self.assertEqual(f.links_hosts, "bit.ly,spam.top")
        self.assertEqual(sorted(h for h, _ in susp(t, e)), ["bit.ly", "spam.top"])

    def test_url_after_emoji_suspicious_domain_analysis(self):
        t = "🔥😀💥 spam.top/2"
        e = [ent("url", utf16_off(t, "spam.top/2"), utf16_len("spam.top/2"))]
        f = extract_features(msg(text=t, entities=e))
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "spam.top")
        s = susp(t, e)
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0][0], "spam.top")
        self.assertTrue(s[0][1])


class EntityDedupTest(unittest.TestCase):
    """Stage 6.4.1: неполные entity url и дедупликация; отсутствие ложного
    links_multi_in_message (link_count == 1)."""

    def test_full_url_and_full_entity(self):
        t = "Смотри https://bit.ly/abc"
        e = [ent("url", 7, len("https://bit.ly/abc"))]
        urls = extract_urls(t, e)
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(urls, ["https://bit.ly/abc"])
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertEqual(len(susp(t, e)), 1)

    def test_full_url_and_short_entity(self):
        t = "Смотри https://bit.ly/abc"
        for ln in (18, 12, 8, 4):
            with self.subTest(length=ln):
                e = [ent("url", 7, ln)]
                urls = extract_urls(t, e)
                f = extract_features(msg(text=t, entities=e))
                self.assertEqual(urls, ["https://bit.ly/abc"])
                self.assertTrue(f.has_links)
                self.assertEqual(f.link_count, 1)
                self.assertEqual(f.links_hosts, "bit.ly")
                self.assertEqual(len(susp(t, e)), 1)

    def test_bare_url_and_entity(self):
        for t in ["bit.ly/abc", "😀 bit.ly/abc", "🔥🔥 bit.ly/abc"]:
            with self.subTest(text=t):
                off = utf16_off(t, "bit.ly/abc")
                for ln in (10, 7, 3):
                    e = [ent("url", off, ln)]
                    urls = extract_urls(t, e)
                    f = extract_features(msg(text=t, entities=e))
                    self.assertEqual(urls, ["bit.ly/abc"])
                    self.assertTrue(f.has_links)
                    self.assertEqual(f.link_count, 1)
                    self.assertEqual(f.links_hosts, "bit.ly")
                    self.assertEqual(len(susp(t, e)), 1)

    def test_bare_url_short_entity_multi_rule_not_triggered(self):
        # link_count == 1 → правило links_multi_in_message (порог 2) не срабатывает
        t = "bit.ly/abc"
        e = [ent("url", 0, 7)]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(f.link_count, 1)
        self.assertLess(f.link_count, 2)

    def test_multiple_standalone_urls_and_entities(self):
        t = "bit.ly/a и ok.com/x и vk.com/g"
        e = [ent("url", utf16_off(t, "bit.ly/a"), utf16_len("bit.ly/a")),
             ent("url", utf16_off(t, "ok.com/x"), utf16_len("ok.com/x")),
             ent("url", utf16_off(t, "vk.com/g"), utf16_len("vk.com/g"))]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["bit.ly/a", "ok.com/x", "vk.com/g"])
        self.assertEqual(f.link_count, 3)
        self.assertEqual(f.links_hosts, "bit.ly,ok.com,vk.com")
        self.assertEqual([h for h, _ in susp(t, e)], ["bit.ly"])

    def test_two_adjacent_different_urls(self):
        t = "https://bit.ly/abc https://ok.com/x"
        e = [ent("url", 0, 18), ent("url", 19, 15)]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["https://bit.ly/abc", "https://ok.com/x"])
        self.assertEqual(f.link_count, 2)
        self.assertEqual(f.links_hosts, "bit.ly,ok.com")
        self.assertEqual([h for h, _ in susp(t, e)], ["bit.ly"])

    def test_entity_that_is_really_a_separate_url(self):
        # entity на фрагмент, но entity.url указывает на другой адрес (text_link)
        t = "смотри тут"
        e = [ent("text_link", 7, 3, url="https://bit.ly/x"),
             ent("text_link", 7, 3, url="https://ok.com/y")]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["https://bit.ly/x", "https://ok.com/y"])
        self.assertEqual(f.link_count, 2)
        self.assertEqual(f.links_hosts, "bit.ly,ok.com")
        # entity url на подстроку, не являющуюся частью текстового URL,
        # передающая самостоятельный URL (https://example.com/bit.ly/abc + bit.ly/abc)
        t2 = "https://example.com/bit.ly/abc"
        e2 = [ent("url", utf16_off(t2, "bit.ly/abc"), 10)]
        self.assertEqual(extract_urls(t2, e2), ["https://example.com/bit.ly/abc"])
        # а отдельный URL без схемы вне текстового URL-диапазона учитывается
        t3 = "ссылка bit.ly/abc"
        e3 = [ent("url", utf16_off(t3, "bit.ly/abc"), 10)]
        self.assertEqual(extract_urls(t3, e3), ["bit.ly/abc"])
        self.assertEqual(extract_features(msg(text=t3, entities=e3)).link_count, 1)
        # самостоятельная entity на отдельный домен рядом с текстовым URL (не в его диапазоне)
        t4 = "https://ok.com/x spam.top/2"
        e4 = [ent("url", utf16_off(t4, "spam.top/2"), 10)]
        self.assertEqual(extract_urls(t4, e4), ["https://ok.com/x", "spam.top/2"])
        f4 = extract_features(msg(text=t4, entities=e4))
        self.assertEqual(f4.link_count, 2)
        self.assertEqual(f4.links_hosts, "ok.com,spam.top")

    def test_duplicate_entities_of_one_url(self):
        t = "😀 bit.ly/abc"
        off = utf16_off(t, "bit.ly/abc")
        e = [ent("url", off, 10), ent("url", off, 10), ent("url", off, 6)]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["bit.ly/abc"])
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")
        self.assertEqual(len(susp(t, e)), 1)

    def test_entity_only_without_text_url(self):
        # entity url на самостоятельный URL вне текстовых ссылок — учитывается
        t = "жми 😀 bit.ly/abc"
        off = utf16_off(t, "bit.ly/abc")
        e = [ent("url", off, 10)]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["bit.ly/abc"])
        self.assertTrue(f.has_links)
        self.assertEqual(f.link_count, 1)
        self.assertEqual(f.links_hosts, "bit.ly")

    def test_partial_entity_does_not_hide_second_real_url(self):
        t = "😀 https://bit.ly/abc и https://ok.com/x"
        e = [ent("url", utf16_off(t, "https://bit.ly/abc"), 12),  # неполная на 1-й URL
             ent("url", utf16_off(t, "https://ok.com/x"), 15)]
        f = extract_features(msg(text=t, entities=e))
        self.assertEqual(extract_urls(t, e), ["https://bit.ly/abc", "https://ok.com/x"])
        self.assertEqual(f.link_count, 2)
        self.assertEqual(f.links_hosts, "bit.ly,ok.com")


if __name__ == "__main__":
    unittest.main()

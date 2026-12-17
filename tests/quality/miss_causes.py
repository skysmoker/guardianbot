"""Анализ причин пропусков (miss-cause research, P0-C) по отчёту корпуса v4.

Читает report_v4.json (результат eval_v4.py — production-путь стенда, правила не менялись)
и corpus_v4.json, разбирает причины по группам:

  C1 — реклама без ссылок (ad_no_links, ad_series_varied, ad_dm_cta, earnings_finance,
       disguised_ad): какие правила сработали, сколько баллов, какие promo_markers уже
       есть в signals движка, но не дают флага;
  C2 — флуд (flood_short, flood_varied): срабатывает ли flood, на каком сообщении,
       сколько баллов не хватает до medium=8;
  C3 — холодный старт (cold_start_ads): что происходит при паузе > 600 с (near_dup_window),
       какие правила и баллы.

Пишет tests/quality/miss_causes_v4.json и miss_causes_v4.md.
Запуск: python tests/quality/miss_causes.py (без aiogram, только json).
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).with_name("corpus_v4.json").parent
REPORT = HERE / "report_v4.json"
CORPUS = HERE / "corpus_v4.json"
OUT = HERE / "miss_causes_v4.json"

C1_CATS = ("ad_no_links", "ad_series_varied", "ad_dm_cta", "earnings_finance", "disguised_ad")
C2_CATS = ("flood_short", "flood_varied")
C3_CATS = ("cold_start_ads",)


def _promo(m: dict) -> list:
    echo = m.get("signals_echo") or {}
    return echo.get("promo_markers") or (m.get("signals") or {}).get("promo_markers") or []


def _group(rep: dict, cats: tuple[str, ...], *, promo_stats: bool = False) -> dict:
    d: dict = {"categories": {}, "examples": [], "score_histogram": {}, "rule_histogram": {}}
    for cat in cats:
        sc = [s for s in rep["scenarios"] if s["category"] == cat]
        scores = Counter()
        rules = Counter()
        promo_msgs = 0
        msgs = 0
        for s in sc:
            for m in s["per_message"]:
                msgs += 1
                scores[m["risk_score"]] += 1
                if promo_stats and _promo(m):
                    promo_msgs += 1
                for r in m["matched_rules"]:
                    rules[r] += 1
        entry = {
            "scenarios": len(sc),
            "flagged_scenarios": sum(1 for s in sc if s["outcome"] == "hit"),
            "messages": msgs,
            "flagged_messages": sum(s["flagged_messages"] for s in sc),
            "max_score": max((s["max_risk_score"] for s in sc), default=0),
            "score_histogram": dict(sorted(scores.items())),
            "rule_histogram": dict(rules.most_common()),
            "notes": sorted({s["notes"] for s in sc})[:8],
        }
        if promo_stats:
            entry["messages_with_promo_markers"] = promo_msgs
        if cat in C2_CATS:
            fire = Counter(m["n"] for s in sc for m in s["per_message"] if "flood" in m["matched_rules"])
            entry["flood_fired_at_n"] = dict(sorted(fire.items()))
        d["categories"][cat] = entry
        for k, v in scores.items():
            d["score_histogram"][str(k)] = d["score_histogram"].get(str(k), 0) + v
        for k, v in rules.items():
            d["rule_histogram"][k] = d["rule_histogram"].get(k, 0) + v
        for s in sc:
            ex = {
                "id": s["id"], "category": cat, "notes": s["notes"], "outcome": s["outcome"],
                "intervals": s["intervals"], "max_risk_score": s["max_risk_score"],
                "scores": [m["risk_score"] for m in s["per_message"]],
                "rules_by_msg": [m["matched_rules"] for m in s["per_message"]],
            }
            if promo_stats:
                ex["promo_by_msg"] = [_promo(m) for m in s["per_message"]]
            d["examples"].append(ex)
    d["score_histogram"] = dict(sorted(d["score_histogram"].items(), key=lambda kv: int(kv[0])))
    return d


def analyze() -> dict:
    rep = json.loads(REPORT.read_text(encoding="utf-8"))
    out = {
        "c1_ad_without_links": _group(rep, C1_CATS, promo_stats=True),
        "c2_flood": _group(rep, C2_CATS),
        "c3_cold_start": _group(rep, C3_CATS, promo_stats=True),
    }
    flagged = [s for s in rep["scenarios"] if s["outcome"] == "hit"]
    missed = [s for s in rep["scenarios"] if s["outcome"] == "miss"]
    out["cross"] = {
        "flagged_by_category": dict(Counter(s["category"] for s in flagged)),
        "missed_by_category": dict(Counter(s["category"] for s in missed)),
        "flagged_rules": dict(Counter(r for s in flagged for r in s["rules_fired"])),
        "max_score_by_category": {c: max((s["max_risk_score"] for s in rep["scenarios"] if s["category"] == c), default=0)
                                  for c in rep["per_category"]},
        "overall": rep["overall"],
    }
    return out


def render_md(a: dict) -> str:
    c1, c2, c3 = a["c1_ad_without_links"], a["c2_flood"], a["c3_cold_start"]
    L: list[str] = []
    L.append("# Причины пропусков (P0-C): C1 реклама без ссылок, C2 флуд, C3 холодный старт\n")
    L.append("Источник: `report_v4.json` (production-путь стенда, правила/веса/пороги не менялись). "
             "Баллы и правила — фактические из движка.\n")
    L.append("## C1 — реклама без ссылок и упоминаний\n")
    L.append("| Категория | Сценариев | Поймано | Сообщений | Сообщений с promo_markers | С флагом | Макс. балл | Правила (сообщений) |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---|")
    for cat, d in c1["categories"].items():
        L.append(f"| {cat} | {d['scenarios']} | {d['flagged_scenarios']} | {d['messages']} | "
                 f"{d['messages_with_promo_markers']} | {d['flagged_messages']} | {d['max_score']} | {d['rule_histogram']} |")
    L.append(f"\nГистограмма баллов по сообщениям C1: {c1['score_histogram']}.\n")
    L.append("Примеры (первое сообщение серии):\n")
    for ex in c1["examples"][:18]:
        L.append(f"- **{ex['id']}** ({ex['notes']}): n1: {ex['scores'][0]} б., правила {ex['rules_by_msg'][0]}, "
                 f"промо-маркеры {ex['promo_by_msg'][0]}; баллы серии {ex['scores']}; итог {ex['outcome']}.")
    L.append("\n**Причина (факт):** реклама без ссылок/упоминаний получает только `self_promo_repeat` = 4 балла "
             "(третье и далее промо-сообщение в окне 600 с) — меньше порога medium=8; `self_promo` (3 б.) срабатывает "
             "только при наличии ссылки или упоминания; `repeat_message` (2 б.)/`repeat_message_series` (5 б.) — "
             "только для одинакового текста (repeat_count >= 2/3); `near_duplicate` (5 б.) — для похожих текстов в окне "
             "10 мин (в C1 тексты разные). Ни одно правило не даёт >= 8 без ссылки/упоминания/повтора, поэтому "
             "0 сценариев C1 поймано, хотя промо-маркеры уже вычислены движком (`signals.promo_markers`).\n")
    L.append("## C2 — флуд короткими и разными сообщениями\n")
    L.append("| Категория | Сценариев | Поймано | Сообщений | С флагом | Макс. балл | Когда сработал flood (n -> сообщений) |")
    L.append("|---|---:|---:|---:|---:|---:|---|")
    for cat, d in c2["categories"].items():
        L.append(f"| {cat} | {d['scenarios']} | {d['flagged_scenarios']} | {d['messages']} | {d['flagged_messages']} | "
                 f"{d['max_score']} | {d['flood_fired_at_n']} |")
    L.append(f"\nГистограмма баллов по сообщениям C2: {c2['score_histogram']}.\n")
    L.append("**Причина (факт):** `flood` срабатывает на 8-м сообщении в окне 60 с и даёт 6 баллов (< 8); других "
             "правил у короткого/разного флуда нет (тексты не повторяются, `repeat`/`near_duplicate` не срабатывают). "
             "Итог: 0 сценариев C2 поймано.\n")
    L.append("## C3 — холодный старт (реклама с паузой > 10 минут)\n")
    L.append("| Категория | Сценариев | Поймано | Сообщений | Сообщений с promo_markers | С флагом | Макс. балл | Правила |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---|")
    for cat, d in c3["categories"].items():
        L.append(f"| {cat} | {d['scenarios']} | {d['flagged_scenarios']} | {d['messages']} | "
                 f"{d['messages_with_promo_markers']} | {d['flagged_messages']} | {d['max_score']} | {d['rule_histogram']} |")
    L.append("\nПаузы и результат:")
    for ex in c3["examples"]:
        gaps = [b - a for a, b in zip(ex["intervals"], ex["intervals"][1:])]
        L.append(f"- {ex['id']}: паузы {gaps} с -> {ex['outcome']}, max_score={ex['max_risk_score']}, "
                 f"правила={sorted({r for rs in ex['rules_by_msg'] for r in rs}) or '—'}, промо {ex['scores']}")
    L.append("\n**Причина (факт):** `self_promo_repeat` считает промо-сообщения в окне `near_dup_window` (600 с); "
             "при паузе > 600 с в окне всегда 1 промо-сообщение -> правило не срабатывает (0 баллов). Остальные "
             "правила требуют ссылку/упоминание/повтор/похожесть. Итог: 0 сценариев C3 поймано.\n")
    L.append("## Сводка\n")
    L.append(f"- Overall: {a['cross']['overall']}")
    L.append(f"- Пойманные категории: {a['cross']['flagged_by_category']}")
    L.append(f"- Пропущенные категории: {a['cross']['missed_by_category']}")
    L.append(f"- Максимальный балл по категориям: {a['cross']['max_score_by_category']}")
    return "\n".join(L) + "\n"


def main() -> int:
    a = analyze()
    OUT.write_text(json.dumps(a, ensure_ascii=False, indent=2), encoding="utf-8")
    (HERE / "miss_causes_v4.md").write_text(render_md(a), encoding="utf-8")
    print("written:", OUT.name, "and miss_causes_v4.md")
    for k in ("c1_ad_without_links", "c2_flood", "c3_cold_start"):
        print("==", k)
        for cat, d in a[k]["categories"].items():
            print("  ", cat, {kk: vv for kk, vv in d.items() if kk not in ("notes",)})
    print("cross:", {k: v for k, v in a["cross"].items() if k != "overall"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

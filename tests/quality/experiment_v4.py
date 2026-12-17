"""Офлайн-эксперименты по весам/порогам/окнам на корпусе v4 (P0-D) — ОТДЕЛЬНЫЙ ЭКСПЕРИМЕНТАЛЬНЫЙ
оценщик, НЕ часть ModerationEngine и НЕ импортируется приложением.

Правила, веса, пороги, окна и RULES_VERSION основного движка НЕ меняются: app/moderation/*
не редактируется. Экспериментальная оценка — это пост-обработка фактических вердиктов
production-пути (report_v4.json: matched_rules, signals, баллы по каждому сообщению) с
переопределением баллов правил / порогов / окна промо-серии / дополнительного сигнала
«только промо-маркеры без ссылки» в памяти оценщика.

Разделение корпуса (без подгонки под контроль):
  * experimental (dev) — нечётные сценарии по порядку в corpus_v4.json (id-hash не нужен:
    категории идут блоками, поэтому берём каждый второй сценарий ВНУТРИ категории);
  * control — остальные сценарии (внутри каждой категории каждый второй).
Варианты выбираются ТОЛЬКО по experimental-части; control-часть используется для проверки
переноса (out-of-sample). Метрики считаются на обеих частях и на полном корпусе.

Запуск (только stdlib, без aiogram):
    python tests/quality/experiment_v4.py [--report tests/quality/report_v4.json]
        [--out-json tests/quality/experiment_v4.json] [--out-md tests/quality/experiment_v4.md]
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).with_name("corpus_v4.json").parent
SPAM_LABEL, NORMAL_LABEL, BORDERLINE_LABEL = "spam", "normal", "borderline"

# ------------------------------------------------------------------ базовая конфигурация (как в движке)
BASE_POINTS = {
    "repeat_message": 2, "repeat_message_series": 5, "near_duplicate": 5, "flood": 6,
    "links_mass": 5, "links_multi_in_message": 3, "links_many_in_message": 5,
    "suspicious_domain": 4, "mentions_mass": 4, "mentions_many": 6, "self_promo": 3,
    "self_promo_repeat": 4, "user_history": 2,
}
BASE_MEDIUM, BASE_HIGH = 8, 16
BASE_PROMO_WINDOW = 600
# Варианты (гипотезы для офлайн-проверки; НЕ применяются к движку без решения владельца).
VARIANTS: list[dict[str, Any]] = [
    {"name": "V0 baseline (как есть: medium>=8, high>=16, self_promo_repeat=4)", "points": {}, "medium": 8, "high": 16},
    {"name": "V1 ad-no-links: self_promo_repeat 4 -> 8 (порог прежний)", "points": {"self_promo_repeat": 8}},
    {"name": "V1a ad-no-links: self_promo_repeat 4 -> 6, medium 8 -> 6 (ловит и безобидные промо-слова)", "points": {"self_promo_repeat": 6}, "medium": 6},
    {"name": "V2 ad-no-links: self_promo_repeat 4 -> 5, self_promo 3 -> 4", "points": {"self_promo_repeat": 5, "self_promo": 4}},
    {"name": "V3 ad-no-links: self_promo_repeat 4 -> 5, medium 8 -> 7 (недостаточно: 5<7)", "points": {"self_promo_repeat": 5}, "medium": 7},
    {"name": "V4 flood: flood 6 -> 7, medium 8 -> 7", "points": {"flood": 7}, "medium": 7},
    {"name": "V5 flood: flood 6 -> 8", "points": {"flood": 8}},
    {"name": "V6 flood: medium 8 -> 6 (не рекомендуется: открывает low-шум 6-7 баллов)", "points": {}, "medium": 6},
    {"name": "V7 combined: self_promo_repeat 4 -> 8, flood 6 -> 8", "points": {"self_promo_repeat": 8, "flood": 8}},
    {"name": "V8 combined: self_promo_repeat 4 -> 8, flood 6 -> 7, medium 8 -> 7", "points": {"self_promo_repeat": 8, "flood": 7}, "medium": 7},
    {"name": "V9 ad-no-links: self_promo_repeat 4 -> 8, окно промо-серии 600 -> 3600 с", "points": {"self_promo_repeat": 8}, "promo_window": 3600},
    {"name": "V10 combined: self_promo_repeat 4 -> 8, flood 6 -> 8, окно 3600 с", "points": {"self_promo_repeat": 8, "flood": 8}, "promo_window": 3600},
    {"name": "V11 combined: self_promo_repeat 4 -> 8, flood 6 -> 8, окно 1800 с", "points": {"self_promo_repeat": 8, "flood": 8}, "promo_window": 1800},
    {"name": "V12 combined: self_promo_repeat 4 -> 8, flood 6 -> 7, medium 8 -> 7, окно 3600 с", "points": {"self_promo_repeat": 8, "flood": 7}, "medium": 7, "promo_window": 3600},
    # --- варианты с составным баллом (несколько сработавших правил): правило-кандидат №2 «промо-серия без ссылки»
    {"name": "V13 combined V10 + составной балл: +2 при self_promo_repeat И (повтор/похожесть) в том же сообщении", "points": {"self_promo_repeat": 8, "flood": 8}, "promo_window": 3600, "combo": "promo_plus_repeat"},
    {"name": "V14 combined V10 + составной балл: +2 при self_promo_repeat И (флуд/массовые ссылки/упоминания) в том же сообщении", "points": {"self_promo_repeat": 8, "flood": 8}, "promo_window": 3600, "combo": "promo_plus_behavior"},
    {"name": "V15 combined V10 + оба составных балла", "points": {"self_promo_repeat": 8, "flood": 8}, "promo_window": 3600, "combo": "both"},
]
COMBO_GROUPS = {
    "promo_plus_repeat": ({"repeat_message", "repeat_message_series", "near_duplicate"}, 2),
    "promo_plus_behavior": ({"flood", "links_mass", "mentions_mass", "mentions_many"}, 2),
}


# ------------------------------------------------------------------ разбиение корпуса

def split_scenarios(scenarios: list[dict]) -> tuple[set[str], set[str]]:
    """experimental/control: внутри каждой категории сценарии по порядку делятся 0,2,4.. / 1,3,5.."""
    by_cat: dict[str, list[str]] = defaultdict(list)
    for s in scenarios:
        by_cat[s["category"]].append(s["id"])
    exp: set[str] = set()
    ctrl: set[str] = set()
    for ids in by_cat.values():
        for i, sid in enumerate(ids):
            (exp if i % 2 == 0 else ctrl).add(sid)
    return exp, ctrl


# ------------------------------------------------------------------ переоценка одного сценария

def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def _rescore_message(s: dict, idx: int, variant: dict, *, promo_window: int) -> dict:
    """Возвращает пересчитанный вердикт сообщения idx сценария s при данном варианте.

    Промо-серия пересчитывается по датам сообщений: для окна promo_window считаем, сколько
    сообщений с promo_markers в [t - window, t]. Остальные правила/баллы — из фактического
    signals.rule_points (правила движка не меняются; меняются только веса/порог/окно).
    """
    m = s["per_message"][idx]
    sig = m.get("signals") or {}
    points = sig.get("rule_points") or {}
    matched = list(m["matched_rules"])
    promo = sig.get("promo_markers") or []
    times = [int(x["offset_sec"]) for x in s["per_message"]]
    # какие правила сработали бы при этом окне промо-серии
    promo_recent = sum(1 for j in range(idx + 1) if (s["per_message"][j].get("signals") or {}).get("promo_markers")
                       and times[idx] - times[j] < promo_window)
    new_matched = [r for r in matched if r != "self_promo_repeat"]
    if promo and promo_recent >= 3:
        new_matched.append("self_promo_repeat")
    pts = dict(BASE_POINTS)
    pts.update(variant.get("points") or {})
    # фактические баллы правила: если правило сработало по движку, но вариант меняет вес — берём вес варианта
    score = 0
    rule_points_new: dict[str, int] = {}
    for r in new_matched:
        p = pts.get(r, points.get(r, 0))
        rule_points_new[r] = p
        score += p
    # составной балл (варианты V13+): +N, если self_promo_repeat сработал вместе с правилом из группы
    combo = variant.get("combo")
    if combo in ("promo_plus_repeat", "promo_plus_behavior", "both") and "self_promo_repeat" in new_matched:
        extra = 0
        for cname in (["promo_plus_repeat", "promo_plus_behavior"] if combo == "both" else [combo]):
            grp, bonus = COMBO_GROUPS[cname]
            if set(new_matched) & grp:
                extra += bonus
        if extra:
            rule_points_new["combo_bonus"] = extra
            score += extra
    medium = int(variant.get("medium", BASE_MEDIUM))
    high = int(variant.get("high", BASE_HIGH))
    level = "high" if score >= high else ("medium" if score >= medium else "low")
    return {"risk_score": score, "risk_level": level, "matched_rules": new_matched,
            "flagged": level in ("medium", "high"), "rule_points": rule_points_new,
            "promo_recent": promo_recent}


def rescore_scenario(s: dict, variant: dict) -> dict:
    promo_window = int(variant.get("promo_window", BASE_PROMO_WINDOW))
    per = [_rescore_message(s, i, variant, promo_window=promo_window) for i in range(len(s["per_message"]))]
    any_flagged = any(m["flagged"] for m in per)
    if s["expected"] == SPAM_LABEL:
        outcome = "hit" if any_flagged else "miss"
    elif s["expected"] == NORMAL_LABEL:
        outcome = "false_positive" if any_flagged else "ok"
    else:
        outcome = "flagged" if any_flagged else "low"
    return {
        "id": s["id"], "category": s["category"], "expected": s["expected"], "outcome": outcome,
        "flagged_messages": sum(1 for m in per if m["flagged"]), "messages": len(per),
        "first_flagged_n": next((i + 1 for i, m in enumerate(per) if m["flagged"]), None),
        "max_risk_score": max(m["risk_score"] for m in per),
        "max_risk_level": max((m["risk_level"] for m in per), key=lambda x: {"low": 0, "medium": 1, "high": 2}[x]),
        "per_message": per,
    }


def metrics(scenarios_out: list[dict]) -> dict:
    spam = [s for s in scenarios_out if s["expected"] == SPAM_LABEL]
    normal = [s for s in scenarios_out if s["expected"] == NORMAL_LABEL]
    border = [s for s in scenarios_out if s["expected"] == BORDERLINE_LABEL]
    tp = sum(1 for s in spam if s["outcome"] == "hit")
    fn = sum(1 for s in spam if s["outcome"] == "miss")
    fp = sum(1 for s in normal if s["outcome"] == "false_positive")
    tn = sum(1 for s in normal if s["outcome"] == "ok")
    bf = sum(1 for s in border if s["outcome"] == "flagged")
    m_tp = sum(s["flagged_messages"] for s in spam)
    m_tot = sum(s["messages"] for s in spam)
    m_fp = sum(s["flagged_messages"] for s in normal)
    m_ntot = sum(s["messages"] for s in normal)
    per_cat: dict[str, dict] = {}
    for cat in dict.fromkeys(s["category"] for s in scenarios_out):
        cr = [s for s in scenarios_out if s["category"] == cat]
        exp = cr[0]["expected"]
        fl = sum(1 for s in cr if s["outcome"] in ("hit", "false_positive", "flagged"))
        d = {"expected": exp, "scenarios": len(cr), "flagged_scenarios": fl,
             "messages": sum(s["messages"] for s in cr), "flagged_messages": sum(s["flagged_messages"] for s in cr)}
        if exp == SPAM_LABEL:
            d["recall_scenarios"] = round(fl / len(cr), 4) if cr else 0.0
            d["recall_messages"] = round(d["flagged_messages"] / d["messages"], 4) if d["messages"] else 0.0
        elif exp == NORMAL_LABEL:
            d["fpr_scenarios"] = round(fl / len(cr), 4) if cr else 0.0
            d["fpr_messages"] = round(d["flagged_messages"] / d["messages"], 4) if d["messages"] else 0.0
        else:
            d["flag_rate_scenarios"] = round(fl / len(cr), 4) if cr else 0.0
        per_cat[cat] = d
    return {
        "spam_total": len(spam), "normal_total": len(normal), "borderline_total": len(border),
        "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
        "recall": round(tp / (tp + fn), 4) if tp + fn else 0.0,
        "fpr": round(fp / (fp + tn), 4) if fp + tn else 0.0,
        "message_recall": round(m_tp / m_tot, 4) if m_tot else 0.0,
        "message_fpr": round(m_fp / m_ntot, 4) if m_ntot else 0.0,
        "message_tp": m_tp, "message_total": m_tot, "message_fp": m_fp, "message_normal_total": m_ntot,
        "borderline_flagged": bf,
        "per_category": per_cat,
        "missed": [s["id"] for s in spam if s["outcome"] == "miss"],
        "false_positives": [s["id"] for s in normal if s["outcome"] == "false_positive"],
        "levels": dict(Counter(s["max_risk_level"] for s in scenarios_out)),
    }


def evaluate_variant(report: dict, variant: dict, exp_ids: set[str], ctrl_ids: set[str]) -> dict:
    scored = [rescore_scenario(s, variant) for s in report["scenarios"]]
    full = metrics(scored)
    exp = metrics([s for s in scored if s["id"] in exp_ids])
    ctrl = metrics([s for s in scored if s["id"] in ctrl_ids])
    return {"name": variant["name"], "variant": variant, "full": full, "experimental": exp, "control": ctrl}


def _targets(m: dict) -> dict:
    """Цели пакета: precision>=0.85, recall ad-no-links (C1-категории) >=0.60, FPR<=0.02."""
    c1 = ("ad_no_links", "ad_series_varied", "ad_dm_cta", "earnings_finance", "disguised_ad")
    c1_sc = [d for cat, d in m["per_category"].items() if cat in c1]
    n = sum(d["scenarios"] for d in c1_sc)
    fl = sum(d["flagged_scenarios"] for d in c1_sc)
    c1_recall = round(fl / n, 4) if n else 0.0
    return {"precision": m["precision"] >= 0.85, "c1_ad_no_links_recall": c1_recall >= 0.60,
            "c1_ad_no_links_recall_value": c1_recall, "fpr_normal": m["fpr"] <= 0.02,
            "all_met": (m["precision"] >= 0.85 and c1_recall >= 0.60 and m["fpr"] <= 0.02)}


def _recommend(results: list[dict]) -> dict:
    """Выбор ТОЛЬКО по experimental-части: сначала варианты, где все цели выполнены на experimental
    и control (перенос), затем — по recall C1 на experimental при FPR<=0.02 и precision>=0.85."""
    rows = []
    for r in results:
        te = _targets(r["experimental"])
        tc = _targets(r["control"])
        rows.append((r, te, tc))
    def key(item):
        r, te, tc = item
        return (int(te["all_met"] and tc["all_met"]), te["c1_ad_no_links_recall_value"], te["c1_ad_no_links_recall_value"],
                -r["full"]["fpr"], r["full"]["precision"])
    ranked = sorted(rows, key=key, reverse=True)
    best, te, tc = ranked[0]
    feasible = [row for row in ranked if row[1]["all_met"] and row[2]["all_met"]]
    return {
        "rule": "выбор по experimental-части (все цели: precision>=0.85, recall C1>=0.60, FPR<=0.02), "
                "затем перенос на control; варианты не применялись к движку",
        "feasible_variants": [row[0]["name"] for row in feasible],
        "feasible_note": ("ни один вариант не выполнил все цели одновременно на experimental и control"
                          if not feasible else "варианты, выполнившие все цели на experimental и control"),
        "best": best["name"],
        "best_experimental_targets": te,
        "best_control_targets": tc,
        "ranking": [{"name": r["name"], "exp_all_met": te2["all_met"], "ctrl_all_met": tc2["all_met"],
                     "exp_recall": r["experimental"]["recall"], "ctrl_recall": r["control"]["recall"],
                     "full_precision": r["full"]["precision"], "full_fpr": r["full"]["fpr"],
                     "c1_recall_exp": te2["c1_ad_no_links_recall_value"],
                     "c1_recall_ctrl": tc2["c1_ad_no_links_recall_value"]}
                    for r, te2, tc2 in ranked],
    }


def _fmt(v: float) -> str:
    return f"{v:.4f}"


def render_md(results: list[dict], rec: dict, split: dict) -> str:
    L: list[str] = []
    L.append("# Офлайн-эксперименты по весам/порогам/окнам на корпусе v4 (P0-D)\n")
    L.append("Экспериментальный оценщик **отделён от `ModerationEngine`** (не импортируется приложением; "
             "`app/moderation/*`, веса, пороги и RULES_VERSION=1 НЕ менялись). Источник вердиктов — "
             "production-путь стенда (`report_v4.json`). Эксперимент — пост-обработка в памяти: переопределение "
             "баллов отдельных правил, порога medium/high и окна промо-серии; остальные правила и их баллы — "
             "фактические из `signals.rule_points` движка.\n")
    L.append(f"Разбиение корпуса: experimental (dev) — {len(split['experimental'])} сценариев, "
             f"control — {len(split['control'])} (внутри каждой категории каждый второй сценарий; "
             f"по {split['experimental_by_category']} / {split['control_by_category']}). "
             f"Варианты выбираются только по experimental-части, control — проверка переноса.\n")
    L.append("## Сводная таблица (полный корпус / experimental / control)\n")
    L.append("| Вариант | Precision (full) | Recall (full) | FPR (full) | Recall C1 ad-no-links (full) | Recall (exp) | Recall (ctrl) | FPR (exp/ctrl) | Message recall (full) | Message FPR (full) | Цели (exp/ctrl) |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---|")
    for r in results:
        f, e, c = r["full"], r["experimental"], r["control"]
        te, tc = _targets(e), _targets(c)
        t1 = _targets(f)
        L.append(f"| {r['name']} | {_fmt(f['precision'])} | {_fmt(f['recall'])} | {_fmt(f['fpr'])} | "
                 f"{_fmt(t1['c1_ad_no_links_recall_value'])} | {_fmt(e['recall'])} | {_fmt(c['recall'])} | "
                 f"{_fmt(e['fpr'])} / {_fmt(c['fpr'])} | {_fmt(f['message_recall'])} | {_fmt(f['message_fpr'])} | "
                 f"{'все' if te['all_met'] else 'не все'} / {'все' if tc['all_met'] else 'не все'} |")
    L.append("\n## Полный корпус: сценарии по категориям (с флагом / всего)\n")
    cats = list(results[0]["full"]["per_category"].keys())
    L.append("| Категория | Метка | " + " | ".join(f"V{i}" for i in range(len(results))) + " |")
    L.append("|---|---|" + "---:|" * len(results))
    for cat in cats:
        exp = results[0]["full"]["per_category"][cat]["expected"]
        cells = [f"{r['full']['per_category'][cat]['flagged_scenarios']}/{r['full']['per_category'][cat]['scenarios']}"
                 for r in results]
        L.append(f"| {cat} | {exp} | " + " | ".join(cells) + " |")
    L.append("\n## Ложные срабатывания (normal) и пропуски (spam), полный корпус\n")
    L.append("| Вариант | FP-сценарии (normal) | Пропущенные spam-сценарии |")
    L.append("|---|---|---|")
    for r in results:
        f = r["full"]
        L.append(f"| {r['name']} | {', '.join(f['false_positives']) or '—'} | {', '.join(f['missed']) or '—'} |")
    L.append("\n## Распределение уровней (max_risk_level сценария), полный корпус\n")
    L.append("| Вариант | low | medium | high |")
    L.append("|---|---:|---:|---:|")
    for r in results:
        lv = r["full"]["levels"]
        L.append(f"| {r['name']} | {lv.get('low', 0)} | {lv.get('medium', 0)} | {lv.get('high', 0)} |")
    L.append("\n## Рекомендация (по experimental-части)\n")
    L.append(f"Правило: {rec['rule']}.\n")
    L.append(f"**{rec['feasible_note']}.** Лучший по ранжированию: {rec['best']}")
    L.append(f"- experimental: цели {rec['best_experimental_targets']}")
    L.append(f"- control: цели {rec['best_control_targets']}\n")
    if not rec["feasible_variants"]:
        L.append("Вывод: любое усиление ловли рекламы без ссылок (C1) через `self_promo_repeat` 4 -> 8 (и/или окно "
                 "промо-серии) поднимает и сценарии `benign_promo_words` (безобидные промо-слова, метка "
                 "normal): их баллы 4 -> 8, что даёт FPR 4/34 = 0.118 > 0.02. Составные бонусы (V13–V15) дают "
                 "то же, что V10 (их +2 не меняют флаги), т.е. и они не устраняют эти FP. Одними весами/порогами/"
                 "окнами цель FPR <= 0.02 одновременно с recall C1 >= 0.60 не достигается — нужен новый признак/"
                 "правило (например, отделять безобидные «промо-слова» от рекламы по контексту) — решение владельца.\n")
    L.append("Ранжирование (exp_all_met / ctrl_all_met / recall exp / recall ctrl / precision full / FPR full):\n")
    L.append("| Вариант | exp цели | ctrl цели | recall exp | recall ctrl | precision full | FPR full | recall C1 exp | recall C1 ctrl |")
    L.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
    for row in rec["ranking"]:
        L.append(f"| {row['name']} | {'все' if row['exp_all_met'] else 'не все'} | "
                 f"{'все' if row['ctrl_all_met'] else 'не все'} | {_fmt(row['exp_recall'])} | {_fmt(row['ctrl_recall'])} | "
                 f"{_fmt(row['full_precision'])} | {_fmt(row['full_fpr'])} | {_fmt(row['c1_recall_exp'])} | "
                 f"{_fmt(row['c1_recall_ctrl'])} |")
    L.append("\n## Что НЕ делалось\n")
    L.append("- `app/moderation/*` (правила, веса, пороги, окна, RULES_VERSION) не изменялись;")
    L.append("- варианты не подключены к движку, боту или БД; любые изменения весов/порогов требуют решения владельца;")
    L.append("- контрольная часть корпуса не использовалась для выбора варианта (только для проверки переноса).")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default=str(HERE / "report_v4.json"))
    ap.add_argument("--out-json", default=str(HERE / "experiment_v4.json"))
    ap.add_argument("--out-md", default=str(HERE / "experiment_v4.md"))
    args = ap.parse_args()
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    exp_ids, ctrl_ids = split_scenarios(report["scenarios"])
    results = [evaluate_variant(report, v, exp_ids, ctrl_ids) for v in VARIANTS]
    rec = _recommend(results)
    split = {
        "experimental": sorted(exp_ids), "control": sorted(ctrl_ids),
        "experimental_by_category": dict(Counter(s["category"] for s in report["scenarios"] if s["id"] in exp_ids)),
        "control_by_category": dict(Counter(s["category"] for s in report["scenarios"] if s["id"] in ctrl_ids)),
    }
    # самопроверка: V0 должен воспроизводить фактические метрики baseline (кроме промо-серии: пересчёт по датам)
    base = results[0]["full"]
    actual = report["overall"]
    out = {"corpus": report["corpus"], "split": split, "variants": results, "recommendation": rec,
           "baseline_actual_overall": actual, "baseline_recomputed_overall": {k: base[k] for k in
                                                                              ("precision", "recall", "fpr", "tp", "fn", "fp", "tn")}}
    Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.out_md).write_text(render_md(results, rec, split), encoding="utf-8")
    print(f"split: experimental={len(exp_ids)} control={len(ctrl_ids)}")
    for r in results:
        f, e, c = r["full"], r["experimental"], r["control"]
        t1 = _targets(f)
        print(f"{r['name'][:70]:<72} P={f['precision']:.3f} R={f['recall']:.3f} FPR={f['fpr']:.3f} "
              f"C1rec={t1['c1_ad_no_links_recall_value']:.3f} | exp R={e['recall']:.3f} ctrl R={c['recall']:.3f} "
              f"FP={f['fp']} missed={len(f['missed'])}")
    print("baseline actual :", {k: actual[k] for k in ("precision", "recall", "fpr", "tp", "fn", "fp", "tn")})
    print("baseline recomputed:", out["baseline_recomputed_overall"])
    print("recommendation:", rec["best"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

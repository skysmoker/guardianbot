"""Оценка качества модерации на корпусе v4 (production-путь стенда) — P0-C.

Запуск (нужен aiogram: venv стенда; сеть/dotenv заблокированы netguard):
    python tests/quality/eval_v4.py [--corpus tests/quality/corpus_v4.json]
        [--out-json tests/quality/report_v4.json] [--out-md tests/quality/report_v4.md]

Методика:
  * тот же production-путь, что и в eval_sequences.py (v3): изолированный функциональный
    стенд (tests/functional/stand.py) на сценарий — aiogram Dispatcher -> on_group_message ->
    MessageRepository.record (FakeDB: record_message, message_hashes.repeat_count) ->
    ModerationService.analyze_message -> ModerationEngine (shadow, RULES_VERSION=1) ->
    moderation_results; Update JSON -> Update.model_validate; сеть/dotenv заблокированы;
  * правила, веса, пороги и RULES_VERSION НЕ меняются;
  * метки сценариев независимы от правил движка: expected = spam | normal | borderline
    (категории-потомки — из corpus_v4.json);
  * «флаг» = risk_level in (medium, high);
  * spam-сценарий «пойман», если флаг выставлен хотя бы одному сообщению серии;
    normal-сценарий — ложное срабатывание, если флаг выставлен хотя бы одному;
    borderline — информационно (в precision/recall/FPR не входит);
  * самопроверка арифметики: доли пересчитываются из счётчиков и сверяются.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# ------------------------------------------------------------------ изоляция ДО импорта app.*
import tests.functional.netguard as netguard  # noqa: E402

netguard.install(scrub_env=True)

from app.moderation.engine import MessageInput, ModerationEngine  # noqa: E402

SPAM_LABEL = "spam"
NORMAL_LABEL = "normal"
BORDERLINE_LABEL = "borderline"
DEFAULT_CHAT_ID = -1009000000400
LEVEL_RANK = {"low": 0, "medium": 1, "high": 2}

# источники сигналов для пер-сообщенческих строк (какие ключи signals движка сохраняем)
_SIGNAL_KEYS = ("link_count", "mention_count", "repeat_count", "promo_markers", "rule_points",
                "rule_explanations", "hosts", "suspicious_link_count", "is_duplicate",
                "disabled_rules", "mode", "rules_version")


def _check_math(rep: dict) -> list[str]:
    """Независимая сверка арифметики метрик; возвращает список расхождений."""
    errs: list[str] = []
    o = rep["overall"]
    tp, fn, fp, tn = o["tp"], o["fn"], o["fp"], o["tn"]
    if tp + fn != o["spam_total"]:
        errs.append(f"tp+fn={tp + fn} != spam_total={o['spam_total']}")
    if fp + tn != o["normal_total"]:
        errs.append(f"fp+tn={fp + tn} != normal_total={o['normal_total']}")
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    fpr = fp / (fp + tn) if fp + tn else 0.0
    for name, val in (("precision", prec), ("recall", rec), ("fpr", fpr)):
        if round(val, 4) != o[name]:
            errs.append(f"{name}: recomputed {round(val, 4)} != reported {o[name]}")
    sc = rep["scenarios"]
    if sum(1 for s in sc if s["expected"] == SPAM_LABEL and s["outcome"] == "hit") != tp:
        errs.append("scenario tp mismatch")
    if sum(1 for s in sc if s["expected"] == SPAM_LABEL and s["outcome"] == "miss") != fn:
        errs.append("scenario fn mismatch")
    if sum(1 for s in sc if s["expected"] == NORMAL_LABEL and s["outcome"] == "false_positive") != fp:
        errs.append("scenario fp mismatch")
    if sum(1 for s in sc if s["expected"] == NORMAL_LABEL and s["outcome"] == "ok") != tn:
        errs.append("scenario tn mismatch")
    if sum(d["messages"] for d in rep["per_category"].values()) != rep["messages_total"]:
        errs.append("per_category messages != messages_total")
    if sum(d["flagged_messages"] for d in rep["per_category"].values()) != rep["flagged_messages"]:
        errs.append("per_category flagged_messages sum mismatch")
    pm = rep["per_message"]
    mp = round(pm["tp"] / (pm["tp"] + pm["fp"]), 4) if pm["tp"] + pm["fp"] else 0.0
    mr = round(pm["tp"] / (pm["tp"] + pm["fn"]), 4) if pm["tp"] + pm["fn"] else 0.0
    mf = round(pm["fp"] / (pm["fp"] + pm["tn"]), 4) if pm["fp"] + pm["tn"] else 0.0
    for name, val in (("precision", mp), ("recall", mr), ("fpr", mf)):
        if val != pm[name]:
            errs.append(f"per_message.{name}: recomputed {val} != reported {pm[name]}")
    if sum(d["messages"] for d in rep["per_message_by_category"].values()) != rep["messages_total"]:
        errs.append("per_message_by_category messages mismatch")
    return errs


# ------------------------------------------------------------------ production-путь одного сценария

def _run_scenario_production(sc: dict, chat_id: int) -> tuple[list[dict], list[dict]]:
    """Прогон одного сценария через production-путь функционального стенда (свой Stand на сценарий)."""
    os.environ["ADMIN_IDS"] = "900000777"
    from tests.functional import builders as b
    from tests.functional.stand import NOW, build_stand, run

    stand = build_stand(now=NOW)
    user_id = int(sc["user_id"])
    per_msg: list[dict] = []
    rows: list[dict] = []
    for i, m in enumerate(sc["messages"], 1):
        mid = i
        date_ts = int(datetime.fromisoformat(m["date"]).timestamp())
        body = b._base_message(
            mid, text=m["text"], date=date_ts, chat_id=chat_id,
            from_user=b.user(user_id, is_bot=False, first_name="User", username="user_u"),
        )
        update = b.message_update(body, update_id=mid)
        stand.db.advance_to(datetime.fromtimestamp(date_ts, tz=timezone.utc))
        run(stand.feed(update))
        mod = stand.moderation_row(mid, chat_id=chat_id)
        if mod is None:
            # Сообщение не дошло до модерации — ошибка методики, не «miss».
            raise RuntimeError(f"no moderation result for {sc['id']} n={m['n']}")
        msg_row = stand.message_row(mid, chat_id=chat_id) or {}
        sig = {k: (mod["signals"] or {}).get(k) for k in _SIGNAL_KEYS}
        repeat_after = stand.db.message_hashes.get((chat_id, user_id, msg_row.get("text_sha256") or ""), {})
        flagged = mod["risk_level"] in ("medium", "high")
        row = {
            "scenario_id": sc["id"], "n": m["n"], "offset_sec": m["offset_sec"],
            "risk_score": mod["risk_score"], "risk_level": mod["risk_level"],
            "matched_rules": list(mod["matched_rules"]), "flagged": flagged,
            "signals": sig,
            "signals_echo": {
                "link_count": sig["link_count"], "mention_count": sig["mention_count"],
                "repeat_count": sig["repeat_count"],
                "db_repeat_count": repeat_after.get("repeat_count"),
                "text_sha256": (msg_row.get("text_sha256") or "")[:16],
                "promo_markers": sig["promo_markers"],
                "rule_points": sig["rule_points"],
            },
        }
        per_msg.append(row)
        rows.append({**row, "category": sc["category"], "expected": sc["expected"], "_text": m["text"]})
    return per_msg, rows


def _expected_of(sc: dict) -> str:
    exp = sc.get("expected")
    if exp in (SPAM_LABEL, NORMAL_LABEL, BORDERLINE_LABEL):
        return exp
    # совместимость с corpus_v2-подобными метками
    if exp == "ad_no_links":
        return SPAM_LABEL
    return BORDERLINE_LABEL


def evaluate(corpus: dict) -> dict:
    """Оценка корпуса v4 через production-путь (синхронно; каждый сценарий — свой event loop)."""
    from app.moderation.config import ModerationConfig
    from tests.functional.stand import NOW
    from tests.functional.stand_db import StandDB

    cfg = ModerationConfig(disabled_rules=frozenset())
    chat_id = int(corpus.get("chat_id", DEFAULT_CHAT_ID))
    scenarios_out: list[dict] = []
    msg_rows: list[dict] = []
    cat_rules: dict[str, Counter] = {}
    cat_scores: dict[str, Counter] = {}
    for sc in corpus["scenarios"]:
        sc = {**sc, "expected": _expected_of(sc)}
        per_msg, rows = _run_scenario_production(sc, chat_id)
        msg_rows.extend(rows)
        any_flagged = any(r["flagged"] for r in per_msg)
        first_flagged = next((r["n"] for r in per_msg if r["flagged"]), None)
        if sc["expected"] == SPAM_LABEL:
            outcome = "hit" if any_flagged else "miss"
        elif sc["expected"] == NORMAL_LABEL:
            outcome = "false_positive" if any_flagged else "ok"
        else:
            outcome = "flagged" if any_flagged else "low"
        # Факт по каждой категории: какие правила сработали хотя бы раз за серию (по сообщениям).
        for r in per_msg:
            for rule in r["matched_rules"]:
                cat_rules.setdefault(sc["category"], Counter())[rule] += 1
                cat_scores.setdefault(sc["category"], Counter())[r["risk_score"]] += 1
        scenarios_out.append({
            "id": sc["id"], "category": sc["category"], "expected": sc["expected"], "notes": sc["notes"],
            "user_id": int(sc["user_id"]),
            "intervals": [m["offset_sec"] for m in sc["messages"]],
            "messages": len(per_msg), "flagged_messages": sum(1 for r in per_msg if r["flagged"]),
            "first_flagged_n": first_flagged,
            "max_risk_score": max(r["risk_score"] for r in per_msg),
            "max_risk_level": max((r["risk_level"] for r in per_msg), key=lambda x: LEVEL_RANK[x]),
            "outcome": outcome,
            "rules_fired": sorted({rule for r in per_msg for rule in r["matched_rules"]}),
            "expected_signals": {"flagged": sc["expected"] == SPAM_LABEL,
                                 "note": "флаг medium/high ожидается хотя бы на одном сообщении (spam)"},
            "actual": [{"n": r["n"], "risk_score": r["risk_score"], "risk_level": r["risk_level"],
                        "matched_rules": r["matched_rules"], "promo_markers": r["signals"]["promo_markers"],
                        "link_count": r["signals"]["link_count"], "mention_count": r["signals"]["mention_count"]}
                       for r in per_msg],
            "per_message": per_msg,
        })

    def agg_scenarios(rows: list[dict]) -> dict:
        spam = [r for r in rows if r["expected"] == SPAM_LABEL]
        normal = [r for r in rows if r["expected"] == NORMAL_LABEL]
        tp = sum(1 for r in spam if r["outcome"] == "hit")
        fn = sum(1 for r in spam if r["outcome"] == "miss")
        fp = sum(1 for r in normal if r["outcome"] == "false_positive")
        tn = sum(1 for r in normal if r["outcome"] == "ok")
        return {
            "spam_total": len(spam), "normal_total": len(normal), "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
            "recall": round(tp / (tp + fn), 4) if tp + fn else 0.0,
            "fpr": round(fp / (fp + tn), 4) if fp + tn else 0.0,
        }

    overall = agg_scenarios(scenarios_out)
    overall["targets"] = {"precision_min": 0.85, "ad_no_links_recall_min": 0.60, "fpr_normal_max": 0.02}

    # ---------------- по категориям сценариев
    cats = list(dict.fromkeys(s["category"] for s in scenarios_out))
    per_cat: dict[str, dict] = {}
    for cat in cats:
        cr = [s for s in scenarios_out if s["category"] == cat]
        exp = cr[0]["expected"]
        flagged_sc = sum(1 for s in cr if s["outcome"] in ("hit", "false_positive", "flagged"))
        d: dict[str, Any] = {
            "expected": exp, "scenarios": len(cr), "scenarios_flagged": flagged_sc,
            "messages": sum(s["messages"] for s in cr),
            "flagged_messages": sum(s["flagged_messages"] for s in cr),
            "levels": dict(Counter(s["max_risk_level"] for s in cr)),
            "rules_fired_messages": dict(cat_rules.get(cat, Counter()).most_common()),
            "score_histogram": dict(sorted(cat_scores.get(cat, Counter()).items())),
        }
        if exp == SPAM_LABEL:
            d["recall_scenarios"] = round(flagged_sc / len(cr), 4) if cr else 0.0
            d["recall_messages"] = round(d["flagged_messages"] / d["messages"], 4) if d["messages"] else 0.0
        elif exp == NORMAL_LABEL:
            d["fpr_scenarios"] = round(flagged_sc / len(cr), 4) if cr else 0.0
            d["fpr_messages"] = round(d["flagged_messages"] / d["messages"], 4) if d["messages"] else 0.0
        else:
            d["flag_rate_scenarios"] = round(flagged_sc / len(cr), 4) if cr else 0.0
        per_cat[cat] = d

    # ---------------- по сообщениям
    msg_tp = sum(1 for r in msg_rows if r["expected"] == SPAM_LABEL and r["flagged"])
    msg_fn = sum(1 for r in msg_rows if r["expected"] == SPAM_LABEL and not r["flagged"])
    msg_fp = sum(1 for r in msg_rows if r["expected"] == NORMAL_LABEL and r["flagged"])
    msg_tn = sum(1 for r in msg_rows if r["expected"] == NORMAL_LABEL and not r["flagged"])
    per_message = {
        "spam_total": msg_tp + msg_fn, "normal_total": msg_fp + msg_tn,
        "tp": msg_tp, "fn": msg_fn, "fp": msg_fp, "tn": msg_tn,
        "precision": round(msg_tp / (msg_tp + msg_fp), 4) if msg_tp + msg_fp else 0.0,
        "recall": round(msg_tp / (msg_tp + msg_fn), 4) if msg_tp + msg_fn else 0.0,
        "fpr": round(msg_fp / (msg_fp + msg_tn), 4) if msg_fp + msg_tn else 0.0,
    }
    pm_by_cat: dict[str, dict] = {}
    for cat in cats:
        cr = [r for r in msg_rows if r["category"] == cat]
        exp = cr[0]["expected"]
        fl = sum(1 for r in cr if r["flagged"])
        d = {"expected": exp, "messages": len(cr), "flagged_messages": fl,
             "levels": dict(Counter(r["risk_level"] for r in cr))}
        if exp == SPAM_LABEL:
            d["recall_messages"] = round(fl / len(cr), 4) if cr else 0.0
        elif exp == NORMAL_LABEL:
            d["fpr_messages"] = round(fl / len(cr), 4) if cr else 0.0
        else:
            d["flag_rate_messages"] = round(fl / len(cr), 4) if cr else 0.0
        pm_by_cat[cat] = d

    # ---------------- по правилам (сообщения)
    per_rule: dict[str, dict] = {}
    for r in msg_rows:
        bucket = r["expected"]
        for rule in r["matched_rules"]:
            d = per_rule.setdefault(rule, {"spam_messages": 0, "spam_flagged": 0, "normal_messages": 0,
                                           "normal_flagged": 0, "borderline_messages": 0, "borderline_flagged": 0,
                                           "by_category": Counter()})
            d[f"{bucket}_messages"] += 1
            if r["flagged"]:
                d[f"{bucket}_flagged"] += 1
            d["by_category"][r["category"]] += 1
    # ---------------- аномалии сигналов
    import re as _re
    anomalies: dict[str, dict] = {}
    for r in msg_rows:
        text = r["_text"]
        n_ment = len(_re.findall(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{1,31}", text))
        n_links = len(_re.findall(r"https?://[^\s]+", text))
        for key, in_text, by_engine in (("mentions", n_ment, r["signals_echo"]["mention_count"]),
                                        ("links", n_links, r["signals_echo"]["link_count"])):
            if in_text > 0 and not by_engine:
                anomalies.setdefault(key, {"messages": 0, "examples": []})["messages"] += 1
                if len(anomalies[key]["examples"]) < 3:
                    anomalies[key]["examples"].append({"scenario_id": r["scenario_id"], "n": r["n"]})
    rule_first_n: dict[str, Counter] = {}
    for s in scenarios_out:
        for r in s["per_message"]:
            for rule in r["matched_rules"]:
                rule_first_n.setdefault(rule, Counter())[r["n"]] += 1

    misses = [{"id": s["id"], "category": s["category"], "notes": s["notes"], "messages": s["messages"],
               "max_risk_score": s["max_risk_score"], "rules_fired": s["rules_fired"],
               "per_message_scores": [r["risk_score"] for r in s["per_message"]],
               "per_message_rules": [r["matched_rules"] for r in s["per_message"]],
               "per_message_promo": [r["signals"]["promo_markers"] for r in s["per_message"]]}
              for s in scenarios_out if s["outcome"] == "miss"]
    fps = [{"id": s["id"], "category": s["category"], "notes": s["notes"], "rules_fired": s["rules_fired"],
            "per_message_scores": [r["risk_score"] for r in s["per_message"]],
            "per_message_rules": [r["matched_rules"] for r in s["per_message"]]}
           for s in scenarios_out if s["outcome"] == "false_positive"]
    return {
        "corpus": {"scenarios": len(scenarios_out), "messages": len(msg_rows),
                   "categories": dict(Counter(s["category"] for s in scenarios_out)),
                   "by_expected": dict(Counter(s["expected"] for s in scenarios_out)),
                   "version": corpus.get("version")},
        "messages_total": len(msg_rows), "flagged_messages": sum(1 for r in msg_rows if r["flagged"]),
        "config": {"rules_version": "1", "medium_threshold": cfg.medium_threshold, "high_threshold": cfg.high_threshold,
                   "disabled_rules": [], "user_history_passed": False, "mode": "production",
                   "stand_db": "per_scenario",
                   "note": ("production path via functional stand: aiogram Dispatcher -> on_group_message -> "
                            "record_message (FakeDB) -> ModerationService.analyze_message -> ModerationEngine; "
                            "extract_features/repeat_count/entities as in production; weights/thresholds not changed; "
                            "one isolated stand per scenario; one unique user per scenario (no user_history leakage)")},
        "overall": overall,
        "per_message": per_message,
        "per_message_rows": msg_rows,
        "per_category": per_cat,
        "per_message_by_category": pm_by_cat,
        "per_rule": {k: {**{kk: vv for kk, vv in v.items() if kk != "by_category"}, "by_category": dict(v["by_category"])}
                     for k, v in sorted(per_rule.items())},
        "rule_first_fired_at_message_n": {k: dict(sorted(v.items())) for k, v in sorted(rule_first_n.items())},
        "signal_anomalies": anomalies,
        "misclassifications": {"misses": misses, "false_positives": fps},
        "scenarios": scenarios_out,
    }


def _md_table_row(cells: list[Any]) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def _markdown(rep: dict) -> str:
    o = rep["overall"]
    pm = rep["per_message"]
    L: list[str] = []
    L.append("# Оценка качества модерации на корпусе v4 (P0-C, production-путь, базовая линия)\n")
    L.append(f"Сценариев: **{rep['corpus']['scenarios']}** (spam {rep['corpus']['by_expected'].get('spam', 0)}, "
             f"normal {rep['corpus']['by_expected'].get('normal', 0)}, borderline "
             f"{rep['corpus']['by_expected'].get('borderline', 0)}), сообщений: **{rep['corpus']['messages']}**. "
             f"Правила, веса и пороги не менялись (RULES_VERSION=1, medium>=8, high>=16). "
             f"Методика: изолированный функциональный стенд (aiogram Dispatcher -> on_group_message -> "
             f"record_message/FakeDB -> ModerationService.analyze_message -> ModerationEngine), один стенд на сценарий, "
             f"у каждого сценария свой user_id (нет утечки user_history), сеть/dotenv заблокированы.\n")
    L.append("## Метрики по сценариям\n")
    L.append("| Метрика | Значение |")
    L.append("|---|---:|")
    L.append(f"| Precision | {o['precision']:.4f} |")
    L.append(f"| Recall (все spam-сценарии) | {o['recall']:.4f} |")
    L.append(f"| FPR (normal) | {o['fpr']:.4f} |")
    L.append(f"| TP / FN / FP / TN (сценарии) | {o['tp']} / {o['fn']} / {o['fp']} / {o['tn']} |")
    L.append(f"| TP / FN / FP / TN (сообщения) | {pm['tp']} / {pm['fn']} / {pm['fp']} / {pm['tn']} |")
    L.append(f"| Precision / Recall / FPR по сообщениям | {pm['precision']:.4f} / {pm['recall']:.4f} / {pm['fpr']:.4f} |\n")
    L.append("## По категориям сценариев\n")
    L.append("| Категория | Метка | Сценариев | С флагом | Сообщений | С флагом | Доля (сценарии) | Доля (сообщения) | Уровни |")
    L.append("|---|---|---:|---:|---:|---:|---:|---:|---|")
    for cat, d in rep["per_category"].items():
        rate_sc = d.get("recall_scenarios", d.get("fpr_scenarios", d.get("flag_rate_scenarios", 0)))
        rate_msg = d.get("recall_messages", d.get("fpr_messages", 0))
        L.append(f"| {cat} | {d['expected']} | {d['scenarios']} | {d['scenarios_flagged']} | {d['messages']} | "
                 f"{d['flagged_messages']} | {rate_sc:.4f} | {rate_msg:.4f} | {d['levels']} |")
    L.append("\n## По правилам (сообщения)\n")
    L.append("| Правило | spam сообщений | spam с флагом | normal сообщений | normal с флагом | borderline сообщений | borderline с флагом |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for rule, d in rep["per_rule"].items():
        L.append(f"| {rule} | {d['spam_messages']} | {d['spam_flagged']} | {d['normal_messages']} | {d['normal_flagged']} | "
                 f"{d['borderline_messages']} | {d['borderline_flagged']} |")
    L.append("\n## Аномалии сигналов (сообщения)\n")
    if rep["signal_anomalies"]:
        for key, d in rep["signal_anomalies"].items():
            L.append(f"- {key}: сигнал = 0 в {d['messages']} сообщениях, например {d['examples']}")
    else:
        L.append("- нет: signals движка совпадают с признаками extract_features (link_count/mention_count/repeat_count)")
    L.append("\n## Где впервые срабатывает правило (номер сообщения серии -> число срабатываний)\n")
    for rule, d in rep["rule_first_fired_at_message_n"].items():
        L.append(f"- {rule}: {d}")
    L.append("\n## Сценарии\n")
    L.append("| ID | Категория | Метка | Сообщений | С флагом | Первый флаг (n) | Макс. балл | Итог | Правила |")
    L.append("|---|---|---|---:|---:|---:|---:|---|---|")
    for s in rep["scenarios"]:
        L.append(f"| {s['id']} | {s['category']} | {s['expected']} | {s['messages']} | {s['flagged_messages']} | "
                 f"{s['first_flagged_n'] if s['first_flagged_n'] is not None else '—'} | {s['max_risk_score']} | "
                 f"{s['outcome']} | {', '.join(s['rules_fired']) or '—'} |")
    mc = rep["misclassifications"]
    L.append(f"\n## Ошибки\n- Пропущенные spam-сценарии: {len(mc['misses'])}")
    for m in mc["misses"]:
        L.append(f"  - {m['id']} ({m['notes']}): max_score={m['max_risk_score']}, баллы={m['per_message_scores']}, "
                 f"правила={m['rules_fired'] or '—'}, промо-маркеры={m['per_message_promo'][:2]}")
    L.append(f"- Ложные срабатывания (normal): {len(mc['false_positives'])}")
    for f in mc["false_positives"]:
        L.append(f"  - {f['id']} ({f['notes']}): правила={f['rules_fired']}, баллы={f['per_message_scores']}")
    return "\n".join(L)


def main() -> int:
    here = Path(__file__).with_name("corpus_v4.json").parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(here / "corpus_v4.json"))
    ap.add_argument("--out-json", default=str(here / "report_v4.json"))
    ap.add_argument("--out-md", default=str(here / "report_v4.md"))
    args = ap.parse_args()
    corpus = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    rep = evaluate(corpus)
    errs = _check_math(rep)
    rep["math_check"] = {"ok": not errs, "errors": errs}
    Path(args.out_json).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.out_md).write_text(_markdown(rep) + "\n", encoding="utf-8")
    o = rep["overall"]
    print(f"[v4 baseline production] scenarios={rep['corpus']['scenarios']} messages={rep['corpus']['messages']} "
          f"precision={o['precision']} recall={o['recall']} fpr={o['fpr']} tp/fn/fp/tn={o['tp']}/{o['fn']}/{o['fp']}/{o['tn']}")
    for cat, d in rep["per_category"].items():
        print(f"  {cat:<20} {d['expected']:<10} scenarios={d['scenarios']:>2} flagged={d['scenarios_flagged']:>2} "
              f"msgs={d['messages']:>3} flagged_msgs={d['flagged_messages']:>3} levels={d['levels']}")
    print("signal_anomalies:", rep["signal_anomalies"])
    print("math_check:", rep["math_check"])
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())

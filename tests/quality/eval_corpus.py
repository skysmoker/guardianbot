"""Оценка качества модерации (направление B) на синтетическом корпусе.

Запуск (без aiogram/БД, только движок):
    python tests/quality/eval_corpus.py [--corpus tests/quality/corpus_v1.json]

Правила оценки:
  * «флаг» = движок выставил medium/high (риск >= 8); low = не сработало;
  * spam = категории spam_obvious + ad_no_links + suspicious_links;
  * normal = контроль (ложное срабатывание = medium/high);
  * borderline — информационно (не входит в precision/recall/FPR);
  * метрики считаются по фактическим правилам движка, веса/пороги не меняются.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from app.moderation.config import ModerationConfig  # noqa: E402
from app.moderation.engine import MessageInput, ModerationEngine  # noqa: E402

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
SPAM_CATS = ("spam_obvious", "ad_no_links", "suspicious_links")


def _make_input(item: dict, idx: int) -> MessageInput:
    return MessageInput(
        chat_id=-1009000000100,
        message_id=500000 + idx,
        user_id=930000000 + idx,
        text=item["text"],
        date=NOW,
        message_type="text",
    )


async def evaluate(corpus: dict) -> dict:
    cfg = ModerationConfig(disabled_rules=frozenset())
    items = corpus["items"]
    rows: list[dict] = []
    for idx, it in enumerate(items):
        engine = ModerationEngine(config=cfg, storage=None)  # свежий движок: изоляция состояния
        res = await engine.analyze(_make_input(it, idx), persist=False)
        flagged = res.risk_level in ("medium", "high")
        cat = it["category"]
        if cat in SPAM_CATS:
            outcome = "hit" if flagged else "miss"
        elif cat == "normal":
            outcome = "false_positive" if flagged else "ok"
        else:
            outcome = "flagged" if flagged else "low"
        rows.append({
            "id": it["id"], "category": cat, "expected": it["expected"], "text": it["text"],
            "risk_score": res.risk_score, "risk_level": res.risk_level,
            "matched_rules": list(res.matched_rules), "outcome": outcome,
            "signals": {k: res.signals.get(k) for k in ("rule_points", "link_count", "mention_count",
                                                          "suspicious_link_count", "promo_markers", "hosts")},
        })

    # ---------------- aggregate metrics
    spam_rows = [r for r in rows if r["category"] in SPAM_CATS]
    normal_rows = [r for r in rows if r["category"] == "normal"]
    border_rows = [r for r in rows if r["category"] == "borderline"]
    tp = sum(1 for r in spam_rows if r["outcome"] == "hit")
    fn = sum(1 for r in spam_rows if r["outcome"] == "miss")
    fp = sum(1 for r in normal_rows if r["outcome"] == "false_positive")
    tn = sum(1 for r in normal_rows if r["outcome"] == "ok")
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    per_cat: dict[str, dict] = {}
    for cat in ("spam_obvious", "ad_no_links", "suspicious_links", "normal", "borderline"):
        cr = [r for r in rows if r["category"] == cat]
        flagged = sum(1 for r in cr if r["risk_level"] in ("medium", "high"))
        d = {
            "total": len(cr), "flagged": flagged, "not_flagged": len(cr) - flagged,
            "levels": dict(Counter(r["risk_level"] for r in cr)),
        }
        if cat in SPAM_CATS:
            d["recall"] = round(flagged / len(cr), 4) if cr else 0.0
        elif cat == "normal":
            d["fpr"] = round(flagged / len(cr), 4) if cr else 0.0
        else:
            d["flag_rate"] = round(flagged / len(cr), 4) if cr else 0.0
        per_cat[cat] = d
    # ---------------- per-rule
    per_rule: dict[str, dict] = {}
    for cat in SPAM_CATS + ("normal", "borderline"):
        cr = [r for r in rows if r["category"] == cat]
        for r in cr:
            for rule in r["matched_rules"]:
                d = per_rule.setdefault(rule, {"spam_hits": 0, "normal_fp": 0, "borderline": 0, "by_category": Counter()})
                if cat in SPAM_CATS:
                    d["spam_hits"] += 1
                elif cat == "normal":
                    d["normal_fp"] += 1
                else:
                    d["borderline"] += 1
                d["by_category"][cat] += 1
    # ---------------- intersections
    inter: dict[str, int] = {}
    for r in rows:
        if len(r["matched_rules"]) >= 2:
            key = " + ".join(sorted(r["matched_rules"]))
            inter[key] = inter.get(key, 0) + 1
    # ---------------- misclassifications
    misses = [r for r in spam_rows if r["outcome"] == "miss"]
    fps = [r for r in normal_rows if r["outcome"] == "false_positive"]
    borderline_flagged = [r for r in border_rows if r["outcome"] == "flagged"]
    borderline_low = [r for r in border_rows if r["outcome"] == "low"]
    return {
        "corpus": {"size": len(rows), "categories": dict(Counter(r["category"] for r in rows))},
        "config": {"rules_version": "1", "medium_threshold": cfg.medium_threshold, "high_threshold": cfg.high_threshold,
                    "disabled_rules": [], "note": "default config, weights/thresholds not changed"},
        "overall": {
            "spam_total": len(spam_rows), "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "precision": round(precision, 4), "recall": round(recall, 4), "fpr": round(fpr, 4),
            "ad_no_links_recall": round(per_cat["ad_no_links"]["recall"], 4),
            "targets": {"precision_min": 0.85, "ad_no_links_recall_min": 0.60, "fpr_normal_max": 0.02},
            "targets_met": {
                "precision": precision >= 0.85,
                "ad_no_links_recall": per_cat["ad_no_links"]["recall"] >= 0.60,
                "fpr_normal": fpr <= 0.02,
            },
        },
        "per_category": per_cat,
        "per_rule": {k: {**{kk: vv for kk, vv in v.items() if kk != "by_category"}, "by_category": dict(v["by_category"])} for k, v in sorted(per_rule.items())},
        "rule_intersections": dict(sorted(inter.items(), key=lambda kv: -kv[1])),
        "misclassifications": {
            "misses": [{"id": r["id"], "category": r["category"], "risk_score": r["risk_score"], "risk_level": r["risk_level"],
                         "matched_rules": r["matched_rules"], "text": r["text"]} for r in misses],
            "false_positives": [{"id": r["id"], "risk_score": r["risk_score"], "risk_level": r["risk_level"],
                                  "matched_rules": r["matched_rules"], "text": r["text"]} for r in fps],
            "borderline_flagged": [{"id": r["id"], "risk_score": r["risk_score"], "risk_level": r["risk_level"],
                                     "matched_rules": r["matched_rules"], "text": r["text"]} for r in borderline_flagged],
            "borderline_low": [{"id": r["id"], "risk_score": r["risk_score"], "matched_rules": r["matched_rules"], "text": r["text"]} for r in borderline_low],
        },
        "rows": rows,
    }


def _markdown(rep: dict) -> str:
    o = rep["overall"]
    lines = []
    lines.append("# Оценка качества модерации (направление B)\n")
    lines.append(f"Корпус: **{rep['corpus']['size']}** сообщений {rep['corpus']['categories']}; правила и пороги не менялись "
                 f"(RULES_VERSION=1, medium>={rep['config']['medium_threshold']}, high>={rep['config']['high_threshold']}).\n")
    lines.append("## Итоговые метрики\n")
    lines.append("| Метрика | Значение | Цель | Статус |")
    lines.append("|---|---:|---:|---|")
    tm = o["targets_met"]
    lines.append(f"| Precision (spam) | {o['precision']:.4f} | >= 0.85 | {'OK' if tm['precision'] else 'FAIL'} |")
    lines.append(f"| Recall ad-without-links | {o['ad_no_links_recall']:.4f} | >= 0.60 | {'OK' if tm['ad_no_links_recall'] else 'FAIL'} |")
    lines.append(f"| FPR (normal) | {o['fpr']:.4f} | <= 0.02 | {'OK' if tm['fpr_normal'] else 'FAIL'} |")
    lines.append(f"| TP / FN / FP / TN | {o['tp']} / {o['fn']} / {o['fp']} / {o['tn']} | — | — |\n")
    lines.append("## По категориям\n")
    lines.append("| Категория | Всего | С флагом | Доля | Уровни |")
    lines.append("|---|---:|---:|---:|---|")
    for cat, d in rep["per_category"].items():
        rate = d.get("recall", d.get("fpr", d.get("flag_rate", 0)))
        lines.append(f"| {cat} | {d['total']} | {d['flagged']} | {rate:.4f} | {d['levels']} |")
    lines.append("\n## По правилам\n")
    lines.append("| Правило | spam hits | normal FP | borderline |")
    lines.append("|---|---:|---:|---:|")
    for rule, d in rep["per_rule"].items():
        lines.append(f"| {rule} | {d['spam_hits']} | {d['normal_fp']} | {d['borderline']} |")
    lines.append("\n## Пересечения правил\n")
    if rep["rule_intersections"]:
        for k, v in rep["rule_intersections"].items():
            lines.append(f"- {k}: {v}")
    else:
        lines.append("- нет")
    mc = rep["misclassifications"]
    lines.append(f"\n## Ошибки\n- Пропуски (miss): {len(mc['misses'])}")
    lines.append(f"- Ложные срабатывания (FP): {len(mc['false_positives'])}")
    lines.append(f"- Borderline с флагом: {len(mc['borderline_flagged'])}; borderline без флага: {len(mc['borderline_low'])}")
    return "\n".join(lines)


def _check_math(rep: dict) -> list[str]:
    """Независимая сверка арифметики метрик v1 (пересчёт из строк); список расхождений."""
    errs: list[str] = []
    o = rep["overall"]
    rows = rep["rows"]
    spam = [r for r in rows if r["category"] in SPAM_CATS]
    normal = [r for r in rows if r["category"] == "normal"]
    tp = sum(1 for r in spam if r["outcome"] == "hit")
    fn = sum(1 for r in spam if r["outcome"] == "miss")
    fp = sum(1 for r in normal if r["outcome"] == "false_positive")
    tn = sum(1 for r in normal if r["outcome"] == "ok")
    if (tp, fn, fp, tn) != (o["tp"], o["fn"], o["fp"], o["tn"]):
        errs.append(f"counts mismatch: recomputed {(tp, fn, fp, tn)} != reported {(o['tp'], o['fn'], o['fp'], o['tn'])}")
    if tp + fn != len(spam) or fp + tn != len(normal):
        errs.append("tp+fn or fp+tn != category size")
    for name, val in (("precision", tp / (tp + fp) if tp + fp else 0.0),
                      ("recall", tp / (tp + fn) if tp + fn else 0.0),
                      ("fpr", fp / (fp + tn) if fp + tn else 0.0)):
        if round(val, 4) != o[name]:
            errs.append(f"{name}: recomputed {round(val, 4)} != reported {o[name]}")
    ad = [r for r in spam if r["category"] == "ad_no_links"]
    ad_rec = round(sum(1 for r in ad if r["outcome"] == "hit") / len(ad), 4) if ad else 0.0
    if ad_rec != o["ad_no_links_recall"]:
        errs.append(f"ad_no_links_recall: recomputed {ad_rec} != reported {o['ad_no_links_recall']}")
    # «флаг» = medium/high, а outcome hit/false_positive/flagged должны совпадать с флагом
    for r in rows:
        flagged = r["risk_level"] in ("medium", "high")
        if r["category"] in SPAM_CATS and (r["outcome"] == "hit") != flagged:
            errs.append(f"{r['id']}: outcome {r['outcome']} inconsistent with level {r['risk_level']}")
        if r["category"] == "normal" and (r["outcome"] == "false_positive") != flagged:
            errs.append(f"{r['id']}: outcome {r['outcome']} inconsistent with level {r['risk_level']}")
    if rep["corpus"]["size"] != len(rows) or sum(rep["corpus"]["categories"].values()) != len(rows):
        errs.append("corpus size mismatch")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(Path(__file__).with_name("corpus_v1.json")))
    ap.add_argument("--out-json", default=str(Path(__file__).with_name("report_v1.json")))
    ap.add_argument("--out-md", default=str(Path(__file__).with_name("report_v1.md")))
    args = ap.parse_args()
    corpus = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    rep = asyncio.run(evaluate(corpus))
    errs = _check_math(rep)
    rep["math_check"] = {"ok": not errs, "errors": errs}
    Path(args.out_json).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    md = _markdown(rep)
    Path(args.out_md).write_text(md + "\n", encoding="utf-8")
    o = rep["overall"]
    print(f"size={rep['corpus']['size']} precision={o['precision']} recall={o['recall']} fpr={o['fpr']} ad_no_links_recall={o['ad_no_links_recall']}")
    print("per_category:", {k: (v['total'], v['flagged']) for k, v in rep['per_category'].items()})
    print("targets_met:", o["targets_met"])
    print("math_check:", rep["math_check"])
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())

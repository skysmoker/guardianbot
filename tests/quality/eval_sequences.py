"""Оценка качества модерации на последовательностях сообщений (B v2).

Запуск (без aiogram/БД, только движок):
    python tests/quality/eval_sequences.py [--corpus tests/quality/corpus_v2.json]
        [--out-json tests/quality/report_v2.json] [--out-md tests/quality/report_v2.md]

Методика:
  * один экземпляр ModerationEngine(config=ModerationConfig(disabled_rules=frozenset()), storage=None)
    на сценарий (изоляция состояния между отправителями, как в production: состояние
    хранится по (chat_id, user_id) в памяти процесса);
  * сообщения сценария подаются по порядку с датами из offset_sec; user_history не передаётся
    (история в БД не хранится в этом прогоне; см. примечание в отчёте);
  * «флаг» = risk_level in (medium, high) (балл >= 8);
  * метрика сценария: spam-сценарий «пойман», если флаг выставлен хотя бы одному сообщению
    серии; normal-сценарий — ложное срабатывание, если флаг выставлен хотя бы одному;
  * метрика сообщений считается по всем сообщениям spam/normal-сценариев;
  * borderline — информационно, в precision/recall/FPR не входит.
  * самопроверка арифметики: доли считаются повторно из счётчиков и сверяются.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from app.moderation.config import ModerationConfig  # noqa: E402
from app.moderation.engine import MessageInput, ModerationEngine  # noqa: E402

SPAM_CATS = ("seq_repeat_series", "seq_near_dup", "seq_flood", "seq_link_series", "seq_ad_series",
             "seq_mentions_series", "seq_cold_start")
NORMAL_CATS = ("seq_normal_chat", "seq_normal_links")
BORDERLINE_CATS = ("seq_links_multi",)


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
    # сверка по строкам сценариев
    spam_sc = [s for s in rep["scenarios"] if s["category"] in SPAM_CATS]
    normal_sc = [s for s in rep["scenarios"] if s["category"] in NORMAL_CATS]
    if sum(1 for s in spam_sc if s["outcome"] == "hit") != tp:
        errs.append("scenario tp != message tp")
    if sum(1 for s in spam_sc if s["outcome"] == "miss") != fn:
        errs.append("scenario fn != message fn")
    if sum(1 for s in normal_sc if s["outcome"] == "false_positive") != fp:
        errs.append("scenario fp != message fp")
    if sum(1 for s in normal_sc if s["outcome"] == "ok") != tn:
        errs.append("scenario tn != message tn")
    # сумма по категориям
    if sum(d["messages"] for d in rep["per_category"].values()) != rep["messages_total"]:
        errs.append("per_category total != messages_total")
    flagged_sum = sum(d["flagged_messages"] for d in rep["per_category"].values())
    if flagged_sum != rep["flagged_messages"]:
        errs.append("per_category flagged_messages sum mismatch")
    return errs


async def evaluate(corpus: dict) -> dict:
    cfg = ModerationConfig(disabled_rules=frozenset())
    chat_id = int(corpus.get("chat_id", -1009000000200))
    scenarios_out: list[dict] = []
    msg_rows: list[dict] = []

    for sc in corpus["scenarios"]:
        engine = ModerationEngine(config=cfg, storage=None)
        per_msg: list[dict] = []
        for m in sc["messages"]:
            mi = MessageInput(
                chat_id=chat_id, message_id=600000 + len(msg_rows), user_id=sc["user_id"],
                text=m["text"], date=datetime.fromisoformat(m["date"]), message_type="text",
            )
            res = await engine.analyze(mi, persist=False)
            flagged = res.risk_level in ("medium", "high")
            row = {
                "scenario_id": sc["id"], "n": m["n"], "offset_sec": m["offset_sec"],
                "risk_score": res.risk_score, "risk_level": res.risk_level,
                "matched_rules": list(res.matched_rules), "flagged": flagged,
                "signals_echo": {
                    "link_count": res.signals.get("link_count"),
                    "mention_count": res.signals.get("mention_count"),
                    "repeat_count": res.signals.get("repeat_count"),
                },
            }
            per_msg.append(row)
            msg_rows.append({**row, "category": sc["category"], "_text": m["text"]})
        any_flagged = any(r["flagged"] for r in per_msg)
        first_flagged = next((r["n"] for r in per_msg if r["flagged"]), None)
        cat = sc["category"]
        if cat in SPAM_CATS:
            outcome = "hit" if any_flagged else "miss"
        elif cat in NORMAL_CATS:
            outcome = "false_positive" if any_flagged else "ok"
        else:
            outcome = "flagged" if any_flagged else "low"
        scenarios_out.append({
            "id": sc["id"], "category": cat, "expected": sc["expected"], "notes": sc["notes"],
            "messages": len(per_msg), "flagged_messages": sum(1 for r in per_msg if r["flagged"]),
            "first_flagged_n": first_flagged, "max_risk_score": max(r["risk_score"] for r in per_msg),
            "max_risk_level": max((r["risk_level"] for r in per_msg), key=lambda x: {"low": 0, "medium": 1, "high": 2}[x]),
            "outcome": outcome,
            "rules_fired": sorted({rule for r in per_msg for rule in r["matched_rules"]}),
            "per_message": per_msg,
        })

    # ---------------- агрегаты по сценариям (основная метрика) и по сообщениям
    def agg(rows: list[dict]) -> dict:
        spam = [r for r in rows if r["category"] in SPAM_CATS]
        normal = [r for r in rows if r["category"] in NORMAL_CATS]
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

    overall = agg(scenarios_out)
    overall["targets"] = {"precision_min": 0.85, "ad_no_links_recall_min": 0.60, "fpr_normal_max": 0.02}
    per_cat: dict[str, dict] = {}
    for cat in list(SPAM_CATS) + list(NORMAL_CATS) + list(BORDERLINE_CATS):
        cr = [s for s in scenarios_out if s["category"] == cat]
        flagged_sc = sum(1 for s in cr if s["outcome"] in ("hit", "false_positive", "flagged"))
        d = {
            "scenarios": len(cr), "scenarios_flagged": flagged_sc,
            "messages": sum(s["messages"] for s in cr),
            "flagged_messages": sum(s["flagged_messages"] for s in cr),
            "levels": dict(Counter(s["max_risk_level"] for s in cr)),
        }
        if cat in SPAM_CATS:
            d["recall_scenarios"] = round(flagged_sc / len(cr), 4) if cr else 0.0
            d["recall_messages"] = round(d["flagged_messages"] / d["messages"], 4) if d["messages"] else 0.0
        elif cat in NORMAL_CATS:
            d["fpr_scenarios"] = round(flagged_sc / len(cr), 4) if cr else 0.0
            d["fpr_messages"] = round(d["flagged_messages"] / d["messages"], 4) if d["messages"] else 0.0
        else:
            d["flag_rate_scenarios"] = round(flagged_sc / len(cr), 4) if cr else 0.0
        per_cat[cat] = d

    ad_rows = [s for s in scenarios_out if s["category"] == "seq_ad_series"]
    ad_recall = round(sum(1 for s in ad_rows if s["outcome"] == "hit") / len(ad_rows), 4) if ad_rows else 0.0
    cold_rows = [s for s in scenarios_out if s["category"] == "seq_cold_start"]
    cold_recall = round(sum(1 for s in cold_rows if s["outcome"] == "hit") / len(cold_rows), 4) if cold_rows else 0.0
    overall["ad_no_links_recall"] = ad_recall
    overall["ad_no_links_cold_start_recall"] = cold_recall
    overall["targets_met"] = {
        "precision": overall["precision"] >= 0.85,
        "ad_no_links_recall": ad_recall >= 0.60,
        "fpr_normal": overall["fpr"] <= 0.02,
    }

    # ---------------- по сообщениям (для сравнения с v1 и per-rule)
    msg_tp = sum(1 for r in msg_rows if r["category"] in SPAM_CATS and r["flagged"])
    msg_fn = sum(1 for r in msg_rows if r["category"] in SPAM_CATS and not r["flagged"])
    msg_fp = sum(1 for r in msg_rows if r["category"] in NORMAL_CATS and r["flagged"])
    msg_tn = sum(1 for r in msg_rows if r["category"] in NORMAL_CATS and not r["flagged"])
    per_message = {
        "spam_total": msg_tp + msg_fn, "normal_total": msg_fp + msg_tn,
        "tp": msg_tp, "fn": msg_fn, "fp": msg_fp, "tn": msg_tn,
        "precision": round(msg_tp / (msg_tp + msg_fp), 4) if msg_tp + msg_fp else 0.0,
        "recall": round(msg_tp / (msg_tp + msg_fn), 4) if msg_tp + msg_fn else 0.0,
        "fpr": round(msg_fp / (msg_fp + msg_tn), 4) if msg_fp + msg_tn else 0.0,
    }

    # ---------------- per-rule (по сообщениям) и пересечения правил (по сообщениям)
    per_rule: dict[str, dict] = {}
    for r in msg_rows:
        bucket = "spam" if r["category"] in SPAM_CATS else ("normal" if r["category"] in NORMAL_CATS else "borderline")
        for rule in r["matched_rules"]:
            d = per_rule.setdefault(rule, {"spam_messages": 0, "spam_flagged": 0, "normal_messages": 0, "normal_flagged": 0,
                                           "borderline_messages": 0, "borderline_flagged": 0, "by_category": Counter()})
            d[f"{bucket}_messages"] += 1
            if r["flagged"]:
                d[f"{bucket}_flagged"] += 1
            d["by_category"][r["category"]] += 1
    # ---------------- пересечения (общее число сообщений с данным набором правил >= 2)
    inter: dict[str, int] = {}
    for r in msg_rows:
        if len(r["matched_rules"]) >= 2:
            key = " + ".join(sorted(r["matched_rules"]))
            inter[key] = inter.get(key, 0) + 1
    inter_by_bucket: dict[str, Counter] = {}
    for r in msg_rows:
        if len(r["matched_rules"]) >= 2:
            bucket = "spam" if r["category"] in SPAM_CATS else ("normal" if r["category"] in NORMAL_CATS else "borderline")
            inter_by_bucket.setdefault(" + ".join(sorted(r["matched_rules"])), Counter())[bucket] += 1

    # ---------------- аномалии сигналов: упоминания/ссылки есть в тексте, но движок их не видит
    # (в MessageInput.mention_count/link_count передаётся только то, что вычислил
    #  extract_features вызывающего кода; при entities=[] движок сам упоминания не считает)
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
    # ---------------- правило -> сценарий: на каком сообщении впервые сработало
    rule_first_n: dict[str, Counter] = {}
    for s in scenarios_out:
        for r in s["per_message"]:
            for rule in r["matched_rules"]:
                rule_first_n.setdefault(rule, Counter())[r["n"]] += 1

    misses = [{"id": s["id"], "category": s["category"], "notes": s["notes"], "messages": s["messages"],
               "max_risk_score": s["max_risk_score"], "rules_fired": s["rules_fired"],
               "per_message_scores": [r["risk_score"] for r in s["per_message"]]}
              for s in scenarios_out if s["outcome"] == "miss"]
    fps = [{"id": s["id"], "category": s["category"], "notes": s["notes"],
            "rules_fired": s["rules_fired"], "per_message_scores": [r["risk_score"] for r in s["per_message"]]}
           for s in scenarios_out if s["outcome"] == "false_positive"]
    return {
        "corpus": {"scenarios": len(scenarios_out), "messages": len(msg_rows),
                   "categories": dict(Counter(s["category"] for s in scenarios_out))},
        "messages_total": len(msg_rows), "flagged_messages": sum(1 for r in msg_rows if r["flagged"]),
        "config": {"rules_version": "1", "medium_threshold": cfg.medium_threshold, "high_threshold": cfg.high_threshold,
                   "disabled_rules": [], "user_history_passed": False,
                   "note": "default config, weights/thresholds not changed; one engine per scenario"},
        "overall": overall,
        "per_message": per_message,
        "per_category": per_cat,
        "per_rule": {k: {**{kk: vv for kk, vv in v.items() if kk != "by_category"}, "by_category": dict(v["by_category"])}
                     for k, v in sorted(per_rule.items())},
        "rule_first_fired_at_message_n": {k: dict(sorted(v.items())) for k, v in sorted(rule_first_n.items())},
        "rule_intersections": dict(sorted(inter.items(), key=lambda kv: -kv[1])),
        "rule_intersections_by_bucket": {k: dict(v) for k, v in sorted(inter_by_bucket.items(), key=lambda kv: -sum(kv[1].values()))},
        "signal_anomalies": anomalies,
        "misclassifications": {"misses": misses, "false_positives": fps},
        "scenarios": scenarios_out,
    }


def _markdown(rep: dict) -> str:
    o = rep["overall"]
    pm = rep["per_message"]
    L: list[str] = []
    L.append("# Оценка качества модерации на последовательностях сообщений (B v2)\n")
    L.append(f"Сценариев: **{rep['corpus']['scenarios']}**, сообщений: **{rep['corpus']['messages']}**. "
             f"Правила, веса и пороги не менялись (RULES_VERSION=1, medium>=8, high>=16). "
             f"Один экземпляр движка на сценарий, состояние по (chat,user) как в production.\n")
    L.append("## Метрики по сценариям (основная метрика v2)\n")
    L.append("| Метрика | Значение | Цель | Статус |")
    L.append("|---|---:|---:|---|")
    tm = o["targets_met"]
    L.append(f"| Precision | {o['precision']:.4f} | >= 0.85 | {'OK' if tm['precision'] else 'FAIL'} |")
    L.append(f"| Recall ad-without-links (серия из 3+ сообщений) | {o['ad_no_links_recall']:.4f} | >= 0.60 | {'OK' if tm['ad_no_links_recall'] else 'FAIL'} |")
    L.append(f"| FPR (normal) | {o['fpr']:.4f} | <= 0.02 | {'OK' if tm['fpr_normal'] else 'FAIL'} |")
    L.append(f"| Recall (все spam-сценарии) | {o['recall']:.4f} | — | — |")
    L.append(f"| TP / FN / FP / TN (сценарии) | {o['tp']} / {o['fn']} / {o['fp']} / {o['tn']} | — | — |")
    L.append(f"| Recall холодного старта (2 рекламы с паузой >10 мин) | {o['ad_no_links_cold_start_recall']:.4f} | — | — |")
    L.append(f"| TP / FN / FP / TN (сообщения) | {pm['tp']} / {pm['fn']} / {pm['fp']} / {pm['tn']} | — | — |")
    L.append(f"| Precision / Recall / FPR по сообщениям | {pm['precision']:.4f} / {pm['recall']:.4f} / {pm['fpr']:.4f} | — | — |\n")
    L.append("## По категориям сценариев\n")
    L.append("| Категория | Сценариев | С флагом | Сообщений | С флагом | Доля (сценарии) | Доля (сообщения) | Уровни |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---|")
    for cat, d in rep["per_category"].items():
        rate_sc = d.get("recall_scenarios", d.get("fpr_scenarios", d.get("flag_rate_scenarios", 0)))
        rate_msg = d.get("recall_messages", d.get("fpr_messages", 0))
        L.append(f"| {cat} | {d['scenarios']} | {d['scenarios_flagged']} | {d['messages']} | {d['flagged_messages']} | "
                 f"{rate_sc:.4f} | {rate_msg:.4f} | {d['levels']} |")
    L.append("\n## По правилам (сообщения)\n")
    L.append("| Правило | spam сообщений | spam с флагом | normal сообщений | normal с флагом | borderline сообщений | borderline с флагом |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for rule, d in rep["per_rule"].items():
        L.append(f"| {rule} | {d['spam_messages']} | {d['spam_flagged']} | {d['normal_messages']} | {d['normal_flagged']} | "
                 f"{d['borderline_messages']} | {d['borderline_flagged']} |")
    L.append("\n## Аномалии сигналов (сообщения)\n")
    for key, d in rep["signal_anomalies"].items():
        L.append(f"- {key}: сигнал = 0 в {d['messages']} сообщениях, например {d['examples']}")
    L.append("\n## Пересечения правил (сообщения)\n")
    for k, v in rep["rule_intersections_by_bucket"].items():
        L.append(f"- {k}: {v}")
    L.append("\n## Где впервые срабатывает правило (номер сообщения серии -> число срабатываний)\n")
    for rule, d in rep["rule_first_fired_at_message_n"].items():
        L.append(f"- {rule}: {d}")
    L.append("\n## Сценарии\n")
    L.append("| ID | Категория | Сообщений | С флагом | Первый флаг (n) | Макс. балл | Итог | Правила |")
    L.append("|---|---|---:|---:|---:|---:|---|---|")
    for s in rep["scenarios"]:
        L.append(f"| {s['id']} | {s['category']} | {s['messages']} | {s['flagged_messages']} | "
                 f"{s['first_flagged_n'] if s['first_flagged_n'] is not None else '—'} | {s['max_risk_score']} | "
                 f"{s['outcome']} | {', '.join(s['rules_fired']) or '—'} |")
    mc = rep["misclassifications"]
    L.append(f"\n## Ошибки\n- Пропущенные spam-сценарии: {len(mc['misses'])}")
    for m in mc["misses"]:
        L.append(f"  - {m['id']} ({m['notes']}): max_score={m['max_risk_score']}, баллы по сообщениям={m['per_message_scores']}, правила={m['rules_fired'] or '—'}")
    L.append(f"- Ложные срабатывания (normal): {len(mc['false_positives'])}")
    for f in mc["false_positives"]:
        L.append(f"  - {f['id']} ({f['notes']}): правила={f['rules_fired']}, баллы={f['per_message_scores']}")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(Path(__file__).with_name("corpus_v2.json")))
    ap.add_argument("--out-json", default=str(Path(__file__).with_name("report_v2.json")))
    ap.add_argument("--out-md", default=str(Path(__file__).with_name("report_v2.md")))
    args = ap.parse_args()
    corpus = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    rep = asyncio.run(evaluate(corpus))
    errs = _check_math(rep)
    rep["math_check"] = {"ok": not errs, "errors": errs}
    Path(args.out_json).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.out_md).write_text(_markdown(rep) + "\n", encoding="utf-8")
    o = rep["overall"]
    print(f"scenarios={rep['corpus']['scenarios']} messages={rep['corpus']['messages']} "
          f"precision={o['precision']} recall={o['recall']} fpr={o['fpr']} "
          f"ad_no_links_recall={o['ad_no_links_recall']} cold_start_recall={o['ad_no_links_cold_start_recall']}")
    print("per_category:", {k: (v["scenarios"], v["scenarios_flagged"], v["messages"], v["flagged_messages"])
                             for k, v in rep["per_category"].items()})
    print("targets_met:", o["targets_met"])
    print("math_check:", rep["math_check"])
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())

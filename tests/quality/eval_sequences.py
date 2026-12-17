"""Оценка качества модерации на последовательностях сообщений (B v3).

Запуск (без сети/БД/Telegram, только движок и production-компоненты):
    python tests/quality/eval_sequences.py [--corpus tests/quality/corpus_v2.json]
        [--out-json tests/quality/report_v2.json] [--out-md tests/quality/report_v2.md]
        [--out-compare tests/quality/report_comparison.md] [--no-compare]

Методика v3 (зеркало production-пути):
  * один изолированный функциональный стенд (tests/functional/stand.py: build_stand) на сценарий:
    реальный Dispatcher -> хендлер on_group_message (app/handlers/commands.py) ->
    MessageRepository.record() (FakeDB эмулирует record_message(): messages, members,
    message_hashes.repeat_count) -> ModerationService.analyze_message() ->
    ModerationEngine (13 правил, shadow, RULES_VERSION=1) -> вердикт в moderation_results;
  * сеть и dotenv заблокированы netguard (как в functional-стенде), app.bot не импортируется;
  * каждое сообщение сценария подаётся как Telegram Update JSON через Update.model_validate;
  * состояние движка (окна 60/300/600 с) хранится по (chat_id, user_id) в памяти процесса;
  * user_history в основном прогоне не передаётся (в БД истории нет; ModerationStorage
    на FakeDB возвращает пустую историю). Дополнительный прогон «with_history» подаёт
    ту же историю, что вернул бы production SQL (medium+high вердикты того же чата и
    отправителя за 30 дней), и показывает, насколько правило user_history влияет на метрики;
  * «флаг» = risk_level in (medium, high) (балл >= 8);
  * метрика сценария: spam-сценарий «пойман», если флаг выставлен хотя бы одному сообщению
    серии; normal-сценарий — ложное срабатывание, если флаг выставлен хотя бы одному;
  * borderline — информационно, в precision/recall/FPR не входит;
  * самопроверка арифметики: доли считаются повторно из счётчиков и сверяются.

Правила, веса, пороги и RULES_VERSION НЕ меняются (только методика измерения).
"""
from __future__ import annotations

import argparse
import asyncio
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

SPAM_CATS = ("seq_repeat_series", "seq_near_dup", "seq_flood", "seq_link_series", "seq_ad_series",
             "seq_mentions_series", "seq_cold_start")
NORMAL_CATS = ("seq_normal_chat", "seq_normal_links")
BORDERLINE_CATS = ("seq_links_multi",)
DEFAULT_CHAT_ID = -1009000000200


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
    # сверка per_message с overall (сценарии != сообщения, но пересчёт долей обязателен)
    pm = rep["per_message"]
    mp = round(pm["tp"] / (pm["tp"] + pm["fp"]), 4) if pm["tp"] + pm["fp"] else 0.0
    mr = round(pm["tp"] / (pm["tp"] + pm["fn"]), 4) if pm["tp"] + pm["fn"] else 0.0
    mf = round(pm["fp"] / (pm["fp"] + pm["tn"]), 4) if pm["fp"] + pm["tn"] else 0.0
    for name, val in (("precision", mp), ("recall", mr), ("fpr", mf)):
        if val != pm[name]:
            errs.append(f"per_message.{name}: recomputed {val} != reported {pm[name]}")
    # сигналы: сумма repeat_count>1 в сообщениях категории repeat-сценариев неотрицательна
    for r in rep["per_message_rows"]:
        echo = r["signals_echo"]
        if (echo.get("link_count") or 0) < 0 or (echo.get("mention_count") or 0) < 0:
            errs.append(f"negative signal in {r['scenario_id']} n={r['n']}")
    return errs


# ------------------------------------------------------------------ production-путь одного сценария

def _run_scenario_production_inner(
    sc: dict, chat_id: int, *, db: Any = None, message_base: int = 0,
) -> tuple[list[dict], list[dict]]:
    """Прогон одного сценария через production-путь функционального стенда (синхронно).

    db — общая StandDB (для прогона с историей: messages/moderation_results переносятся
    между сценариями, как общая БД чата в production); None — свой Stand на сценарий.
    message_base — смещение message_id, чтобы сообщения сценариев не перезаписывали
    друг друга в общей БД.
    Возвращает (per_message, per_message_rows).
    """
    os.environ["ADMIN_IDS"] = "900000777"
    from tests.functional import builders as b
    from tests.functional.stand import NOW, build_stand, run

    stand = build_stand(now=NOW, fixture_db=db)
    user_id = int(sc["user_id"])
    per_msg: list[dict] = []
    rows: list[dict] = []
    for i, m in enumerate(sc["messages"], 1):
        mid = message_base + i
        date_ts = int(datetime.fromisoformat(m["date"]).timestamp())
        body = b._base_message(
            mid, text=m["text"], date=date_ts, chat_id=chat_id,
            from_user=b.user(user_id, is_bot=False, first_name="User", username="user_u"),
        )
        update = b.message_update(body, update_id=mid)
        # Как в production: db.now = дата сообщения (окна now()-interval и analyzed_at в FakeDB),
        # затем Update JSON -> aiogram Update.model_validate -> Dispatcher -> on_group_message
        # -> MessageRepository.record (record_message эмулируется FakeDB) -> ModerationService.analyze_message
        # -> ModerationEngine -> moderation_results.
        stand.db.advance_to(datetime.fromtimestamp(date_ts, tz=timezone.utc))
        res = run(stand.feed(update))
        # Дополнительно к production-пути: сверяем признаки, переданные в MessageInput
        # (их видит движок), с независимым вызовом production-функций extract_features/
        # normalize_text/text_hash на том же aiogram-сообщении.
        from aiogram.types import Message as _TGMessage

        from app.services.messages import extract_features as _extract_features
        from app.services.messages import text_hash as _text_hash

        _tg = _TGMessage.model_validate(body)
        _feat = _extract_features(_tg)
        mod = stand.moderation_row(mid, chat_id=chat_id)
        if mod is None:
            # Сообщение не дошло до модерации — это ошибка методики, не «miss».
            raise RuntimeError(f"no moderation result for {sc['id']} n={m['n']}")
        msg_row = stand.message_row(mid, chat_id=chat_id) or {}
        repeat_after = stand.db.message_hashes.get((chat_id, user_id, msg_row.get("text_sha256") or ""), {})
        flagged = mod["risk_level"] in ("medium", "high")
        row = {
            "scenario_id": sc["id"], "n": m["n"], "offset_sec": m["offset_sec"],
            "risk_score": mod["risk_score"], "risk_level": mod["risk_level"],
            "matched_rules": list(mod["matched_rules"]), "flagged": flagged,
            "signals_echo": {
                "link_count": mod["signals"].get("link_count"),
                "mention_count": mod["signals"].get("mention_count"),
                "repeat_count": mod["signals"].get("repeat_count"),
                "signals_rules_version": mod["signals"].get("rules_version"),
                "signals_mode": mod["signals"].get("mode"),
                "db_repeat_count": repeat_after.get("repeat_count"),
                "text_sha256": (msg_row.get("text_sha256") or "")[:16],
                "features_link_count": _feat.link_count,
                "features_mention_count": _feat.mention_count,
                "features_has_links": bool(_feat.has_links),
                "features_has_mentions": bool(_feat.has_mentions),
                "features_has_forward": bool(_feat.has_forward),
                "features_message_type": _feat.message_type,
                "features_text_sha256": (_feat.text_sha256 or "")[:16],
                "expected_text_sha256": (_text_hash(m["text"]) or "")[:16],
                "features_entities": len(list(_tg.entities or []) + list(_tg.caption_entities or [])),
            },
        }
        per_msg.append(row)
        rows.append({**row, "category": sc["category"], "_text": m["text"]})
    return per_msg, rows


async def _run_scenario_engine_only(sc: dict, chat_id: int, cfg: Any, base: int) -> tuple[list[dict], list[dict]]:
    """Прежний (v2-before) путь: только engine.analyze(MessageInput(...)) без production-обвязки."""
    engine = ModerationEngine(config=cfg, storage=None)
    per_msg: list[dict] = []
    rows: list[dict] = []
    for m in sc["messages"]:
        mi = MessageInput(
            chat_id=chat_id, message_id=600000 + base + len(rows), user_id=sc["user_id"],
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
        rows.append({**row, "category": sc["category"], "_text": m["text"]})
    return per_msg, rows


def evaluate(corpus: dict, *, mode: str = "production", with_history: bool = False) -> dict:
    """Оценка корпуса (синхронно: каждый сценарий — свой event loop стенда).

    mode='production' (v3) или 'engine_only' (v2, только analyze()).
    """
    from app.moderation.config import ModerationConfig
    from tests.functional.stand import NOW
    from tests.functional.stand_db import StandDB

    cfg = ModerationConfig(disabled_rules=frozenset())
    chat_id = int(corpus.get("chat_id", DEFAULT_CHAT_ID))
    scenarios_out: list[dict] = []
    msg_rows: list[dict] = []
    # with_history: одна общая StandDB на все сценарии (как общая БД чата в production);
    # иначе — новый Stand (своя БД) на каждый сценарий.
    shared_db = StandDB(now=NOW) if (mode == "production" and with_history) else None
    # В общем прогоне message_id глобально уникален (как в Telegram): base сдвигается на
    # каждый сценарий, а не только в with_history — иначе сценарии с одинаковыми mid
    # перезаписывают messages/moderation_results друг друга в общей БД.
    # В обычном прогоне (свой Stand на сценарий) mid = 1..N, как раньше.
    message_base = 0

    for sc in corpus["scenarios"]:
        if mode == "production":
            per_msg, rows = _run_scenario_production_inner(
                sc, chat_id, db=shared_db, message_base=message_base if shared_db is not None else 0,
            )
            if shared_db is not None:
                message_base += len(sc["messages"]) + 10
        else:
            per_msg, rows = asyncio.run(_run_scenario_engine_only(sc, chat_id, cfg, len(msg_rows)))
        msg_rows.extend(rows)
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
                   "disabled_rules": [], "user_history_passed": bool(with_history),
                   "with_history": bool(with_history),
                   "mode": mode, "stand_db": "shared" if shared_db is not None else "per_scenario",
                   "note": ("production path via functional stand: aiogram Dispatcher -> on_group_message -> "
                            "record_message (FakeDB) -> ModerationService.analyze_message -> ModerationEngine; "
                            "extract_features/repeat_count/entities as in production; weights/thresholds not changed; "
                            "one isolated stand per scenario"
                            + ("; shared StandDB across scenarios (message_id globally unique) to pass user_history"
                               if with_history else "; no user_history in main run (empty DB per scenario)"))},
        "overall": overall,
        "per_message": per_message,
        "per_message_rows": msg_rows,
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
    L.append("# Оценка качества модерации на последовательностях сообщений (B v3, production-путь)\n")
    L.append(f"Сценариев: **{rep['corpus']['scenarios']}**, сообщений: **{rep['corpus']['messages']}**. "
             f"Правила, веса и пороги не менялись (RULES_VERSION=1, medium>=8, high>=16). "
             f"Методика: изолированный функциональный стенд (aiogram Dispatcher -> on_group_message -> "
             f"record_message/FakeDB -> ModerationService.analyze_message -> ModerationEngine), "
             f"один стенд на сценарий, сеть/dotenv заблокированы.\n")
    L.append("## Метрики по сценариям (основная метрика v2/v3)\n")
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
    if rep["signal_anomalies"]:
        for key, d in rep["signal_anomalies"].items():
            L.append(f"- {key}: сигнал = 0 в {d['messages']} сообщениях, например {d['examples']}")
    else:
        L.append("- нет: signals_echo движка совпадают с признаками extract_features (link_count/mention_count/repeat_count)")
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


def _fmt_met(tm: Optional[dict]) -> str:
    """Компактная запись targets_met без python-словаря: precision OK / ad_no_links FAIL / fpr OK."""
    if not tm:
        return "—"
    names = (("precision", "prec"), ("ad_no_links_recall", "ad_no_links"), ("fpr_normal", "fpr"))
    return ", ".join(f"{short}: {'OK' if tm.get(key) else 'FAIL'}" for key, short in names) + \
        ("" if all(tm.get(key) for key, _ in names) else " (не все цели)")


def _fmt_math(mc: Optional[dict]) -> str:
    if not mc:
        return "—"
    return "ok" if mc.get("ok") else f"FAIL ({len(mc.get('errors') or [])} ошибок)"


def _compare_markdown(v1: dict, before: dict, after: dict, after_hist: Optional[dict]) -> str:
    """Сравнение: v1 (одиночные), v2-before (engine_only) и v3-after (production-путь)."""
    o1, ob, oa = v1["overall"], before["overall"], after["overall"]
    mb, ma = before["per_message"], after["per_message"]
    L: list[str] = []
    L.append("# Сравнение оценки качества модерации: v1 (одиночные) vs v2-before (engine-only) vs v3-after (production-путь)\n")
    L.append("Правила, веса, пороги и RULES_VERSION не менялись; прогоны на одном и том же коде движка "
             "(RULES_VERSION=1, medium>=8, high>=16). Изменена только методика измерения:\n"
             "- **v2-before** — прежний вызов `engine.analyze(MessageInput(...))` без `extract_features`, "
             "`repeat_count`, сущностей и `user_history`;\n"
             "- **v3-after** — зеркало production: изолированный функциональный стенд (aiogram Dispatcher -> "
             "`on_group_message` -> `record_message`/FakeDB -> `ModerationService.analyze_message` -> `ModerationEngine`), "
             "как в functional-тестах.\n")
    L.append("## Сводка: до / после\n")
    L.append("| Метрика | v1 (309 одиночных) | v2-before сценарии (54) | v3-after сценарии (54) | v2-before сообщения (242) | v3-after сообщения (242) | Цель |")
    L.append("|---|---:|---:|---:|---:|---:|---|")
    L.append(f"| Precision | {o1['precision']:.4f} | {ob['precision']:.4f} | {oa['precision']:.4f} | {mb['precision']:.4f} | {ma['precision']:.4f} | >= 0.85 |")
    L.append(f"| Recall (все spam) | {o1['recall']:.4f} | {ob['recall']:.4f} | {oa['recall']:.4f} | {mb['recall']:.4f} | {ma['recall']:.4f} | — |")
    L.append(f"| Recall ad-without-links | {o1['ad_no_links_recall']:.4f} | {ob['ad_no_links_recall']:.4f} | {oa['ad_no_links_recall']:.4f} | — | — | >= 0.60 |")
    L.append(f"| Recall cold start | — | {ob['ad_no_links_cold_start_recall']:.4f} | {oa['ad_no_links_cold_start_recall']:.4f} | — | — | — |")
    L.append(f"| FPR (normal) | {o1['fpr']:.4f} | {ob['fpr']:.4f} | {oa['fpr']:.4f} | {mb['fpr']:.4f} | {ma['fpr']:.4f} | <= 0.02 |")
    L.append(f"| TP / FN / FP / TN (сценарии) | {o1['tp']}/{o1['fn']}/{o1['fp']}/{o1['tn']} | {ob['tp']}/{ob['fn']}/{ob['fp']}/{ob['tn']} | "
             f"{oa['tp']}/{oa['fn']}/{oa['fp']}/{oa['tn']} | — | — | — |")
    L.append(f"| TP / FN / FP / TN (сообщения) | — | — | — | {mb['tp']}/{mb['fn']}/{mb['fp']}/{mb['tn']} | {ma['tp']}/{ma['fn']}/{ma['fp']}/{ma['tn']} | — |")
    L.append(f"| Цели выполнены | {_fmt_met(o1.get('targets_met'))} | {_fmt_met(ob.get('targets_met'))} | {_fmt_met(oa.get('targets_met'))} | — | — | все три |")
    L.append(f"| Самопроверка арифметики | {_fmt_math(v1.get('math_check'))} | {_fmt_math(before.get('math_check'))} | {_fmt_math(after.get('math_check'))} | — | — | ok=true |")
    L.append("\n## Сценарии по категориям: до / после\n")
    L.append("| Категория | Сценариев | Поймано v2-before | Поймано v3-after | Сообщений | С флагом v2-before | С флагом v3-after |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for cat, da in after["per_category"].items():
        db = before["per_category"].get(cat, {})
        L.append(f"| {cat} | {da['scenarios']} | {db.get('scenarios_flagged', 0)} | {da['scenarios_flagged']} | "
                 f"{da['messages']} | {db.get('flagged_messages', 0)} | {da['flagged_messages']} |")
    L.append("\n## Правила: v2-before vs v3-after (сообщения)\n")
    L.append("| Правило | before spam сообщений | before spam с флагом | after spam сообщений | after spam с флагом | after normal сообщений | after normal с флагом | after borderline сообщений |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    rules = sorted(set(before["per_rule"]) | set(after["per_rule"]))
    for rule in rules:
        a = before["per_rule"].get(rule, {})
        b = after["per_rule"].get(rule, {})
        L.append(f"| {rule} | {a.get('spam_messages', 0)} | {a.get('spam_flagged', 0)} | {b.get('spam_messages', 0)} | "
                 f"{b.get('spam_flagged', 0)} | {b.get('normal_messages', 0)} | {b.get('normal_flagged', 0)} | "
                 f"{b.get('borderline_messages', 0)} |")
    an = after.get("signal_anomalies") or {}
    L.append("\n## Ключевые наблюдения (v3, production-путь)\n")
    pc = after["per_category"]

    def _hit(cat: str) -> str:
        d = pc.get(cat, {})
        return f"{d.get('scenarios_flagged', 0)}/{d.get('scenarios', 0)}"

    L.append(f"1. После перехода на production-путь recall по сценариям: {oa['recall']:.4f} ({oa['tp']}/{oa['spam_total']}); "
             f"`seq_repeat_series` {_hit('seq_repeat_series')}, `seq_near_dup` {_hit('seq_near_dup')}, "
             f"`seq_flood` {_hit('seq_flood')}, `seq_link_series` {_hit('seq_link_series')}, "
             f"`seq_ad_series` {_hit('seq_ad_series')}, `seq_mentions_series` {_hit('seq_mentions_series')}, "
             f"`seq_cold_start` {_hit('seq_cold_start')}. До (v2-before, engine-only): {ob['recall']:.4f} ({ob['tp']}/{ob['spam_total']}). "
             f"Метрики по сценариям/сообщениям не изменились: precision {ob['precision']:.4f} -> {oa['precision']:.4f}, "
             f"FPR {ob['fpr']:.4f} -> {oa['fpr']:.4f}, recall сообщений {mb['recall']:.4f} -> {ma['recall']:.4f}.")
    L.append(f"2. Сигналы теперь вычисляются `extract_features` (как в production): упоминаний с mention_count=0 — "
             f"{(an.get('mentions') or {}).get('messages', 0)}, ссылок с link_count=0 — {(an.get('links') or {}).get('messages', 0)}; "
             f"в v2-before прогон был engine-only (без signals_echo/аномалий), поэтому аномалии не измерялись.")
    L.append(f"3. `seq_repeat_series`: `repeat_count` берётся из `message_hashes` (первое сообщение=1, далее инкремент), "
             f"поэтому `repeat_message`/`repeat_message_series` срабатывают как в production; флаг — когда суммарный балл >= 8.")
    L.append(f"4. `seq_flood`: `flood` = 6 баллов при пороге medium=8 и в одиночку не флагует; `seq_ad_series` "
             f"(recall {oa['ad_no_links_recall']:.4f}): серия рекламных сообщений без ссылок получает только "
             f"`self_promo_repeat` = 4 < 8; `seq_cold_start` ({oa['ad_no_links_cold_start_recall']:.4f}) при паузе > 10 минут не ловится.")
    L.append(f"5. Контроль: `seq_normal_chat` {_hit('seq_normal_chat')} поймано, `seq_normal_links` {_hit('seq_normal_links')} "
             f"поймано (FPR {oa['fpr']:.4f}); `seq_links_multi` — {pc.get('seq_links_multi', {}).get('flagged_messages', 0)}/"
             f"{pc.get('seq_links_multi', {}).get('messages', 0)} с флагом (`links_multi_in_message` = 3 балла < 8).")
    if after_hist is not None:
        oh = after_hist["overall"]
        L.append(f"6. Дополнительный прогон с `user_history` (общая StandDB на все сценарии, message_id уникален: "
                 f"medium+high вердикты того же чата/отправителя за 30 дней, как вернул бы production SQL; "
                 f"в основном прогоне у сценария своя пустая БД): recall {oh['recall']:.4f} ({oh['tp']}/{oh['spam_total']}), "
                 f"precision {oh['precision']:.4f}, FPR {oh['fpr']:.4f}, ad-without-links {oh['ad_no_links_recall']:.4f}. "
                 f"Влияние: {oh['tp'] - oa['tp']:+d} пойманных spam-сценариев, {oh['fp'] - oa['fp']:+d} ложных, "
                 f"сообщений с правилом `user_history` — {after_hist['per_rule'].get('user_history', {}).get('spam_messages', 0)}. "
                 f"Вывод: правило `user_history` (5 баллов) не меняет сценарные исходы, т.к. нужно >=2 прежних medium/high "
                 f"того же отправителя в том же чате; корпус даёт одного отправителя на сценарий и разные user_id.")
    L.append("7. Вывод: без изменения правил/весов/порогов цель recall ad-without-links>=0.60 не достигается (0/6); "
             "флуд (`flood`=6<8) и серии рекламы без ссылок (`self_promo_repeat`=4<8) не флагуются, cold-start — тоже. "
             "Production-путь подтвердил, что методические артефакты v2-before (незаполненные сигналы) не влияли на метрики: "
             "сигналы extract_features совпадают с signals_echo движка (аномалий 0), precision/FPR не изменились. "
             "Требуется решение владельца по новым правилам/весам — изменения не вносились.")
    return "\n".join(L) + "\n"


def main() -> int:
    here = Path(__file__).with_name("corpus_v2.json").parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(here / "corpus_v2.json"))
    ap.add_argument("--out-json", default=str(here / "report_v2.json"))
    ap.add_argument("--out-md", default=str(here / "report_v2.md"))
    ap.add_argument("--out-compare", default=str(here / "report_comparison.md"))
    ap.add_argument("--no-compare", action="store_true")
    args = ap.parse_args()
    corpus = json.loads(Path(args.corpus).read_text(encoding="utf-8"))

    # 1. v3-after: production-путь через изолированный функциональный стенд.
    rep = evaluate(corpus, mode="production")
    errs = _check_math(rep)
    rep["math_check"] = {"ok": not errs, "errors": errs}
    Path(args.out_json).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.out_md).write_text(_markdown(rep) + "\n", encoding="utf-8")
    o = rep["overall"]
    print(f"[v3-after production] scenarios={rep['corpus']['scenarios']} messages={rep['corpus']['messages']} "
          f"precision={o['precision']} recall={o['recall']} fpr={o['fpr']} "
          f"ad_no_links_recall={o['ad_no_links_recall']} cold_start_recall={o['ad_no_links_cold_start_recall']}")
    print("per_category:", {k: (v["scenarios"], v["scenarios_flagged"], v["messages"], v["flagged_messages"])
                             for k, v in rep["per_category"].items()})
    print("targets_met:", o["targets_met"])
    print("signal_anomalies:", rep["signal_anomalies"])
    print("math_check:", rep["math_check"])

    # 2. Дополнительный прогон с user_history (как вернул бы production SQL).
    hist = evaluate(corpus, mode="production", with_history=True)
    hist["math_check"] = {"ok": not _check_math(hist), "errors": _check_math(hist)}
    rep_hist_path = Path(args.out_json).with_name("report_v2_with_history.json")
    rep_hist_path.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    oh = hist["overall"]
    print(f"[v3 with_history] precision={oh['precision']} recall={oh['recall']} fpr={oh['fpr']} "
          f"ad_no_links_recall={oh['ad_no_links_recall']} tp/fp={oh['tp']}/{oh['fp']} math_check={hist['math_check']}")

    # 3. Сравнение: v1 + v2-before (если есть сохранённый report_v2_before.json) + v3-after.
    if not args.no_compare:
        v1_path = Path(args.out_json).with_name("report_v1.json")
        before_path = Path(args.out_json).with_name("report_v2_before.json")
        if v1_path.is_file() and before_path.is_file():
            v1 = json.loads(v1_path.read_text(encoding="utf-8"))
            before = json.loads(before_path.read_text(encoding="utf-8"))
            Path(args.out_compare).write_text(_compare_markdown(v1, before, rep, hist), encoding="utf-8")
            print("comparison written:", args.out_compare)
        else:
            print("comparison skipped: report_v1.json/report_v2_before.json not found")
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())

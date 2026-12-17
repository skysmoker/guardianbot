"""Сравнение отчётов оценки качества модерации (B: v1 одиночные vs v2 последовательности).

Запуск: python tests/quality/compare_reports.py
Читает report_v1.json и report_v2.json, пишет report_comparison.md (и печатает сводку).
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent


def _load(name: str) -> dict:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def build() -> str:
    v1 = _load("report_v1.json")
    v2 = _load("report_v2.json")
    o1, o2 = v1["overall"], v2["overall"]
    m2 = v2["per_message"]
    L: list[str] = []
    L.append("# Сравнение оценки качества модерации: v1 (одиночные) vs v2 (последовательности)\n")
    L.append("Правила, веса, пороги и RULES_VERSION не менялись; оба прогона — на одном и том же коде движка.\n")
    L.append("## Сводка\n")
    L.append("| Метрика | v1 (309 одиночных) | v2 сценарии (54) | v2 сообщения (242) | Цель |")
    L.append("|---|---:|---:|---:|---|")
    L.append(f"| Precision | {o1['precision']:.4f} | {o2['precision']:.4f} | {m2['precision']:.4f} | >= 0.85 |")
    L.append(f"| Recall (все spam) | {o1['recall']:.4f} | {o2['recall']:.4f} | {m2['recall']:.4f} | — |")
    L.append(f"| Recall ad-without-links | {o1['ad_no_links_recall']:.4f} | {o2['ad_no_links_recall']:.4f} | — | >= 0.60 |")
    L.append(f"| FPR (normal) | {o1['fpr']:.4f} | {o2['fpr']:.4f} | {m2['fpr']:.4f} | <= 0.02 |")
    L.append(f"| TP / FN / FP / TN | {o1['tp']}/{o1['fn']}/{o1['fp']}/{o1['tn']} | {o2['tp']}/{o2['fn']}/{o2['fp']}/{o2['tn']} | "
             f"{m2['tp']}/{m2['fn']}/{m2['fp']}/{m2['tn']} | — |")
    L.append(f"| Цели выполнены | {o1['targets_met']} | {o2['targets_met']} | — | все три |")
    L.append(f"| Самопроверка арифметики | {v1.get('math_check')} | {v2.get('math_check')} | — | ok=true |")
    L.append("\n## v2: по категориям сценариев\n")
    L.append("| Категория | Сценариев | Поймано сценариев | Сообщений | С флагом |")
    L.append("|---|---:|---:|---:|---:|")
    for cat, d in v2["per_category"].items():
        L.append(f"| {cat} | {d['scenarios']} | {d['scenarios_flagged']} | {d['messages']} | {d['flagged_messages']} |")
    L.append("\n## Правила: v1 (по сообщениям) vs v2 (по сообщениям)\n")
    L.append("| Правило | v1 spam hits | v1 normal FP | v1 borderline | v2 spam сообщений | v2 spam с флагом | v2 normal сообщений | v2 normal с флагом | v2 borderline |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    rules = sorted(set(v1["per_rule"]) | set(v2["per_rule"]))
    for rule in rules:
        a = v1["per_rule"].get(rule, {})
        b = v2["per_rule"].get(rule, {})
        L.append(f"| {rule} | {a.get('spam_hits', 0)} | {a.get('normal_fp', 0)} | {a.get('borderline', 0)} | "
                 f"{b.get('spam_messages', 0)} | {b.get('spam_flagged', 0)} | {b.get('normal_messages', 0)} | "
                 f"{b.get('normal_flagged', 0)} | {b.get('borderline_messages', 0)} |")
    L.append("\n## Ключевые наблюдения\n")
    pc2 = v2["per_category"]
    pc1 = v1["per_category"]

    def _hit(cat: str) -> str:
        d = pc2.get(cat, {})
        return f"{d.get('scenarios_flagged', 0)}/{d.get('scenarios', 0)}"

    L.append(f"1. Одиночные сообщения: recall {o1['recall']:.4f} — движок ловит только `spam_obvious` "
             f"({pc1['spam_obvious']['flagged']}/{pc1['spam_obvious']['total']}); реклама без ссылок "
             f"({pc1['ad_no_links']['flagged']}/{pc1['ad_no_links']['total']}) и подозрительные ссылки без маркеров "
             f"({pc1['suspicious_links']['flagged']}/{pc1['suspicious_links']['total']}) не флагуются. "
             f"Precision={o1['precision']:.4f}, FPR={o1['fpr']:.4f}.")
    L.append(f"2. Последовательности: по сценариям recall {o2['recall']:.4f} ({o2['tp']}/{o2['spam_total']}); "
             f"`seq_near_dup` {_hit('seq_near_dup')}, `seq_link_series` {_hit('seq_link_series')}, "
             f"`seq_repeat_series` {_hit('seq_repeat_series')}, `seq_flood` {_hit('seq_flood')}, "
             f"`seq_ad_series` {_hit('seq_ad_series')}, `seq_mentions_series` {_hit('seq_mentions_series')}, "
             f"`seq_cold_start` {_hit('seq_cold_start')}.")
    L.append("3. `seq_repeat_series`: в прогоне через `analyze()` без `repeat_count` правила `repeat_message`/"
             "`repeat_message_series` не срабатывают (в production `repeat_count` передаёт ModerationService из "
             "message_hashes); флаг появляется только при совпадении с self_promo_repeat (4 балла) и др. правилами.")
    L.append("4. `seq_flood`: `flood` даёт 6 баллов при пороге medium=8 и в одиночку не флагует; `self_promo_repeat` "
             "не срабатывает, т.к. короткие фразы не содержат рекламных маркеров.")
    L.append(f"5. `seq_ad_series` (recall ad-without-links {o2['ad_no_links_recall']:.4f}): серия из 3–4 рекламных "
             f"сообщений без ссылок получает только self_promo_repeat = 4 < 8; `seq_cold_start` "
             f"({o2['ad_no_links_cold_start_recall']:.4f}) при паузе > 10 минут не ловится.")
    an = v2.get("signal_anomalies") or {}
    L.append(f"6. `seq_mentions_series`: сообщений с упоминаниями в тексте, но с mention_count=0 от движка — "
             f"{(an.get('mentions') or {}).get('messages', 0)} (MessageInput.mention_count передаёт вызывающий код; "
             f"движок упоминания в тексте сам не считает).")
    L.append(f"7. Контроль: `seq_normal_chat` {_hit('seq_normal_chat')} поймано, `seq_normal_links` "
             f"{_hit('seq_normal_links')} поймано (FPR {o2['fpr']:.4f}); `seq_links_multi` — "
             f"{pc2.get('seq_links_multi', {}).get('flagged_messages', 0)}/{pc2.get('seq_links_multi', {}).get('messages', 0)} "
             f"с флагом (links_multi_in_message=3 балла).")
    L.append("8. Вывод: без изменения правил/весов/порогов цели recall ad-without-links>=0.60 и покрытия "
             "флуда/серий повторов не достигаются; требуется решение владельца по новым правилам (ad-without-links, "
             "повторяемые фразы) и/или пересмотр весов — изменения не вносились.")
    return "\n".join(L) + "\n"


def main() -> int:
    md = build()
    out = HERE / "report_comparison.md"
    out.write_text(md, encoding="utf-8")
    print("written:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

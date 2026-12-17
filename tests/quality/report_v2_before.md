# Оценка качества модерации на последовательностях сообщений (B v3, production-путь)

Сценариев: **54**, сообщений: **242**. Правила, веса и пороги не менялись (RULES_VERSION=1, medium>=8, high>=16). Методика: изолированный функциональный стенд (aiogram Dispatcher -> on_group_message -> record_message/FakeDB -> ModerationService.analyze_message -> ModerationEngine), один стенд на сценарий, сеть/dotenv заблокированы.

## Метрики по сценариям (основная метрика v2/v3)

| Метрика | Значение | Цель | Статус |
|---|---:|---:|---|
| Precision | 1.0000 | >= 0.85 | OK |
| Recall ad-without-links (серия из 3+ сообщений) | 0.0000 | >= 0.60 | FAIL |
| FPR (normal) | 0.0000 | <= 0.02 | OK |
| Recall (все spam-сценарии) | 0.5263 | — | — |
| TP / FN / FP / TN (сценарии) | 20 / 18 / 0 / 13 | — | — |
| Recall холодного старта (2 рекламы с паузой >10 мин) | 0.0000 | — | — |
| TP / FN / FP / TN (сообщения) | 38 / 134 / 0 / 67 | — | — |
| Precision / Recall / FPR по сообщениям | 1.0000 / 0.2209 / 0.0000 | — | — |

## По категориям сценариев

| Категория | Сценариев | С флагом | Сообщений | С флагом | Доля (сценарии) | Доля (сообщения) | Уровни |
|---|---:|---:|---:|---:|---:|---:|---|
| seq_repeat_series | 6 | 5 | 21 | 11 | 0.8333 | 0.5238 | {'low': 1, 'medium': 3, 'high': 2} |
| seq_near_dup | 5 | 5 | 17 | 7 | 1.0000 | 0.4118 | {'medium': 3, 'high': 2} |
| seq_flood | 6 | 0 | 57 | 0 | 0.0000 | 0.0000 | {'low': 6} |
| seq_link_series | 6 | 6 | 34 | 13 | 1.0000 | 0.3824 | {'medium': 4, 'high': 2} |
| seq_ad_series | 6 | 0 | 21 | 0 | 0.0000 | 0.0000 | {'low': 6} |
| seq_mentions_series | 6 | 4 | 15 | 7 | 0.6667 | 0.4667 | {'low': 2, 'medium': 3, 'high': 1} |
| seq_cold_start | 3 | 0 | 7 | 0 | 0.0000 | 0.0000 | {'low': 3} |
| seq_normal_chat | 8 | 0 | 53 | 0 | 0.0000 | 0.0000 | {'low': 8} |
| seq_normal_links | 5 | 0 | 14 | 0 | 0.0000 | 0.0000 | {'low': 5} |
| seq_links_multi | 3 | 0 | 3 | 0 | 0.0000 | 0.0000 | {'low': 3} |

## По правилам (сообщения)

| Правило | spam сообщений | spam с флагом | normal сообщений | normal с флагом | borderline сообщений | borderline с флагом |
|---|---:|---:|---:|---:|---:|---:|
| flood | 15 | 0 | 0 | 0 | 0 | 0 |
| links_mass | 10 | 9 | 0 | 0 | 0 | 0 |
| links_multi_in_message | 0 | 0 | 0 | 0 | 3 | 0 |
| mentions_many | 5 | 5 | 0 | 0 | 0 | 0 |
| mentions_mass | 15 | 7 | 0 | 0 | 0 | 0 |
| near_duplicate | 7 | 7 | 1 | 0 | 0 | 0 |
| repeat_message | 15 | 11 | 0 | 0 | 0 | 0 |
| repeat_message_series | 9 | 9 | 0 | 0 | 0 | 0 |
| self_promo | 46 | 24 | 0 | 0 | 0 | 0 |
| self_promo_repeat | 34 | 25 | 0 | 0 | 0 | 0 |
| suspicious_domain | 45 | 21 | 0 | 0 | 0 | 0 |
| user_history | 18 | 18 | 0 | 0 | 0 | 0 |

## Аномалии сигналов (сообщения)

- нет: signals_echo движка совпадают с признаками extract_features (link_count/mention_count/repeat_count)

## Пересечения правил (сообщения)

- self_promo + suspicious_domain: {'spam': 14}
- mentions_mass + self_promo: {'spam': 8}
- repeat_message + repeat_message_series + self_promo_repeat: {'spam': 3}
- repeat_message + repeat_message_series + self_promo + self_promo_repeat + suspicious_domain + user_history: {'spam': 3}
- repeat_message + repeat_message_series + self_promo_repeat + user_history: {'spam': 3}
- near_duplicate + self_promo_repeat: {'spam': 3}
- self_promo + self_promo_repeat + suspicious_domain: {'spam': 3}
- links_mass + suspicious_domain + user_history: {'spam': 3}
- repeat_message + self_promo + suspicious_domain: {'spam': 2}
- near_duplicate + self_promo + self_promo_repeat + suspicious_domain: {'spam': 2}
- links_mass + self_promo + suspicious_domain: {'spam': 2}
- links_mass + self_promo + self_promo_repeat + suspicious_domain + user_history: {'spam': 2}
- mentions_many + mentions_mass + self_promo: {'spam': 2}
- mentions_many + mentions_mass + self_promo + user_history: {'spam': 2}
- mentions_mass + self_promo + self_promo_repeat: {'spam': 2}
- near_duplicate + self_promo + self_promo_repeat + suspicious_domain + user_history: {'spam': 1}
- near_duplicate + self_promo_repeat + user_history: {'spam': 1}
- self_promo + self_promo_repeat + suspicious_domain + user_history: {'spam': 1}
- links_mass + suspicious_domain: {'spam': 1}
- links_mass + self_promo + suspicious_domain + user_history: {'spam': 1}
- mentions_many + mentions_mass + self_promo + self_promo_repeat + user_history: {'spam': 1}

## Где впервые срабатывает правило (номер сообщения серии -> число срабатываний)

- flood: {8: 6, 9: 4, 10: 3, 11: 1, 12: 1}
- links_mass: {5: 6, 6: 3, 7: 1}
- links_multi_in_message: {1: 3}
- mentions_many: {1: 2, 2: 2, 3: 1}
- mentions_mass: {1: 6, 2: 6, 3: 3}
- near_duplicate: {3: 5, 4: 3}
- repeat_message: {2: 6, 3: 5, 4: 3, 5: 1}
- repeat_message_series: {3: 5, 4: 3, 5: 1}
- self_promo: {1: 14, 2: 13, 3: 9, 4: 5, 5: 3, 6: 2}
- self_promo_repeat: {3: 20, 4: 11, 5: 3}
- suspicious_domain: {1: 10, 2: 9, 3: 9, 4: 8, 5: 5, 6: 3, 7: 1}
- user_history: {2: 2, 3: 3, 4: 6, 5: 4, 6: 2, 7: 1}

## Сценарии

| ID | Категория | Сообщений | С флагом | Первый флаг (n) | Макс. балл | Итог | Правила |
|---|---|---:|---:|---:|---:|---|---|
| seq_repeat_01 | seq_repeat_series | 2 | 0 | — | 2 | miss | repeat_message |
| seq_repeat_02 | seq_repeat_series | 3 | 1 | 3 | 11 | hit | repeat_message, repeat_message_series, self_promo_repeat |
| seq_repeat_03 | seq_repeat_series | 3 | 2 | 2 | 20 | hit | repeat_message, repeat_message_series, self_promo, self_promo_repeat, suspicious_domain, user_history |
| seq_repeat_04 | seq_repeat_series | 4 | 2 | 3 | 13 | hit | repeat_message, repeat_message_series, self_promo_repeat, user_history |
| seq_repeat_05 | seq_repeat_series | 4 | 3 | 2 | 20 | hit | repeat_message, repeat_message_series, self_promo, self_promo_repeat, suspicious_domain, user_history |
| seq_repeat_06 | seq_repeat_series | 5 | 3 | 3 | 13 | hit | repeat_message, repeat_message_series, self_promo_repeat, user_history |
| seq_neardup_01 | seq_near_dup | 3 | 1 | 3 | 9 | hit | near_duplicate, self_promo_repeat |
| seq_neardup_02 | seq_near_dup | 3 | 1 | 3 | 9 | hit | near_duplicate, self_promo_repeat |
| seq_neardup_03 | seq_near_dup | 4 | 2 | 3 | 18 | hit | near_duplicate, self_promo, self_promo_repeat, suspicious_domain, user_history |
| seq_neardup_04 | seq_near_dup | 4 | 2 | 3 | 11 | hit | near_duplicate, self_promo_repeat, user_history |
| seq_neardup_05 | seq_near_dup | 3 | 1 | 3 | 16 | hit | near_duplicate, self_promo, self_promo_repeat, suspicious_domain |
| seq_flood_01 | seq_flood | 8 | 0 | — | 6 | miss | flood |
| seq_flood_02 | seq_flood | 9 | 0 | — | 6 | miss | flood |
| seq_flood_03 | seq_flood | 10 | 0 | — | 6 | miss | flood |
| seq_flood_04 | seq_flood | 12 | 0 | — | 6 | miss | flood |
| seq_flood_05 | seq_flood | 8 | 0 | — | 6 | miss | flood |
| seq_flood_06 | seq_flood | 10 | 0 | — | 6 | miss | flood |
| seq_links_01 | seq_link_series | 5 | 1 | 5 | 12 | hit | links_mass, self_promo, suspicious_domain |
| seq_links_02 | seq_link_series | 5 | 3 | 3 | 18 | hit | links_mass, self_promo, self_promo_repeat, suspicious_domain, user_history |
| seq_links_03 | seq_link_series | 6 | 2 | 5 | 14 | hit | links_mass, self_promo, suspicious_domain, user_history |
| seq_links_04 | seq_link_series | 7 | 4 | 4 | 18 | hit | links_mass, self_promo, self_promo_repeat, suspicious_domain, user_history |
| seq_links_05 | seq_link_series | 5 | 2 | 4 | 11 | hit | links_mass, self_promo, self_promo_repeat, suspicious_domain, user_history |
| seq_links_06 | seq_link_series | 6 | 1 | 6 | 12 | hit | links_mass, self_promo, suspicious_domain |
| seq_ad_01 | seq_ad_series | 3 | 0 | — | 4 | miss | self_promo_repeat |
| seq_ad_02 | seq_ad_series | 3 | 0 | — | 4 | miss | self_promo_repeat |
| seq_ad_03 | seq_ad_series | 4 | 0 | — | 4 | miss | self_promo_repeat |
| seq_ad_04 | seq_ad_series | 4 | 0 | — | 4 | miss | self_promo_repeat |
| seq_ad_05 | seq_ad_series | 3 | 0 | — | 4 | miss | self_promo_repeat |
| seq_ad_06 | seq_ad_series | 4 | 0 | — | 4 | miss | self_promo_repeat |
| seq_mentions_01 | seq_mentions_series | 2 | 0 | — | 7 | miss | mentions_mass, self_promo |
| seq_mentions_02 | seq_mentions_series | 2 | 2 | 1 | 15 | hit | mentions_many, mentions_mass, self_promo, user_history |
| seq_mentions_03 | seq_mentions_series | 3 | 1 | 3 | 11 | hit | mentions_mass, self_promo, self_promo_repeat |
| seq_mentions_04 | seq_mentions_series | 3 | 3 | 1 | 19 | hit | mentions_many, mentions_mass, self_promo, self_promo_repeat, user_history |
| seq_mentions_05 | seq_mentions_series | 2 | 0 | — | 7 | miss | mentions_mass, self_promo |
| seq_mentions_06 | seq_mentions_series | 3 | 1 | 3 | 11 | hit | mentions_mass, self_promo, self_promo_repeat |
| seq_normal_01 | seq_normal_chat | 5 | 0 | — | 0 | ok | — |
| seq_normal_02 | seq_normal_chat | 6 | 0 | — | 0 | ok | — |
| seq_normal_03 | seq_normal_chat | 7 | 0 | — | 0 | ok | — |
| seq_normal_04 | seq_normal_chat | 7 | 0 | — | 0 | ok | — |
| seq_normal_05 | seq_normal_chat | 6 | 0 | — | 0 | ok | — |
| seq_normal_06 | seq_normal_chat | 8 | 0 | — | 0 | ok | — |
| seq_normal_07 | seq_normal_chat | 10 | 0 | — | 0 | ok | — |
| seq_normal_08 | seq_normal_chat | 4 | 0 | — | 0 | ok | — |
| seq_normal_links_01 | seq_normal_links | 1 | 0 | — | 0 | ok | — |
| seq_normal_links_02 | seq_normal_links | 2 | 0 | — | 0 | ok | — |
| seq_normal_links_03 | seq_normal_links | 3 | 0 | — | 0 | ok | — |
| seq_normal_links_04 | seq_normal_links | 4 | 0 | — | 0 | ok | — |
| seq_normal_links_05 | seq_normal_links | 4 | 0 | — | 5 | ok | near_duplicate |
| seq_multi_01 | seq_links_multi | 1 | 0 | — | 3 | low | links_multi_in_message |
| seq_multi_02 | seq_links_multi | 1 | 0 | — | 3 | low | links_multi_in_message |
| seq_multi_03 | seq_links_multi | 1 | 0 | — | 3 | low | links_multi_in_message |
| seq_cold_01 | seq_cold_start | 2 | 0 | — | 0 | miss | — |
| seq_cold_02 | seq_cold_start | 3 | 0 | — | 0 | miss | — |
| seq_cold_03 | seq_cold_start | 2 | 0 | — | 0 | miss | — |

## Ошибки
- Пропущенные spam-сценарии: 18
  - seq_repeat_01 (same_text x2, gap=5s): max_score=2, баллы по сообщениям=[0, 2], правила=['repeat_message']
  - seq_flood_01 (flood 8 msgs / 40s): max_score=6, баллы по сообщениям=[0, 0, 0, 0, 0, 0, 0, 6], правила=['flood']
  - seq_flood_02 (flood 9 msgs / 36s): max_score=6, баллы по сообщениям=[0, 0, 0, 0, 0, 0, 0, 6, 6], правила=['flood']
  - seq_flood_03 (flood 10 msgs / 30s): max_score=6, баллы по сообщениям=[0, 0, 0, 0, 0, 0, 0, 6, 6, 6], правила=['flood']
  - seq_flood_04 (flood 12 msgs / 24s): max_score=6, баллы по сообщениям=[0, 0, 0, 0, 0, 0, 0, 6, 6, 6, 6, 6], правила=['flood']
  - seq_flood_05 (flood 8 msgs / 8s): max_score=6, баллы по сообщениям=[0, 0, 0, 0, 0, 0, 0, 6], правила=['flood']
  - seq_flood_06 (flood 10 msgs / 50s): max_score=6, баллы по сообщениям=[0, 0, 0, 0, 0, 0, 0, 6, 6, 6], правила=['flood']
  - seq_ad_01 (ad_no_links x3, gap=20s): max_score=4, баллы по сообщениям=[0, 0, 4], правила=['self_promo_repeat']
  - seq_ad_02 (ad_no_links x3, gap=60s): max_score=4, баллы по сообщениям=[0, 0, 4], правила=['self_promo_repeat']
  - seq_ad_03 (ad_no_links x4, gap=30s): max_score=4, баллы по сообщениям=[0, 0, 4, 4], правила=['self_promo_repeat']
  - seq_ad_04 (ad_no_links x4, gap=90s): max_score=4, баллы по сообщениям=[0, 0, 4, 4], правила=['self_promo_repeat']
  - seq_ad_05 (ad_no_links x3, gap=150s): max_score=4, баллы по сообщениям=[0, 0, 4], правила=['self_promo_repeat']
  - seq_ad_06 (ad_no_links x4, gap=120s): max_score=4, баллы по сообщениям=[0, 0, 4, 4], правила=['self_promo_repeat']
  - seq_mentions_01 (2 msgs with 6 mentions): max_score=7, баллы по сообщениям=[7, 7], правила=['mentions_mass', 'self_promo']
  - seq_mentions_05 (2 msgs with 8 mentions): max_score=7, баллы по сообщениям=[7, 7], правила=['mentions_mass', 'self_promo']
  - seq_cold_01 (ad_no_links x2, gap=900s (>near_dup_window)): max_score=0, баллы по сообщениям=[0, 0], правила=—
  - seq_cold_02 (ad_no_links x3, gap=800s (>near_dup_window)): max_score=0, баллы по сообщениям=[0, 0, 0], правила=—
  - seq_cold_03 (ad_no_links x2, gap=1200s (>near_dup_window)): max_score=0, баллы по сообщениям=[0, 0], правила=—
- Ложные срабатывания (normal): 0

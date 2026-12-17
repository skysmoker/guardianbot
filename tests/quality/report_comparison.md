# Сравнение оценки качества модерации: v1 (одиночные) vs v2-before (engine-only) vs v3-after (production-путь)

Правила, веса, пороги и RULES_VERSION не менялись; прогоны на одном и том же коде движка (RULES_VERSION=1, medium>=8, high>=16). Изменена только методика измерения:
- **v2-before** — прежний вызов `engine.analyze(MessageInput(...))` без `extract_features`, `repeat_count`, сущностей и `user_history`;
- **v3-after** — зеркало production: изолированный функциональный стенд (aiogram Dispatcher -> `on_group_message` -> `record_message`/FakeDB -> `ModerationService.analyze_message` -> `ModerationEngine`), как в functional-тестах.

## Сводка: до / после

| Метрика | v1 (309 одиночных) | v2-before сценарии (54) | v3-after сценарии (54) | v2-before сообщения (242) | v3-after сообщения (242) | Цель |
|---|---:|---:|---:|---:|---:|---|
| Precision | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | >= 0.85 |
| Recall (все spam) | 0.1495 | 0.5263 | 0.5263 | 0.2209 | 0.2209 | — |
| Recall ad-without-links | 0.0000 | 0.0000 | 0.0000 | — | — | >= 0.60 |
| Recall cold start | — | 0.0000 | 0.0000 | — | — | — |
| FPR (normal) | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | <= 0.02 |
| TP / FN / FP / TN (сценарии) | 32/182/0/75 | 20/18/0/13 | 20/18/0/13 | — | — | — |
| TP / FN / FP / TN (сообщения) | — | — | — | 38/134/0/67 | 38/134/0/67 | — |
| Цели выполнены | prec: OK, ad_no_links: FAIL, fpr: OK (не все цели) | prec: OK, ad_no_links: FAIL, fpr: OK (не все цели) | prec: OK, ad_no_links: FAIL, fpr: OK (не все цели) | — | — | все три |
| Самопроверка арифметики | ok | ok | ok | — | — | ok=true |

## Сценарии по категориям: до / после

| Категория | Сценариев | Поймано v2-before | Поймано v3-after | Сообщений | С флагом v2-before | С флагом v3-after |
|---|---:|---:|---:|---:|---:|---:|
| seq_repeat_series | 6 | 5 | 5 | 21 | 11 | 11 |
| seq_near_dup | 5 | 5 | 5 | 17 | 7 | 7 |
| seq_flood | 6 | 0 | 0 | 57 | 0 | 0 |
| seq_link_series | 6 | 6 | 6 | 34 | 13 | 13 |
| seq_ad_series | 6 | 0 | 0 | 21 | 0 | 0 |
| seq_mentions_series | 6 | 4 | 4 | 15 | 7 | 7 |
| seq_cold_start | 3 | 0 | 0 | 7 | 0 | 0 |
| seq_normal_chat | 8 | 0 | 0 | 53 | 0 | 0 |
| seq_normal_links | 5 | 0 | 0 | 14 | 0 | 0 |
| seq_links_multi | 3 | 0 | 0 | 3 | 0 | 0 |

## Правила: v2-before vs v3-after (сообщения)

| Правило | before spam сообщений | before spam с флагом | after spam сообщений | after spam с флагом | after normal сообщений | after normal с флагом | after borderline сообщений |
|---|---:|---:|---:|---:|---:|---:|---:|
| flood | 15 | 0 | 15 | 0 | 0 | 0 | 0 |
| links_mass | 10 | 9 | 10 | 9 | 0 | 0 | 0 |
| links_multi_in_message | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| mentions_many | 5 | 5 | 5 | 5 | 0 | 0 | 0 |
| mentions_mass | 15 | 7 | 15 | 7 | 0 | 0 | 0 |
| near_duplicate | 7 | 7 | 7 | 7 | 1 | 0 | 0 |
| repeat_message | 15 | 11 | 15 | 11 | 0 | 0 | 0 |
| repeat_message_series | 9 | 9 | 9 | 9 | 0 | 0 | 0 |
| self_promo | 46 | 24 | 46 | 24 | 0 | 0 | 0 |
| self_promo_repeat | 34 | 25 | 34 | 25 | 0 | 0 | 0 |
| suspicious_domain | 45 | 21 | 45 | 21 | 0 | 0 | 0 |
| user_history | 18 | 18 | 18 | 18 | 0 | 0 | 0 |

## Ключевые наблюдения (v3, production-путь)

1. После перехода на production-путь recall по сценариям: 0.5263 (20/38); `seq_repeat_series` 5/6, `seq_near_dup` 5/5, `seq_flood` 0/6, `seq_link_series` 6/6, `seq_ad_series` 0/6, `seq_mentions_series` 4/6, `seq_cold_start` 0/3. До (v2-before, engine-only): 0.5263 (20/38). Метрики по сценариям/сообщениям не изменились: precision 1.0000 -> 1.0000, FPR 0.0000 -> 0.0000, recall сообщений 0.2209 -> 0.2209.
2. Сигналы теперь вычисляются `extract_features` (как в production): упоминаний с mention_count=0 — 0, ссылок с link_count=0 — 0; в v2-before прогон был engine-only (без signals_echo/аномалий), поэтому аномалии не измерялись.
3. `seq_repeat_series`: `repeat_count` берётся из `message_hashes` (первое сообщение=1, далее инкремент), поэтому `repeat_message`/`repeat_message_series` срабатывают как в production; флаг — когда суммарный балл >= 8.
4. `seq_flood`: `flood` = 6 баллов при пороге medium=8 и в одиночку не флагует; `seq_ad_series` (recall 0.0000): серия рекламных сообщений без ссылок получает только `self_promo_repeat` = 4 < 8; `seq_cold_start` (0.0000) при паузе > 10 минут не ловится.
5. Контроль: `seq_normal_chat` 0/8 поймано, `seq_normal_links` 0/5 поймано (FPR 0.0000); `seq_links_multi` — 0/3 с флагом (`links_multi_in_message` = 3 балла < 8).
6. Дополнительный прогон с `user_history` (общая StandDB на все сценарии, message_id уникален: medium+high вердикты того же чата/отправителя за 30 дней, как вернул бы production SQL; в основном прогоне у сценария своя пустая БД): recall 0.5263 (20/38), precision 1.0000, FPR 0.0000, ad-without-links 0.0000. Влияние: +0 пойманных spam-сценариев, +0 ложных, сообщений с правилом `user_history` — 18. Вывод: правило `user_history` (5 баллов) не меняет сценарные исходы, т.к. нужно >=2 прежних medium/high того же отправителя в том же чате; корпус даёт одного отправителя на сценарий и разные user_id.
7. Вывод: без изменения правил/весов/порогов цель recall ad-without-links>=0.60 не достигается (0/6); флуд (`flood`=6<8) и серии рекламы без ссылок (`self_promo_repeat`=4<8) не флагуются, cold-start — тоже. Production-путь подтвердил, что методические артефакты v2-before (незаполненные сигналы) не влияли на метрики: сигналы extract_features совпадают с signals_echo движка (аномалий 0), precision/FPR не изменились. Требуется решение владельца по новым правилам/весам — изменения не вносились.

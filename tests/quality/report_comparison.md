# Сравнение оценки качества модерации: v1 (одиночные) vs v2 (последовательности)

Правила, веса, пороги и RULES_VERSION не менялись; оба прогона — на одном и том же коде движка.

## Сводка

| Метрика | v1 (309 одиночных) | v2 сценарии (54) | v2 сообщения (242) | Цель |
|---|---:|---:|---:|---|
| Precision | 1.0000 | 1.0000 | 1.0000 | >= 0.85 |
| Recall (все spam) | 0.1495 | 0.3421 | 0.1337 | — |
| Recall ad-without-links | 0.0000 | 0.0000 | — | >= 0.60 |
| FPR (normal) | 0.0000 | 0.0000 | 0.0000 | <= 0.02 |
| TP / FN / FP / TN | 32/182/0/75 | 13/25/0/13 | 23/149/0/67 | — |
| Цели выполнены | {'precision': True, 'ad_no_links_recall': False, 'fpr_normal': True} | {'precision': True, 'ad_no_links_recall': False, 'fpr_normal': True} | — | все три |
| Самопроверка арифметики | {'ok': True, 'errors': []} | {'ok': True, 'errors': []} | — | ok=true |

## v2: по категориям сценариев

| Категория | Сценариев | Поймано сценариев | Сообщений | С флагом |
|---|---:|---:|---:|---:|
| seq_repeat_series | 6 | 2 | 21 | 3 |
| seq_near_dup | 5 | 5 | 17 | 7 |
| seq_flood | 6 | 0 | 57 | 0 |
| seq_link_series | 6 | 6 | 34 | 13 |
| seq_ad_series | 6 | 0 | 21 | 0 |
| seq_mentions_series | 6 | 0 | 15 | 0 |
| seq_cold_start | 3 | 0 | 7 | 0 |
| seq_normal_chat | 8 | 0 | 53 | 0 |
| seq_normal_links | 5 | 0 | 14 | 0 |
| seq_links_multi | 3 | 0 | 3 | 0 |

## Правила: v1 (по сообщениям) vs v2 (по сообщениям)

| Правило | v1 spam hits | v1 normal FP | v1 borderline | v2 spam сообщений | v2 spam с флагом | v2 normal сообщений | v2 normal с флагом | v2 borderline |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| flood | 0 | 0 | 0 | 15 | 0 | 0 | 0 | 0 |
| links_many_in_message | 18 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| links_mass | 18 | 0 | 0 | 10 | 9 | 0 | 0 | 0 |
| links_multi_in_message | 32 | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| near_duplicate | 0 | 0 | 0 | 7 | 7 | 1 | 0 | 0 |
| self_promo | 84 | 0 | 0 | 31 | 15 | 0 | 0 | 0 |
| self_promo_repeat | 0 | 0 | 0 | 34 | 16 | 0 | 0 | 0 |
| suspicious_domain | 110 | 0 | 0 | 45 | 19 | 0 | 0 | 0 |

## Ключевые наблюдения

1. Одиночные сообщения: recall 0.1495 — движок ловит только `spam_obvious` (32/90); реклама без ссылок (0/74) и подозрительные ссылки без маркеров (0/50) не флагуются. Precision=1.0000, FPR=0.0000.
2. Последовательности: по сценариям recall 0.3421 (13/38); `seq_near_dup` 5/5, `seq_link_series` 6/6, `seq_repeat_series` 2/6, `seq_flood` 0/6, `seq_ad_series` 0/6, `seq_mentions_series` 0/6, `seq_cold_start` 0/3.
3. `seq_repeat_series`: в прогоне через `analyze()` без `repeat_count` правила `repeat_message`/`repeat_message_series` не срабатывают (в production `repeat_count` передаёт ModerationService из message_hashes); флаг появляется только при совпадении с self_promo_repeat (4 балла) и др. правилами.
4. `seq_flood`: `flood` даёт 6 баллов при пороге medium=8 и в одиночку не флагует; `self_promo_repeat` не срабатывает, т.к. короткие фразы не содержат рекламных маркеров.
5. `seq_ad_series` (recall ad-without-links 0.0000): серия из 3–4 рекламных сообщений без ссылок получает только self_promo_repeat = 4 < 8; `seq_cold_start` (0.0000) при паузе > 10 минут не ловится.
6. `seq_mentions_series`: сообщений с упоминаниями в тексте, но с mention_count=0 от движка — 15 (MessageInput.mention_count передаёт вызывающий код; движок упоминания в тексте сам не считает).
7. Контроль: `seq_normal_chat` 0/8 поймано, `seq_normal_links` 0/5 поймано (FPR 0.0000); `seq_links_multi` — 0/3 с флагом (links_multi_in_message=3 балла).
8. Вывод: без изменения правил/весов/порогов цели recall ad-without-links>=0.60 и покрытия флуда/серий повторов не достигаются; требуется решение владельца по новым правилам (ad-without-links, повторяемые фразы) и/или пересмотр весов — изменения не вносились.

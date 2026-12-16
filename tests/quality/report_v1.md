# Оценка качества модерации (направление B)

Корпус: **309** сообщений {'spam_obvious': 90, 'ad_no_links': 74, 'suspicious_links': 50, 'normal': 75, 'borderline': 20}; правила и пороги не менялись (RULES_VERSION=1, medium>=8, high>=16).

## Итоговые метрики

| Метрика | Значение | Цель | Статус |
|---|---:|---:|---|
| Precision (spam) | 1.0000 | >= 0.85 | OK |
| Recall ad-without-links | 0.0000 | >= 0.60 | FAIL |
| FPR (normal) | 0.0000 | <= 0.02 | OK |
| TP / FN / FP / TN | 32 / 182 / 0 / 75 | — | — |

## По категориям

| Категория | Всего | С флагом | Доля | Уровни |
|---|---:|---:|---:|---|
| spam_obvious | 90 | 32 | 0.3556 | {'low': 58, 'medium': 14, 'high': 18} |
| ad_no_links | 74 | 0 | 0.0000 | {'low': 74} |
| suspicious_links | 50 | 0 | 0.0000 | {'low': 50} |
| normal | 75 | 0 | 0.0000 | {'low': 75} |
| borderline | 20 | 0 | 0.0000 | {'low': 20} |

## По правилам

| Правило | spam hits | normal FP | borderline |
|---|---:|---:|---:|
| links_many_in_message | 18 | 0 | 0 |
| links_mass | 18 | 0 | 0 |
| links_multi_in_message | 32 | 0 | 0 |
| self_promo | 84 | 0 | 0 |
| suspicious_domain | 110 | 0 | 0 |

## Пересечения правил

- self_promo + suspicious_domain: 52
- links_many_in_message + links_mass + links_multi_in_message + self_promo + suspicious_domain: 18
- links_multi_in_message + self_promo + suspicious_domain: 14

## Ошибки
- Пропуски (miss): 182
- Ложные срабатывания (FP): 0
- Borderline с флагом: 0; borderline без флага: 20

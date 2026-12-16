# GuardianBot 3.0 — операционный контур модерации (направление C): дизайн-предложение

Статус: **предложение, не реализовано в production**; проверено изолированным прототипом
`tests/quality/ops_prototype.py` + `tests/quality/test_ops_prototype.py` (9 тестов, Fake Bot API,
без сети/БД/реальных действий в Telegram). Любое изменение архитектуры, схемы БД, прав бота
или правил выполняется только после отдельного согласования.

## 1. Цели пилота (до 2026-12-30, ограниченный продакшен-пилот)

1. Админы получают уведомления о срабатываниях `high` (и опционально `medium` после калибровки).
2. Админ вручную подтверждает (`/confirm`) или отклоняет (`/dismiss`) событие.
3. Только после ручного подтверждения и только для «очевидного спама» бот:
   - удаляет сообщение (`deleteMessage`);
   - ограничивает участника (`restrictChatMember`: запрет отправки сообщений на N часов).
4. Все действия пишутся в журнал (кто, что, когда, результат, идемпотентный ключ).
5. Kill-switch (глобальный и на чат) мгновенно запрещает любые действия бота.
6. Ошибки Telegram API (400/403/429/5xx) классифицируются, не роняют обработчик, пишутся в журнал.

Вне объёма пилота: автоматические санкции без подтверждения, изменение весов/порогов/`RULES_VERSION`,
новые правила модерации, рассылки, массовые действия.

## 2. Архитектура (изолированные компоненты)

```
Telegram Update ──► aiogram handler (on_group_message)
                        │
                        ├─► ModerationService ─► ModerationEngine (shadow, без изменений)
                        │        └─ результат (risk_level, matched_rules, ...)
                        │
                        └─► ModerationOps.on_moderation_event(...)   [новый, за kill-switch]
                                 ├─ фильтр уровня (high / medium)
                                 ├─ дедупликация уведомлений (chat_id, message_id)
                                 └─► AdminNotifier ─► Telegram Bot API (sendMessage админам)

Админ: /confirm chat:msg  /dismiss chat:msg
        │
        └─► ModerationOps.confirm/dismiss
                 ├─ проверка admin_ids (существующий ADMIN_IDS)
                 ├─ проверка kill-switch
                 ├─ идемпотентность по ключу (chat_id, message_id, action)
                 ├─ TelegramGateway: deleteMessage, restrictChatMember (retry/классификация)
                 └─► ActionJournal (журнал действий)
```

Компоненты:
- `ModerationOps` — оркестратор решений (без прямых вызовов aiogram; зависит от `TelegramGateway` и `ActionJournal`).
- `TelegramGateway` — тонкая обёртка над `aiogram.Bot` с таймаутами и классификацией `TelegramAPIError`.
- `AdminNotifier` — рассылка уведомлений по `ADMIN_IDS` с дедупликацией и rate-limit.
- `ActionJournal` — хранилище журнала (на пилоте — таблица PostgreSQL или JSONL-файл в `/opt/guardianbot/data`; решение за заказчиком).

Новые команды: `/confirm <chat_id>:<message_id>`, `/dismiss <chat_id>:<message_id>`, `/modops status`,
`/modops kill on|off`, `/modops kill_chat <chat_id> on|off` (только `ADMIN_IDS`).

## 3. Изменения схемы БД (предложение, требует согласования)

Отдельная миграция `007_moderation_ops.sql` (не трогает существующие таблицы и CHECK-ограничения):

```sql
CREATE TABLE IF NOT EXISTS moderation_actions (
    id           BIGSERIAL PRIMARY KEY,
    idem_key     TEXT NOT NULL UNIQUE,          -- '<chat_id>:<message_id>:<action>'
    chat_id      BIGINT NOT NULL,
    message_id   BIGINT NOT NULL,
    user_id      BIGINT,
    action       TEXT NOT NULL CHECK (action IN ('notify','confirm','dismiss','kill_switch')),
    actor_id     BIGINT,
    result       TEXT NOT NULL,                 -- ok | denied:* | error:<kind>
    detail       JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS moderation_actions_chat_idx ON moderation_actions (chat_id, created_at DESC);

CREATE TABLE IF NOT EXISTS moderation_ops_state (
    key        TEXT PRIMARY KEY,                -- 'kill_global' | 'kill_chat:<id>'
    value      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

Замечания:
- Миграция должна быть согласована с расхождением D1 (CHECK на `moderation_results.action/mode` в 006 против production); 007 не должна зависеть от D1.
- В production-БД миграции не применяются до отдельного решения; для пилота допустим и файловый журнал (JSONL) без изменения схемы.

## 4. Права бота в Telegram (требуют согласования владельца группы)

| Право | Зачем | Обязательно |
|---|---|---|
| `can_delete_messages` | удаление очевидного спама по `/confirm` | да |
| `can_restrict_members` | ограничение участника на N часов | да |
| `can_send_messages` (в ЛС админам) | уведомления | да |
| `can_pin_messages` / `can_invite_users` | не требуются | нет |

Бот не должен получать права администратора «без ограничений»; выдаются только два права выше.
Перед включением — проверка `getChatMember` для бота и целевого участника; если прав нет,
действие возвращает `error:forbidden` и пишется в журнал, сообщение не удаляется.

## 5. Идемпотентность и повторные доставки

- Ключ идемпотентности: `(chat_id, message_id, action)`; повторный `/confirm` возвращает
  существующую запись журнала и не вызывает Telegram API повторно.
- Повторная доставка того же Update (Telegram retry) не создаёт дубль: ключ уже в журнале.
- Уведомления дедуплицируются по `(chat_id, message_id)` в окне `notify_dedupe_seconds` (3600 с).
- Ретраи Telegram API: только `429` (по `retry_after`, не более 3 попыток) и `5xx` (экспоненциальная
  задержка, 3 попытки); `400`/`403` не ретраятся.

## 6. Обработка ошибок Telegram API

| Код | Классификация | Поведение |
|---|---|---|
| 400 Bad Request | `bad_request` | не ретраить, записать `error:delete:bad_request` |
| 403 Forbidden | `forbidden` | не ретраить, записать; админу — подсказка «проверьте права бота» |
| 429 Too Many Requests | `rate_limited` | ретрай по `retry_after` (до 3), затем `error:*:rate_limited` |
| 5xx | `server_error` | ретрай с backoff (до 3), затем запись ошибки |
| сеть/таймаут | `network` | ретрай (до 3), запись ошибки |

Ошибка уведомления одному админу не блокирует остальных; ошибка удаления не отменяет попытку
ограничения (и наоборот) — итог в журнале фиксируется как частичный (`deleted`/`restrict=403`).

## 7. Kill-switch

- `kill_switch_global` — env `MODERATION_OPS_KILL=1` (перечитывается при старте и по команде `/modops kill on|off`).
- `kill_switch_chats` — множество chat_id (env `MODERATION_OPS_KILL_CHATS` или `moderation_ops_state`).
- При активном kill-switch: `on_moderation_event` не отправляет уведомления, `confirm` возвращает
  `denied:kill_switch` и пишет запись в журнал; уже начатые вызовы Telegram не отменяются.
- Shadow-анализ и учёт сообщений продолжают работать (kill-switch касается только действий).

## 8. Журнал действий (аудит)

Поля: `idem_key, chat_id, message_id, user_id, action, actor_id, result, detail(JSONB), created_at`.
Просмотр: `/modops log [chat_id] [limit]` (только админы). Ротация/retention: 90 дней (предложение).
Персональные данные не пишутся (только id, без текста сообщений).

## 9. План изолированных тестов (Fake Bot API, без сети/БД)

1. Уведомление `high` → ровно одно сообщение каждому админу; `medium` по умолчанию не уведомляется.
2. Дедупликация уведомлений в окне.
3. `/confirm` админом → `deleteMessage` + `restrictChatMember`, запись журнала `ok`.
4. Повторный `/confirm` → без повторных вызовов API, та же запись.
5. `/confirm` не-админом → `denied:not_admin`, API не вызывается.
6. Kill-switch глобальный и на чат → `denied:kill_switch`, API не вызывается.
7. `/dismiss` → запись в журнал, API не вызывается.
8. Ошибки 400/403/429/5xx → классификация, частичный результат, без исключений наружу.
9. Ошибка уведомления одному админу не мешает остальным.
10. Инъекция часов → корректный `until` для `restrictChatMember`.

Прототип и тесты 1–10 (кроме п.9 в части «остальных админов») — в `tests/quality/ops_prototype.py`,
`tests/quality/test_ops_prototype.py` (9 тестов, все проходят на локальном Python без aiogram).

## 10. Что нужно согласовать до реализации

1. Хранилище журнала: таблица `moderation_actions` (миграция 007) или JSONL-файл на пилоте.
2. Уровни уведомлений: только `high` или `high` + `medium`.
3. Права бота в группе пилота (`can_delete_messages`, `can_restrict_members`).
4. Срок ограничения участника (по умолчанию 24 ч) и возможность снять ограничение.
5. Судьба расхождения D1 (CHECK в 006) — до применения миграций в production.

# GuardianBot 3.0 — операционный контур модерации (направление C): дизайн-предложение (v2)

Статус: **предложение, не реализовано в production**; проверено изолированным прототипом
`tests/quality/ops_prototype.py` + `tests/quality/test_ops_prototype.py` (30 тестов, Fake Bot API,
без сети/БД/реальных действий в Telegram). Любое изменение архитектуры, схемы БД, прав бота
или правил выполняется только после отдельного согласования.

Изменения v2 (по итогам ревью v1):
- **разделение операций**: удаление сообщения и ограничение участника — две независимые операции
  (`confirm_delete`, `confirm_restrict`) со своими подтверждениями, идемпотентными ключами и записями
  журнала; составной `confirm` оставлен только для совместимости и явно помечает частичное выполнение;
- **персистентность журнала**: JSONL-файл (append + fsync), идемпотентность и дедупликация уведомлений
  переживают перезапуск процесса; повреждённые строки пропускаются и считаются;
- **kill-switch на лету** (`set_kill_switch`) и приоритет запретов: не-админ → kill-switch → идемпотентность;
- **ретраи** 429 (по `retry_after`), 5xx и сетевых ошибок (backoff, до 3 попыток), 400/403 не ретраятся;
- **уведомления**: успешная отправка фиксируется в дедупликации, ошибка одной отправки не «съедает» окно;
- **секреты/приватность**: в журнал не пишется текст сообщений.

## 1. Цели пилота (до 2026-12-30, ограниченный продакшен-пилот)

1. Админы получают уведомления о срабатываниях `high` (и опционально `medium` после калибровки).
2. Админ вручную подтверждает (`/confirm_delete`, `/confirm_restrict`) или отклоняет (`/dismiss`) событие.
3. Только после ручного подтверждения и только для «очевидного спама» бот:
   - удаляет сообщение (`deleteMessage`) — по `/confirm_delete`;
   - ограничивает участника (`restrictChatMember`: запрет отправки сообщений на N часов) — по `/confirm_restrict`.
4. Все действия и запреты пишутся в журнал (кто, что, когда, результат, число попыток, идемпотентный ключ).
5. Kill-switch (глобальный и на чат) мгновенно запрещает любые действия и уведомления.
6. Ошибки Telegram API (400/403/429/5xx/сеть) классифицируются, не роняют обработчик, пишутся в журнал.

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
                                 ├─ дедупликация уведомлений (chat_id, message_id) — в журнале
                                 └─► AdminNotifier ─► Telegram Bot API (sendMessage админам)

Админ: /confirm_delete chat:msg   /confirm_restrict chat:msg   /dismiss chat:msg
        │
        └─► ModerationOps.confirm_delete / confirm_restrict / dismiss
                 ├─ проверка admin_ids (существующий ADMIN_IDS)
                 ├─ проверка kill-switch
                 ├─ идемпотентность по ключу (chat_id, message_id, action)
                 ├─ TelegramGateway: deleteMessage | restrictChatMember (retry/классификация)
                 └─► ActionJournal (журнал действий, JSONL или таблица PostgreSQL)
```

Компоненты:
- `ModerationOps` — оркестратор решений (без прямых вызовов aiogram; зависит от `TelegramGateway` и `ActionJournal`).
- `TelegramGateway` — тонкая обёртка над `aiogram.Bot` с таймаутами и классификацией `TelegramAPIError`.
- `AdminNotifier` — рассылка уведомлений по `ADMIN_IDS` с дедупликацией и rate-limit.
- `ActionJournal` — хранилище журнала: **на пилоте — JSONL-файл** `/opt/guardianbot/data/moderation_ops/journal.jsonl`
  (append + fsync, ротация по размеру); таблица PostgreSQL `moderation_actions` — опция после согласования миграции 007.

Новые команды: `/confirm_delete <chat_id>:<message_id>`, `/confirm_restrict <chat_id>:<message_id>`,
`/dismiss <chat_id>:<message_id>`, `/modops status`, `/modops kill on|off`, `/modops kill_chat <chat_id> on|off`,
`/modops log [chat_id] [limit]` (только `ADMIN_IDS`).

## 3. Разделение операций: удаление сообщения и ограничение участника

| Операция | Команда | Ключ идемпотентности | Вызов API | Журнал |
|---|---|---|---|---|
| Удалить сообщение | `/confirm_delete chat:msg` | `chat:msg:confirm_delete` | `deleteMessage` | `action=confirm_delete`, `result=ok` / `error:delete:<kind>` |
| Ограничить участника | `/confirm_restrict chat:msg` | `chat:msg:confirm_restrict` | `restrictChatMember` (until = now + 24 ч) | `action=confirm_restrict`, `result=ok` / `error:restrict:<kind>` |
| Отклонить | `/dismiss chat:msg` | `chat:msg:dismiss` | — | `action=dismiss`, `result=ok` |
| Составной (совместимость) | `/confirm chat:msg` | `chat:msg:confirm` | оба вызова последовательно | `ok` / `partial:delete=...;restrict=...` / `error:delete:...;restrict:...` |

Правила разделения:
- каждое подтверждение покрывает **только свою операцию**; отказ/ошибка одной операции не отменяет и не
  запускает другую; повторное подтверждение уже выполненной операции возвращает существующую запись журнала
  и не вызывает Telegram API (в т.ч. после перезапуска процесса — запись читается из журнала);
- `restrict_chat_member` требует известный `user_id`; он берётся из уведомления/результата модерации
  (в прототипе передаётся явно);
- в уведомлении админу показываются обе независимые команды; рекомендуется **отдельная кнопка/команда**
  на каждую операцию, чтобы нельзя было случайно ограничить участника одним нажатием «удалить»;
- частичное выполнение составного `/confirm` фиксируется как `partial:...` и не считается `ok`.

## 4. Изменения схемы БД (опция, требует согласования)

По умолчанию пилот использует JSONL-журнал и **не требует миграций**. Если выбран вариант с PostgreSQL —
отдельная миграция `007_moderation_ops.sql` (не трогает существующие таблицы и CHECK-ограничения):

```sql
CREATE TABLE IF NOT EXISTS moderation_actions (
    id           BIGSERIAL PRIMARY KEY,
    idem_key     TEXT NOT NULL UNIQUE,          -- '<chat_id>:<message_id>:<action>[:denied:<reason>]'
    chat_id      BIGINT NOT NULL,
    message_id   BIGINT NOT NULL,
    user_id      BIGINT,
    action       TEXT NOT NULL CHECK (action IN ('notify','confirm','confirm_delete','confirm_restrict','dismiss')),
    actor_id     BIGINT,
    result       TEXT NOT NULL,                 -- ok | partial:* | denied:* | error:<op>:<kind>
    detail       TEXT NOT NULL DEFAULT '',
    attempts     INTEGER NOT NULL DEFAULT 1,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS moderation_actions_chat_idx ON moderation_actions (chat_id, created_at DESC);

CREATE TABLE IF NOT EXISTS moderation_ops_state (
    key        TEXT PRIMARY KEY,                -- 'kill_global' | 'kill_chat:<id>' | 'notified:<chat>:<msg>'
    value      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

Замечания:
- `action='confirm'` (составной) в CHECK включён намеренно — для совместимости; в v1 дизайна его не было;
- denied-записи хранятся с суффиксом причины (`...:denied:not_admin`, `...:denied:kill_switch`), чтобы запреты
  не конфликтовали с ключом успешной операции и не перезаписывали друг друга;
- миграция должна быть согласована с расхождением D1 (CHECK на `moderation_results.action/mode` в 006 против
  production); 007 не должна зависеть от D1;
- в production-БД миграции не применяются до отдельного решения.

## 5. Права бота в Telegram (требуют согласования владельца группы)

| Право | Зачем | Обязательно |
|---|---|---|
| `can_delete_messages` | удаление очевидного спама по `/confirm_delete` | да (только если включено удаление) |
| `can_restrict_members` | ограничение участника на N часов по `/confirm_restrict` | да (только если включено ограничение) |
| `can_send_messages` (в ЛС админам) | уведомления | да |
| `can_pin_messages` / `can_invite_users` | не требуются | нет |

Бот не должен получать права администратора «без ограничений»; выдаются только два права выше.
Перед включением — проверка `getChatMember` для бота и целевого участника; если прав нет,
действие возвращает `error:...:forbidden` и пишется в журнал, сообщение не удаляется / участник не ограничивается.
Разделение операций позволяет выдать на первом этапе пилота только `can_delete_messages` (или только
`can_restrict_members`) и включить вторую операцию позже — независимо.

## 6. Идемпотентность, повторные доставки, перезапуск

- Ключ идемпотентности: `(chat_id, message_id, action)`; повторное подтверждение возвращает существующую запись
  журнала и не вызывает Telegram API повторно.
- Повторная доставка того же Update (Telegram retry) не создаёт дубль: ключ уже в журнале.
- Журнал пишется на диск (append + fsync) до возврата результата; после перезапуска процесса записи
  восстанавливаются из файла (последняя запись по ключу), поэтому идемпотентность сохраняется.
- Обрыв записи (неполная последняя строка) не роняет старт: строка пропускается, счётчик `corrupted_lines`.
- Уведомления дедуплицируются по `(chat_id, message_id)` в окне `notify_dedupe_seconds` (3600 с);
  фиксируется только **успешная** отправка хотя бы одному админу; ошибка отправки не «съедает» окно.
- Ретраи Telegram API: только `429` (по `retry_after`, всего до 3 попыток), `5xx` и сетевые ошибки
  (backoff 0.5 → 1.0 с, до 3 попыток); `400`/`403` не ретраятся.

## 7. Обработка ошибок Telegram API и частичное выполнение

| Код | Классификация | Поведение |
|---|---|---|
| 400 Bad Request | `bad_request` | не ретраить, записать `error:delete:bad_request` / `error:restrict:bad_request` |
| 403 Forbidden | `forbidden` | не ретраить, записать; админу — подсказка «проверьте права бота» |
| 429 Too Many Requests | `rate_limited` | ретрай по `retry_after` (до 3), затем `error:*:rate_limited` |
| 5xx | `server_error` | ретрай с backoff (до 3), затем запись ошибки |
| сеть/таймаут | `network` | ретрай (до 3), запись ошибки |

Ошибка уведомления одному админу не блокирует остальных. При раздельных операциях каждая фиксируется
отдельной записью (`ok` или `error:<op>:<kind>`), частичное выполнение отсутствует по построению.
В составном `/confirm` ошибка удаления не отменяет попытку ограничения (и наоборот) — итог фиксируется
как `partial:delete=ok;restrict=forbidden` и т.п. (не `ok`).

## 8. Kill-switch

- `kill_switch_global` — env `MODERATION_OPS_KILL=1` (перечитывается при старте и по команде `/modops kill on|off`).
- `kill_switch_chats` — множество chat_id (env `MODERATION_OPS_KILL_CHATS` или `moderation_ops_state`).
- Переключение на лету (`set_kill_switch`) действует немедленно для последующих вызовов.
- Порядок проверок: не-админ → `denied:not_admin`; kill-switch → `denied:kill_switch`; затем идемпотентность.
  Запрет важнее повтора: при активном kill-switch повторное подтверждение возвращает `denied:kill_switch`.
- При активном kill-switch: `on_moderation_event` не отправляет уведомления, подтверждения возвращают
  `denied:kill_switch` и пишут запись в журнал; уже начатые вызовы Telegram не отменяются.
- Shadow-анализ и учёт сообщений продолжают работать (kill-switch касается только действий и уведомлений).

## 9. Журнал действий (аудит)

Поля: `key, chat_id, message_id, user_id, action, actor_id, result, detail, attempts, created_at, updated_at`.
JSONL-строки: `{"type":"action","record":{...}}` и `{"type":"notify","chat_id":...,"message_id":...,"at":...}`
(последняя — только для восстановления дедупликации уведомлений после перезапуска).
Просмотр: `/modops log [chat_id] [limit]` (только админы). Ротация/retention: 90 дней (предложение).
Персональные данные не пишутся (только id, без текста сообщений).

## 10. План изолированных тестов (Fake Bot API, без сети/БД) — реализовано в v2

1. Уведомление `high` → ровно одно сообщение каждому админу; `medium` по умолчанию не уведомляется.
2. Дедупликация уведомлений в окне; истечение окна; ошибка отправки одному админу не мешает остальным.
3. `/confirm` (составной) → `deleteMessage` + `restrictChatMember`, запись журнала `ok`; повтор идемпотентен.
4. `/confirm_delete` → только удаление; `/confirm_restrict` → только ограничение; независимые ключи и записи.
5. Ошибка одной раздельной операции не блокирует другую; 400/403 не ретраятся; 429/5xx/сеть ретраятся.
6. Не-админ → `denied:not_admin`, API не вызывается (для всех операций).
7. Kill-switch глобальный/на чат/на лету → `denied:kill_switch`, уведомления не отправляются.
8. `/dismiss` → запись в журнал, API не вызывается.
9. Частичное выполнение составного `/confirm` → `partial:...`.
10. Инъекция часов → корректный `until` для `restrictChatMember`.
11. Персистентность журнала: после «перезапуска» идемпотентность и дедупликация сохраняются; повреждённая строка пропускается.

Итого 30 тестов в `tests/quality/test_ops_prototype.py` (все проходят на локальном Python без aiogram).

## 11. Что нужно согласовать до реализации

1. Хранилище журнала: JSONL-файл на пилоте (рекомендуется — без миграций) или таблица `moderation_actions` (миграция 007).
2. Уровни уведомлений: только `high` или `high` + `medium`.
3. Права бота в группе пилота (`can_delete_messages`, `can_restrict_members`) и порядок их включения.
4. Раздельные подтверждения (`/confirm_delete`, `/confirm_restrict`) как основной режим; нужен ли составной `/confirm`.
5. Срок ограничения участника (по умолчанию 24 ч) и возможность снять ограничение.
6. Судьба расхождения D1 (CHECK в 006) — до применения миграций в production.

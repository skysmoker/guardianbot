# GuardianBot — Статус проекта

## Этап 1. Подготовка инфраструктуры — ЗАВЕРШЁН

| Шаг | Статус | Результат |
|---|---|---|
| 1.1 Аудит VPS | Готово | `docs/infrastructure_audit.md` |
| 1.2 Архитектура размещения | Готово | `docs/infrastructure.md` |
| 1.3 Docker-инфраструктура | Готово | `guardianbot-postgres` (PostgreSQL 17.6) healthy; Redis не используется на этапе 1 |
| 1.4 Структура репозитория | Готово | Git-репозиторий GuardianBot, первый коммит |
| 1.5 Управление секретами | Готово | `.env` (600, вне Git), `.env.example`, `scripts/init_env.sh` |
| 1.6 Резервное копирование | Готово | `scripts/backup_postgres.sh`, `scripts/restore_postgres.sh`, проверено на тестовой БД; см. `docs/backup_restore.md` |
| 1.7 Проверки готовности | Готово | см. ниже |

## Выполненные изменения на VPS

1. Установлен только пакет `docker-compose-v2` (Compose Plugin 2.40.3) из репозитория Ubuntu.
2. Создан каталог `/opt/guardianbot` (владелец `guardianbot-agent`) с файлами репозитория.
3. Создан `.env` со случайными паролями (прикладная и административная роли PostgreSQL), права `600`.
4. Запущен Docker Compose проект `guardianbot`:
   - контейнер `guardianbot-postgres` (`postgres:17.6`, `restart: unless-stopped`, `mem_limit 256m`, `cpus 0.50`, healthcheck `pg_isready`);
   - сеть `guardianbot-network` (bridge, `172.30.11.0/24`);
   - том `guardianbot-postgres-data`.
5. Созданы роли PostgreSQL: `guardianbot_admin` (суперпользователь, только администрирование) и `guardianbot` (прикладная, без привилегий, владелец БД `guardianbot`).
6. Redis был создан при первом запуске и удалён (контейнер `guardianbot-redis` и том `guardianbot-redis-data`) — на этапе 1 не используется.
7. Настроены скрипты: `init_env.sh`, `deploy.sh`, `verify_infrastructure.sh`, `backup_postgres.sh`, `restore_postgres.sh`.
8. Подготовлены документы: `README.md`, `docs/infrastructure_audit.md`, `docs/infrastructure.md`, `docs/deployment.md`, `docs/backup_restore.md`, `docs/progress.md`.

Не изменялись: SSH (порты 22/4232), UFW, nftables/iptables, Fail2Ban, Tailscale, WireGuard, Dante, `mtproto-proxy`, системный Python, прочие пакеты и службы.

## Результаты проверок (1.7)

- Docker daemon активен; `docker compose config -q` — OK, сервис `postgres`.
- `guardianbot-postgres` — `healthy`; PostgreSQL 17.6 отвечает по паролю из внутренней сети.
- Порт 5432 не слушается на хосте, не публикуется, снаружи `100.70.196.84:5432` закрыт.
- `guardianbot` не суперпользователь, не может создавать роли; владелец БД `guardianbot`.
- Данные сохраняются после пересоздания контейнера (`down` без `-v` → `up -d`), тестовая строка сохранилась.
- Автозапуск: `restart=unless-stopped`, `docker` enabled/active.
- Бэкап создаётся, `sha256` и `pg_restore --list` проверены; восстановление в `guardianbot_restore_test` успешно (данные совпали), тестовая БД удалена.
- `mtproto-proxy` работает, не затронут.
- Потребление: `guardianbot-postgres` ~26 MiB RSS, ~0% CPU; свободно ~1.4 GiB RAM, 54G диска.

## Текущее состояние ресурсов GuardianBot

| Компонент | Состояние |
|---|---|
| `guardianbot-postgres` | запущен, healthy |
| `guardianbot-redis` | отсутствует (не используется на этапе 1) |
| `guardianbot-network` | существует |
| `guardianbot-postgres-data` | существует |

## Ограничения и замечания

- Временный полный `sudo` предоставлен администратором на период работ; `guardianbot-agent` не добавлен в группы `sudo`/`docker`. Команды Docker выполняются через `sudo -n docker ...`.
- Автозапуск бэкапа по расписанию и политика хранения копий не настроены (до согласования).
- Бэкапы хранятся на том же VPS (`/opt/guardianbot/backups`).
- Внешний Git-remote не подключён; публикация — после согласования.
- Системный Python 3.10.12 не изменялся; Python 3.12 будет в образе контейнера бота на этапе 2.

## Этап 2. Telegram-интеграция и GitHub — В РАБОТЕ (ожидается токен Telegram)

| Шаг | Статус | Результат |
|---|---|---|
| A. Подключение GitHub | Готово | `origin` → `https://github.com/skysmoker/guardianbot.git`, ветка `main`; опубликованы `5623436`, `a233472`, `3efb8e8` |
| 2.1 Структура приложения | Готово | `app/` (bot, config, logging_setup, handlers, services, database, middlewares), `docker/Dockerfile`, `requirements.txt`, сервис `bot` в Compose |
| 2.2 Конфигурация | Частично | `.env` дополнен `TELEGRAM_BOT_TOKEN` (пуст) и `ADMIN_IDS`; приложение подключается к БД прикладной ролью `guardianbot` (не суперпользователь) |
| 2.3 Минимальная функциональность | Готово | `/start`, `/help`, `/status` (только `ADMIN_IDS`), журналирование текстовых сообщений; код написан, ждёт реального токена для запуска |
| 2.4 Проверки | Частично | образ собран (`guardianbot-bot:0.2.0`), 7 unit-тестов OK, подключение к PostgreSQL OK; проверка Telegram API и ответов бота — после передачи токена |

### Проверки этапа 2 (факт)

- `docker compose config -q` — OK; сервисы `postgres`, `bot`; порты на хосте ни у одного сервиса не публикуются.
- `docker compose build bot` — успешно, образ `guardianbot-bot:0.2.0` (~160 MB, Python 3.12-slim, пользователь `guardian`).
- Импорты в образе: `aiogram 3.20.0`, `asyncpg 0.30.0`, `dotenv`; модули `app.*` импортируются.
- Unit-тесты в образе: 7 тестов, OK.
- Подключение к PostgreSQL из контейнера бота в сети `guardianbot-network` с прикладной ролью: `role: guardianbot | superuser: False | db: guardianbot | PostgreSQL 17.6`.
- Без токена контейнер завершается с `RuntimeError: TELEGRAM_BOT_TOKEN is not set` (фиктивный токен не подставляется); `.env` в образ не попадает, `POSTGRES_ADMIN_*` в контейнер бота не передаются.
- Секретов в Git/GitHub нет; `.env` в Git не отслеживается; `backups/` игнорируется.
- `mtproto-proxy` работает; `guardianbot-postgres` healthy; том `guardianbot-postgres-data` не пересоздавался.

### Не сделано (ждёт токена Telegram и ADMIN_IDS)

- Запуск контейнера `guardianbot-bot` и подключение к Telegram API (`getMe`), проверка ответов `/start`, `/help`, `/status`.
- Проверка сохранности данных после пересоздания контейнера приложения и автоперезапуска (после запуска с токеном).

## Этап 3. Учёт участников и сообщений — ЗАВЕРШЁН (2026-12-15)

| Шаг | Статус | Результат |
|---|---|---|
| 3.1 Учёт участников | Готово | `members` (`user_id`, `username`, `first_name`, `last_name`, `first_seen_at`, `last_activity_at`, `message_count`, `status`); `first_seen_at` не меняется; `message_count` растёт только при фактической регистрации нового сообщения; статус (`active`/`restricted`/`banned`/`kicked`/`left`) меняется только событиями Telegram или явными админ-действиями, обычная активность его не трогает |
| 3.2 Учёт сообщений | Готово | `messages` (метаданные, тип, признаки ссылок/упоминаний/пересылки, `text_sha256`, `is_duplicate`, `duplicate_of`, `link_count`/`mention_count`, до 10 хостов ссылок `links_hosts`); `message_hashes` (сводка повторов); полный текст, полные URL, имена упоминаний и `media_file_id` не хранятся; запись сообщения+участника+сводки атомарна (SQL-функция `record_message()`) |
| 3.3 Статистика `/stats` | Готово | участники, обработанные сообщения, сообщения и активные участники за 24 ч, новые участники за 24 ч, дата последнего обработанного сообщения; доступ только `ADMIN_IDS` |
| 3.4 Архитектура и миграции | Готово | SQL-миграции `001`–`005` в `docker/postgres-init/migrations/`, применяются при старте бота (`schema_migrations`); индексы; `UNIQUE (chat_id, message_id)`; `CHECK` статусов с `kicked`; Redis не добавлялся; БД и том не пересоздавались |
| 3.5 Telegram Privacy Mode | Готово (документация) | Описано в `README.md`: Privacy Mode по умолчанию ограничивает получение сообщений групп (нужно выключить в BotFather — только по согласованию, или права администратора); `chat_member`-апдейты — при правах администратора |
| 3.6 Тестирование | Готово | 61 unit-тест OK (локально и в образе); интеграционная проверка на реальном PostgreSQL пройдена; маркер сохранности данных пережил перезапуск контейнера бота; контрольные бэкапы созданы |

### Корректировка этапа 3 (после проверки отчёта и кода)

| Замечание | Исправление |
|---|---|
| Повторная доставка апдейта увеличивала `message_count` | Запись сообщения, участника (`message_count`) и сводки повторов перенесена в одну SQL-функцию `record_message()` (миграция `005`): `INSERT ... ON CONFLICT DO NOTHING`; при конфликте функция сразу возвращает `new_message=false` и ничего не меняет. Хендлер больше не вызывает `upsert_activity()` перед записью сообщения. |
| `upsert_activity()` превращал `restricted`/`left` в `active` | Из `ON CONFLICT DO UPDATE` убрано изменение `status`; статус меняется только `set_status()` из обработчика `chat_member` или явных админ-действий. |
| Статусы `chat_member` | Маппинг `TELEGRAM_STATUS_MAP`: `creator`/`administrator`/`member`→`active`, `restricted`→`restricted`, `left`→`left`, `kicked`→`kicked`; в `CHECK` добавлен `kicked`; события `join` (при входе/возврате), `leave` (при уходе), `kicked` пишутся в `member_events`. |
| Личные сообщения учитывались | `on_group_message()` и `on_chat_member_updated()` учитывают только `chat.type` ∈ {`group`, `supergroup`}; личные чаты, каналы и служебное игнорируются; сообщения ботов игнорируются. |
| `purge_old_data()` не удалял `member_events` | `purge_old_data(msg_retention_days DEFAULT 30, event_retention_days DEFAULT 90)` в одной транзакции удаляет устаревшие `messages` (`created_at`), `message_hashes` (`last_seen_at`), `member_events` (`created_at`) и возвращает `deleted_messages`, `deleted_hashes`, `deleted_member_events`; `members` не очищается. `/purge [дней]` показывает удалённые события. |
| Полные URL и `media_file_id` | Миграция `005` удаляет колонки `links_preview`, `mentions_preview`, `media_file_id` (старые ссылки конвертируются в хост) и добавляет `links_hosts`. `extract_features()` сохраняет только количество ссылок/упоминаний и до 10 хостов ссылок (без пути/query/fragment). |
| Тесты | Добавлен `tests/test_stage3_fixes.py` (повторная доставка, сохранение `restricted`/`left`/`kicked`/`banned`, маппинг статусов, личные чаты, retention `member_events`, атомарность при ошибке + повторная попытка, персональные данные). Обновлены `fake_db.py`, `test_accounting.py`, `test_stage3_extra.py`, `integration_check.py`. Всего 61 тест. |

### Проверки этапа 3 (факт)

- Образ `guardianbot-bot:0.2.0` пересобран (код версии `0.3.0`), контейнер бота пересоздан без `-v`; в логах: `Applied migration 001..004`, затем после корректировки `Applied migration 005_atomic_accounting`, `Telegram API connected: @Guardian_AS_Bot`, `Starting Long Polling`.
- Unit-тесты: 61 тест, OK (локально и в образе).
- Интеграционная проверка на реальном PostgreSQL (после миграции `005`): новое сообщение → участник `count=1`, `links_hosts=example.com` → 3× повторная доставка → `count` по-прежнему 1, сообщений 1, username не перезаписан → повтор текста новым сообщением → `count=2`, `is_duplicate=true`, `duplicate_of` заполнен, `repeat_count=2`, колонок в `messages` 17 (без `links_preview`/`mentions_preview`/`media_file_id`, с `links_hosts`) → статусы `restricted`/`left`/`kicked` не изменились обычными сообщениями → `purge_old(30, 90)`: `deleted_messages=1, deleted_hashes=1, deleted_member_events=1`, старые строки удалены, свежие сохранены, `members` не тронуты → статистика (members=3, messages=3, messages_24h=3, active=3, new=3) → тестовые данные удалены → `ALL INTEGRATION CHECKS PASSED`.
- Миграция `005` перед применением проверена dry-run в транзакции с `ROLLBACK`; применена автоматически при старте бота; `schema_migrations=5`.
- Функции в БД: `record_message(bigint,...,text)` и `purge_old_data(integer,integer)`; ограничение `members_status_check` допускает `kicked`.
- Таблицы: `member_events`, `members`, `message_hashes`, `messages`, `schema_migrations`; миграции: `001_members_messages`, `002_retention_indexes`, `003_moderation_metadata`, `004_member_events`, `005_atomic_accounting`; 19 индексов/ключей.
- Сохранность данных: до/после перезапуска бота счётчики строк не изменились (members=0, messages=0, message_hashes=0, member_events=0, schema_migrations=5); тестовый маркер пережил `docker compose restart bot` и удалён. Том `guardianbot-postgres-data` не пересоздавался.
- Потребление: `guardianbot-bot` ~85.7 MiB / 128 MiB, 0.00% CPU; `guardianbot-postgres` ~22.8 MiB / 256 MiB, 0.01% CPU; БД ~8 MB.
- Контрольные бэкапы: `backups/guardianbot-20261215-095236.pgdump` (до корректировки) и `backups/guardianbot-20261215-100516.pgdump` (перед миграцией `005`). Старые бэкапы не удалялись.
- `mtproto-proxy` работает, не затронут; порты БД/бота не публикуются; существующие службы и сетевые настройки не изменялись.

### Ограничения и замечания этапа 3

- Полный текст сообщений не хранится (только метаданные, хеш, количества и хосты ссылок).
- Автоматическая периодическая очистка по политике хранения не настроена (есть SQL-функция `purge_old_data(30, 90)` и команда `/purge [дней]`).
- Privacy Mode в BotFather не менялся; бот не добавлялся в реальные группы. Для получения всех сообщений группы потребуется отключение Privacy Mode или права администратора (по согласованию).
- Боты-отправители не регистрируются в `members` и не учитываются как сообщения участников (хендлер проверяет `is_bot`).
- Служебные сообщения Telegram (вход/выход, закреп, смена названия и т.п.) не пишутся в `messages`; вход участника фиксируется в `members` и `member_events`.
- `members` хранятся бессрочно; рекомендация на будущее (если потребуется): не удалять автоматически, а помечать давно неактивных/ушедших (`left`) и по отдельной согласованной политике очищать их персональные поля (username/имя/фамилия), сохраняя техническую запись `user_id`/`status`/`message_count`; срок и необходимость такой очистки не вводились.

## Этап 4 (не начат)

- Модерация/антиспам (удаление сообщений, ограничения, баны) — только после отдельного задания; Redis не добавлялся.

## Этап 4. Движок модерации (shadow mode)

| Шаг | Статус | Результат |
|---|---|---|
| 4.1 Архитектура | Готово | Пакет `app/moderation/` (config, links, signals, engine, storage, service); движок подключён к обработчику групповых сообщений только после успешной регистрации нового сообщения (`is_new=True`); учёт участников/сообщений не дублируется и не изменяется |
| 4.2 Правила | Готово | 13 правил: repeat_message, repeat_message_series, near_duplicate, flood, links_mass, links_multi_in_message, links_many_in_message, suspicious_domain, mentions_mass, mentions_many, self_promo, self_promo_repeat, user_history |
| 4.3 Оценка риска | Готово | Баллы за признак + пороги: low < 8, medium 8–15, high >= 16 (предварительные, настраиваются через env и ModerationConfig); результат: chat_id, message_id, user_id, риск-балл, признаки, объяснение, время анализа; категории не применяются как санкции |
| 4.4 Shadow mode | Готово | Только запись вердикта в `moderation_results` (action='none', mode='shadow'); engine не вызывает delete/ban/restrict; обработчик не меняет members/messages/message_hashes/member_events; ошибка БД при сохранении вердикта не ломает учёт; состояние окна — в памяти с TTL и лимитами |
| 4.5 Админ-интерфейс | Готово | `/moderation`, `/moderation_stats [дней]`, `/moderation_rules` — только ADMIN_IDS; отключение правил через env `GUARDIANBOT_DISABLED_RULES` и таблицу `moderation_rule_overrides` |
| 4.6 БД | Готово | Миграция `006_moderation_shadow`: `moderation_results` (UNIQUE chat_id,message_id; индексы), `moderation_rule_overrides`; `purge_moderation_data()`; `purge_old_data(msg_days, event_days)` дополнена `deleted_moderation_results` |
| 4.7 Тестирование | Готово | 104 unit-теста OK (61 этап 3 + 43 этапа 4), интеграционная проверка на реальном PostgreSQL пройдена |

### Проверки этапа 4 (факт)

- Миграция `006_moderation_shadow` проверена dry-run в транзакции с ROLLBACK, затем применена автоматически при старте бота; `schema_migrations` содержит 6 строк; функции `purge_old_data(integer,integer)` (4 столбца) и `purge_moderation_data(integer)`.
- Unit-тесты: 104 OK (локально и в образе) — каждое правило отдельно, комбинации, отсутствие ложных срабатываний на обычных сообщениях (включая обычные ссылки и одиночные рекламные слова без ссылки), пороги/кастомные пороги, сохранение результата, ошибка БД при сохранении, изоляция от учёта, отключение правил, админ-команды и отказ не-админам, отсутствие вызовов санкций в пакете moderation.
- Интеграционная проверка на реальном PostgreSQL: обычное сообщение → low risk, запись в moderation_results; подозрительное сообщение с комбинацией (сокращатели + @-обнаружение/спам-домен + упоминания + самореклама) → medium/high, признаки и объяснение сохранены, полный текст не сохранён; повторная запись не дублируется; правило отключается через moderation_rule_overrides; статистика и рендер команд; учётные таблицы не изменены; purge_old(30) удалил устаревшие moderation_results и оставил свежие; ошибка записи вердикта обработана без исключения; тестовые данные удалены; `ALL MODERATION INTEGRATION CHECKS PASSED`.
- Режим: shadow (санкции не реализованы и не запланированы к включению без отдельного согласования). Privacy Mode/BotFather и инфраструктура VPS не изменялись; Redis и платные API не использовались.
- Ограничения: пороги и список подозрительных доменов предварительные; автомат-планировщик purge не настроен (`/purge` и SQL-функция); состояние окна в памяти сбрасывается при перезапуске (вердикты в БД сохраняются).

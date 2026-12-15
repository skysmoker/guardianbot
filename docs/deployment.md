# GuardianBot — Развёртывание и эксплуатация

## 1. Требования

- VPS `100.70.196.84`, пользователь `guardianbot-agent` (SSH-порт 4232, вход по ключу).
- Docker Engine 29.1.3 и Docker Compose Plugin 2.40.3 (установлены).
- Временный `sudo` для команд Docker (предоставлен администратором на период работ; агент не входит в группы `sudo`/`docker`).
- Ресурсы: 1 vCPU, ~2 GiB RAM, swap отсутствует. Поэтому все лимиты (`mem_limit`, `cpus`) заданы в `docker-compose.yml`.

## 2. Расположение на VPS

```
/opt/guardianbot/            # корень репозитория (владелец guardianbot-agent)
├── .env                     # секреты, chmod 600 (в Git не хранится)
├── .env.example
├── docker-compose.yml
├── docker/postgres-init/01-create-app-role.sh
├── scripts/
│   ├── init_env.sh
│   ├── deploy.sh
│   ├── verify_infrastructure.sh
│   ├── backup_postgres.sh
│   └── restore_postgres.sh
├── backups/                 # дампы PostgreSQL (chmod 700)
└── docs/
```

## 3. Первичное развёртывание (выполнено)

Выполнялось из `guardianbot-agent` (Docker — через `sudo -n`):

1. Установлен только `docker-compose-v2`:
   ```bash
   sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker-compose-v2
   ```
2. Создан каталог `/opt/guardianbot` и скопированы файлы репозитория.
3. Создан `.env` со случайными паролями: `bash scripts/init_env.sh` (пароли не выводятся в лог).
4. Проверка конфигурации: `docker compose config -q`.
5. Запуск: `sudo -n docker compose up -d` (скачаны `postgres:17.6`, созданы сеть `guardianbot-network`, том `guardianbot-postgres-data`).
6. Проверки: `bash scripts/verify_infrastructure.sh`.

`scripts/deploy.sh` — аналогичный сценарий «с нуля»; **осторожно**: он удаляет том `guardianbot-postgres-data` и пересоздаёт инстанс. Применять только для пустого инстанса (первичная инициализация), НЕ на рабочих данных.

## 4. Ежедневная эксплуатация

| Действие | Команда |
|---|---|
| Статус | `cd /opt/guardianbot && sudo -n docker compose ps` |
| Логи | `sudo -n docker compose logs --tail 50 postgres` |
| Проверка инфраструктуры | `bash scripts/verify_infrastructure.sh` |
| Перезапуск | `sudo -n docker compose restart postgres` |
| Остановить GuardianBot | `sudo -n docker compose down` (том сохраняется) |
| Запустить снова | `sudo -n docker compose up -d` |
| Проверить автозапуск | `sudo -n docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' guardianbot-postgres` → `unless-stopped`; `systemctl is-enabled docker` → `enabled` |

**Важно:** не выполнять `docker compose down -v`, `docker system prune`, `docker volume prune` и аналогичные операции — они удаляют данные/образы/тома.

## 4.1. Сервис бота (этап 2)

`docker-compose.yml` содержит сервис `bot` (образ `guardianbot-bot:0.2.0`, собирается из `docker/Dockerfile`, Python 3.12-slim, непривилегированный пользователь `guardian`):

- `depends_on: postgres (condition: service_healthy)`;
- в контейнер передаются только прикладные переменные: `TELEGRAM_BOT_TOKEN`, `ADMIN_IDS`, `POSTGRES_HOST=guardianbot-postgres`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `APP_ENV`, `LOG_LEVEL` (административные `POSTGRES_ADMIN_*` не передаются);
- порты не публикуются; `mem_limit 128m`, `cpus 0.50`, `restart: unless-stopped`.

Запуск после заполнения `.env` (`TELEGRAM_BOT_TOKEN`, `ADMIN_IDS`):

```bash
cd /opt/guardianbot
sudo -n docker compose up -d --build bot
sudo -n docker compose logs -f bot          # ожидается "Telegram API connected: @...", "Starting Long Polling"
```

Проверка без токена (разрешена, фиктивный токен не подставляется): контейнер завершается с `RuntimeError: TELEGRAM_BOT_TOKEN is not set`.

## 4.2. GitHub и синхронизация

- `origin` = `https://github.com/skysmoker/guardianbot.git`, ветка `main`.
- После каждого подэтапа: `git status` → `git diff` → `git add` → `git commit -m "..."` → `git push origin main` (без `--force`).
- PAT не хранится в репозитории, `.env`, `.git/config` или документации; для push использовался локальный helper вне проекта. Fine-grained PAT ограничен репозиторием `skysmoker/guardianbot`.
- Ветка `main` защищена от принудительной перезаписи правилом процесса: history не переписывается.

## 4.3. Учёт участников и сообщений (этап 3)

- Миграции: `docker/postgres-init/migrations/*.sql` копируются в образ (`/app/docker/postgres-init/migrations`) и применяются автоматически при старте бота (`app/database/migrations.py`, учёт в `schema_migrations`); неприменённые — по порядку имён, каждая в своей транзакции. Миграция `005_atomic_accounting`: функция `record_message()` (атомарная запись сообщения+участника+сводки повторов), `purge_old_data(msg_days DEFAULT 30, event_days DEFAULT 90)` с удалением `member_events`, замена `links_preview`/`mentions_preview`/`media_file_id` на `links_hosts`, статус `kicked` в `CHECK`.
- Таблицы: `members`, `messages`, `message_hashes`, `member_events`, `schema_migrations`.
- Политика хранения по умолчанию: `messages` — 30 дней (`created_at`), `message_hashes` — 30 дней с последнего появления (`last_seen_at`), `member_events` — 90 дней (`created_at`), `members` — бессрочно (не очищается автоматически). Очистка: `SELECT * FROM purge_old_data(30, 90)` или команда администратора `/purge [дней]` (сообщения/повторы — N дней, события — 90 дней). Автоматический планировщик не настроен.
- Учитываются только чаты `group`/`supergroup`; личные сообщения и каналы не попадают в `members`/`messages`. Статусы `members` меняются только `chat_member` (маппинг `TELEGRAM_STATUS_MAP`: `creator`/`administrator`/`member`→`active`, `restricted`→`restricted`, `left`→`left`, `kicked`→`kicked`) или явными админ-действиями.
- Обновление после изменений кода: синхронизировать файлы в `/opt/guardianbot` → `sudo -n docker compose build bot` → `sudo -n docker compose up -d --no-deps bot` (без `-v`; том и БД сохраняются). Перед миграцией — `bash scripts/backup_postgres.sh`; миграцию `005` можно проверить dry-run в транзакции с `ROLLBACK`.
- Проверка на реальном PostgreSQL (тестовые id, данные удаляются скриптом, в т.ч. при ошибке): копия `tests/integration_check.py` в `/tmp` с правами `644`, затем `sudo -n docker run --rm --network guardianbot-network --env-file .env -v /tmp/gb_integration_check.py:/tmp/integration_check.py:ro --entrypoint python guardianbot-bot:0.2.0 /tmp/integration_check.py`.
- Unit-тесты: `python -m unittest discover -s tests -q` (61 тест; локально и в образе: `docker run --rm --entrypoint python -v /tmp/tests:/tests:ro guardianbot-bot:0.2.0 -m unittest discover -s /tests` — каталог тестов должен быть доступен пользователю `guardian` uid 10001, например `/tmp`-копия с правами 644/755).

## 4.4. Telegram: Privacy Mode и права бота

- Privacy Mode (по умолчанию у ботов BotFather): в группах бот получает только команды с упоминанием и ответы на свои сообщения; обычные сообщения участников ему не доставляются. Для полного учёта сообщений нужно отключить Privacy Mode в BotFather (`/setprivacy` → Disable) — только по согласованию с администратором; в рамках этапа 3 не выполнялось.
- При включённом Privacy Mode бот получает все сообщения группы, если он администратор группы. Апдейты `chat_member` (вход/выход/смена статуса) приходят только для чатов, где бот — администратор, и при наличии `chat_member` в `allowed_updates` (у бота используется `dispatcher.resolve_used_update_types()`).
- Необходимые права администратора для полноценной работы: чтение сообщений (назначается вместе с админкой), удаление сообщений, ограничение участников (мут/бан); при необходимости — закрепление сообщений и изменение информации. Выдача прав — вручную администратором группы; бот не добавлялся в реальные группы.
- Токен и настройки BotFather не изменялись.

## 5. Проверка работоспособности (что и как проверялось)

`scripts/verify_infrastructure.sh` проверяет:

1. PostgreSQL принимает подключения из внутренней сети (`psql -h guardianbot-postgres` из контейнера в `guardianbot-network`) — выводит версию PostgreSQL 17.6.
2. Роли: `guardianbot` — не суперпользователь (`rolsuper = f`); БД `guardianbot` существует.
3. На хосте нет слушателей 5432/6379 (`ss -lnt`).
4. `docker port guardianbot-postgres` пуст — порты не опубликованы.
5. Внешнее подключение к `100.70.196.84:5432` и `:6379` закрыто.
6. Контейнер `guardianbot-redis` и том `guardianbot-redis-data` отсутствуют.
7. Ресурсы: `docker stats` по `guardianbot-postgres` (~26–30 MiB, ~0% CPU), `free -m`.
8. `mtproto-proxy` работает и не затронут.

Отдельно проверено вручную:
- `docker compose config --services` → `postgres`.
- Healthcheck: `docker inspect -f '{{.State.Health.Status}}' guardianbot-postgres` → `healthy`.
- Сохранность данных: строка в таблице `_persist_test` сохранилась после `docker compose down` (без `-v`) и `up -d`; таблица затем удалена.
- Роль `guardianbot` не может создавать роли: `CREATE ROLE should_not_work` → `permission denied to create role`.
- Административная роль `guardianbot_admin` подключается по паролю; прикладная роль `guardianbot` подключается по паролю.
- Бэкап и восстановление (см. `docs/backup_restore.md`).

## 6. Секреты

- `.env` создаётся `scripts/init_env.sh`: случайные пароли для `guardianbot` и `guardianbot_admin`, права `600`, в Git не попадает (`.gitignore`).
- Не выводить содержимое `.env` в консоль/документацию. Для проверки использовать `grep -E ... | sed ... <redacted>`.
- Токен Telegram-бота добавляется на этапе 2 после создания бота в BotFather.

## 7. Остановка GuardianBot

```bash
cd /opt/guardianbot
sudo -n docker compose down          # остановить и удалить контейнер; том с данными остаётся
```

Полное удаление (только по решению администратора): `down -v` + `docker volume rm guardianbot-postgres-data`. Существующие проекты (`mtproto-proxy`, Dante, WireGuard, Tailscale, Fail2Ban) не затрагиваются.

## 8. Откат

- Остановить: `sudo -n docker compose down`.
- Удалить сеть/том/образ только при необходимости: `docker network rm guardianbot-network`, `docker volume rm guardianbot-postgres-data`, `docker rmi postgres:17.6` (том удалять только после согласования — данные будут потеряны).
- `docker-compose-v2` установлен из репозитория Ubuntu (`docker-compose-v2`), при необходимости снимается `apt-get remove docker-compose-v2`. Удаление плагина не удаляет Docker Engine и существующие контейнеры.

## 4.4. Движок модерации (этап 4, shadow mode)

- Миграция `006_moderation_shadow.sql`: таблицы `moderation_results` (вердикты, `UNIQUE (chat_id, message_id)`, `action='none'`, `mode='shadow'`), `moderation_rule_overrides` (отключение правил), `purge_moderation_data()`; `purge_old_data(msg_days, event_days)` теперь возвращает 4 столбца (`deleted_moderation_results`). `/purge [дней]` показывает и удалённые результаты модерации (срок — как у сообщений, 30 дн.).
- Настройка без изменения кода: `GUARDIANBOT_DISABLED_RULES=rule1,rule2` (env), `GUARDIANBOT_MEDIUM_THRESHOLD`/`GUARDIANBOT_HIGH_THRESHOLD` и окна (env), таблица `moderation_rule_overrides (rule_id, enabled)` — применяется без перезапуска.
- Проверка на реальном PostgreSQL: копия `tests/moderation_integration_check.py` в `/tmp` с правами 644, затем `sudo -n docker run --rm --network guardianbot-network --env-file .env -v /tmp/moderation_integration_check.py:/tmp/moderation_integration_check.py:ro --entrypoint python guardianbot-bot:0.2.0 /tmp/moderation_integration_check.py` (тестовые строки удаляются скриптом).
- Перед миграцией: `bash scripts/backup_postgres.sh`; обновление: `docker compose build bot` → `docker compose up -d --no-deps bot` (без `-v`). Миграция `006` проверяется dry-run в транзакции с `ROLLBACK`.

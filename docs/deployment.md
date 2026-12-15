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

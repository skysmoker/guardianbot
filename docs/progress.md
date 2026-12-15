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

## Этап 3 (не начат)

- Модерация/антиспам, тесты; Redis только при необходимости.

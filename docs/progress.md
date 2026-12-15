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

## Этап 2 (не начат)

- Контейнер `guardianbot-bot` (Python 3.12), Telegram Bot API через Long Polling.
- Бизнес-логика модерации/антиспама, тесты.
- Redis — только при реальной необходимости.
- Токен бота — через BotFather.

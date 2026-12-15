# GuardianBot

Telegram-бот-модератор (проект находится на этапе подготовки инфраструктуры).

**Текущий статус:** Этап 1 «Подготовка инфраструктуры» завершён. Инфраструктура (PostgreSQL 17 в Docker) развёрнута на VPS и проверена. Бизнес-логика бота ещё не реализована — это Этап 2.

## Что уже есть

- Инфраструктура этапа 1 (PostgreSQL 17 в Docker Compose проекте `guardianbot`).
- Приложение этапа 2: aiogram 3, Long Polling, команды `/start`, `/help`, `/status` (только администраторам), журналирование текстовых сообщений. Модерации и антиспама пока нет.
- Dockerfile контейнера приложения (`docker/Dockerfile`), сервис `bot` в `docker-compose.yml`.
- Прикладная роль БД `guardianbot` без привилегий (владелец БД `guardianbot`) и административная роль `guardianbot_admin` (только для администрирования/бэкапа).
- Скрипты бэкапа (`scripts/backup_postgres.sh`) и восстановления (`scripts/restore_postgres.sh`), проверенные на тестовой БД.
- Управление секретами через `.env` (не в Git, права `600`), образец — `.env.example`.
- Документация в `docs/`.

Redis на этапе 1 не используется и не установлен (добавляется на этапе 2 только при необходимости).

## Структура репозитория

```
guardianbot/
├── app/                 # каркас пакета приложения (этап 2)
├── config/              # конфигурация (этап 1: через .env)
├── docker/              # Docker-файлы; docker/postgres-init/ — init-скрипт роли БД
├── docs/
│   ├── infrastructure_audit.md   # аудит VPS (этап 1.1)
│   ├── infrastructure.md         # архитектура размещения
│   ├── deployment.md             # развёртывание и эксплуатация
│   ├── backup_restore.md         # резервное копирование и восстановление
│   └── progress.md               # статус проекта
├── scripts/
│   ├── init_env.sh               # создать .env со случайными паролями
│   ├── deploy.sh                 # первичное развёртывание (с пересозданием тома — только для пустого инстанса)
│   ├── verify_infrastructure.sh  # контрольные проверки
│   ├── backup_postgres.sh        # бэкап (pg_dump -Fc)
│   └── restore_postgres.sh       # восстановление в тестовую БД
├── tests/               # зарезервировано для тестов (этап 2)
├── .env.example
├── .gitignore
├── docker-compose.yml
├── requirements.txt
└── README.md
```

## Быстрый старт (на VPS)

```bash
cd /opt/guardianbot
sudo docker compose ps                 # состояние
sudo docker compose logs -f postgres   # логи
bash scripts/verify_infrastructure.sh  # проверки
```

Остановить GuardianBot: `sudo docker compose down` (том с данными сохраняется).

Подробнее: [docs/deployment.md](docs/deployment.md), [docs/backup_restore.md](docs/backup_restore.md), [docs/progress.md](docs/progress.md).

## Безопасность

- `.env` содержит пароли и не должен попадать в Git; в репозитории только `.env.example` с заглушками.
- Порты PostgreSQL наружу не публикуются; доступ только из сети `guardianbot-network`.
- Существующие службы VPS (SSH, UFW, Fail2Ban, Tailscale, WireGuard, Dante, MTProto Proxy) не изменяются.

## Часть A. GitHub

Удалённый репозиторий: `https://github.com/skysmoker/guardianbot` (ветка `main`).

```bash
git remote -v                              # origin → https://github.com/skysmoker/guardianbot.git
git status -sb                             # ## main...origin/main, чисто
git add <files>                            # осознанно, не .env/backups
git commit -m "GuardianBot: <что сделано>"
git push origin main                       # без --force
```

Порядок дальнейшей синхронизации: **проверить `git status` → `git diff` → `git add` → `git commit` → `git push origin main`** после каждого логически завершённого подэтапа. Публикация токенов/PAT/паролей в файлы, `.env`, Git config, документацию или отчёты запрещена. Fine-grained PAT используется только для этого репозитория и не хранится в исходниках.

## Этап 2 (в работе)

Структура приложения:

```
app/
├── __init__.py
├── bot.py            # точка входа: PostgreSQL + Long Polling
├── config.py         # настройки из .env (токен, БД, ADMIN_IDS)
├── logging_setup.py  # журналирование технических событий
├── handlers/
│   ├── __init__.py
│   └── commands.py   # /start, /help, /status, журнал текстовых сообщений
├── services/
│   ├── __init__.py
│   └── status.py     # сбор статуса для /status
├── database/
│   ├── __init__.py
│   └── pool.py       # пул asyncpg (прикладная роль guardianbot)
└── middlewares/
    └── __init__.py   # зарезервировано под этап 3
docker/
├── Dockerfile
└── postgres-init/01-create-app-role.sh
```

Не реализовано намеренно: удаление сообщений, ограничения участников, баны, антиспам (этап 3).

Команды бота:

| Команда | Кому | Что делает |
|---|---|---|
| `/start` | всем | приветствие и список команд |
| `/help` | всем | справка |
| `/status` | только `ADMIN_IDS` | статус процесса и PostgreSQL (роль, версия, соединения); остальным — отказ |
| любой текст | всем | фиксируется в журнале (без ответа и модерации) |

Запуск (после заполнения `TELEGRAM_BOT_TOKEN` и `ADMIN_IDS` в `.env`):

```bash
cd /opt/guardianbot
sudo -n docker compose up -d --build bot
sudo -n docker compose logs -f bot
```

Остановить бота: `sudo -n docker compose stop bot` (или `down` для всего проекта; том с данными сохраняется).

Тесты: `python -m unittest discover -s tests -q` (6 тестов, без внешних зависимостей).

Подробнее: [docs/deployment.md](docs/deployment.md), [docs/backup_restore.md](docs/backup_restore.md), [docs/progress.md](docs/progress.md).

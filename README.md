# GuardianBot

Telegram-бот-модератор (проект находится на этапе подготовки инфраструктуры).

**Текущий статус:** Этап 1 «Подготовка инфраструктуры» завершён. Инфраструктура (PostgreSQL 17 в Docker) развёрнута на VPS и проверена. Бизнес-логика бота ещё не реализована — это Этап 2.

## Что уже есть

- Docker Compose проект `guardianbot` с сервисом PostgreSQL 17 (`guardianbot-postgres`), отдельной внутренней сетью `guardianbot-network` и томом `guardianbot-postgres-data`.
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

## Этап 2 (план)

Реализация Telegram-бота: контейнер `guardianbot-bot` (Python 3.12), Long Polling, модули модерации и антиспама, при необходимости — Redis для счётчиков.

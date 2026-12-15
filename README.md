# GuardianBot

Telegram-бот-модератор (проект находится на этапе подготовки инфраструктуры).

**Текущий статус:** Этап 1 «Подготовка инфраструктуры» завершён. Инфраструктура (PostgreSQL 17 в Docker) развёрнута на VPS и проверена. Этап 2 (минимальный бот на aiogram 3, Long Polling) и этап 3 (учёт участников и сообщений, `/stats`, миграции) реализованы и развёрнуты на VPS. Модерация/антиспам не реализованы.

## Что уже есть

- Инфраструктура этапа 1 (PostgreSQL 17 в Docker Compose проекте `guardianbot`).
- Приложение этапа 2: aiogram 3, Long Polling, команды `/start`, `/help`, `/status` (только администраторам), журналирование текстовых сообщений. Модерации и антиспама пока нет.
- Этап 3: учёт участников (`members`) и сообщений из групп (`messages`, `message_hashes`, `member_events`), миграции (SQL, `schema_migrations`), команда `/stats` и ручная очистка `/purge [дней]` (только `ADMIN_IDS`), политика хранения метаданных. Подробности — в разделе «Этап 3» ниже.
- Dockerfile контейнера приложения (`docker/Dockerfile`), сервис `bot` в `docker-compose.yml`.
- Прикладная роль БД `guardianbot` без привилегий (владелец БД `guardianbot`) и административная роль `guardianbot_admin` (только для администрирования/бэкапа).
- Скрипты бэкапа (`scripts/backup_postgres.sh`) и восстановления (`scripts/restore_postgres.sh`), проверенные на тестовой БД.
- Управление секретами через `.env` (не в Git, права `600`), образец — `.env.example`.
- Документация в `docs/`.

Redis на этапе 1 не используется и не установлен (добавляется на этапе 2 только при необходимости).

## Структура репозитория

```
guardianbot/
├── app/                 # пакет приложения (этапы 2–3)
├── config/              # конфигурация (этап 1: через .env)
├── docker/              # Docker-файлы; docker/postgres-init/ — init-скрипт роли БД и SQL-миграции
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
├── tests/               # unit- и интеграционные тесты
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

Тесты: `python -m unittest discover -s tests -q` (61 тест, без внешних зависимостей).

Подробнее: [docs/deployment.md](docs/deployment.md), [docs/backup_restore.md](docs/backup_restore.md), [docs/progress.md](docs/progress.md).

## Этап 3. Учёт участников и сообщений

**Статус:** реализовано, скорректировано и развёрнуто на VPS; бот пересобран (`guardianbot-bot:0.2.0` → код версии `0.3.0`), миграции `001`–`005` применены автоматически при старте, бот работает через Long Polling.

### Структура (добавлено на этапе 3)

```
app/
├── database/migrations.py       # применение SQL-миграций (schema_migrations)
├── middlewares/admin.py         # проверка ADMIN_IDS (is_admin)
├── services/
│   ├── members.py               # MemberRepository: регистрация/обновление участников, статусы
│   ├── messages.py              # MessageRepository: метаданные, хосты ссылок, повторы, retention
│   └── stats.py                 # StatsService: статистика для /stats
docker/postgres-init/migrations/
├── 001_members_messages.sql     # schema_migrations, members, messages, message_hashes + индексы
├── 002_retention_indexes.sql    # индексы по created_at/last_seen_at для очистки
├── 003_moderation_metadata.sql  # link_count/mention_count, purge_old_data() (первоначальная версия)
├── 004_member_events.sql        # member_events (вход/выход участников)
└── 005_atomic_accounting.sql    # record_message(), purge_old_data(days, event_days) с member_events,
                                 # удаление links_preview/mentions_preview/media_file_id → links_hosts,
                                 # статус 'kicked' в CHECK
tests/
├── test_accounting.py           # участники, сообщения, дубли, статистика, доступ
├── test_stage3_extra.py         # /stats, /purge, признаки сообщений
├── test_stage3_fixes.py         # согласованность счётчиков, статусы, личные чаты, retention, атомарность
├── integration_check.py         # интеграционная проверка на реальном PostgreSQL
└── fake_db.py                   # in-memory заглушка БД для юнит-тестов
```

### Команды бота

| Команда | Кому | Что делает |
|---|---|---|
| `/start` | всем | приветствие и список команд |
| `/help` | всем | справка |
| `/status` | только `ADMIN_IDS` | статус процесса и PostgreSQL; остальным — отказ |
| `/stats` | только `ADMIN_IDS` | участники, обработанные сообщения, активность и новые участники за 24 ч, дата последнего обработанного сообщения |
| `/purge [дней]` | только `ADMIN_IDS` | ручная очистка: метаданные сообщений и сводка повторов старше N дней (по умолчанию 30), `member_events` старше 90 дней |
| любой текст в группе/супергруппе | всем | сохраняет метаданные сообщения и обновляет участника (без ответа и модерации); личные диалоги не учитываются |

### Что сохраняется и как долго

- `members`: Telegram user ID, username, имя, фамилия, `first_seen_at`, `last_activity_at`, `message_count`, `status` (`active`/`restricted`/`banned`/`kicked`/`left`). `message_count` увеличивается только при фактической регистрации нового сообщения (повторная доставка апдейта счётчик не меняет). Статус меняется только событиями Telegram (`chat_member`) или явными административными действиями; обычная активность статус не трогает.
- `messages`: ID сообщения, ID чата, ID отправителя, дата/время, тип, признаки ссылок/упоминаний/пересылки, длина текста, sha256 нормализованного текста, флаги повтора и `duplicate_of`, количество ссылок и упоминаний, до 10 **хостов** ссылок (`links_hosts`, без пути/query/fragment). **Полный текст сообщений, полные URL, имена упоминаний и `media_file_id` не хранятся.**
- `message_hashes`: сводка повторов по `(chat_id, user_id, text_sha256)` с `repeat_count`, первым/последним ID сообщения.
- `member_events`: события участия (`join`, `leave`, `kicked`) — аудит статусов.
- Запись сообщения, участника и сводки повторов выполняется атомарно одной SQL-функцией `record_message()` (одна транзакция): при ошибке не остаётся частичных записей и несогласованных счётчиков.
- Политика хранения (по умолчанию): `messages` — 30 дней по `created_at`; `message_hashes` — 30 дней с последнего появления (`last_seen_at`); `member_events` — 90 дней по `created_at`; `members` — бессрочно (не очищается автоматически). Очистка: `SELECT * FROM purge_old_data(30, 90)` или `/purge [дней]`; автоматический планировщик пока не настроен.

### Обработка чатов

- Учитываются **только** сообщения из групп (`group`) и супергрупп (`supergroup`). Личные диалоги, каналы и прочие типы чатов не попадают в `members`, `messages`, `message_hashes`, `member_events`.
- Сообщения ботов не учитываются; служебные сообщения Telegram не пишутся в `messages`.
- Вход участника (`new_chat_members`) создаёт запись в `members` (без увеличения `message_count`) и событие `join`.
- `chat_member`-апдейты: `creator`/`administrator`/`member` → `active`, `restricted` → `restricted`, `left` → `left`, `kicked` → `kicked`; события `leave` (при уходе) и `kicked`/`join` фиксируются в `member_events`.

### Telegram: Privacy Mode и права

- **Privacy Mode (по умолчанию включён у ботов BotFather)** — бот в группах получает только команды с упоминанием `/команда@BotUsername` и сообщения-ответы на свои сообщения; обычные сообщения участников ему **не приходят**. В личных чатах Privacy Mode не действует.
- Для полноценного учёта всех сообщений группы нужно **выключить Privacy Mode** в BotFather (`/setprivacy` → Disable) — это изменение настройки BotFather выполняется только по согласованию; в рамках этапа 3 не выполнялось.
- Получение сообщений групп работает и при включённом Privacy Mode, если бот — **администратор группы**: ему приходят все сообщения, а также события `chat_member` (для этого нужно право администратора и `allowed_updates` с `chat_member`).
- Права администратора, которые понадобятся боту для полноценной работы (в т.ч. на будущих этапах): чтение сообщений (назначается вместе с админкой), удаление сообщений, ограничение участников (мут/бан), при необходимости — закрепление/изменение информации. Проверка «бот — администратор» (`getChatMember`) и выдача прав выполняются администратором группы вручную; бот **не добавляется** в реальные группы и настройки BotFather **не меняются** без отдельного согласования.
- `allowed_updates` у бота: `dispatcher.resolve_used_update_types()` — `message`, `chat_member` (и другие, используемые зарегистрированными хендлерами).
- Ограничение Bot API: `chat_member`-апдейты приходят только для чатов, где бот — администратор, и только при перечислении `chat_member` в `allowed_updates`.

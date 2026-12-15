# GuardianBot — Резервное копирование и восстановление

## 1. Политика (текущая)

| Параметр | Значение |
|---|---|
| Объект | БД `guardianbot` (PostgreSQL 17.6 в контейнере `guardianbot-postgres`) |
| Формат | `pg_dump -Fc` (custom, сжатый) — совместим с `pg_restore` |
| Расположение | `/opt/guardianbot/backups/` (каталог `700`, файлы `600`, владелец `guardianbot-agent`) |
| Имя файла | `guardianbot-YYYYMMDD-HHMMSS.pgdump` + `.sha256` |
| Автоудаление старых копий | **НЕ настроено** — ожидает согласования политики хранения |
| Автозапуск по расписанию | **НЕ настроен** — выполняется вручную/внешним планировщиком по согласованию |

## 2. Создание резервной копии

```bash
cd /opt/guardianbot
bash scripts/backup_postgres.sh
```

Скрипт:
1. Проверяет, что контейнер `guardianbot-postgres` запущен и `pg_isready` успешен.
2. Делает `pg_dump -U guardianbot -d guardianbot -Fc` внутри контейнера (пароль передаётся через `docker exec -e`, в хостовую среду не выводится).
3. Проверяет, что файл не пуст и читается `pg_restore --list`.
4. Переименовывает временный файл в итоговый, выставляет `chmod 600`, считает `sha256`.
5. Печатает только путь и размер.

Пример успешного вывода:
```
OK: backup created: /opt/guardianbot/backups/guardianbot-20261215-090343.pgdump (1134 bytes)
```

## 3. Восстановление

### 3.1. В тестовую БД (по умолчанию, безопасно)

```bash
cd /opt/guardianbot
bash scripts/restore_postgres.sh /opt/guardianbot/backups/guardianbot-<stamp>.pgdump
```

- Целевая БД по умолчанию — `guardianbot_restore_test` (рабочая `guardianbot` не затрагивается).
- Скрипт отказывается восстанавливать в рабочую БД: `ERROR: refusing to restore into the production database 'guardianbot' by default.`
- Проверяет `sha256` (если файл `.sha256` есть) и читаемость архива.
- Создаёт тестовую БД от административной роли `guardianbot_admin` (`POSTGRES_ADMIN_USER`), восстанавливает от прикладной роли, выводит число таблиц.

Фактическая проверка: дамп с тестовыми строками `(1,'alpha'), (2,'beta')` восстановлен в `guardianbot_restore_test`; запрос вернул `1|alpha`, `2|beta`; затем тестовая БД удалена, тестовая таблица из рабочей БД удалена.

### 3.2. Восстановление в рабочую БД (только при аварии, по решению администратора)

Автоматический скрипт намеренно это запрещает. Ручной порядок:

```bash
cd /opt/guardianbot
set -a; . ./.env; set +a
# 1. Остановить сервисы, использующие БД (на этапе 2 — контейнер бота).
# 2. Пересоздать рабочую БД (данные будут потеряны — убедиться в наличии свежего дампа!):
sudo -n docker exec -e PGPASSWORD="$POSTGRES_ADMIN_PASSWORD" guardianbot-postgres \
  psql -U "$POSTGRES_ADMIN_USER" -d postgres -c 'DROP DATABASE guardianbot WITH (FORCE);'
sudo -n docker exec -e PGPASSWORD="$POSTGRES_ADMIN_PASSWORD" guardianbot-postgres \
  psql -U "$POSTGRES_ADMIN_USER" -d postgres -c 'CREATE DATABASE guardianbot OWNER guardianbot;'
# 3. Восстановить:
sudo -n docker exec -i -e PGPASSWORD="$POSTGRES_PASSWORD" guardianbot-postgres \
  pg_restore -U guardianbot -d guardianbot --no-owner < backups/guardianbot-<stamp>.pgdump
# 4. Проверить: psql ... -c '\dt' и запросы приложения.
```

## 4. Проверка целостности копии

```bash
cd /opt/guardianbot/backups
sha256sum -c guardianbot-<stamp>.pgdump.sha256
```

## 5. Ограничения

- Автоматическое удаление старых копий не настроено (не согласована политика хранения).
- Расписание (cron/systemd timer) не создавалось: для запуска `backup_postgres.sh` из cron потребуется либо включить `guardianbot-agent` в группу `docker`, либо настроить выполнение через `sudo -n`; это изменение прав — по согласованию администратора.
- Резервные копии находятся на том же VPS (`/opt/guardianbot/backups`); вынос на отдельное хранилище не выполнен (не требуется на этапе 1, можно добавить позже).

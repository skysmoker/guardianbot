#!/usr/bin/env bash
# GuardianBot - восстановление PostgreSQL из дампа.
# По умолчанию восстанавливает в тестовую БД (не трогая рабочую).
# Использование:
#   scripts/restore_postgres.sh <backup.pgdump> [target_db]
# Если target_db не указана - используется guardianbot_restore_test.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER="${PG_CONTAINER:-guardianbot-postgres}"

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <backup.pgdump> [target_db]" >&2
  exit 2
fi

DUMP_FILE="$1"
TARGET_DB="${2:-guardianbot_restore_test}"

if [[ -f "$PROJECT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$PROJECT_DIR/.env"
  set +a
fi
: "${POSTGRES_USER:?POSTGRES_USER is not set}"
: "${POSTGRES_DB:?POSTGRES_DB is not set}"
: "${POSTGRES_ADMIN_USER:?POSTGRES_ADMIN_USER is not set}"
: "${POSTGRES_ADMIN_PASSWORD:?POSTGRES_ADMIN_PASSWORD is not set}"

if [[ ! -f "$DUMP_FILE" ]]; then
  echo "ERROR: dump file not found: $DUMP_FILE" >&2
  exit 1
fi

# Предохранитель: по умолчанию не перезаписываем рабочую БД
if [[ "$TARGET_DB" == "$POSTGRES_DB" ]]; then
  echo "ERROR: refusing to restore into the production database '$POSTGRES_DB' by default." >&2
  echo "       Use a test database name (e.g. guardianbot_restore_test) or restore manually." >&2
  exit 1
fi

if [[ -f "${DUMP_FILE}.sha256" ]]; then
  sha256sum -c "${DUMP_FILE}.sha256" >/dev/null || { echo "ERROR: checksum mismatch" >&2; exit 1; }
fi

# Проверяем читаемость архива
sudo -n docker exec -i "$CONTAINER" pg_restore --list < "$DUMP_FILE" >/dev/null || { echo "ERROR: invalid archive" >&2; exit 1; }

# Создаём/пересоздаём тестовую БД (только НЕ рабочую). Требуются права CREATEDB
# (используется административная роль из POSTGRES_ADMIN_USER).
sudo -n docker exec -e PGPASSWORD="$POSTGRES_ADMIN_PASSWORD" "$CONTAINER" psql -U "$POSTGRES_ADMIN_USER" -d postgres -v ON_ERROR_STOP=1 -c \
  "DROP DATABASE IF EXISTS \"$TARGET_DB\" WITH (FORCE);" >/dev/null
sudo -n docker exec -e PGPASSWORD="$POSTGRES_ADMIN_PASSWORD" "$CONTAINER" psql -U "$POSTGRES_ADMIN_USER" -d postgres -v ON_ERROR_STOP=1 -c \
  "CREATE DATABASE \"$TARGET_DB\" OWNER \"$POSTGRES_USER\";" >/dev/null

# Восстанавливаем
if ! sudo -n docker exec -i -e PGPASSWORD="$POSTGRES_PASSWORD" "$CONTAINER" pg_restore -U "$POSTGRES_USER" -d "$TARGET_DB" --no-owner < "$DUMP_FILE" >/dev/null 2>&1; then
  echo "WARN: pg_restore returned non-zero (check output)" >&2
fi

# Контрольная проверка: число таблиц в восстановленной БД
TABLES="$(sudo -n docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" "$CONTAINER" psql -U "$POSTGRES_USER" -d "$TARGET_DB" -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")"
echo "OK: restored '$DUMP_FILE' into '$TARGET_DB' (public tables: $TABLES)"

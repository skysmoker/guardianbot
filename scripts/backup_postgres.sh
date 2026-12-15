#!/usr/bin/env bash
# GuardianBot - резервное копирование PostgreSQL.
# Создаёт сжатый custom-формат дамп, совместимый с pg_restore.
# Автоматическое удаление старых копий НЕ выполняется (политика хранения не согласована).
# Запускать из сессии guardianbot-agent (нужен sudo -n для docker).

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$PROJECT_DIR/backups}"
CONTAINER="${PG_CONTAINER:-guardianbot-postgres}"
MIN_SIZE_BYTES="${MIN_SIZE_BYTES:-500}"

umask 077
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

# Загружаем .env, не печатая его содержимое
if [[ -f "$PROJECT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$PROJECT_DIR/.env"
  set +a
fi

: "${POSTGRES_DB:?POSTGRES_DB is not set}"
: "${POSTGRES_USER:?POSTGRES_USER is not set}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is not set}"

STAMP="$(date +%Y%m%d-%H%M%S)"
OUT_FILE="$BACKUP_DIR/guardianbot-${STAMP}.pgdump"
TMP_FILE="${OUT_FILE}.tmp"

cleanup() { rm -f "$TMP_FILE"; }
trap cleanup EXIT

# Проверяем, что контейнер запущен
if ! sudo -n docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true; then
  echo "ERROR: container $CONTAINER is not running" >&2
  exit 1
fi

# Проверяем, что БД доступна внутри контейнера
if ! sudo -n docker exec "$CONTAINER" pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
  echo "ERROR: PostgreSQL is not ready" >&2
  exit 1
fi

# Дамп в custom-формате, сжатый (пароль передаётся только внутри контейнера)
if ! sudo -n docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" "$CONTAINER" pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > "$TMP_FILE"; then
  echo "ERROR: pg_dump failed" >&2
  exit 1
fi

# Проверка сформированного файла: размер и читаемость через pg_restore --list
SIZE="$(stat -c '%s' "$TMP_FILE")"
if [[ "$SIZE" -lt "$MIN_SIZE_BYTES" ]]; then
  echo "ERROR: backup too small ($SIZE bytes)" >&2
  exit 1
fi
if ! sudo -n docker exec -i "$CONTAINER" pg_restore --list < "$TMP_FILE" >/dev/null 2>&1; then
  echo "ERROR: backup archive is not readable by pg_restore" >&2
  exit 1
fi

mv "$TMP_FILE" "$OUT_FILE"
# Владелец - guardianbot-agent, права только для владельца
sudo -n chown "$(id -un):$(id -gn)" "$OUT_FILE" 2>/dev/null || true
chmod 600 "$OUT_FILE"

# Контрольная сумма для проверки целостности при восстановлении
sha256sum "$OUT_FILE" > "${OUT_FILE}.sha256"
chmod 600 "${OUT_FILE}.sha256"

echo "OK: backup created: $OUT_FILE ($SIZE bytes)"

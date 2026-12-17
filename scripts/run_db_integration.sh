#!/usr/bin/env bash
# GuardianBot — запуск интеграционных тестов PostgreSQL на РЕАЛЬНОЙ тестовой БД gb_test.
#
# ВАЖНО: контейнер guardianbot-test-postgres, сеть guardianbot-test-network (internal, 172.31.20.0/24)
# и volume guardianbot-test-postgres-data поднимаются/останавливаются ТОЛЬКО администратором
# (нужен docker/sudo). Скрипт НЕ вызывает docker compose up/start/stop и НЕ управляет
# контейнерами; он лишь проверяет (если доступен docker), что тестовый контейнер уже запущен,
# и затем запускает integration_runner.py (миграции 001–006, интеграционные тесты, изоляция).
#
# Использование (после того как администратор поднял тестовый контейнер):
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh            # миграции + тесты + изоляция
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh --all      # то же явно
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh --migrations-only
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh --tests
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh --isolation
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh --self-test   # только локальные проверки, без БД
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh reset --confirm # удалить ТОЛЬКО тестовый volume
#
# Вариант Б (docker exec, порт НЕ публикуется; см. docs/db_test_isolation_docker_exec.md):
#   bash /opt/guardianbot-testing/scripts/run_db_integration.sh --exec-mode [--migrations-only|--tests|--isolation]
#   (--exec-mode можно ставить первым или после режима; скрипт выставляет GB_TEST_PG_MODE=docker-exec
#    и передаёт --exec-mode в integration_runner.py; DSN с хостом guardianbot-test-postgres:5432
#    берутся из GB_TEST_PG_EXEC_DSN / GB_TEST_PG_EXEC_ADMIN_DSN, если они заданы в .pg-test.env,
#    иначе из GB_TEST_PG_DSN / GB_TEST_PG_ADMIN_DSN; loopback-хост в этом режиме отклоняется db_guard.
#    Для варианта Б процесс запускается ВНУТРИ контейнера: docker exec -i guardianbot-test-postgres
#    bash -lc 'cd /opt/guardianbot-testing && bash scripts/run_db_integration.sh --exec-mode').
#
# Безопасность:
#   * читает ТОЛЬКО /opt/guardianbot-testing/.pg-test.env (production .env не читается);
#   * очищает production-переменные (POSTGRES_*, DATABASE_URL, PG*, TELEGRAM_*);
#   * cwd /tmp, PYTHONPATH=/opt/guardianbot-testing, PYTHONDONTWRITEBYTECODE=1;
#   * DSN проверяется db_guard (только GB_TEST_PG_DSN / GB_TEST_PG_ADMIN_DSN, gb_test);
#   * Docker-команды (сброс) — только с sudo -n и только для guardianbot-testing.
#
#
set -u

ROOT=/opt/guardianbot-testing
PY="$ROOT/.venv/bin/python"
ENV_FILE="$ROOT/.pg-test.env"
COMPOSE_FILE="$ROOT/docker-compose.test.yml"
SCRIPT="$ROOT/scripts/integration_runner.py"

fail() { echo "DB INTEGRATION RUN FAILED: $*" >&2; exit "${2:-1}"; }

[ -x "$PY" ] || fail "venv python not found: $PY" 2
VER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')" || fail "cannot run venv python" 2
[ "$VER" = "3.12" ] || fail "unexpected Python version: $VER (expected 3.12)" 2

# 1. Только локальный self-test: без сети, Docker и .pg-test.env.
for arg in "$@"; do
  if [ "$arg" = "--self-test" ]; then
    cd /tmp || fail "cd /tmp failed" 2
    export PYTHONPATH="$ROOT" PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8
    "$PY" "$ROOT/scripts/check_db_isolation.py" --self-test
    exit $?
  fi
done

# 2. Режим reset: требует .pg-test.env для compose и подтверждения --confirm.
if [ "${1:-}" = "reset" ]; then
  [ -f "$COMPOSE_FILE" ] || fail "missing $COMPOSE_FILE" 2
  [ -f "$ENV_FILE" ] || fail "missing $ENV_FILE (create from .pg-test.env.example, chmod 600)" 2
  export GB_TEST_DOCKER_PREFIX="${GB_TEST_DOCKER_PREFIX-sudo -n}"
  shift
  cd /tmp || fail "cd /tmp failed" 2
  exec "$PY" "$SCRIPT" --mode reset "$@"
fi

# 3. Обычный запуск: нужен .pg-test.env.
[ -f "$ENV_FILE" ] || fail "missing $ENV_FILE (create from .pg-test.env.example, chmod 600; production .env is never read)" 6
PERM="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo '?')"
if [ "$PERM" != "600" ] && [ "$PERM" != "400" ]; then
  echo "WARNING: $ENV_FILE permissions are $PERM (expected 600); fix with chmod 600" >&2
fi

cd /tmp || fail "cd /tmp failed" 2

# 4. Очистка production-переменных (как в run_functional.sh).
for name in TELEGRAM_BOT_TOKEN TELEGRAM_PROXY POSTGRES_PASSWORD POSTGRES_USER POSTGRES_DB POSTGRES_HOST POSTGRES_PORT \
            POSTGRES_ADMIN_USER POSTGRES_ADMIN_PASSWORD POSTGRES_SHARED_BUFFERS POSTGRES_WORK_MEM \
            POSTGRES_MAINTENANCE_WORK_MEM POSTGRES_MAX_CONNECTIONS POSTGRES_EFFECTIVE_CACHE_SIZE \
            DATABASE_URL PGPASSWORD PGUSER PGHOST PGPORT PGDATABASE ADMIN_IDS APP_ENV LOG_LEVEL \
            GUARDIANBOT_DISABLED_RULES HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy; do
  unset "$name" 2>/dev/null || true
done

# 5. Загрузка ТОЛЬКО тестового env-файла (GB_TEST_PG_*).
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
export GB_TEST_DOCKER_PREFIX="${GB_TEST_DOCKER_PREFIX-sudo -n}"
export PYTHONPATH="$ROOT"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONIOENCODING=utf-8

# 6. Аргументы -> режим runner (+ --exec-mode для варианта Б).
MODE="all"
EXEC_FLAG=""
for arg in "$@"; do
  case "$arg" in
    --all) MODE="all" ;;
    --migrations-only|--migrate) MODE="migrations-only" ;;
    --tests) MODE="tests" ;;
    --isolation) MODE="isolation" ;;
    --exec-mode) EXEC_FLAG="--exec-mode" ;;
    *) fail "unknown argument: $arg (use --all | --migrations-only | --tests | --isolation | --exec-mode | --self-test | reset --confirm)" 6 ;;
  esac
done

# 7. docker-exec (вариант Б): runner ожидает DSN с хостом guardianbot-test-postgres:5432.
#    Если в .pg-test.env есть отдельные EXEC-DSN — подставляем их только в этом режиме.
if [ -n "$EXEC_FLAG" ]; then
  export GB_TEST_PG_MODE="docker-exec"
  if [ -n "${GB_TEST_PG_EXEC_DSN:-}" ]; then export GB_TEST_PG_DSN="$GB_TEST_PG_EXEC_DSN"; fi
  if [ -n "${GB_TEST_PG_EXEC_ADMIN_DSN:-}" ]; then export GB_TEST_PG_ADMIN_DSN="$GB_TEST_PG_EXEC_ADMIN_DSN"; fi
fi

# 8. Предварительная проверка (только loopback-режим): тестовый контейнер должен быть уже запущен
#    администратором. Скрипт сам docker compose up/start НЕ выполняет. Проверка выполняется,
#    только если доступен docker (Docker-демон и права); иначе — продолжаем, runner сам вернёт
#    понятный отказ и запишет отчёт (или выполнит тесты, если контейнер всё же доступен).
if [ -z "$EXEC_FLAG" ]; then
  DOCKER_OK=0
  # shellcheck disable=SC2086
  if [ "${GB_TEST_DOCKER_PREFIX}" = "sudo -n" ]; then
    if sudo -n true 2>/dev/null; then DOCKER_OK=1; fi
  else
    DOCKER_OK=1
  fi
  if [ "$DOCKER_OK" = "1" ]; then
    # shellcheck disable=SC2086
    STATE="$(${GB_TEST_DOCKER_PREFIX} docker inspect -f '{{.State.Status}}' guardianbot-test-postgres 2>/dev/null || echo missing)"
    if [ "$STATE" != "running" ]; then
      fail "контейнер guardianbot-test-postgres не запущен (state=$STATE). Поднимите его как администратор:
  sudo docker compose -p guardianbot-testing -f /opt/guardianbot-testing/docker-compose.test.yml --env-file /opt/guardianbot-testing/.pg-test.env up -d
и повторите запуск. Это отдельное действие администратора (docker/sudo)." 2
    fi
  fi
fi

if [ -n "$EXEC_FLAG" ]; then
  exec "$PY" "$SCRIPT" --mode "$MODE" --exec-mode
fi
exec "$PY" "$SCRIPT" --mode "$MODE"

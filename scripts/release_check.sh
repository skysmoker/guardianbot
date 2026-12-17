#!/usr/bin/env bash
# GuardianBot 3.0 — единая проверка готовности релиз-кандидата (направление D, v2).
#
# Запуск: bash scripts/release_check.sh [--out DIR] [--skip-functional] [--skip-pg]
#         [--report-only] [--no-unit] [--skip-ops] [--skip-quality]
#   --out DIR          каталог для отчётов (по умолчанию: $TMPDIR/guardianbot_release_check_<stamp>)
#   --skip-functional  не запускать функциональный стенд (пункт получает статус skipped -> не ok)
#   --skip-pg          не запускать проверку PostgreSQL-интеграции (статус skipped -> не ok)
#   --report-only      не запускать проверки, а пересчитать сводку по уже собранным артефактам
#   --no-unit          не запускать unit-тесты (вместе с --report-only берёт unit.json, иначе skipped)
#   --skip-ops         не запускать изолированные тесты прототипа ops (статус skipped -> не ok)
#   --skip-quality     не пересчитывать оценку качества модерации (используется report_v2.json из репо)
#
# Принципы честности (v2):
#   * НИ ОДИН статус не задан жёстко: все статусы вычисляются в scripts/release_check_report.py
#     из фактов (файлы, коды возврата, содержимое артефактов, наличие инструментов). Если проверить
#     нельзя — статус not_verified / skipped / blocked с причиной, и он НЕ считается ok;
#   * skipped-пункты BLOCKING не дают готовности RC; ready_for_rc=true только если ВСЕ пункты
#     класса BLOCKING имеют статус ok;
#   * git_clean: если каталог не является git-репозиторием — статус not_verified (не ok);
#   * статусы: ok | fail | skipped | not_verified | blocked (BLOCKING-пункт с любым из них не ok).
#
# Скрипт ТОЛЬКО читает состояние и запускает существующие проверки; ничего не меняет
# в production, не трогает /opt/guardianbot, не деплоит. PostgreSQL-проверка запускается
# только по явному решению (по умолчанию без --skip-pg скрипт запустит run_db_integration.sh).
# Классификация пунктов: BLOCKING (блокирует RC) / DEFERRABLE (можно отложить) / INFO.
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR=""
SKIP_FUNC=0
SKIP_PG=0
REPORT_ONLY=0
NO_UNIT=0
SKIP_OPS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT_DIR="$2"; shift 2 ;;
    --skip-functional) SKIP_FUNC=1; shift ;;
    --skip-pg) SKIP_PG=1; shift ;;
    --report-only) REPORT_ONLY=1; shift ;;
    --no-unit) NO_UNIT=1; shift ;;
    --skip-ops) SKIP_OPS=1; shift ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
if [ "$REPORT_ONLY" = "1" ]; then SKIP_FUNC=1; SKIP_PG=1; NO_UNIT=1; SKIP_OPS=1; fi
if [ -z "$OUT_DIR" ]; then
  OUT_DIR="${TMPDIR:-/tmp}/guardianbot_release_check_$(date +%Y%m%d_%H%M%S)"
fi
mkdir -p "$OUT_DIR" || { echo "cannot create out dir: $OUT_DIR" >&2; exit 2; }
OUT_DIR="$(cd "$OUT_DIR" && pwd)"

PY="${GB_PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then PY=python; fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "python not found (set GB_PYTHON)" >&2; exit 2
fi

# ---------------------------------------------------------------- 1. Git / версия
GIT_IS_REPO="$(git -C "$REPO_DIR" rev-parse --is-inside-work-tree 2>/dev/null || echo false)"
GIT_HEAD="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"
GIT_BRANCH="$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
# Незакоммиченные изменения; пользовательские файлы в корне репозитория (stage_6_4.patch,
# fast-track-package.diff) игнорируются. Если это не git-репозиторий — список пуст, но
# статус git_clean всё равно not_verified (см. отчёт).
GIT_DIRTY_LIST="$(git -C "$REPO_DIR" status --porcelain 2>/dev/null \
  | grep -v -E '^\?\? (stage_6_4\.patch|fast-track-package\.diff)$' \
  | sed -n 's/^...//p' | tr '\n' ',' | sed 's/,$//')"
if [ "$GIT_IS_REPO" = "true" ] && [ -n "$GIT_DIRTY_LIST" ]; then
  GIT_DIRTY="$(printf '%s' "$GIT_DIRTY_LIST" | awk -F, 'NF>0 {print NF+0}')"
else
  GIT_DIRTY="0"
fi
APP_VERSION="$(grep -m1 -oE '"[0-9]+\.[0-9]+(\.[0-9]+)?"' "$REPO_DIR/app/__init__.py" 2>/dev/null | tr -d '"' || true)"
[ -n "$APP_VERSION" ] || APP_VERSION="unknown"
RULES_VERSION="$(grep -m1 -oE 'RULES_VERSION\s*=\s*"[^"]+"' "$REPO_DIR/app/moderation/config.py" 2>/dev/null | sed -E 's/.*"([^"]+)"/\1/' || true)"
[ -n "$RULES_VERSION" ] || RULES_VERSION="unknown"

# ---------------------------------------------------------------- 2. Unit-тесты (локальный runner, без aiogram/БД)
UNIT_JSON="$OUT_DIR/unit.json"
UNIT_STATE="not_run"; UNIT_RC=""
if [ "$NO_UNIT" = "1" ]; then
  if [ "$REPORT_ONLY" = "1" ] && [ -f "$UNIT_JSON" ]; then
    UNIT_STATE="artifact"
  else
    UNIT_STATE="skipped"
  fi
elif [ -f "$REPO_DIR/tests/quality/run_unit.py" ]; then
  ( cd "$REPO_DIR" && "$PY" tests/quality/run_unit.py --json "$UNIT_JSON" ) >"$OUT_DIR/unit.log" 2>&1
  UNIT_RC=$?
  UNIT_STATE="run"
else
  UNIT_STATE="runner_missing"
fi

# ---------------------------------------------------------------- 3. Функциональный стенд (если установлен)
# Стенд: GB_STAND_ROOT (по умолчанию /opt/guardianbot-testing) — каталог с app/, tests/functional/, scripts/.
STAND_ROOT="${GB_STAND_ROOT:-/opt/guardianbot-testing}"
if [ ! -r "$STAND_ROOT/scripts/run_functional.sh" ] && [ -r "$REPO_DIR/../scripts/run_functional.sh" ]; then
  STAND_ROOT="$(cd "$REPO_DIR/.." && pwd)"   # запасной вариант: каталог рядом с репозиторием
fi
FUNC_JSON="$OUT_DIR/functional.json"
FUNC_STATE="not_run"; FUNC_RC=""
if [ "$REPORT_ONLY" = "1" ]; then
  [ -f "$FUNC_JSON" ] && FUNC_STATE="artifact" || FUNC_STATE="missing_artifact"
elif [ "$SKIP_FUNC" = "1" ]; then
  FUNC_STATE="skipped"
elif [ -r "$STAND_ROOT/scripts/run_functional.sh" ] && [ -d "$STAND_ROOT/tests/functional" ]; then
  ( cd "$STAND_ROOT" && bash scripts/run_functional.sh ) >"$OUT_DIR/functional.log" 2>&1
  FUNC_RC=$?
  FUNC_STATE="run"
  if [ -f "$STAND_ROOT/reports/functional_last.json" ]; then
    cp "$STAND_ROOT/reports/functional_last.json" "$FUNC_JSON"
  fi
else
  FUNC_STATE="stand_missing"
fi

# ---------------------------------------------------------------- 4. PostgreSQL-интеграция
PG_JSON="$OUT_DIR/pg_integration.json"
PG_STATE="not_run"; PG_RC=""
if [ "$REPORT_ONLY" = "1" ]; then
  [ -f "$PG_JSON" ] && PG_STATE="artifact" || PG_STATE="missing_artifact"
elif [ "$SKIP_PG" = "1" ]; then
  PG_STATE="skipped"
elif [ -r "$STAND_ROOT/scripts/run_db_integration.sh" ]; then
  ( cd "$STAND_ROOT" && bash scripts/run_db_integration.sh ) >"$OUT_DIR/pg_integration.log" 2>&1
  PG_RC=$?
  PG_STATE="run"
  if [ -f "$STAND_ROOT/reports/db_integration_last.json" ]; then
    cp "$STAND_ROOT/reports/db_integration_last.json" "$PG_JSON"
  fi
else
  PG_STATE="runner_missing"
fi

# ---------------------------------------------------------------- 5. Миграции репозитория
MIG_DIR="$REPO_DIR/docker/postgres-init/migrations"
MIG_COUNT="$(ls "$MIG_DIR"/[0-9]*.sql 2>/dev/null | wc -l | tr -d ' ')"
MIG_LIST="$(ls "$MIG_DIR"/[0-9]*.sql 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ' | sed 's/ $//')"
MIG_D1="$(grep -l "action = 'none'\|mode = 'shadow'" "$MIG_DIR"/[0-9]*.sql 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ' | sed 's/ $//')"

# ---------------------------------------------------------------- 6. Сетевая изоляция: локальный self-test guard
ISO_STATE="not_checked"; ISO_RC=""
if [ "$REPORT_ONLY" != "1" ] && [ -f "$STAND_ROOT/scripts/check_db_isolation.py" ]; then
  ( cd "$STAND_ROOT" && "$PY" scripts/check_db_isolation.py --self-test ) >"$OUT_DIR/isolation_selftest.log" 2>&1
  ISO_RC=$?
  ISO_STATE="run"
elif [ -f "$OUT_DIR/isolation_selftest.log" ]; then
  ISO_STATE="artifact_log"
fi

# ---------------------------------------------------------------- 7. Изолированные тесты прототипа ops (без сети/БД)
OPS_JSON="$OUT_DIR/ops_prototype_tests.json"
OPS_STATE="not_run"
if [ "$SKIP_OPS" = "1" ] || [ "$REPORT_ONLY" = "1" ]; then
  if [ -f "$OPS_JSON" ]; then OPS_STATE="artifact"; else OPS_STATE="skipped"; fi
elif [ -f "$REPO_DIR/tests/quality/test_ops_prototype.py" ]; then
  ( cd "$REPO_DIR" && "$PY" tests/quality/run_unit.py --json "$OPS_JSON" tests/quality/test_ops_prototype.py ) >"$OUT_DIR/ops_prototype.log" 2>&1
  OPS_STATE="run"
fi

# ---------------------------------------------------------------- 8. Сводный отчёт (все статусы вычисляются)
REPORT_JSON="$OUT_DIR/release_check.json"
REPORT_MD="$OUT_DIR/release_check.md"
RC_REPO_DIR="$REPO_DIR" RC_GIT_IS_REPO="$GIT_IS_REPO" RC_GIT_DIRTY="$GIT_DIRTY" RC_GIT_DIRTY_LIST="$GIT_DIRTY_LIST" \
RC_GIT_HEAD="$GIT_HEAD" RC_GIT_BRANCH="$GIT_BRANCH" RC_APP_VERSION="$APP_VERSION" RC_RULES_VERSION="$RULES_VERSION" \
RC_UNIT_STATE="$UNIT_STATE" RC_UNIT_RC="$UNIT_RC" RC_UNIT_JSON="$UNIT_JSON" \
RC_FUNC_STATE="$FUNC_STATE" RC_FUNC_RC="$FUNC_RC" RC_FUNC_JSON="$FUNC_JSON" RC_STAND_ROOT="$STAND_ROOT" \
RC_PG_STATE="$PG_STATE" RC_PG_RC="$PG_RC" RC_PG_JSON="$PG_JSON" \
RC_MIG_COUNT="$MIG_COUNT" RC_MIG_LIST="$MIG_LIST" RC_MIG_D1="$MIG_D1" \
RC_ISO_STATE="$ISO_STATE" RC_ISO_RC="$ISO_RC" \
RC_OPS_STATE="$OPS_STATE" RC_OPS_JSON="$OPS_JSON" \
"$PY" "$SCRIPT_DIR/release_check_report.py" "$REPORT_JSON" "$REPORT_MD" "$OUT_DIR"
RC=$?
echo "report: $REPORT_MD"
exit $RC

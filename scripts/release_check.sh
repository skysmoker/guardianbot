#!/usr/bin/env bash
# GuardianBot 3.0 — единая проверка готовности релиз-кандидата (направление D, v3).
#
# Запуск: bash scripts/release_check.sh [--out DIR] [--skip-functional] [--skip-pg]
#         [--report-only] [--no-unit] [--skip-ops] [--skip-quality] [--skip-stand-code]
#   --out DIR          каталог для отчётов (по умолчанию: $TMPDIR/guardianbot_release_check_<stamp>)
#   --skip-functional  не запускать функциональный стенд (пункт получает статус skipped -> не ok)
#   --skip-pg          не запускать проверку PostgreSQL-интеграции (статус skipped -> не ok)
#   --report-only      не запускать проверки, а пересчитать сводку по уже собранным артефактам
#   --no-unit          не запускать unit-тесты (вместе с --report-only берёт unit.json, иначе skipped)
#   --skip-ops         не запускать изолированные тесты прототипа ops (статус skipped -> не ok)
#   --skip-quality     не пересчитывать оценку качества модерации (используется report_v2.json из репо)
#   --skip-stand-code  не проверять соответствие кода, который импортирует стенд, текущему HEAD
#
# Что нового в v3 (по сравнению с v2):
#   * functional: кроме tests_run/ok проверяется, что стенд импортировал код ТЕКУЩЕГО HEAD
#     (functional.json -> app_under_test.code_sha == git HEAD; app_under_test.content_sha256
#     совпадает с хэшем app/ в репозитории; app_is_symlink=true). Если кода стенда нет
#     в functional.json — статус not_verified (не ok), а не «ok по умолчанию»;
#   * pg_integration / pg_container / migrations / network_isolation: честная проверка реального
#     прогона (tests.ok=true, все тесты без skipped, migrations.applied_second_run==[], ровно 6
#     миграций, docker-проверки выполнены: docker.skipped==false и docker.ok==true, сеть
#     internal:true, egress-изоляция ok). Отчёт db_integration_last.json без реального прогона
#     (например, DSN-guard отказ/недоступная БД) НЕ даёт ok;
#   * migrations: отдельно проверяется, что применённые файлы совпадают с файлами репозитория
#     (список applied_first_run == 001..006) и что в них нет неожиданного D1-дрейфа;
#     CHECK в 006 при непринятом решении владельца (docs/d1_schema_check_decision.md) держит
#     migrations в fail; строка «решение владельца принято» в этом документе -> migrations ok и
#     d1_schema_drift ok;
#   * d1_schema_drift: проверяется по фактическим CHECK в 006_moderation_shadow.sql и решению
#     владельца (docs/d1_schema_check_decision.md: решение не принято -> not_verified/fail);
#   * integration_test_defects: если pg_integration.json есть и тесты прошли — ok; если прогона
#     не было — not_verified; если есть failures/errors — fail;
#   * stage_6_4_deploy: по app_under_test.code_sha == HEAD и ok стенда (а не просто ok стенда);
#   * moderation_quality: отчёт должен быть production-методикой (config.mode=production),
#     math_check.ok=true и signal_anomalies пусты; иначе not_verified/fail;
#   * moderation_ops_design: документ должен содержать «минимальный пилот» и список решений
#     владельца; согласование владельца автоматически не подтверждается (not_verified).
#
# Принципы честности (v2/v3):
#   * НИ ОДИН статус не задан жёстко: все статусы вычисляются в scripts/release_check_report.py
#     из фактов (файлы, коды возврата, содержимое артефактов, наличие инструментов). Если проверить
#     нельзя — статус not_verified / skipped / blocked с причиной, и он НЕ считается ok;
#   * skipped/not_verified/blocked-пункты BLOCKING не дают готовности RC; ready_for_rc=true только
#     если ВСЕ пункты класса BLOCKING имеют статус ok;
#   * git_clean: если каталог не является git-репозиторием — статус not_verified (не ok);
#   * статусы: ok | fail | skipped | not_verified | blocked (BLOCKING-пункт с любым из них не ok).
#
# Скрипт ТОЛЬКО читает состояние и запускает существующие проверки; ничего не меняет
# в production, не трогает /opt/guardianbot, не деплоит. PostgreSQL-проверка запускается
# только по явному решению (по умолчанию без --skip-pg скрипт запустит run_db_integration.sh;
# без прав администратора она завершится честным not_verified/fail, а не ok).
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
SKIP_QUALITY=0
SKIP_STAND_CODE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT_DIR="$2"; shift 2 ;;
    --skip-functional) SKIP_FUNC=1; shift ;;
    --skip-pg) SKIP_PG=1; shift ;;
    --report-only) REPORT_ONLY=1; shift ;;
    --no-unit) NO_UNIT=1; shift ;;
    --skip-ops) SKIP_OPS=1; shift ;;
    --skip-quality) SKIP_QUALITY=1; shift ;;
    --skip-stand-code) SKIP_STAND_CODE=1; shift ;;
    -h|--help) sed -n '2,50p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
if [ "$REPORT_ONLY" = "1" ]; then SKIP_FUNC=1; SKIP_PG=1; NO_UNIT=1; SKIP_OPS=1; SKIP_QUALITY=1; fi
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

# Хэш содержимого app/ (тот же алгоритм, что в tests/functional/runner.py: _tree_sha256)
# — для сверки «код, который импортирует стенд» с текущим HEAD репозитория.
REPO_APP_SHA="$("$PY" -c 'import hashlib, os, sys
root = os.path.join(sys.argv[1], "app")
h = hashlib.sha256()
files = []
for d, _, names in os.walk(root):
    if "__pycache__" in d.split(os.sep):
        continue
    for n in names:
        if n.endswith((".py", ".sql", ".json")):
            files.append(os.path.join(d, n))
for f in sorted(files):
    rel = os.path.relpath(f, root).replace(os.sep, "/")
    h.update(rel.encode("utf-8") + b"\0")
    with open(f, "rb") as fh:
        h.update(fh.read())
    h.update(b"\0")
print(h.hexdigest())' "$REPO_DIR" 2>/dev/null || true)"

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
  # v3: прогон с --check, чтобы вместе с тестами выполнились проверки check_app_sha.py
  # (симлинк app -> app-under-test, .sha, импортированный пакет) и check_admin_commands.py.
  ( cd "$STAND_ROOT" && bash scripts/run_functional.sh --check ) >"$OUT_DIR/functional.log" 2>&1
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
  ( cd /tmp && PYTHONPATH="$STAND_ROOT" PYTHONDONTWRITEBYTECODE=1 "$PY" -B "$STAND_ROOT/scripts/check_db_isolation.py" --self-test ) >"$OUT_DIR/isolation_selftest.log" 2>&1
  ISO_RC=$?
  ISO_STATE="run"
elif [ -f "$OUT_DIR/isolation_selftest.log" ]; then
  ISO_STATE="artifact_log"
fi

# ---------------------------------------------------------------- 7. Изолированные тесты прототипа ops (без сети/БД)
# Запускаются test_ops_prototype.py (прототип v2) и, если есть, test_ops_stage1.py (Этап 1: только
# уведомления high; Fake Bot API) — сводный JSON по обоим файлам; пропуски не считаются успехом.
OPS_JSON="$OUT_DIR/ops_prototype_tests.json"
OPS_STATE="not_run"
OPS_MODULES="tests/quality/test_ops_prototype.py"
if [ -f "$REPO_DIR/tests/quality/test_ops_stage1.py" ]; then
  OPS_MODULES="$OPS_MODULES tests/quality/test_ops_stage1.py"
fi
if [ "$SKIP_OPS" = "1" ] || [ "$REPORT_ONLY" = "1" ]; then
  if [ -f "$OPS_JSON" ]; then OPS_STATE="artifact"; else OPS_STATE="skipped"; fi
elif [ -f "$REPO_DIR/tests/quality/test_ops_prototype.py" ]; then
  ( cd "$REPO_DIR" && "$PY" tests/quality/run_unit.py --json "$OPS_JSON" $OPS_MODULES ) >"$OUT_DIR/ops_prototype.log" 2>&1
  OPS_STATE="run"
fi

# ---------------------------------------------------------------- 8. Оценка качества (production-путь, v3)
# --skip-quality: используется tests/quality/report_v2.json из репозитория (метка source=repo).
# Иначе, если в окружении есть aiogram (venv стенда), eval_sequences.py запускается заново.
QUALITY_JSON="$OUT_DIR/report_v2.json"
QUALITY_STATE="not_run"
if [ "$SKIP_QUALITY" = "1" ] || [ "$REPORT_ONLY" = "1" ]; then
  QUALITY_STATE="repo"
elif [ -f "$REPO_DIR/tests/quality/eval_sequences.py" ] && [ -f "$REPO_DIR/tests/quality/corpus_v2.json" ]; then
  # Оценка идёт production-путём стенда (aiogram), поэтому нужен python с aiogram:
  # GB_PYTHON_QUALITY (venv стенда) или venv рядом со STAND_ROOT; иначе — честный not_verified.
  QPY="${GB_PYTHON_QUALITY:-}"
  if [ -z "$QPY" ] && [ -x "$STAND_ROOT/.venv/bin/python" ]; then QPY="$STAND_ROOT/.venv/bin/python"; fi
  if [ -n "$QPY" ] && [ -x "$QPY" ]; then
    ( cd "$REPO_DIR" && PYTHONPATH="$REPO_DIR:$STAND_ROOT" PYTHONDONTWRITEBYTECODE=1 "$QPY" -B tests/quality/eval_sequences.py --no-compare \
        --out-json "$QUALITY_JSON" --out-md "$OUT_DIR/report_v2.md" ) >"$OUT_DIR/quality.log" 2>&1
    if [ -f "$QUALITY_JSON" ]; then QUALITY_STATE="run"; else QUALITY_STATE="run_failed"; fi
  else
    QUALITY_STATE="no_aiogram"
  fi
fi

# ---------------------------------------------------------------- 9. Сводный отчёт (все статусы вычисляются)
REPORT_JSON="$OUT_DIR/release_check.json"
REPORT_MD="$OUT_DIR/release_check.md"
RC_REPO_DIR="$REPO_DIR" RC_GIT_IS_REPO="$GIT_IS_REPO" RC_GIT_DIRTY="$GIT_DIRTY" RC_GIT_DIRTY_LIST="$GIT_DIRTY_LIST" \
RC_GIT_HEAD="$GIT_HEAD" RC_GIT_BRANCH="$GIT_BRANCH" RC_APP_VERSION="$APP_VERSION" RC_RULES_VERSION="$RULES_VERSION" \
RC_REPO_APP_SHA="$REPO_APP_SHA" RC_SKIP_STAND_CODE="$SKIP_STAND_CODE" \
RC_UNIT_STATE="$UNIT_STATE" RC_UNIT_RC="$UNIT_RC" RC_UNIT_JSON="$UNIT_JSON" \
RC_FUNC_STATE="$FUNC_STATE" RC_FUNC_RC="$FUNC_RC" RC_FUNC_JSON="$FUNC_JSON" RC_STAND_ROOT="$STAND_ROOT" \
RC_PG_STATE="$PG_STATE" RC_PG_RC="$PG_RC" RC_PG_JSON="$PG_JSON" \
RC_MIG_COUNT="$MIG_COUNT" RC_MIG_LIST="$MIG_LIST" RC_MIG_D1="$MIG_D1" \
RC_ISO_STATE="$ISO_STATE" RC_ISO_RC="$ISO_RC" \
RC_OPS_STATE="$OPS_STATE" RC_OPS_JSON="$OPS_JSON" \
RC_QUALITY_STATE="$QUALITY_STATE" RC_QUALITY_JSON="$QUALITY_JSON" \
"$PY" "$SCRIPT_DIR/release_check_report.py" "$REPORT_JSON" "$REPORT_MD" "$OUT_DIR"
RC=$?
echo "report: $REPORT_MD"
exit $RC

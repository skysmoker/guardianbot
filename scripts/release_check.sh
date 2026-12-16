#!/usr/bin/env bash
# GuardianBot 3.0 — единая проверка готовности релиз-кандидата (направление D).
#
# Запуск: bash scripts/release_check.sh [--out DIR] [--skip-functional] [--skip-pg]
#   --out DIR         каталог для отчётов (по умолчанию reports/release_check)
#   --skip-functional не запускать функциональный стенд (если его нет на машине)
#   --skip-pg         не запускать проверку PostgreSQL-интеграции
#
# Скрипт ТОЛЬКО читает состояние и запускает существующие проверки; ничего не меняет
# в production, не трогает /opt/guardianbot, не ходит в сеть и не деплоит.
# Классификация пунктов: BLOCKING (блокирует RC) / DEFERRABLE (можно отложить) / INFO.
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR="$REPO_DIR/reports/release_check"
SKIP_FUNC=0
SKIP_PG=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT_DIR="$2"; shift 2 ;;
    --skip-functional) SKIP_FUNC=1; shift ;;
    --skip-pg) SKIP_PG=1; shift ;;
    # Пропуск по классу: BLOCKING (блокирует RC) | DEFERRABLE (можно отложить) | INFO.
    # Влияет только на сводку «готовность RC», но не скрывает фактические статусы.
  -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    --report-only)
      # Только сводка по уже собранным артефактам (unit.json/functional.json/pg_integration.json)
      REPORT_ONLY=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
REPORT_ONLY="${REPORT_ONLY:-0}"
if [ "$REPORT_ONLY" = "1" ]; then SKIP_FUNC=1; SKIP_PG=1; fi
mkdir -p "$OUT_DIR"

PY="${GB_PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then PY=python; fi

# ---------------------------------------------------------------- 1. Git / версия
GIT_HEAD="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"
GIT_BRANCH="$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
GIT_DIRTY="$(git -C "$REPO_DIR" status --porcelain 2>/dev/null | grep -v '^?? stage_6_4.patch' | wc -l | tr -d ' ')"
APP_VERSION="$(grep -m1 -oE '"[0-9]+\.[0-9]+(\.[0-9]+)?"' "$REPO_DIR/app/__init__.py" 2>/dev/null | tr -d '"' || echo unknown)"
RULES_VERSION="$(grep -m1 -oE 'RULES_VERSION\s*=\s*"[^"]+"' "$REPO_DIR/app/moderation/config.py" 2>/dev/null | sed -E 's/.*"([^"]+)"/\1/' || echo unknown)"

# ---------------------------------------------------------------- 2. Unit-тесты (локальный runner, без aiogram/БД)
UNIT_JSON="$OUT_DIR/unit.json"
UNIT_OK=0; UNIT_RUN=0; UNIT_FAIL=0; UNIT_ERR=0; UNIT_RC=2
if [ "$REPORT_ONLY" = "1" ] && [ -f "$UNIT_JSON" ]; then
  UNIT_RC=0
  read -r UNIT_RUN UNIT_OK UNIT_FAIL UNIT_ERR <<EOF
$("$PY" -c "import json;d=json.load(open(r'$UNIT_JSON',encoding='utf-8'));print(d['tests'],d['ok'],d['failures'],d['errors'])" 2>/dev/null || echo "0 0 0 0")
EOF
elif [ -f "$REPO_DIR/tests/quality/run_unit.py" ]; then
  "$PY" "$REPO_DIR/tests/quality/run_unit.py" --json "$UNIT_JSON" >"$OUT_DIR/unit.log" 2>&1
  UNIT_RC=$?
  if [ -f "$UNIT_JSON" ]; then
    read -r UNIT_RUN UNIT_OK UNIT_FAIL UNIT_ERR <<EOF
$("$PY" -c "import json;d=json.load(open(r'$UNIT_JSON',encoding='utf-8'));print(d['tests'],d['ok'],d['failures'],d['errors'])" 2>/dev/null || echo "0 0 0 0")
EOF
  fi
else
  UNIT_RC=2
fi

# ---------------------------------------------------------------- 3. Функциональный стенд (если установлен)
# Стенд: GB_STAND_ROOT (по умолчанию /opt/guardianbot-testing) — каталог с app/, tests/functional/, scripts/.
STAND_ROOT="${GB_STAND_ROOT:-/opt/guardianbot-testing}"
if [ ! -r "$STAND_ROOT/scripts/run_functional.sh" ] && [ -r "$REPO_DIR/../scripts/run_functional.sh" ]; then
  STAND_ROOT="$(cd "$REPO_DIR/.." && pwd)"   # запасной вариант: каталог рядом с репозиторием
fi
FUNC_JSON="$OUT_DIR/functional.json"
FUNC_STATUS="not_run"
FUNC_SUMMARY=""
if [ "$REPORT_ONLY" = "1" ] && [ -f "$FUNC_JSON" ]; then
  FUNC_STATUS="artifact"
  FUNC_SUMMARY="$("$PY" -c "import json;d=json.load(open(r'$FUNC_JSON',encoding='utf-8'));print('run=%s ok=%s failures=%s errors=%s'%(d.get('tests_run'),d.get('ok'),d.get('failures'),d.get('errors')))" 2>/dev/null || echo "parse_error")"
elif [ "$SKIP_FUNC" = "0" ] && [ -r "$STAND_ROOT/scripts/run_functional.sh" ] && [ -d "$STAND_ROOT/tests/functional" ]; then
  ( cd "$STAND_ROOT" && bash scripts/run_functional.sh ) >"$OUT_DIR/functional.log" 2>&1
  FUNC_RC=$?
  if [ -f "$STAND_ROOT/reports/functional_last.json" ]; then
    cp "$STAND_ROOT/reports/functional_last.json" "$FUNC_JSON"
    FUNC_SUMMARY="$("$PY" -c "import json;d=json.load(open(r'$FUNC_JSON',encoding='utf-8'));print('run=%s ok=%s failures=%s errors=%s'%(d.get('tests_run'),d.get('ok'),d.get('failures'),d.get('errors')))" 2>/dev/null || echo "parse_error")"
  fi
  FUNC_STATUS="rc=$FUNC_RC"
else
  FUNC_SUMMARY="стенд не найден ($STAND_ROOT) или пропущен (--skip-functional)"
fi

# ---------------------------------------------------------------- 4. PostgreSQL-интеграция
PG_STATUS="not_run"
PG_SUMMARY=""
if [ "$REPORT_ONLY" = "1" ] && [ -f "$OUT_DIR/pg_integration.json" ]; then
  PG_STATUS="artifact"
  PG_SUMMARY="$("$PY" -c "import json;d=json.load(open(r'$OUT_DIR/pg_integration.json',encoding='utf-8'));t=d.get('tests') or {};print('mode=%s tests=%s failures=%s errors=%s ok=%s'%(d.get('mode'),t.get('tests_run'),len(t.get('failures') or []),len(t.get('errors') or []),t.get('ok')))" 2>/dev/null || echo "parse_error")"
elif [ "$SKIP_PG" = "0" ] && [ -r "$STAND_ROOT/scripts/run_db_integration.sh" ]; then
  ( cd "$STAND_ROOT" && bash scripts/run_db_integration.sh ) >"$OUT_DIR/pg_integration.log" 2>&1
  PG_RC=$?
  PG_STATUS="rc=$PG_RC"
  if [ -f "$STAND_ROOT/reports/db_integration_last.json" ]; then
    cp "$STAND_ROOT/reports/db_integration_last.json" "$OUT_DIR/pg_integration.json"
    PG_SUMMARY="$("$PY" -c "import json;d=json.load(open(r'$OUT_DIR/pg_integration.json',encoding='utf-8'));t=d.get('tests') or {};print('mode=%s tests=%s failures=%s errors=%s ok=%s'%(d.get('mode'),t.get('tests_run'),len(t.get('failures') or []),len(t.get('errors') or []),t.get('ok')))" 2>/dev/null || echo "parse_error")"
  fi
else
  PG_SUMMARY="не запускалось (нет $STAND_ROOT/scripts/run_db_integration.sh или --skip-pg)"
fi

# ---------------------------------------------------------------- 5. Миграции репозитория
MIG_DIR="$REPO_DIR/docker/postgres-init/migrations"
MIG_COUNT="$(ls "$MIG_DIR"/[0-9]*.sql 2>/dev/null | wc -l | tr -d ' ')"
MIG_LIST="$(ls "$MIG_DIR"/[0-9]*.sql 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ')"
MIG_D1="$(grep -l "action = 'none'\|mode = 'shadow'" "$MIG_DIR"/[0-9]*.sql 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ')"

# ---------------------------------------------------------------- 6. Сетевая изоляция тестового контура
ISO_STATUS="not_checked"
if [ -f "$STAND_ROOT/scripts/check_db_isolation.py" ]; then
  ( cd "$STAND_ROOT" && "$PY" scripts/check_db_isolation.py --self-test ) >"$OUT_DIR/isolation_selftest.log" 2>&1
  ISO_STATUS="self_test_rc=$?"
fi

# ---------------------------------------------------------------- 7. Сводный отчёт
REPORT_JSON="$OUT_DIR/release_check.json"
REPORT_MD="$OUT_DIR/release_check.md"
"$PY" - "$REPORT_JSON" "$REPORT_MD" <<PYEOF
import json, sys, datetime
out_json, out_md = sys.argv[1], sys.argv[2]
items = [
  {"id": "git_clean", "title": "Рабочее дерево без незакоммиченных изменений (кроме stage_6_4.patch)", "class": "BLOCKING",
   "status": "ok" if "$GIT_DIRTY" == "0" else "fail", "detail": "dirty_files=$GIT_DIRTY, HEAD=$GIT_HEAD, branch=$GIT_BRANCH"},
  {"id": "unit", "title": "Unit-тесты (7 модулей, без aiogram/БД)", "class": "BLOCKING",
   "status": "ok" if ("$UNIT_RC" == "0" and "$UNIT_FAIL" == "0" and "$UNIT_ERR" == "0") else "fail",
   "detail": "run=$UNIT_RUN ok=$UNIT_OK failures=$UNIT_FAIL errors=$UNIT_ERR rc=$UNIT_RC"},
  {"id": "functional", "title": "Функциональный стенд (153 теста, aiogram + FakeDB)", "class": "BLOCKING",
   "status": "ok" if "$FUNC_STATUS" in ("rc=0", "artifact") and "ok=True" in "$FUNC_SUMMARY" else "fail", "detail": "$FUNC_STATUS; $FUNC_SUMMARY"},
  {"id": "pg_integration", "title": "PostgreSQL-интеграция (test-DB, миграции, репозитории)", "class": "BLOCKING",
   "status": "ok" if "$PG_STATUS" in ("rc=0", "artifact") and "ok=True" in "$PG_SUMMARY" else "fail", "detail": "$PG_STATUS; $PG_SUMMARY"},
  {"id": "pg_container", "title": "Тестовый контейнер PostgreSQL 17.6 (docker compose, internal:true)", "class": "BLOCKING",
   "status": "blocked", "detail": "создание контейнера требует docker/sudo администратора (guardianbot-agent не имеет доступа); сеть/архитектура не менялись"},
  {"id": "migrations", "title": "Миграции репозитория (001-006) идемпотентны и применены на чистой test-DB", "class": "BLOCKING",
   "status": "partial", "detail": "files=$MIG_COUNT: $MIG_LIST; расхождение D1: CHECK action/mode в 006 ($MIG_D1) отсутствуют в production"},
  {"id": "network_isolation", "title": "Сетевая изоляция тестового контура (internal:true, без доступа к prod PG)", "class": "BLOCKING",
   "status": "not_verified", "detail": "self-test guard: $ISO_STATUS; фактическая проверка контейнера недоступна без docker"},
  {"id": "d1_schema_drift", "title": "D1: CHECK moderation_results.action/mode (006 vs production)", "class": "DEFERRABLE",
   "status": "open", "detail": "2 интеграционных теста падают на чистой БД из-за CHECK в 006; нужно решение: ослабить тесты или убрать CHECK из 006"},
  {"id": "integration_test_defects", "title": "Дефекты интеграционных тестов (load_rule_overrides().get; members.status='not-a-status')", "class": "DEFERRABLE",
   "status": "open", "detail": "исправление тестов требует согласования (не входило в объём A)"},
  {"id": "stage_6_4_deploy", "title": "Развёртывание 6.2-6.4.1 в /opt/guardianbot", "class": "DEFERRABLE",
   "status": "open", "detail": "не выполнялось (запрещено без решения); из-за этого 57 функциональных тестов падают на старом коде"},
  {"id": "moderation_quality", "title": "Качество модерации: precision>=0.85, recall ad-no-links>=0.60, FPR<=2%", "class": "DEFERRABLE",
   "status": "partial", "detail": "precision=1.0 OK, FPR=0.0 OK, recall ad_no_links=0.0 FAIL (правило не вводилось)"},
  {"id": "moderation_ops", "title": "Операционный контур модерации (уведомления, confirm, kill-switch, журнал)", "class": "DEFERRABLE",
   "status": "design_only", "detail": "дизайн docs/moderation_ops_design.md + изолированный прототип 9/9; требует согласования схемы/прав"},
  {"id": "moderation_ops_design", "title": "Дизайн операционного контура согласован (хранилище журнала, права бота, уровни уведомлений)", "class": "DEFERRABLE",
   "status": "open", "detail": "решение владельца до реализации; production не затронут"},
]
blocking_bad = [i for i in items if i["class"] == "BLOCKING" and i["status"] not in ("ok",)]
blocking_ok = [i for i in items if i["class"] == "BLOCKING" and i["status"] == "ok"]
ready = len(blocking_bad) == 0
rep = {
  "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
  "repo": "$REPO_DIR", "head": "$GIT_HEAD", "branch": "$GIT_BRANCH",
  "app_version": "$APP_VERSION", "rules_version": "$RULES_VERSION",
  "ready_for_rc": ready,
  "blocking_total": len([i for i in items if i["class"] == "BLOCKING"]),
  "blocking_ok": len(blocking_ok), "blocking_not_ok": len(blocking_bad),
  "items": items,
}
open(out_json, "w", encoding="utf-8").write(json.dumps(rep, ensure_ascii=False, indent=2))
L = ["# GuardianBot 3.0 — release check\\n",
     f"Сформирован: {rep['generated_at']}; HEAD {rep['head']} ({rep['branch']}); app {rep['app_version']}; RULES_VERSION {rep['rules_version']}",
     f"**Готовность RC: {'ДА' if ready else 'НЕТ'}** — BLOCKING OK {len(blocking_ok)}/{rep['blocking_total']}, не OK: {len(blocking_bad)}\\n",
     "| Класс | Пункт | Статус | Детали |", "|---|---|---|---|"]
for i in items:
    L.append(f"| {i['class']} | {i['title']} | {i['status']} | {i['detail']} |")
open(out_md, "w", encoding="utf-8").write("\\n".join(L) + "\\n")
print("READY:", ready, "blocking_ok:", len(blocking_ok), "/", rep["blocking_total"])
for i in items:
    print(f"[{i['class']}] {i['status']:<14} {i['id']}: {i['detail']}")
sys.exit(0 if ready else 1)
PYEOF
RC=$?
echo "report: $REPORT_MD"
exit $RC

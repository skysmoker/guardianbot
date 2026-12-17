#!/usr/bin/env python3
"""Сборка сводного отчёта release_check v3 (вызывается из scripts/release_check.sh).

Все статусы вычисляются из фактов: коды возврата, содержимое артефактов, наличие файлов.
Статусы: ok | fail | skipped | not_verified | blocked.
ready_for_rc = True только если ВСЕ пункты класса BLOCKING имеют статус ok.

v3 (что строже, чем v2):
  * functional: проверяется, что стенд импортировал код ТЕКУЩЕГО HEAD
    (functional.json.app_under_test.code_sha == git HEAD и content_sha256 == хэш app/ репозитория);
    нет app_under_test в functional.json -> not_verified (стенд старой версии без SHA-блока);
  * pg_integration/pg_container/migrations/network_isolation: только реальный прогон на test-DB
    (tests.ok, без skipped, миграции применены дважды идемпотентно, docker-проверки выполнены
    и ok, internal:true и egress-изоляция ok); отчёт без реального прогона -> not_verified;
  * moderation_quality: report_v2.json должен быть production-методикой (config.mode=production),
    math_check.ok=true, signal_anomalies пусты; targets_met все true -> ok, иначе fail;
  * d1_schema_drift / moderation_ops_design: без решения владельца — not_verified (не ok).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

out_json, out_md, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]


def env(name: str) -> str:
    return os.environ.get("RC_" + name, "")


def load_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


items: list[dict] = []


def add(id_: str, title: str, cls: str, status: str, detail: str) -> None:
    assert status in ("ok", "fail", "skipped", "not_verified", "blocked"), status
    items.append({"id": id_, "title": title, "class": cls, "status": status, "detail": detail})


def short(value, n: int = 12) -> str:
    text = str(value or "")
    return text[:n] if text else "—"


repo_dir = os.path.abspath(env("REPO_DIR"))
tests_quality = os.path.join(repo_dir, "tests", "quality")
git_head = env("GIT_HEAD")
repo_app_sha = env("REPO_APP_SHA")

# ---------------------------------------------------------------- git_clean (BLOCKING)
is_repo = env("GIT_IS_REPO") == "true"
dirty = int(env("GIT_DIRTY") or "0")
dirty_list = env("GIT_DIRTY_LIST")
GIT_TITLE = "Рабочее дерево без незакоммиченных изменений (кроме stage_6_4.patch, fast-track-package.diff)"
if not is_repo:
    add("git_clean", GIT_TITLE, "BLOCKING", "not_verified",
        f"каталог не является git-репозиторием: HEAD={git_head}, branch={env('GIT_BRANCH')}")
elif dirty == 0:
    add("git_clean", GIT_TITLE, "BLOCKING", "ok",
        f"dirty_files=0, HEAD={git_head}, branch={env('GIT_BRANCH')}")
else:
    add("git_clean", GIT_TITLE, "BLOCKING", "fail",
        f"dirty_files={dirty} ({dirty_list}), HEAD={git_head}, branch={env('GIT_BRANCH')}")

# ---------------------------------------------------------------- unit (BLOCKING)
unit_state = env("UNIT_STATE")
unit_json = load_json(env("UNIT_JSON"))
UNIT_TITLE = "Unit-тесты (локальный runner, без aiogram/БД)"
if unit_state == "runner_missing":
    add("unit", UNIT_TITLE, "BLOCKING", "not_verified", "tests/quality/run_unit.py не найден")
elif unit_state == "skipped":
    add("unit", UNIT_TITLE, "BLOCKING", "skipped", "unit-тесты не запускались (--no-unit/--report-only без unit.json)")
elif unit_json is None:
    add("unit", UNIT_TITLE, "BLOCKING", "fail", f"unit.json отсутствует или не читается (rc={env('UNIT_RC')})")
else:
    t = unit_json.get("tests", 0)
    ok_n = unit_json.get("ok", 0)
    f_n = unit_json.get("failures", 0)
    e_n = unit_json.get("errors", 0)
    s_n = unit_json.get("skipped", 0)
    rc = env("UNIT_RC")
    good = f_n == 0 and e_n == 0 and s_n == 0 and t > 0 and ok_n == t and rc in ("", "0")
    add("unit", UNIT_TITLE, "BLOCKING", "ok" if good else "fail",
        f"run={t} ok={ok_n} failures={f_n} errors={e_n} skipped={s_n} rc={rc or 'artifact'} "
        f"modules={len(unit_json.get('per_module') or {})}")

# ---------------------------------------------------------------- functional (BLOCKING)
func_state = env("FUNC_STATE")
func_json = load_json(env("FUNC_JSON"))
FUNC_TITLE = "Функциональный стенд (aiogram + FakeDB, без сети/БД; код стенда = HEAD)"
app_info = (func_json or {}).get("app_under_test") if isinstance(func_json, dict) else None
func_code_ok = False
func_code_detail = ""
if isinstance(app_info, dict) and app_info.get("code_sha"):
    code_sha = str(app_info.get("code_sha")).lower()
    content_sha = str(app_info.get("content_sha256") or "")
    code_dir = str(app_info.get("code_dir") or "")
    symlink = bool(app_info.get("app_is_symlink"))
    sha_eq_head = bool(git_head and git_head != "unknown" and code_sha == git_head.lower())
    sha_eq_repo = bool(repo_app_sha and content_sha == repo_app_sha)
    func_code_ok = symlink and sha_eq_head and sha_eq_repo
    func_code_detail = (f"stand_code_sha={short(code_sha)} (HEAD={short(git_head)}, {'=HEAD' if sha_eq_head else '!=HEAD'}), "
                        f"content_sha256={short(content_sha)} ({'=app/ репо' if sha_eq_repo else '!=app/ репо'}), "
                        f"app_is_symlink={symlink}, code_dir={code_dir}")
elif func_json is not None:
    func_code_detail = "app_under_test отсутствует в functional.json (стенд старой версии без SHA-блока)"
else:
    func_code_detail = "functional.json отсутствует"
if func_state == "skipped":
    add("functional", FUNC_TITLE, "BLOCKING", "skipped", "стенд не запускался (--skip-functional/--report-only)")
elif func_state == "stand_missing":
    add("functional", FUNC_TITLE, "BLOCKING", "not_verified",
        f"стенд не найден: {env('STAND_ROOT')}/scripts/run_functional.sh")
elif func_state == "missing_artifact":
    add("functional", FUNC_TITLE, "BLOCKING", "not_verified", f"нет артефакта {env('FUNC_JSON')}")
elif func_json is None:
    add("functional", FUNC_TITLE, "BLOCKING", "fail", f"functional.json отсутствует/не читается (rc={env('FUNC_RC')})")
else:
    run = func_json.get("tests_run", 0)
    fails = func_json.get("failures", 0)
    errs = func_json.get("errors", 0)
    skipped = func_json.get("skipped", 0)
    ok_flag = func_json.get("ok") is True
    net_bad = func_json.get("network_blocked_unexpected") or []
    dot_bad = func_json.get("dotenv_calls_unexpected") or []
    rc = env("FUNC_RC")
    tests_good = (run > 0 and ok_flag and fails == 0 and errs == 0 and skipped == 0 and not net_bad and not dot_bad
                  and rc in ("", "0"))
    base = (f"run={run} failures={fails} errors={errs} skipped={skipped} ok={ok_flag} rc={rc or 'artifact'} "
            f"network_unexpected={len(net_bad)} dotenv_unexpected={len(dot_bad)}")
    if not tests_good:
        add("functional", FUNC_TITLE, "BLOCKING", "fail", f"{base}; {func_code_detail}")
    elif not func_code_ok:
        # Тесты прошли, но нельзя подтвердить, что проверялся код текущего HEAD.
        add("functional", FUNC_TITLE, "BLOCKING", "not_verified", f"{base}; {func_code_detail}")
    else:
        add("functional", FUNC_TITLE, "BLOCKING", "ok", f"{base}; {func_code_detail}")

# ---------------------------------------------------------------- pg_integration (BLOCKING)
pg_state = env("PG_STATE")
pg_json = load_json(env("PG_JSON"))
PG_TITLE = "PostgreSQL-интеграция (test-DB gb_test, миграции 001-006, репозитории, изоляция)"
pg_tests = (pg_json or {}).get("tests") or {}
pg_mig = (pg_json or {}).get("migrations") or {}
pg_iso = (pg_json or {}).get("isolation") or {}
pg_iso_docker = pg_iso.get("docker") or {}
# egress-изоляция лежит в docker.checks.egress_isolation (проверка «из тестового контейнера
# prod-PG недоступен»); если структура иная — не подтверждать ok без явного флага.
_docker_checks = pg_iso_docker.get("checks") if isinstance(pg_iso_docker.get("checks"), dict) else {}
pg_iso_egress = (_docker_checks.get("egress_isolation") or _docker_checks.get("egress")
                 or pg_iso.get("egress_isolation") or pg_iso_docker.get("egress_isolation") or {})
pg_tests_ok = bool(pg_tests) and pg_tests.get("ok") is True and int(pg_tests.get("tests_run") or 0) > 0 \
    and not (pg_tests.get("failures") or []) and not (pg_tests.get("errors") or []) \
    and int(pg_tests.get("skipped") or 0) == 0
pg_mig_ok = bool(pg_mig) and pg_mig.get("applied_second_run") == [] \
    and len(pg_mig.get("schema_migrations") or []) == 6 and len(pg_mig.get("applied_first_run") or []) >= 1
pg_docker_ran = bool(pg_iso_docker) and pg_iso_docker.get("skipped") is False
pg_docker_ok = pg_docker_ran and pg_iso_docker.get("ok") is True
pg_egress_ok = bool(pg_iso_egress) and pg_iso_egress.get("ok") is True
pg_iso_ok = bool(pg_iso) and pg_iso.get("ok") is True and pg_docker_ok and pg_egress_ok
if pg_state == "skipped":
    add("pg_integration", PG_TITLE, "BLOCKING", "skipped", "PG-проверка не запускалась (--skip-pg/--report-only)")
elif pg_state == "runner_missing":
    add("pg_integration", PG_TITLE, "BLOCKING", "not_verified", f"нет {env('STAND_ROOT')}/scripts/run_db_integration.sh")
elif pg_state == "missing_artifact":
    add("pg_integration", PG_TITLE, "BLOCKING", "not_verified", f"нет артефакта {env('PG_JSON')}")
elif pg_json is None:
    add("pg_integration", PG_TITLE, "BLOCKING", "fail", f"pg_integration.json отсутствует/не читается (rc={env('PG_RC')})")
else:
    rc = env("PG_RC")
    parts = [f"mode={pg_json.get('mode')}", f"dsn_mode={pg_json.get('dsn_mode') or 'loopback'}"]
    if pg_tests:
        parts.append(f"tests: run={pg_tests.get('tests_run', 0)} failures={len(pg_tests.get('failures') or [])} "
                     f"errors={len(pg_tests.get('errors') or [])} skipped={pg_tests.get('skipped', 0)} ok={pg_tests.get('ok')}")
    else:
        parts.append("tests: не выполнялись в этом прогоне")
    if pg_mig:
        parts.append(f"migrations: applied_first={len(pg_mig.get('applied_first_run') or [])} "
                     f"applied_second={len(pg_mig.get('applied_second_run') or [])} "
                     f"versions={len(pg_mig.get('schema_migrations') or [])}")
    else:
        parts.append("migrations: не выполнялись в этом прогоне")
    if pg_iso:
        parts.append(f"isolation: ok={pg_iso.get('ok')} docker_skipped={pg_iso_docker.get('skipped')} "
                     f"docker_ok={pg_iso_docker.get('ok')} egress_ok={pg_iso_egress.get('ok')}")
    else:
        parts.append("isolation: не выполнялась в этом прогоне")
    parts.append(f"rc={rc or 'artifact'}")
    detail = "; ".join(parts)
    if rc in ("", "0") and pg_tests_ok and pg_mig_ok and pg_iso_ok:
        add("pg_integration", PG_TITLE, "BLOCKING", "ok", detail)
    elif not (pg_tests or pg_mig or pg_iso):
        # Прогон не дошёл до реальной БД (guard/DSN/подключение) — это не «fail тестов», а «не проверено».
        err = pg_json.get("error") or pg_json.get("guard_error") or ""
        add("pg_integration", PG_TITLE, "BLOCKING", "not_verified",
            detail + ("; реальный прогон на test-DB не выполнялся (guard/подключение)" + (f": {err}" if err else "")))
    elif not pg_docker_ran or not pg_egress_ok:
        # Тесты/миграции могли пройти, но контейнерная/сетевая изоляция не подтверждена реально.
        add("pg_integration", PG_TITLE, "BLOCKING", "not_verified", detail + "; docker/egress-изоляция не подтверждена")
    else:
        add("pg_integration", PG_TITLE, "BLOCKING", "fail", detail)

docker_ran = pg_docker_ran

# ---------------------------------------------------------------- pg_container (BLOCKING)
if docker_ran:
    add("pg_container", "Тестовый контейнер PostgreSQL 17.6 (docker compose, internal:true, loopback-порт)", "BLOCKING",
        "ok" if pg_iso_docker.get("ok") is True else "fail",
        f"docker-проверки выполнены: ok={pg_iso_docker.get('ok')} failed={pg_iso_docker.get('failed')}")
else:
    reason = pg_iso_docker.get("reason") if pg_iso_docker else "PG-проверка с docker не выполнялась в этом прогоне"
    add("pg_container", "Тестовый контейнер PostgreSQL 17.6 (docker compose, internal:true, loopback-порт)", "BLOCKING",
        "not_verified", f"docker-проверки недоступны/не выполнялись: {reason}")

# ---------------------------------------------------------------- migrations (BLOCKING)
mig_count = int(env("MIG_COUNT") or "0")
mig_list = env("MIG_LIST")
mig_d1 = env("MIG_D1")
MIG_TITLE = "Миграции репозитория (001-006) идемпотентны и применены на чистой test-DB"
mig_applied = bool(pg_json and (pg_json.get("migrations") or {}).get("applied_second_run") == []
                   and len((pg_json.get("migrations") or {}).get("schema_migrations") or []) == 6)
applied_first = list(((pg_json or {}).get("migrations") or {}).get("applied_first_run") or [])
repo_files = [x for x in mig_list.split() if x]
applied_base = [os.path.basename(str(x)) for x in applied_first]
# Применённые файлы могут быть записаны как имена (006_x.sql), относительным путём
# (.../migrations/006_x.sql) или номером версии (006): сравниваем basename и числовой префикс.
repo_prefixes = sorted(x.split("_", 1)[0] for x in repo_files)
schema_versions = sorted(str(x) for x in ((pg_json or {}).get("migrations") or {}).get("schema_migrations") or [])
applied_by_schema = (bool(schema_versions)
                     and sorted(x.split("_", 1)[0] for x in applied_base) == repo_prefixes
                     and schema_versions == repo_prefixes)
mig_files_match = bool(repo_files) and (sorted(applied_base) == sorted(repo_files) or applied_by_schema)
d1_note = f"; D1: CHECK action/mode в {mig_d1} (в production отсутствуют, решение владельца не принято)" if mig_d1 else ""
# Решение владельца по D1 (docs/d1_schema_check_decision.md) может быть зафиксировано строкой
# «решение владельца принято» (тогда migrations перестаёт блокироваться D1, а d1_schema_drift -> ok);
# иначе любое присутствие CHECK в миграциях при незакрытом D1 держит migrations в fail.
# Поиск через regex с \s+ — чтобы строка-маркер находилась независимо от переносов/пробелов.
_D1_RESOLVED_RE = re.compile(r"решение\s+владельца\s+принято", re.IGNORECASE)
try:
    with open(os.path.join(repo_dir, "docs", "d1_schema_check_decision.md"), "r", encoding="utf-8") as _fh:
        d1_resolved = bool(_D1_RESOLVED_RE.search(_fh.read()))
except OSError:
    d1_resolved = False
if mig_count == 0:
    add("migrations", MIG_TITLE, "BLOCKING", "fail", "файлы миграций не найдены")
elif not mig_applied:
    add("migrations", MIG_TITLE, "BLOCKING", "not_verified",
        f"files={mig_count}: {mig_list}; применение на test-DB не подтверждено этим прогоном{d1_note}")
elif not mig_files_match:
    add("migrations", MIG_TITLE, "BLOCKING", "fail",
        f"files={mig_count}: {mig_list}; применены другие файлы: {applied_base}{d1_note}")
elif mig_d1 and not d1_resolved:
    # Идемпотентность подтверждена, но тестовая схема несёт CHECK, которых нет в production (D1).
    add("migrations", MIG_TITLE, "BLOCKING", "fail",
        f"files={mig_count}: {mig_list}; применены идемпотентно на test-DB, но есть расхождение схемы с production{d1_note}")
else:
    add("migrations", MIG_TITLE, "BLOCKING", "ok", f"files={mig_count}: {mig_list}; применены идемпотентно"
        + ("; D1 решён владельцем (CHECK оставлены)" if mig_d1 else ""))

# ---------------------------------------------------------------- network_isolation (BLOCKING)
iso_state = env("ISO_STATE")
iso_rc = env("ISO_RC")
ISO_TITLE = "Сетевая изоляция тестового контура (internal:true, без доступа к prod PG)"
selftest_ok = iso_state in ("run", "artifact_log") and iso_rc in ("0", "")
if iso_state == "not_checked":
    add("network_isolation", ISO_TITLE, "BLOCKING", "not_verified", "self-test guard не запускался")
elif not selftest_ok:
    add("network_isolation", ISO_TITLE, "BLOCKING", "fail", f"self-test guard: rc={iso_rc or 'n/a'} (см. isolation_selftest.log)")
elif not docker_ran:
    add("network_isolation", ISO_TITLE, "BLOCKING", "not_verified",
        "self-test guard: ok; фактическая проверка контейнера/сети недоступна (docker не выполнялся)")
else:
    add("network_isolation", ISO_TITLE, "BLOCKING", "ok" if pg_iso_ok else "fail",
        f"self-test guard: ok; docker: ok={pg_iso_docker.get('ok')} failed={pg_iso_docker.get('failed')}; "
        f"egress_isolation: ok={pg_iso_egress.get('ok')}")

# ---------------------------------------------------------------- d1_schema_drift (DEFERRABLE)
D1_TITLE = "D1: CHECK moderation_results.action/mode (006 vs production)"
d1_doc = os.path.join(repo_dir, "docs", "d1_schema_check_decision.md")
try:
    with open(d1_doc, "r", encoding="utf-8") as _fh:
        d1_text = _fh.read()
    d1_doc_ok = bool(_D1_RESOLVED_RE.search(d1_text)) or "требуется решение владельца" in d1_text
except OSError:
    d1_text = ""
    d1_doc_ok = False
# Вариант решения — первая строка после маркера «решение владельца принято», если она есть.
d1_variant = ""
if d1_resolved:
    _lines = d1_text.splitlines()
    for _i, _ln in enumerate(_lines):
        if _D1_RESOLVED_RE.search(_ln):
            d1_variant = " ".join(x.strip() for x in _lines[_i:_i + 2] if x.strip())[:200]
            break
if mig_d1 and d1_resolved:
    add("d1_schema_drift", D1_TITLE, "DEFERRABLE", "ok",
        f"CHECK action/mode присутствуют в {mig_d1}; в production их нет; решение владельца зафиксировано в "
        f"docs/d1_schema_check_decision.md (решение владельца принято); вариант: {d1_variant}")
elif mig_d1:
    add("d1_schema_drift", D1_TITLE, "DEFERRABLE", "not_verified",
        f"CHECK action/mode присутствуют в {mig_d1}; в production их нет (расхождение схемы); "
        f"решение владельца не принято; документ с вариантами: docs/d1_schema_check_decision.md "
        f"({'есть' if d1_doc_ok else 'нет'})")
else:
    add("d1_schema_drift", D1_TITLE, "DEFERRABLE", "ok", "в миграциях репозитория CHECK action/mode не найдены")

# ---------------------------------------------------------------- integration_test_defects (DEFERRABLE)
bad_tests: list[str] = []
if pg_json:
    bad_tests = list(pg_tests.get("failures") or []) + list(pg_tests.get("errors") or [])
if bad_tests:
    add("integration_test_defects", "Дефекты интеграционных тестов (падения/ошибки в pg_integration.json)", "DEFERRABLE",
        "fail", f"неуспешных тестов={len(bad_tests)}: " + "; ".join(str(n)[:140] for n in bad_tests[:8]))
elif pg_tests_ok:
    add("integration_test_defects", "Дефекты интеграционных тестов (падения/ошибки в pg_integration.json)", "DEFERRABLE",
        "ok", f"реальный прогон: tests_run={pg_tests.get('tests_run')} failures=0 errors=0 skipped=0 ok=true")
elif pg_tests:
    # Тесты реально выполнялись, но не все ok (failures/errors/skipped) — это факт о тестах.
    add("integration_test_defects", "Дефекты интеграционных тестов (падения/ошибки в pg_integration.json)", "DEFERRABLE",
        "fail", f"tests_run={pg_tests.get('tests_run')} failures={len(pg_tests.get('failures') or [])} "
                f"errors={len(pg_tests.get('errors') or [])} skipped={pg_tests.get('skipped', 0)} ok={pg_tests.get('ok')}")
else:
    add("integration_test_defects", "Дефекты интеграционных тестов (падения/ошибки в pg_integration.json)", "DEFERRABLE",
        "not_verified", "pg_integration.json отсутствует или реальные тесты не выполнялись — дефекты не подтверждены и не опровергнуты")

# ---------------------------------------------------------------- stage_6_4_deploy (DEFERRABLE)
DEPLOY_TITLE = "Код стенда (app-under-test) соответствует текущему HEAD репозитория"
if func_json and func_json.get("failures", 0) > 0:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "fail",
        f"функциональный стенд: failures={func_json.get('failures')} из {func_json.get('tests_run')}; {func_code_detail}")
elif func_json and func_json.get("ok") is True and func_code_ok:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "ok",
        f"стенд прошёл на коде HEAD: {func_code_detail}")
elif func_json and func_json.get("ok") is True:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "not_verified",
        f"стенд прошёл, но соответствие кода HEAD не подтверждено: {func_code_detail}")
else:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "not_verified",
        "функциональный стенд не запускался — состояние кода стенда не проверено")

# ---------------------------------------------------------------- moderation_quality (DEFERRABLE)
rq = None
rq_path = ""
quality_state = env("QUALITY_STATE")
cands = []
if env("QUALITY_JSON"):
    cands.append(env("QUALITY_JSON"))
cands.append(os.path.join(tests_quality, "report_v2.json"))
for cand in cands:
    rq = load_json(cand)
    if rq:
        rq_path = cand
        break
MQ_TITLE = "Качество модерации: precision>=0.85, recall ad-no-links>=0.60, FPR<=2% (production-путь)"
if quality_state == "run_failed":
    add("moderation_quality", MQ_TITLE, "DEFERRABLE", "fail", "eval_sequences.py не создал report_v2.json (см. quality.log)")
elif quality_state == "no_aiogram":
    add("moderation_quality", MQ_TITLE, "DEFERRABLE", "not_verified",
        "пересчёт не выполнялся: нет python с aiogram (GB_PYTHON_QUALITY / venv стенда); report_v2.json в репо не перепроверен")
elif rq is None:
    add("moderation_quality", MQ_TITLE, "DEFERRABLE", "not_verified", "report_v2.json не найден")
else:
    o = rq.get("overall") or {}
    tm = o.get("targets_met") or {}
    cfg = rq.get("config") or {}
    math_ok = bool((rq.get("math_check") or {}).get("ok"))
    anomalies = rq.get("signal_anomalies")
    if anomalies is None:
        anomalies = {"signal_anomalies": "отсутствует в отчёте"}
    mode = cfg.get("mode")
    all_met = bool(tm) and all(bool(v) for v in tm.values())
    detail = (f"precision={o.get('precision')} ({'OK' if tm.get('precision') else 'FAIL'}), recall={o.get('recall')}, "
              f"FPR={o.get('fpr')} ({'OK' if tm.get('fpr_normal') else 'FAIL'}), "
              f"recall ad-no-links={o.get('ad_no_links_recall')} ({'OK' if tm.get('ad_no_links_recall') else 'FAIL'}), "
              f"mode={mode}, math_check_ok={math_ok}, signal_anomalies={len(anomalies)}, "
              f"источник={os.path.basename(rq_path)} ({quality_state or 'repo'})")
    if mode != "production":
        add("moderation_quality", MQ_TITLE, "DEFERRABLE", "not_verified", detail + "; отчёт не production-методики")
    elif not math_ok:
        add("moderation_quality", MQ_TITLE, "DEFERRABLE", "fail", detail + "; самопроверка арифметики не пройдена")
    elif anomalies:
        # Сигналы, вычисленные движком, разошлись с extract_features — метрикам нельзя доверять.
        add("moderation_quality", MQ_TITLE, "DEFERRABLE", "fail",
            detail + f"; аномалии сигналов: {', '.join(sorted(anomalies))}")
    else:
        add("moderation_quality", MQ_TITLE, "DEFERRABLE", "ok" if all_met else "fail", detail)

# ---------------------------------------------------------------- moderation_ops (DEFERRABLE)
MO_TITLE = "Операционный контур модерации (уведомления, confirm_delete/confirm_restrict, kill-switch, журнал)"
ops_proto = os.path.join(tests_quality, "ops_prototype.py")
ops_rep = load_json(env("OPS_JSON"))
if not os.path.exists(ops_proto):
    add("moderation_ops", MO_TITLE, "DEFERRABLE", "not_verified", "tests/quality/ops_prototype.py не найден")
elif ops_rep is None:
    add("moderation_ops", MO_TITLE, "DEFERRABLE", "not_verified",
        "прототип есть, но его тесты в этом прогоне не запускались (ops_prototype_tests.json отсутствует)")
else:
    good = (ops_rep.get("tests", 0) > 0 and ops_rep.get("failures", 1) == 0 and ops_rep.get("errors", 1) == 0
            and ops_rep.get("skipped", 0) == 0 and ops_rep.get("ok") == ops_rep.get("tests"))
    add("moderation_ops", MO_TITLE, "DEFERRABLE", "ok" if good else "fail",
        f"прототип (не production): tests={ops_rep.get('tests')} ok={ops_rep.get('ok')} "
        f"failures={ops_rep.get('failures')} errors={ops_rep.get('errors')} skipped={ops_rep.get('skipped')}")

# ---------------------------------------------------------------- moderation_ops_design (DEFERRABLE)
MOD_TITLE = "Дизайн операционного контура (минимальный пилот: уведомления high, удаление после подтверждения, restrict OFF, JSONL) — решения владельца"
design_doc = os.path.join(repo_dir, "docs", "moderation_ops_design.md")
try:
    with open(design_doc, "r", encoding="utf-8") as _fh:
        design_text = _fh.read()
except OSError:
    design_text = ""
if not design_text:
    add("moderation_ops_design", MOD_TITLE, "DEFERRABLE", "fail", "docs/moderation_ops_design.md не найден")
else:
    has_pilot = "минимальный пилот" in design_text.lower()
    has_decisions = "Что нужно согласовать" in design_text
    add("moderation_ops_design", MOD_TITLE, "DEFERRABLE", "not_verified",
        f"дизайн-документ есть (минимальный пилот: {'да' if has_pilot else 'нет'}, список решений владельца: "
        f"{'да' if has_decisions else 'нет'}); согласование владельца автоматически не подтверждается")

# ---------------------------------------------------------------- сводка
blocking = [i for i in items if i["class"] == "BLOCKING"]
blocking_ok = [i for i in blocking if i["status"] == "ok"]
blocking_bad = [i for i in blocking if i["status"] != "ok"]
ready = len(blocking_bad) == 0 and len(blocking) > 0
rep = {
    "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "version": "v3",
    "repo": repo_dir, "head": git_head, "branch": env("GIT_BRANCH"),
    "app_version": env("APP_VERSION"), "rules_version": env("RULES_VERSION"),
    "repo_app_sha256": repo_app_sha,
    "out_dir": out_dir,
    "ready_for_rc": ready,
    "blocking_total": len(blocking), "blocking_ok": len(blocking_ok), "blocking_not_ok": len(blocking_bad),
    "status_counts": {s: sum(1 for i in items if i["status"] == s)
                      for s in ("ok", "fail", "skipped", "not_verified", "blocked")},
    "items": items,
}
with open(out_json, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(rep, ensure_ascii=False, indent=2))
L = ["# GuardianBot 3.0 — release check (v3)\n",
     f"Сформирован: {rep['generated_at']}; HEAD {rep['head']} ({rep['branch']}); app {rep['app_version']}; "
     f"RULES_VERSION {rep['rules_version']}",
     f"**Готовность RC: {'ДА' if ready else 'НЕТ'}** — BLOCKING OK {len(blocking_ok)}/{len(blocking)}, "
     f"не OK: {len(blocking_bad)}; статусы: {rep['status_counts']}",
     "Готовность RC = true только если ВСЕ пункты BLOCKING имеют статус ok; skipped/not_verified/blocked не считаются ok.\n",
     "| Класс | Пункт | Статус | Детали |", "|---|---|---|---|"]
for i in items:
    L.append(f"| {i['class']} | {i['title']} | {i['status']} | {i['detail'].replace('|', '/')} |")
with open(out_md, "w", encoding="utf-8") as fh:
    fh.write("\n".join(L) + "\n")
print("READY:", ready, "blocking_ok:", len(blocking_ok), "/", len(blocking), "statuses:", rep["status_counts"])
for i in items:
    print(f"[{i['class']}] {i['status']:<12} {i['id']}: {i['detail']}")
sys.exit(0 if ready else 1)

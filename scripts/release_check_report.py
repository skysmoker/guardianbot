#!/usr/bin/env python3
"""Сборка сводного отчёта release_check (вызывается из scripts/release_check.sh).

Все статусы вычисляются из фактов: коды возврата, содержимое артефактов, наличие файлов.
Статусы: ok | fail | skipped | not_verified | blocked.
ready_for_rc = True только если ВСЕ пункты класса BLOCKING имеют статус ok.
"""
from __future__ import annotations

import datetime
import json
import os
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


repo_dir = os.path.abspath(env("REPO_DIR"))
tests_quality = os.path.join(repo_dir, "tests", "quality")

# ---------------------------------------------------------------- git_clean (BLOCKING)
is_repo = env("GIT_IS_REPO") == "true"
dirty = int(env("GIT_DIRTY") or "0")
dirty_list = env("GIT_DIRTY_LIST")
if not is_repo:
    add("git_clean", "Рабочее дерево без незакоммиченных изменений (кроме stage_6_4.patch)", "BLOCKING", "not_verified",
        f"каталог не является git-репозиторием: HEAD={env('GIT_HEAD')}, branch={env('GIT_BRANCH')}")
elif dirty == 0:
    add("git_clean", "Рабочее дерево без незакоммиченных изменений (кроме stage_6_4.patch)", "BLOCKING", "ok",
        f"dirty_files=0, HEAD={env('GIT_HEAD')}, branch={env('GIT_BRANCH')}")
else:
    add("git_clean", "Рабочее дерево без незакоммиченных изменений (кроме stage_6_4.patch)", "BLOCKING", "fail",
        f"dirty_files={dirty} ({dirty_list}), HEAD={env('GIT_HEAD')}, branch={env('GIT_BRANCH')}")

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
    rc = env("UNIT_RC")
    good = f_n == 0 and e_n == 0 and t > 0 and ok_n == t and rc in ("", "0")
    add("unit", UNIT_TITLE, "BLOCKING", "ok" if good else "fail",
        f"run={t} ok={ok_n} failures={f_n} errors={e_n} rc={rc or 'artifact'} "
        f"modules={len(unit_json.get('per_module') or {})}")

# ---------------------------------------------------------------- functional (BLOCKING)
func_state = env("FUNC_STATE")
func_json = load_json(env("FUNC_JSON"))
FUNC_TITLE = "Функциональный стенд (aiogram + FakeDB, без сети/БД)"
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
    good = (run > 0 and ok_flag and fails == 0 and errs == 0 and skipped == 0 and not net_bad and not dot_bad
            and rc in ("", "0"))
    add("functional", FUNC_TITLE, "BLOCKING", "ok" if good else "fail",
        f"run={run} failures={fails} errors={errs} skipped={skipped} ok={ok_flag} rc={rc or 'artifact'} "
        f"network_unexpected={len(net_bad)} dotenv_unexpected={len(dot_bad)}")

# ---------------------------------------------------------------- pg_integration (BLOCKING)
pg_state = env("PG_STATE")
pg_json = load_json(env("PG_JSON"))
PG_TITLE = "PostgreSQL-интеграция (test-DB gb_test, миграции 001-006, репозитории, изоляция)"
if pg_state == "skipped":
    add("pg_integration", PG_TITLE, "BLOCKING", "skipped", "PG-проверка не запускалась (--skip-pg/--report-only)")
elif pg_state == "runner_missing":
    add("pg_integration", PG_TITLE, "BLOCKING", "not_verified", f"нет {env('STAND_ROOT')}/scripts/run_db_integration.sh")
elif pg_state == "missing_artifact":
    add("pg_integration", PG_TITLE, "BLOCKING", "not_verified", f"нет артефакта {env('PG_JSON')}")
elif pg_json is None:
    add("pg_integration", PG_TITLE, "BLOCKING", "fail", f"pg_integration.json отсутствует/не читается (rc={env('PG_RC')})")
else:
    t = pg_json.get("tests") or {}
    mig = pg_json.get("migrations") or {}
    iso = pg_json.get("isolation") or {}
    run_n = t.get("tests_run", 0)
    fails = len(t.get("failures") or [])
    errs = len(t.get("errors") or [])
    tests_ok = bool(t) and t.get("ok") is True and run_n > 0 and fails == 0 and errs == 0
    mig_ok = bool(mig) and mig.get("applied_second_run") == [] and len(mig.get("schema_migrations") or []) == 6
    iso_ok = bool(iso) and iso.get("ok") is True
    rc = env("PG_RC")
    parts = [f"mode={pg_json.get('mode')}"]
    if t:
        parts.append(f"tests: run={run_n} failures={fails} errors={errs} ok={t.get('ok')}")
    else:
        parts.append("tests: не выполнялись в этом прогоне")
    if mig:
        parts.append(f"migrations: applied_first={len(mig.get('applied_first_run') or [])} "
                     f"applied_second={len(mig.get('applied_second_run') or [])} "
                     f"versions={len(mig.get('schema_migrations') or [])}")
    else:
        parts.append("migrations: не выполнялись в этом прогоне")
    if iso:
        dk = iso.get("docker") or {}
        parts.append(f"isolation: ok={iso.get('ok')} docker_skipped={dk.get('skipped')}")
    else:
        parts.append("isolation: не выполнялась в этом прогоне")
    parts.append(f"rc={rc or 'artifact'}")
    good = rc in ("", "0") and tests_ok and mig_ok and iso_ok
    add("pg_integration", PG_TITLE, "BLOCKING", "ok" if good else "fail", "; ".join(parts))

iso_docker = ((pg_json or {}).get("isolation") or {}).get("docker") or {}
docker_ran = bool(iso_docker) and iso_docker.get("skipped") is False

# ---------------------------------------------------------------- pg_container (BLOCKING)
if docker_ran:
    add("pg_container", "Тестовый контейнер PostgreSQL 17.6 (docker compose, internal:true, loopback-порт)", "BLOCKING",
        "ok" if iso_docker.get("ok") is True else "fail",
        f"docker-проверки выполнены: ok={iso_docker.get('ok')} failed={iso_docker.get('failed')}")
else:
    reason = iso_docker.get("reason") if iso_docker else "PG-проверка с docker не выполнялась в этом прогоне"
    add("pg_container", "Тестовый контейнер PostgreSQL 17.6 (docker compose, internal:true, loopback-порт)", "BLOCKING",
        "not_verified", f"docker-проверки недоступны/не выполнялись: {reason}")

# ---------------------------------------------------------------- migrations (BLOCKING)
mig_count = int(env("MIG_COUNT") or "0")
mig_list = env("MIG_LIST")
mig_d1 = env("MIG_D1")
MIG_TITLE = "Миграции репозитория (001-006) идемпотентны и применены на чистой test-DB"
mig_applied = bool(pg_json and (pg_json.get("migrations") or {}).get("applied_second_run") == []
                   and len((pg_json.get("migrations") or {}).get("schema_migrations") or []) == 6)
d1_note = f"; D1: CHECK action/mode в {mig_d1} (в production отсутствуют)" if mig_d1 else ""
if mig_count == 0:
    add("migrations", MIG_TITLE, "BLOCKING", "fail", "файлы миграций не найдены")
elif not mig_applied:
    add("migrations", MIG_TITLE, "BLOCKING", "not_verified",
        f"files={mig_count}: {mig_list}; применение на test-DB не подтверждено этим прогоном{d1_note}")
elif mig_d1:
    add("migrations", MIG_TITLE, "BLOCKING", "fail",
        f"files={mig_count}: {mig_list}; применены идемпотентно, но есть расхождение схемы{d1_note}")
else:
    add("migrations", MIG_TITLE, "BLOCKING", "ok", f"files={mig_count}: {mig_list}; применены идемпотентно")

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
    add("network_isolation", ISO_TITLE, "BLOCKING", "ok" if iso_docker.get("ok") is True else "fail",
        f"self-test guard: ok; docker-проверки: ok={iso_docker.get('ok')} failed={iso_docker.get('failed')}")

# ---------------------------------------------------------------- d1_schema_drift (DEFERRABLE)
if mig_d1:
    add("d1_schema_drift", "D1: CHECK moderation_results.action/mode (006 vs production)", "DEFERRABLE", "fail",
        f"CHECK action/mode присутствуют в {mig_d1}; в production их нет (расхождение схемы); решение не принято")
else:
    add("d1_schema_drift", "D1: CHECK moderation_results.action/mode (006 vs production)", "DEFERRABLE", "ok",
        "в миграциях репозитория CHECK action/mode не найдены")

# ---------------------------------------------------------------- integration_test_defects (DEFERRABLE)
bad_tests: list[str] = []
if pg_json:
    t = pg_json.get("tests") or {}
    bad_tests = list(t.get("failures") or []) + list(t.get("errors") or [])
if bad_tests:
    add("integration_test_defects", "Дефекты интеграционных тестов (падения/ошибки в pg_integration.json)", "DEFERRABLE",
        "fail", f"неуспешных тестов={len(bad_tests)}: " + "; ".join(n[:140] for n in bad_tests[:8]))
else:
    add("integration_test_defects", "Дефекты интеграционных тестов (падения/ошибки в pg_integration.json)", "DEFERRABLE",
        "not_verified", "pg_integration.json отсутствует или тесты не выполнялись — дефекты не подтверждены и не опровергнуты")

# ---------------------------------------------------------------- stage_6_4_deploy (DEFERRABLE)
DEPLOY_TITLE = "Развёртывание 6.2-6.4.1 в /opt/guardianbot (код, который импортирует стенд)"
if func_json and func_json.get("failures", 0) > 0:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "fail",
        f"функциональный стенд: failures={func_json.get('failures')} из {func_json.get('tests_run')} — "
        "стенд импортирует /opt/guardianbot/app; развёртывание кода не выполнялось")
elif func_json and func_json.get("ok") is True:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "ok",
        "функциональный стенд прошёл на коде, который импортирует стенд")
else:
    add("stage_6_4_deploy", DEPLOY_TITLE, "DEFERRABLE", "not_verified",
        "функциональный стенд не запускался — состояние кода стенда не проверено")

# ---------------------------------------------------------------- moderation_quality (DEFERRABLE)
rq = None
rq_path = ""
for cand in (os.path.join(out_dir, "report_v2.json"), os.path.join(tests_quality, "report_v2.json")):
    rq = load_json(cand)
    if rq:
        rq_path = cand
        break
MQ_TITLE = "Качество модерации: precision>=0.85, recall ad-no-links>=0.60, FPR<=2%"
if rq is None:
    add("moderation_quality", MQ_TITLE, "DEFERRABLE", "not_verified", "report_v2.json не найден")
else:
    o = rq.get("overall") or {}
    tm = o.get("targets_met") or {}
    all_met = bool(tm) and all(bool(v) for v in tm.values())
    add("moderation_quality", MQ_TITLE, "DEFERRABLE", "ok" if all_met else "fail",
        f"precision={o.get('precision')} ({'OK' if tm.get('precision') else 'FAIL'}), recall={o.get('recall')}, "
        f"FPR={o.get('fpr')} ({'OK' if tm.get('fpr_normal') else 'FAIL'}), "
        f"recall ad-no-links={o.get('ad_no_links_recall')} ({'OK' if tm.get('ad_no_links_recall') else 'FAIL'}); "
        f"источник={os.path.basename(rq_path)}")

# ---------------------------------------------------------------- moderation_ops (DEFERRABLE)
MO_TITLE = "Операционный контур модерации (уведомления, confirm_delete/confirm_restrict, kill-switch, журнал)"
ops_proto = os.path.join(tests_quality, "ops_prototype.py")
ops_rep = load_json(os.path.join(out_dir, "ops_prototype_tests.json"))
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
MOD_TITLE = "Дизайн операционного контура (хранилище журнала, права бота, уровни уведомлений) — согласование владельца"
design_doc = os.path.join(repo_dir, "docs", "moderation_ops_design.md")
if os.path.exists(design_doc):
    add("moderation_ops_design", MOD_TITLE, "DEFERRABLE", "not_verified",
        "дизайн-документ docs/moderation_ops_design.md есть (v2); согласование владельца автоматически не подтверждается")
else:
    add("moderation_ops_design", MOD_TITLE, "DEFERRABLE", "fail", "docs/moderation_ops_design.md не найден")

# ---------------------------------------------------------------- сводка
blocking = [i for i in items if i["class"] == "BLOCKING"]
blocking_ok = [i for i in blocking if i["status"] == "ok"]
blocking_bad = [i for i in blocking if i["status"] != "ok"]
ready = len(blocking_bad) == 0 and len(blocking) > 0
rep = {
    "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "repo": repo_dir, "head": env("GIT_HEAD"), "branch": env("GIT_BRANCH"),
    "app_version": env("APP_VERSION"), "rules_version": env("RULES_VERSION"),
    "out_dir": out_dir,
    "ready_for_rc": ready,
    "blocking_total": len(blocking), "blocking_ok": len(blocking_ok), "blocking_not_ok": len(blocking_bad),
    "status_counts": {s: sum(1 for i in items if i["status"] == s)
                      for s in ("ok", "fail", "skipped", "not_verified", "blocked")},
    "items": items,
}
with open(out_json, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(rep, ensure_ascii=False, indent=2))
L = ["# GuardianBot 3.0 — release check (v2)\n",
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

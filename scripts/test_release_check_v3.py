"""Юнит-сценарии для release_check_report.py (v3): подставные артефакты в /tmp, без PG/Docker.

Проверяет, что v3 не даёт ok по поддельным/неполным артефактам:
  A. functional ok, но app_under_test.code_sha != HEAD -> not_verified;
  B. functional ok + code_sha == HEAD, но content_sha256 != app/ репо -> not_verified;
  C. functional ok + code_sha == HEAD + content_sha256 == репо -> ok;
  D. pg_integration.json = отчёт без реального прогона (mode=isolation, exit_code=2) -> not_verified;
  E. pg_integration.json = реальный прогон с skipped тестом -> fail (pg_integration), migrations not_verified;
  F. pg_integration.json = реальный прогон ok, но docker.skipped=true -> not_verified (не ok);
  G. полный «честный» ok-набор (D1 решён владельцем) -> ready_for_rc=true (все BLOCKING ok) — проверка, что формула работает;
  G2. тот же набор, но D1 не решён -> migrations fail, ready_for_rc=false;
  H. quality с signal_anomalies -> moderation_quality fail;
  I. quality не production-методики (mode=engine_only) -> moderation_quality not_verified.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

# По умолчанию проверяется скрипт рядом с этим тестом (в репозитории scripts/test_release_check_v3.py);
# RC3_REPORT_SCRIPT позволяет указать другой путь (например, /tmp/pgprobe/release_check_report.py).
SCRIPT = os.environ.get("RC3_REPORT_SCRIPT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "release_check_report.py")
HEAD = "a" * 40
REPO_APP_SHA = "b" * 64


def run(tmp, *, func=None, pg=None, iso_rc="0", func_rc="0", pg_rc="0", mig_count="6", mig_d1="006_moderation_shadow.sql",
        quality_state="repo", ops=True, unit_ok=True, quality_override=None, d1_resolved=False):
    repo = os.path.join(tmp, "repo")
    os.makedirs(os.path.join(repo, "tests", "quality"), exist_ok=True)
    os.makedirs(os.path.join(repo, "docs"), exist_ok=True)
    for d in ("ops_prototype.py", "test_ops_prototype.py"):
        open(os.path.join(repo, "tests", "quality", d), "w").write("x")
    open(os.path.join(repo, "docs", "moderation_ops_design.md"), "w", encoding="utf-8").write("минимальный пилот\n## Что нужно согласовать\n")
    d1_doc = os.path.join(repo, "docs", "d1_schema_check_decision.md")
    with open(d1_doc, "w", encoding="utf-8") as _fh:
        _fh.write("решение владельца принято: Вариант 1 — CHECK оставить\n" if d1_resolved else "требуется решение владельца\n")
    json.dump({"overall": {"precision": 1.0, "recall": 0.5, "fpr": 0.0, "ad_no_links_recall": 0.0,
                           "targets_met": {"precision": True, "ad_no_links_recall": False, "fpr_normal": True}},
               "config": {"mode": "production"}, "math_check": {"ok": True}, "signal_anomalies": {}},
              open(os.path.join(repo, "tests", "quality", "report_v2.json"), "w"))
    out = os.path.join(tmp, "out")
    os.makedirs(out, exist_ok=True)
    json.dump({"tests": 180, "ok": 180, "failures": 0, "errors": 0, "skipped": 0 if unit_ok else 1, "per_module": {}}, open(os.path.join(out, "unit.json"), "w"))
    if func is not None:
        json.dump(func, open(os.path.join(out, "functional.json"), "w"))
    if pg is not None:
        json.dump(pg, open(os.path.join(out, "pg_integration.json"), "w"))
    json.dump({"tests": 30, "ok": 30, "failures": 0, "errors": 0, "skipped": 0}, open(os.path.join(out, "ops_prototype_tests.json"), "w"))
    env = {**os.environ,
           "RC_REPO_DIR": repo, "RC_GIT_IS_REPO": "true", "RC_GIT_DIRTY": "0", "RC_GIT_DIRTY_LIST": "",
           "RC_GIT_HEAD": HEAD, "RC_GIT_BRANCH": "fast-track-package", "RC_APP_VERSION": "3.0.0", "RC_RULES_VERSION": "1",
           "RC_REPO_APP_SHA": REPO_APP_SHA,
           "RC_UNIT_STATE": "run", "RC_UNIT_RC": "0" if unit_ok else "1", "RC_UNIT_JSON": os.path.join(out, "unit.json"),
           "RC_FUNC_STATE": "artifact" if func is not None else "skipped", "RC_FUNC_RC": func_rc,
           "RC_FUNC_JSON": os.path.join(out, "functional.json"), "RC_STAND_ROOT": "/opt/guardianbot-testing",
           "RC_PG_STATE": "artifact" if pg is not None else "skipped", "RC_PG_RC": pg_rc,
           "RC_PG_JSON": os.path.join(out, "pg_integration.json"),
           "RC_MIG_COUNT": mig_count, "RC_MIG_LIST": "001_a.sql 002_b.sql 003_c.sql 004_d.sql 005_e.sql 006_f.sql",
           "RC_MIG_D1": mig_d1, "RC_ISO_STATE": "run", "RC_ISO_RC": iso_rc,
           "RC_OPS_STATE": "artifact", "RC_OPS_JSON": os.path.join(out, "ops_prototype_tests.json"),
           "RC_QUALITY_STATE": quality_state, "RC_QUALITY_JSON": os.path.join(out, "report_v2_missing.json")}
    # --report-only: скрипт выставляет QUALITY_STATE=repo и берёт report_v2.json из репо;
    # подставной отчёт в тесте проверяем через QUALITY_JSON, сохраняя state=repo (как в реальном прогоне).
    if quality_override is not None:
        qp = os.path.join(out, "quality_override.json")
        json.dump(quality_override, open(qp, "w"))
        env["RC_QUALITY_STATE"] = "artifact"
        env["RC_QUALITY_JSON"] = qp
    j = os.path.join(out, "release_check.json")
    m = os.path.join(out, "release_check.md")
    p = subprocess.run([sys.executable, "-B", SCRIPT, j, m, out], env=env, capture_output=True, text=True)
    rep = json.load(open(j, encoding="utf-8"))
    return rep, p.returncode


def item(rep, id_):
    return next(i for i in rep["items"] if i["id"] == id_)


FUNC_OK = {"tests_run": 153, "failures": 0, "errors": 0, "skipped": 0, "ok": True,
           "network_blocked_unexpected": [], "dotenv_calls_unexpected": [],
           "app_under_test": {"app_is_symlink": True, "code_sha": HEAD, "content_sha256": REPO_APP_SHA,
                              "code_dir": "/opt/guardianbot-testing/app-under-test"}}
FUNC_BAD_SHA = json.loads(json.dumps(FUNC_OK)); FUNC_BAD_SHA["app_under_test"]["code_sha"] = "c" * 40
FUNC_BAD_CONTENT = json.loads(json.dumps(FUNC_OK)); FUNC_BAD_CONTENT["app_under_test"]["content_sha256"] = "d" * 64
PG_NO_RUN = {"mode": "isolation", "exit_code": 2, "migrations": None, "tests": None, "isolation": None}
PG_SKIP = {"mode": "all", "exit_code": 0,
           "tests": {"tests_run": 120, "failures": [], "errors": [], "skipped": 3, "ok": True},
           "migrations": {"applied_first_run": ["001_a.sql", "002_b.sql", "003_c.sql", "004_d.sql", "005_e.sql", "006_f.sql"],
                          "applied_second_run": [], "schema_migrations": ["001", "002", "003", "004", "005", "006"]},
           "isolation": {"ok": True, "docker": {"ok": True, "skipped": False, "failed": [], "checks": {"egress_isolation": {"ok": True}}}}}
PG_DOCKER_SKIP = json.loads(json.dumps(PG_SKIP)); PG_DOCKER_SKIP["tests"]["skipped"] = 0
PG_DOCKER_SKIP["isolation"]["docker"] = {"ok": None, "skipped": True, "reason": "no docker"}
PG_REAL_OK = json.loads(json.dumps(PG_SKIP)); PG_REAL_OK["tests"]["skipped"] = 0
# Реальный отчёт v3: quality-метрика с production-методикой; targets_met — как в реальном прогоне
# (ad_no_links_recall=false) -> moderation_quality = fail, это ожидаемо и не мешает ready_for_rc.
QUALITY_REAL = {"overall": {"precision": 1.0, "recall": 0.5263, "fpr": 0.0, "ad_no_links_recall": 0.0,
                            "targets_met": {"precision": True, "ad_no_links_recall": False, "fpr_normal": True}},
                "config": {"mode": "production"}, "math_check": {"ok": True}, "signal_anomalies": {}}
QUALITY_ANOMALY = json.loads(json.dumps(QUALITY_REAL)); QUALITY_ANOMALY["signal_anomalies"] = {"mentions": {"messages": 1}}


def scenario(name, fn):
    tmp = tempfile.mkdtemp(prefix="rc3_")
    try:
        res = fn(tmp)
        print(("ok   " if res["ok"] else "FAIL ") + name + ("" if res["ok"] else " :: " + str(res)))
        return res["ok"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def expect(rep, statuses, ready=None):
    bad = {k: item(rep, k)["status"] for k, v in statuses.items() if item(rep, k)["status"] != v}
    out = {"ok": not bad, "bad": bad}
    if ready is not None and rep["ready_for_rc"] is not ready:
        out["ok"] = False
        out["bad"]["ready_for_rc"] = rep["ready_for_rc"]
    return out


tests = [
    ("A functional ok, code_sha != HEAD -> not_verified", lambda t: expect(run(t, func=FUNC_BAD_SHA)[0],
        {"functional": "not_verified", "stage_6_4_deploy": "not_verified"}, ready=False)),
    ("B content sha != repo -> not_verified", lambda t: expect(run(t, func=FUNC_BAD_CONTENT)[0],
        {"functional": "not_verified"}, ready=False)),
    ("C functional ok + HEAD + repo sha -> ok", lambda t: expect(run(t, func=FUNC_OK)[0],
        {"functional": "ok", "stage_6_4_deploy": "ok"}, ready=False)),
    ("D pg no-run artifact -> not_verified", lambda t: expect(run(t, pg=PG_NO_RUN)[0],
        {"pg_integration": "not_verified", "pg_container": "not_verified", "migrations": "not_verified",
         "network_isolation": "not_verified", "integration_test_defects": "not_verified"}, ready=False)),
    ("E pg skipped tests -> fail", lambda t: expect(run(t, pg=PG_SKIP)[0],
        {"pg_integration": "fail", "integration_test_defects": "fail"}, ready=False)),
    ("F pg ok but docker skipped -> not_verified", lambda t: expect(run(t, pg=PG_DOCKER_SKIP)[0],
        {"pg_integration": "not_verified", "pg_container": "not_verified", "network_isolation": "not_verified"}, ready=False)),
    ("G full honest ok set -> ready_for_rc", lambda t: expect(run(t, func=FUNC_OK, pg=PG_REAL_OK, quality_override=QUALITY_REAL, d1_resolved=True)[0],
        {"git_clean": "ok", "unit": "ok", "functional": "ok", "pg_integration": "ok", "pg_container": "ok",
         "migrations": "ok", "network_isolation": "ok", "moderation_ops": "ok", "moderation_quality": "fail",
         "d1_schema_drift": "ok"}, ready=True)),
    ("G2 same but D1 not resolved -> migrations fail, not ready", lambda t: expect(run(t, func=FUNC_OK, pg=PG_REAL_OK, mig_d1="006_moderation_shadow.sql")[0],
        {"migrations": "fail", "d1_schema_drift": "not_verified"}, ready=False)),
    ("H quality signal anomalies -> fail", lambda t: expect(run(t, func=FUNC_OK, pg=PG_REAL_OK, quality_override=QUALITY_ANOMALY, d1_resolved=True)[0],
        {"moderation_quality": "fail"}, ready=True)),
    ("I quality mode != production -> not_verified", lambda t: expect(run(t, quality_override={**QUALITY_REAL, "config": {"mode": "engine_only"}})[0],
        {"moderation_quality": "not_verified"}, ready=False)),
]
ok = sum(1 for name, fn in tests if scenario(name, fn))
print(f"ITOG: {ok}/{len(tests)} ok (script={SCRIPT})")
sys.exit(0 if ok == len(tests) else 1)

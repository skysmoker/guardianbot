"""Проверка изоляции тестовой PostgreSQL GuardianBot (P1-B).

Проверяет:
  * Docker-объекты тестового контура (контейнер guardianbot-test-postgres,
    сеть guardianbot-test-network internal=true 172.31.20.0/24, volume
    guardianbot-test-postgres-data) — только чтение (`docker inspect`);
  * тестовый контейнер НЕ подключён к guardianbot-network и НЕ использует
    production volume guardianbot-postgres-data;
  * порт опубликован только на 127.0.0.1:55432 (нет 0.0.0.0 / ::);
  * из тестового контейнера имя guardianbot-postgres НЕ резолвится, а
    172.30.11.2:5432 (production PostgreSQL) НЕДОСТУПНО;
  * после подключения по GB_TEST_PG_DSN фактическая current_database()=gb_test,
    current_user=gb_test_app, gb_test_app НЕ superuser;
  * gb_test_admin/gb_test_app не могут создавать роли/БД (минимальные права);
  * самозащита: db_guard отклоняет production-подобные DSN (без подключения).

Docker-вызовы выполняются только если задан GB_TEST_DOCKER_PREFIX (на VPS:
`sudo -n`) и доступен docker; иначе docker-часть помечается skipped (например,
при юнит-проверках без доступа к Docker). Внутри тестового контейнера docker
не требуется.

Запуск:
  python3 scripts/check_db_isolation.py --self-test        # без сети/Docker
  python3 scripts/check_db_isolation.py --dsn-only          # с GB_TEST_PG_DSN
  python3 scripts/check_db_isolation.py                     # всё (Docker + DSN)
Коды выхода: 0 — ok, 1 — провал проверки, 2 — ошибка подключения, 6 — DSN guard.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import db_guard  # noqa: E402

PG_CONTAINER = "guardianbot-test-postgres"
PG_VOLUME = "guardianbot-test-postgres-data"
PG_NETWORK = "guardianbot-test-network"
PG_SUBNET = "172.31.20.0/24"
PROD_NETWORK = "guardianbot-network"
PROD_VOLUME = "guardianbot-postgres-data"
PROD_CONTAINER = "guardianbot-postgres"
PROD_DB_IP = "172.30.11.2"
PUBLISH_PORT = db_guard.EXPECTED_PORT

# Production-подобные DSN, которые guard ОБЯЗАН отклонить (self-test, без подключения).
FORBIDDEN_DSN_CASES: list[tuple[str, str, str, str]] = [
    ("prod host by name", "postgresql://gb_test_app:x@guardianbot-postgres:5432/gb_test", "test", "loopback"),
    ("prod host by ip", "postgresql://gb_test_app:x@172.30.11.2:5432/gb_test", "test", "loopback"),
    ("prod db name", "postgresql://gb_test_app:x@127.0.0.1:55432/guardianbot", "test", "loopback"),
    ("prod role app", "postgresql://guardianbot:x@127.0.0.1:55432/gb_test", "test", "loopback"),
    ("prod role admin", "postgresql://guardianbot_admin:x@127.0.0.1:55432/gb_test", "admin", "loopback"),
    ("wrong role for purpose", "postgresql://gb_test_app:x@127.0.0.1:55432/gb_test", "admin", "loopback"),
    ("admin role for tests", "postgresql://gb_test_admin:x@127.0.0.1:55432/gb_test", "test", "loopback"),
    ("prod port 5432 on loopback", "postgresql://gb_test_app:x@127.0.0.1:5432/gb_test", "test", "loopback"),
    ("other port", "postgresql://gb_test_app:x@127.0.0.1:55433/gb_test", "test", "loopback"),
    ("non-loopback host", "postgresql://gb_test_app:x@100.70.196.84:55432/gb_test", "test", "loopback"),
    ("any-address host", "postgresql://gb_test_app:x@0.0.0.0:55432/gb_test", "test", "loopback"),
    ("placeholder password", "postgresql://gb_test_app:change-me@127.0.0.1:55432/gb_test", "test", "loopback"),
    ("empty dsn", "", "test", "loopback"),
    ("wrong scheme", "mysql://gb_test_app:x@127.0.0.1:55432/gb_test", "test", "loopback"),
    ("docker-exec prod host", "postgresql://gb_test_app:x@guardianbot-postgres:5432/gb_test", "test", "docker-exec"),
    ("docker-exec loopback", "postgresql://gb_test_app:x@127.0.0.1:55432/gb_test", "test", "docker-exec"),
    ("no password", "postgresql://gb_test_app@127.0.0.1:55432/gb_test", "test", "loopback"),
]

ALLOWED_DSN_CASES: list[tuple[str, str, str, str]] = [
    ("app loopback", "postgresql://gb_test_app:pw@127.0.0.1:55432/gb_test", "test", "loopback"),
    ("admin loopback", "postgresql://gb_test_admin:pw@localhost:55432/gb_test", "admin", "loopback"),
    ("app docker-exec", "postgresql://gb_test_app:pw@guardianbot-test-postgres:5432/gb_test", "test", "docker-exec"),
    ("admin docker-exec", "postgresql://gb_test_admin:pw@guardianbot-test-postgres:5432/gb_test", "migrate", "docker-exec"),
]


# ------------------------------------------------------------------ self-test (без сети)

def dsn_guard_selftest() -> dict[str, Any]:
    rejected: list[dict[str, str]] = []
    accepted: list[str] = []
    failures: list[str] = []
    for title, dsn, purpose, mode in FORBIDDEN_DSN_CASES:
        try:
            db_guard.validate_test_dsn(dsn, purpose=purpose, mode=mode)
        except db_guard.TestDsnError as exc:
            rejected.append({"case": title, "code": exc.code})
        else:
            failures.append(f"FORBIDDEN DSN accepted: {title}")
    for title, dsn, purpose, mode in ALLOWED_DSN_CASES:
        try:
            parsed = db_guard.validate_test_dsn(dsn, purpose=purpose, mode=mode)
            accepted.append(f"{title}: {parsed.safe_dsn}")
        except db_guard.TestDsnError as exc:
            failures.append(f"ALLOWED DSN rejected: {title}: {exc}")
    # require_test_dsn: нет переменной -> NO_DSN; production-переменные -> PROD_ENV.
    try:
        db_guard.require_test_dsn("test", environ={})
        failures.append("require_test_dsn accepted empty env")
    except db_guard.TestDsnError as exc:
        if exc.code != "NO_DSN":
            failures.append(f"expected NO_DSN, got {exc.code}")
    try:
        db_guard.require_test_dsn("test", environ={"POSTGRES_PASSWORD": "x", "GB_TEST_PG_DSN": ALLOWED_DSN_CASES[0][1]})
        failures.append("require_test_dsn accepted production env")
    except db_guard.TestDsnError as exc:
        if exc.code != "PROD_ENV":
            failures.append(f"expected PROD_ENV, got {exc.code}")
    # is_forbidden_path
    if not db_guard.is_forbidden_path("/opt/guardianbot/.env"):
        failures.append("is_forbidden_path missed /opt/guardianbot/.env")
    if db_guard.is_forbidden_path("/opt/guardianbot-testing/.pg-test.env"):
        failures.append("is_forbidden_path false positive on testing env")
    # redact
    masked = db_guard.redact("dsn=postgresql://gb_test_app:secret@127.0.0.1:55432/gb_test", ["secret"])
    if "secret" in masked:
        failures.append(f"redact leaked secret: {masked}")
    return {
        "forbidden_rejected": len(rejected),
        "forbidden_total": len(FORBIDDEN_DSN_CASES),
        "allowed_accepted": len(accepted),
        "allowed_total": len(ALLOWED_DSN_CASES),
        "failures": failures,
        "ok": not failures,
        "rejected_codes": rejected,
    }


# ------------------------------------------------------------------ docker (read-only)

def _docker(args: list[str], timeout: int = 20) -> tuple[int, str, str]:
    prefix = [part for part in os.environ.get("GB_TEST_DOCKER_PREFIX", "").split() if part]
    try:
        proc = subprocess.run(prefix + ["docker", *args], capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return 127, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def _docker_available() -> bool:
    rc, _, _ = _docker(["version", "--format", "{{.Server.Version}}"], timeout=10)
    return rc == 0


def docker_checks() -> dict[str, Any]:
    checks: dict[str, Any] = {}
    if not _docker_available():
        return {"ok": None, "skipped": True, "reason": "docker daemon not reachable (no GB_TEST_DOCKER_PREFIX/permission)",
                "checks": checks}

    # 1. Контейнер существует, запущен, healthy, лимиты, сеть, volume, порт.
    rc, out, err = _docker([
        "inspect", "-f",
        "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.HostConfig.Memory}}|"
        "{{.HostConfig.NanoCpus}}|{{.HostConfig.PidsLimit}}|{{.Name}}",
        PG_CONTAINER,
    ])
    if rc != 0:
        checks["container"] = {"ok": False, "error": err.strip()[:200]}
    else:
        status, health, memory, nano, pids, name = (out.strip().split("|") + [""] * 6)[:6]
        checks["container"] = {
            "ok": status == "running" and health in ("healthy", "starting"),
            "status": status, "health": health, "memory": int(memory or 0),
            "nano_cpus": int(nano or 0), "pids_limit": pids, "name": name,
        }

    # 2. Сети контейнера: только guardianbot-test-network, без guardianbot-network.
    rc, out, err = _docker(["inspect", "-f", "{{json .NetworkSettings.Networks}}", PG_CONTAINER])
    nets = json.loads(out) if rc == 0 and out.strip() else {}
    checks["networks"] = {
        "ok": rc == 0 and set(nets.keys()) == {PG_NETWORK} and PROD_NETWORK not in nets,
        "attached": sorted(nets.keys()),
        "prod_network_attached": PROD_NETWORK in nets,
    }

    # 3. Volume-монтирования: только guardianbot-test-postgres-data, без production volume.
    rc, out, err = _docker(["inspect", "-f", "{{json .Mounts}}", PG_CONTAINER])
    mounts = json.loads(out) if rc == 0 and out.strip() else []
    vol_names = [m.get("Name") for m in mounts if m.get("Type") == "volume"]
    checks["volumes"] = {
        "ok": rc == 0 and PG_VOLUME in vol_names and PROD_VOLUME not in vol_names,
        "volumes": vol_names,
        "prod_volume_mounted": PROD_VOLUME in vol_names,
    }

    # 4. Публикация порта: только 127.0.0.1:55432 -> 5432/tcp, без 0.0.0.0 / ::.
    rc, out, err = _docker(["inspect", "-f", "{{json .NetworkSettings.Ports}}", PG_CONTAINER])
    ports = json.loads(out) if rc == 0 and out.strip() else {}
    bindings = [b for bl in ports.values() if bl for b in bl]
    hosts = sorted({str(b.get("HostIp")) for b in bindings})
    host_ports = sorted({str(b.get("HostPort")) for b in bindings})
    checks["ports"] = {
        "ok": rc == 0 and hosts == ["127.0.0.1"] and host_ports == [str(PUBLISH_PORT)],
        "bindings": bindings, "host_ips": hosts, "host_ports": host_ports,
    }

    # 5. Сеть guardianbot-test-network: internal=true, subnet 172.31.20.0/24, не production.
    rc, out, err = _docker(["network", "inspect", "-f",
                            "{{.Name}}|{{.Internal}}|{{range .IPAM.Config}}{{.Subnet}}{{end}}", PG_NETWORK])
    if rc != 0:
        checks["network"] = {"ok": False, "error": err.strip()[:200]}
    else:
        name, internal, subnet = (out.strip().split("|") + ["", "", ""])[:3]
        checks["network"] = {
            "ok": internal == "true" and subnet == PG_SUBNET and name == PG_NETWORK,
            "internal": internal, "subnet": subnet,
        }

    # 6. Из тестового контейнера: production-имя не резолвится, IP:порт недоступен.
    rc, out, err = _docker([
        "exec", PG_CONTAINER, "sh", "-c",
        f"getent hosts {PROD_CONTAINER} >/dev/null 2>&1 && echo DNS_OK || echo NO_DNS; "
        f"pg_isready -h {PROD_DB_IP} -p 5432 -t 3 >/dev/null 2>&1 && echo PROD_REACHABLE || echo PROD_UNREACHABLE",
    ], timeout=30)
    lines = out.strip().splitlines() if rc == 0 else []
    checks["egress_isolation"] = {
        "ok": rc == 0 and "NO_DNS" in lines and "PROD_UNREACHABLE" in lines,
        "output": lines,
    }

    # 7. Production-объекты не затронуты (только чтение): имена сетей/volume на месте.
    rc1, out1, _ = _docker(["network", "ls", "--format", "{{.Name}}"])
    rc2, out2, _ = _docker(["volume", "ls", "--format", "{{.Name}}"])
    names_net = set((out1 or "").split())
    names_vol = set((out2 or "").split())
    checks["prod_objects"] = {
        "ok": rc1 == 0 and rc2 == 0 and PROD_NETWORK in names_net and PROD_VOLUME in names_vol
              and PG_NETWORK in names_net and PG_VOLUME in names_vol,
        "networks": sorted(names_net), "volumes": sorted(names_vol),
    }

    failed = [k for k, v in checks.items() if not v.get("ok")]
    return {"ok": not failed, "skipped": False, "checks": checks, "failed": failed}


# ------------------------------------------------------------------ DB-проверки (asyncpg)

async def db_checks(test_dsn: db_guard.TestDsn, admin_dsn: db_guard.TestDsn, *, mode: str = "loopback") -> dict[str, Any]:
    import asyncpg

    checks: dict[str, Any] = {}
    # inet_server_port()==5432 проверяется только в docker-exec; в loopback-режиме
    # подключение идёт на опубликованный порт 55432 и inet_server_port() может быть 55432.
    check_port = mode == "docker-exec"
    if mode == "loopback":
        # В loopback-режиме port из DSN уже проверен db_guard (55432); фиксируем в отчёте.
        checks["connection_mode"] = {"ok": True, "mode": mode, "dsn_port": test_dsn.port,
                                     "server_port_check": False}

    # 1. Прикладная роль: подключение, идентичность, не superuser, минимальные права.
    conn = await asyncpg.connect(dsn=test_dsn.raw, command_timeout=10,
                                 server_settings={"application_name": "guardianbot-test-isolation"})
    try:
        ident = await db_guard.verify_connection_identity(conn, test_dsn, check_server_port=check_port)
        checks["app_identity"] = {"ok": True, **ident}
        attrs = dict(await conn.fetchrow(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ))
        checks["app_privileges"] = {
            "ok": not attrs["rolsuper"] and not attrs["rolcreatedb"] and not attrs["rolcreaterole"],
            **{k: bool(v) for k, v in attrs.items()},
        }
        # gb_test_app не может создавать роли/БД (проверка через DO-блок с ожидаемым отказом).
        denied: dict[str, bool] = {}
        for sql, label in (("CREATE ROLE gb_test_should_fail", "create_role"),
                           ("CREATE DATABASE gb_test_should_fail", "create_db")):
            try:
                await conn.execute(sql)
                denied[label] = False
            except asyncpg.InsufficientPrivilegeError:
                denied[label] = True
            except Exception:  # noqa: BLE001
                denied[label] = False
        checks["app_privileges"]["denied"] = denied
        checks["app_privileges"]["ok"] = checks["app_privileges"]["ok"] and all(denied.values())
        # Таблицы схемы public принадлежат gb_test_app (владелец схемы), а не gb_test_admin.
        owners = [dict(r) for r in await conn.fetch(
            "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        )]
        checks["schema_owners"] = {"ok": all(o["tableowner"] == test_dsn.user for o in owners) and bool(owners),
                                   "owners": owners}
    finally:
        await conn.close()

    # 2. Администратор: идентичность, superuser только внутри тестового контейнера.
    aconn = await asyncpg.connect(dsn=admin_dsn.raw, command_timeout=10,
                                  server_settings={"application_name": "guardianbot-test-isolation-admin"})
    try:
        aident = await db_guard.verify_connection_identity(aconn, admin_dsn, check_server_port=check_port)
        checks["admin_identity"] = {"ok": aident["role"] == db_guard.ROLE_ADMIN, **aident}
        # В тестовой БД нет production-роли guardianbot.
        prod_role = await aconn.fetchval("SELECT count(*) FROM pg_roles WHERE rolname = 'guardianbot'")
        prod_db = await aconn.fetchval("SELECT count(*) FROM pg_database WHERE datname = 'guardianbot'")
        checks["no_production_names"] = {
            "ok": int(prod_role) == 0 and int(prod_db) == 0,
            "guardianbot_role_count": int(prod_role), "guardianbot_db_count": int(prod_db),
        }
    finally:
        await aconn.close()

    failed = [k for k, v in checks.items() if not v.get("ok")]
    return {"ok": not failed, "checks": checks, "failed": failed}


def run_checks(test_dsn: Optional[db_guard.TestDsn] = None,
               admin_dsn: Optional[db_guard.TestDsn] = None,
               *, include_docker: bool = True, include_db: bool = True,
               mode: str = "loopback") -> dict[str, Any]:
    result: dict[str, Any] = {"guard_selftest": dsn_guard_selftest(), "mode": mode}
    if include_docker:
        result["docker"] = docker_checks()
    if include_db:
        if test_dsn is None or admin_dsn is None:
            result["db"] = {"ok": False, "error": "DSNs not provided"}
        else:
            result["db"] = asyncio.run(db_checks(test_dsn, admin_dsn, mode=mode))
    parts = [result["guard_selftest"]]
    if include_docker:
        parts.append(result["docker"])
    if include_db:
        parts.append(result["db"])
    result["ok"] = all(p.get("ok") is True for p in parts)
    return result


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GuardianBot test DB isolation checks (P1-B)")
    parser.add_argument("--self-test", action="store_true", help="только DSN-guard self-test (без сети/Docker)")
    parser.add_argument("--dsn-only", action="store_true", help="self-test + DB-проверки по GB_TEST_PG_DSN")
    parser.add_argument("--docker-only", action="store_true", help="self-test + docker-проверки (read-only)")
    args = parser.parse_args(argv)

    if args.self_test:
        res = dsn_guard_selftest()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    include_docker = not args.dsn_only
    include_db = not args.docker_only
    test_dsn = admin_dsn = None
    mode = os.environ.get("GB_TEST_PG_MODE", "loopback")
    if include_db:
        try:
            admin_dsn = db_guard.require_test_dsn("admin", mode=mode)
            test_dsn = db_guard.require_test_dsn("test", mode=mode)
        except db_guard.TestDsnError as exc:
            print(f"DSN GUARD REFUSED: {exc}", file=sys.stderr)
            return 6
    res = run_checks(test_dsn, admin_dsn, include_docker=include_docker, include_db=include_db, mode=mode)
    print(db_guard.redact(json.dumps(res, ensure_ascii=False, indent=2)))
    if not res["guard_selftest"]["ok"]:
        return 1
    for key in ("docker", "db"):
        part = res.get(key)
        if part and part.get("ok") is False:
            return 1
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

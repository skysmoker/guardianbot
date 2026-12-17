"""Оркестратор интеграционных тестов GuardianBot на РЕАЛЬНОЙ PostgreSQL (P1-B).

Назначение:
  * применить миграции 001–006 из /opt/guardianbot/docker/postgres-init/migrations
    (только чтение) к тестовой БД gb_test (роль gb_test_admin);
  * проверить идемпотентность повторного применения миграций;
  * запустить tests/integration/test_db_integration.py на gb_test (роль gb_test_app);
  * проверить сетевую изоляцию (опционально, --isolation);
  * записать отчёт reports/db_integration_last.json.

Безопасность:
  * DSN — только GB_TEST_PG_DSN (app/test) и GB_TEST_PG_ADMIN_DSN (migrate/admin/reset);
    fallback на production DSN и production .env запрещён (db_guard.require_test_dsn);
  * production-переменные (POSTGRES_*, DATABASE_URL, PG*, TELEGRAM_*) очищаются до
    импорта app.*; production .env не читается (dotenv блокируется, cwd — /tmp);
  * app.config.load_settings() НЕ используется (он читает POSTGRES_* и .env);
    Settings собирается напрямую из проверенного GB_TEST_PG_DSN;
  * после подключения проверяется фактическая current_database()/current_user;
  * app.bot не импортируется; сеть вне test-DSN блокируется audit-hook'ом db_guard.

Коды выхода:
  0 — успех; 1 — ошибки тестов; 2 — ошибка подключения/идентичности/окружения;
  3 — сетевой вызов вне разрешённого test-DSN; 4 — обращение к dotenv/production .env;
  6 — DSN/окружение не прошли строгую проверку.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

TESTING_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = TESTING_ROOT / "scripts"
TESTS_DIR = TESTING_ROOT / "tests" / "integration"
REPORTS_DIR = TESTING_ROOT / "reports"
PROD_MIGRATIONS_DIR = Path("/opt/guardianbot/docker/postgres-init/migrations")
COMPOSE_FILE = TESTING_ROOT / "docker-compose.test.yml"
ENV_FILE = TESTING_ROOT / ".pg-test.env"
PG_CONTAINER = "guardianbot-test-postgres"
PG_VOLUME = "guardianbot-test-postgres-data"
PG_NETWORK = "guardianbot-test-network"

EXIT_OK = 0
EXIT_TESTS = 1
EXIT_DB = 2
EXIT_NETWORK = 3
EXIT_DOTENV = 4
EXIT_DSN = 6

for _p in (str(TESTING_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import db_guard  # noqa: E402

# ------------------------------------------------------------------ блокировки (до импорта app.*)

_ALLOWED_PORTS = {db_guard.EXPECTED_PORT}
_ALLOWED_HOSTS = set(db_guard.ALLOWED_HOSTS)
# docker-exec (вариант Б): код исполняется внутри guardianbot-test-postgres, где БД
# слушает 5432, а наружу порт не публикуется. Разрешён ровно один внутренний endpoint.
_EXEC_ALLOWED_PORTS = {db_guard.ALLOWED_CONTAINER_PORT}
_EXEC_ALLOWED_HOSTS = set(db_guard.ALLOWED_CONTAINER_HOSTS)
_GUARD_EVENTS: list[str] = []
_DOTENV_EVENTS: list[str] = []


def _allowed_endpoints() -> tuple[set[int], set[str]]:
    """Разрешённые (порт, хост) по GB_TEST_PG_MODE; loopback — по умолчанию."""
    if os.environ.get("GB_TEST_PG_MODE", "").strip() == "docker-exec":
        return _EXEC_ALLOWED_PORTS, _EXEC_ALLOWED_HOSTS
    return _ALLOWED_PORTS, _ALLOWED_HOSTS


def _is_allowed_endpoint(host: Any, port: Any) -> bool:
    ports, hosts = _allowed_endpoints()
    if isinstance(port, str):
        try:
            port = int(port)
        except ValueError:
            return False
    if port not in ports:
        return False
    return str(host or "").lower() in hosts


def _install_runtime_guard() -> None:
    """Блокирует сеть вне разрешённого endpoint (127.0.0.1:55432 или, в docker-exec,
    guardianbot-test-postgres:5432) и любые обращения к dotenv."""
    import socket

    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_create_connection = socket.create_connection
    orig_getaddrinfo = socket.getaddrinfo
    orig_gethostbyname = socket.gethostbyname

    def _check(address: Any) -> None:
        if isinstance(address, tuple) and len(address) >= 2 and _is_allowed_endpoint(address[0], address[1]):
            return
        _GUARD_EVENTS.append(f"socket.connect({address!r})")
        raise OSError(f"NETWORK BLOCKED by integration runner: {address!r}")

    def _connect(self, address):  # noqa: ANN001
        _check(address)
        return orig_connect(self, address)

    def _connect_ex(self, address):  # noqa: ANN001
        _check(address)
        return orig_connect_ex(self, address)

    def _create_connection(address, *args, **kwargs):  # noqa: ANN001
        _check(address)
        return orig_create_connection(address, *args, **kwargs)

    def _getaddrinfo(host, port, *args, **kwargs):  # noqa: ANN001
        if not _is_allowed_endpoint(host, port):
            _GUARD_EVENTS.append(f"socket.getaddrinfo({host!r}, {port!r})")
            raise OSError(f"NETWORK BLOCKED by integration runner: getaddrinfo({host!r}, {port!r})")
        return orig_getaddrinfo(host, port, *args, **kwargs)

    def _gethostbyname(host):  # noqa: ANN001
        if str(host or "").lower() not in _allowed_endpoints()[1]:
            _GUARD_EVENTS.append(f"socket.gethostbyname({host!r})")
            raise OSError(f"NETWORK BLOCKED by integration runner: gethostbyname({host!r})")
        return orig_gethostbyname(host)

    socket.socket.connect = _connect  # type: ignore[assignment]
    socket.socket.connect_ex = _connect_ex  # type: ignore[assignment]
    socket.create_connection = _create_connection  # type: ignore[assignment]
    socket.getaddrinfo = _getaddrinfo  # type: ignore[assignment]
    socket.gethostbyname = _gethostbyname  # type: ignore[assignment]

    def _audit(event: str, args: tuple) -> None:
        if event == "socket.connect" and args:
            address = args[1] if len(args) > 1 else args[0]
            if not (isinstance(address, tuple) and len(address) >= 2 and _is_allowed_endpoint(address[0], address[1])):
                _GUARD_EVENTS.append(f"audit socket.connect({address!r})")
                raise OSError(f"NETWORK BLOCKED by integration runner (audit): {address!r}")
        elif event == "socket.getaddrinfo" and len(args) >= 2:
            if not _is_allowed_endpoint(args[0], args[1]):
                _GUARD_EVENTS.append(f"audit socket.getaddrinfo({args[0]!r}, {args[1]!r})")
                raise OSError(f"NETWORK BLOCKED by integration runner (audit): {args[0]!r}")
        elif event in ("socket.gethostbyname", "socket.gethostbyname_ex") and args:
            if str(args[0] or "").lower() not in _allowed_endpoints()[1]:
                _GUARD_EVENTS.append(f"audit {event}({args[0]!r})")
                raise OSError(f"NETWORK BLOCKED by integration runner (audit): {args[0]!r}")

    sys.addaudithook(_audit)

    # dotenv: любые вызовы find_dotenv/load_dotenv — отказ (production .env не читается).
    try:
        import dotenv  # type: ignore
    except Exception:  # noqa: BLE001
        dotenv = None

    def _blocked_find_dotenv(*_a, **_k):
        _DOTENV_EVENTS.append("find_dotenv")
        raise RuntimeError("dotenv is forbidden in DB integration runner (production .env must not be read)")

    def _blocked_load_dotenv(*_a, **_k):
        _DOTENV_EVENTS.append("load_dotenv")
        raise RuntimeError("dotenv is forbidden in DB integration runner (production .env must not be read)")

    if dotenv is not None:
        dotenv.find_dotenv = _blocked_find_dotenv  # type: ignore[attr-defined]
        dotenv.load_dotenv = _blocked_load_dotenv  # type: ignore[attr-defined]


def _prepare_environment() -> list[str]:
    """Очистка production-переменных; возвращает список удалённых имён."""
    removed = db_guard.scrub_production_env()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
                 "GUARDIANBOT_DISABLED_RULES"):
        if name in os.environ:
            os.environ.pop(name, None)
            removed.append(name)
    for name in list(os.environ):
        if name.startswith("GUARDIANBOT_") and name != "GUARDIANBOT_DISABLED_RULES":
            os.environ.pop(name, None)
            removed.append(name)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    return removed


def _build_settings_from_dsn(test_dsn: db_guard.TestDsn):  # noqa: ANN202
    """Settings для app.config.DatabaseConfig собирается ТОЛЬКО из GB_TEST_PG_DSN."""
    from app.config import DatabaseConfig, Settings

    database = DatabaseConfig(
        host=test_dsn.host,
        port=test_dsn.port,
        name=test_dsn.database,
        user=test_dsn.user,
        password=test_dsn.password,
    )
    return Settings(
        bot_token="",
        app_env="testing",
        log_level="WARNING",
        admin_ids=frozenset(),
        database=database,
    )


def _check_prod_paths() -> None:
    db_guard.assert_not_production_path(os.getcwd(), "cwd")
    db_guard.assert_not_production_path(str(TESTING_ROOT), "testing root")


# ------------------------------------------------------------------ docker helpers

def _docker(*args: str, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    """Выполняет `docker ...` (в тестовом режиме на VPS — `sudo -n docker ...`)."""
    prefix = [part for part in os.environ.get("GB_TEST_DOCKER_PREFIX", "").split() if part]
    cmd = prefix + ["docker", *args]
    return subprocess.run(cmd, check=check, capture_output=capture, text=True)


def _compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _docker(
        "compose", "-p", "guardianbot-testing", "-f", str(COMPOSE_FILE),
        "--env-file", str(ENV_FILE), *args, check=check,
    )


# ------------------------------------------------------------------ миграции

async def run_migrations(test_dsn: db_guard.TestDsn, admin_dsn: db_guard.TestDsn,
                         *, mode: str = "loopback") -> dict[str, Any]:
    """Применяет миграции 001–006 к gb_test (роль gb_test_admin) и проверяет повтор.

    app.* импортируется здесь (после scrub и guard). load_settings() не вызывается.
    """
    import asyncpg
    from app.database.migrations import apply_migrations, migration_files

    if not PROD_MIGRATIONS_DIR.is_dir():
        raise RuntimeError(f"migrations dir not found: {PROD_MIGRATIONS_DIR}")
    db_guard.assert_not_production_path(str(PROD_MIGRATIONS_DIR), "migrations dir")
    files = [p.name for p in migration_files(PROD_MIGRATIONS_DIR)]
    expected = [
        "001_members_messages.sql", "002_retention_indexes.sql", "003_moderation_metadata.sql",
        "004_member_events.sql", "005_atomic_accounting.sql", "006_moderation_shadow.sql",
    ]
    if files != expected:
        raise RuntimeError(f"unexpected migrations set: {files!r} (expected {expected!r})")

    conn = await asyncpg.connect(dsn=admin_dsn.raw, command_timeout=30,
                                 server_settings={"application_name": "guardianbot-test-migrate"})
    try:
        # server_port==5432 проверяется только в docker-exec; в loopback-режиме
        # inet_server_port() может отличаться (порт опубликован как 55432).
        ident = await db_guard.verify_connection_identity(conn, admin_dsn, check_server_port=(mode == "docker-exec"))
        if ident["is_super"] is not True:
            raise db_guard.TestDbIdentityError("migrations must run as gb_test_admin (superuser inside test container)")
        pool = _SingleConnPool(conn)
        first = await apply_migrations(pool, PROD_MIGRATIONS_DIR)
        second = await apply_migrations(pool, PROD_MIGRATIONS_DIR)
        versions = [r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations ORDER BY 1")]
    finally:
        await conn.close()

    if first != [Path(f).stem for f in expected]:
        raise RuntimeError(f"migrations applied unexpectedly: {first!r}")
    if second != []:
        raise RuntimeError(f"re-run migrations were not idempotent: {second!r}")
    return {
        "files": files,
        "applied_first_run": first,
        "applied_second_run": second,
        "schema_migrations": versions,
        "identity": ident,
        "mode": mode,
    }


class _SingleConnPool:
    """Минимальная обёртка над asyncpg.Connection с интерфейсом pool.acquire()."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def acquire(self):  # noqa: ANN201
        return _ConnCtx(self._conn)


class _ConnCtx:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def __aenter__(self):  # noqa: ANN204
        return self._conn

    async def __aexit__(self, *exc):  # noqa: ANN002, ANN204
        return False


# ------------------------------------------------------------------ проверки/тесты

def _run_tests(test_dsn: db_guard.TestDsn, admin_dsn: db_guard.TestDsn) -> dict[str, Any]:
    import unittest

    # Передаём проверенные DSN в тестовый модуль через окружение (без production-переменных).
    os.environ[db_guard.ENV_DSN] = test_dsn.raw
    os.environ[db_guard.ENV_ADMIN_DSN] = admin_dsn.raw
    os.environ["GB_TEST_PG_MODE"] = test_dsn_mode(test_dsn)
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS_DIR), pattern="test_*.py", top_level_dir=str(TESTING_ROOT))
    started = time.monotonic()
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2, descriptions=True).run(suite)
    elapsed = time.monotonic() - started
    return {
        "tests_run": result.testsRun,
        "failures": [str(t) for t, _ in result.failures],
        "errors": [str(t) for t, _ in result.errors],
        "skipped": [str(t) for t, _ in result.skipped],
        "ok": result.wasSuccessful(),
        "elapsed_sec": round(elapsed, 3),
    }


def test_dsn_mode(test_dsn: db_guard.TestDsn) -> str:
    return "docker-exec" if test_dsn.host == db_guard.CONTAINER_HOST else "loopback"


def executor_install_hint() -> str:
    """Подсказка для варианта Б: как запускать внутри контейнера (без публикации порта)."""
    return (
        "docker-exec: запуск внутри guardianbot-test-postgres, например: "
        "docker exec -i guardianbot-test-postgres bash -lc 'cd /opt/guardianbot-testing && "
        "PYTHONPATH=/opt/guardianbot-testing GB_TEST_PG_MODE=docker-exec "
        "PYTHONDONTWRITEBYTECODE=1 python3 scripts/integration_runner.py --mode all --exec-mode' "
        "(код стенда должен быть смонтирован в контейнер; .pg-test.env не копируется в образ)"
    )


def _write_report(summary: dict[str, Any]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    text = db_guard.redact(text)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    (REPORTS_DIR / f"db_integration_run_{stamp}.json").write_text(text, encoding="utf-8")
    (REPORTS_DIR / "db_integration_last.json").write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ сброс (только тестовый volume)

def _reset(confirm: bool, keep_volume: bool) -> int:
    """Полный сброс тестовой БД. Удаляет ТОЛЬКО guardianbot-test-postgres-data.

    docker compose down -v НЕ используется. Перед удалением volume проверяется имя.
    """
    if not confirm:
        print("RESET требует явного --confirm: удаляет ТОЛЬКО volume guardianbot-test-postgres-data "
              "(данные тестовой БД gb_test). Production не затрагивается.", file=sys.stderr)
        return EXIT_DSN
    if not COMPOSE_FILE.is_file() or not ENV_FILE.is_file():
        print(f"RESET: missing {COMPOSE_FILE} or {ENV_FILE}", file=sys.stderr)
        return EXIT_DB
    # 1. Остановить и удалить только тестовый контейнер/сеть (down без -v).
    _compose("down", check=False)
    if keep_volume:
        print("RESET: container removed, volume kept (--keep-volume)")
        return EXIT_OK
    # 2. Проверить имя volume перед удалением (защита от production-имени).
    inspect = _docker("volume", "inspect", "-f", "{{.Name}}", PG_VOLUME, check=False)
    name = (inspect.stdout or "").strip()
    if inspect.returncode == 0 and name != PG_VOLUME:
        print(f"RESET: refusing to remove volume with unexpected name {name!r}", file=sys.stderr)
        return EXIT_DB
    if inspect.returncode != 0:
        print("RESET: test volume not found (nothing to remove)")
        return EXIT_OK
    rm = _docker("volume", "rm", PG_VOLUME, check=False)
    if rm.returncode != 0:
        print(f"RESET: volume rm failed: {rm.stderr.strip()[:300]}", file=sys.stderr)
        return EXIT_DB
    print(f"RESET: removed volume {PG_VOLUME}; next start re-initializes gb_test")
    return EXIT_OK


# ------------------------------------------------------------------ main

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GuardianBot DB integration runner (P1-B)")
    parser.add_argument("--mode", choices=("all", "migrate", "migrations-only", "tests", "isolation", "reset"),
                        default="all")
    parser.add_argument("--confirm", action="store_true", help="подтверждение reset")
    parser.add_argument("--keep-volume", action="store_true", help="reset без удаления volume")
    parser.add_argument("--migrations-dir", default=str(PROD_MIGRATIONS_DIR))
    parser.add_argument("--exec-mode", action="store_true",
                        help="docker-exec: DSN с хостом guardianbot-test-postgres:5432 (внутри контейнера)")
    args = parser.parse_args(argv)

    if args.mode == "reset":
        return _reset(args.confirm, args.keep_volume)

    os.chdir("/tmp")
    removed_env = _prepare_environment()
    _install_runtime_guard()
    try:
        _check_prod_paths()
    except db_guard.TestDsnError as exc:
        print(f"DSN GUARD REFUSED: {exc}", file=sys.stderr)
        return EXIT_DSN

    if args.exec_mode:
        os.environ["GB_TEST_PG_MODE"] = "docker-exec"
    dsn_mode = os.environ.get("GB_TEST_PG_MODE", "loopback")
    started = time.monotonic()
    summary: dict[str, Any] = {
        "mode": args.mode, "dsn_mode": dsn_mode, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "scrubbed_env": removed_env, "migrations": None, "tests": None, "isolation": None,
        "network_events": [], "dotenv_events": [],
    }
    try:
        admin_dsn = db_guard.require_test_dsn("admin", mode=dsn_mode)
        test_dsn = db_guard.require_test_dsn("test", mode=dsn_mode)
        summary["admin_dsn"] = admin_dsn.safe_dsn
        summary["test_dsn"] = test_dsn.safe_dsn
    except db_guard.TestDsnError as exc:
        print(f"DSN GUARD REFUSED: {exc}", file=sys.stderr)
        return EXIT_DSN

    rc = EXIT_OK
    try:
        if args.mode in ("all", "migrate", "migrations-only"):
            summary["migrations"] = asyncio.run(run_migrations(test_dsn, admin_dsn, mode=dsn_mode))
            print("MIGRATIONS:", json.dumps(summary["migrations"], ensure_ascii=False))
        if args.mode in ("all", "tests"):
            summary["tests"] = _run_tests(test_dsn, admin_dsn)
            print("TESTS:", json.dumps(summary["tests"], ensure_ascii=False))
            if not summary["tests"]["ok"]:
                rc = EXIT_TESTS
        if args.mode in ("all", "isolation"):
            sys.path.insert(0, str(SCRIPTS_DIR))
            import check_db_isolation  # noqa: E402

            summary["isolation"] = check_db_isolation.run_checks(test_dsn, admin_dsn, mode=dsn_mode)
            print("ISOLATION:", json.dumps(summary["isolation"], ensure_ascii=False))
            if not summary["isolation"].get("ok", False):
                rc = rc or EXIT_TESTS
    except db_guard.TestDsnError as exc:
        print(f"DSN GUARD REFUSED: {exc}", file=sys.stderr)
        rc = EXIT_DSN
    except db_guard.TestDbIdentityError as exc:
        print(f"DB IDENTITY REFUSED: {exc}", file=sys.stderr)
        rc = EXIT_DB
    except Exception as exc:  # noqa: BLE001
        print(f"DB INTEGRATION RUNNER ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        rc = EXIT_DB

    summary["network_events"] = list(_GUARD_EVENTS)
    summary["dotenv_events"] = list(_DOTENV_EVENTS)
    summary["elapsed_sec"] = round(time.monotonic() - started, 3)
    summary["exit_code"] = rc
    if _DOTENV_EVENTS and rc == EXIT_OK:
        rc = EXIT_DOTENV
        summary["exit_code"] = rc
    if _GUARD_EVENTS:
        print(f"ERROR: blocked network events: {_GUARD_EVENTS}", file=sys.stderr)
        if rc in (EXIT_OK, EXIT_TESTS):
            rc = EXIT_NETWORK
            summary["exit_code"] = rc
    _write_report(summary)
    print("=== DB INTEGRATION SUMMARY ===")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("scrubbed_env",)}, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

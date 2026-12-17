"""Автоматизированный запуск функционального стенда GuardianBot (этап 5).

Скрипт делает:
  1. проверку .venv и версии Python (3.12) — выполняет scripts/run_functional.sh;
  2. установку нейтрального рабочего каталога (/tmp) — чтобы python-dotenv
     НИКОГДА не искал .env относительно /opt/guardianbot;
  3. установку PYTHONPATH=/opt/guardianbot-testing (app -> /opt/guardianbot/app,
     tests.functional.* — стенд);
  4. удаление производственных переменных окружения (TELEGRAM_*, POSTGRES_*, ...);
  5. запуск тестов после установки сетевой/dotenv-защиты (она ставится ДО
     импорта app.*); отчёты пишутся в /opt/guardianbot-testing/reports/;
  6. возврат ненулевого кода при любой ошибке.

Не запускает Long Polling, не импортирует app.bot, не обращается к сети/БД/Telegram.
"""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

TESTING_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = TESTING_ROOT / "reports"
TESTS_DIR = TESTING_ROOT / "tests" / "functional"

# ------------------------------------------------------------------ 1. изоляция ДО импорта app.*
if str(TESTING_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTING_ROOT))

import tests.functional.netguard as netguard  # noqa: E402

netguard.install(scrub_env=True)

# убедимся, что app.bot не импортирован и не будет импортирован случайно
assert "app.bot" not in sys.modules, "app.bot must not be imported in the stand"


def _discover() -> unittest.TestSuite:
    loader = unittest.TestLoader()
    return loader.discover(str(TESTS_DIR), pattern="test_*.py", top_level_dir=str(TESTING_ROOT))


def _split_events() -> tuple[list[str], list[str], list, list]:
    # Журнал netguard содержит ВСЕ срабатывания блокировки, в т.ч. намеренные
    # self-tests из NetworkBlockTest (test_isolation.py). Они должны быть ровно
    # такими, как перечислены здесь; любой другой адрес/вызов = попытка выйти в сеть
    # или прочитать настоящий .env и завершает прогон с ненулевым кодом.
    events = netguard.network_events()
    dotenv_calls = netguard.dotenv_calls()
    expected_net_markers = ("8.8.8.8", "api.telegram.org")
    expected_dotenv = [("find_dotenv", ".env"), ("load_dotenv", "/opt/guardianbot/.env")]
    # load_dotenv('/opt/guardianbot/.env') — фиктивный путь из self-test: dotenv-заглушка
    # НЕ открывает файл (возвращает False и только пишет факт вызова в журнал).
    net_selftests = [e for e in events if any(m in str(e) for m in expected_net_markers)]
    net_other = [e for e in events if e not in net_selftests]
    dotenv_selftests = [c for c in dotenv_calls if list(c) in expected_dotenv]
    dotenv_other = [c for c in dotenv_calls if list(c) not in expected_dotenv]
    return net_selftests, net_other, dotenv_selftests, dotenv_other


def _sha_file(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace").strip()
    return text.split()[0].lower() if text else ""


def _tree_sha256(root: Path) -> str:
    """Детерминированный хэш содержимого каталога app-under-test (файлы .py/.sql/.json)."""
    h = hashlib.sha256()
    if not root.is_dir():
        return ""
    # Тот же алгоритм, что в scripts/release_check.sh (REPO_APP_SHA): rel + \0 + bytes + \0.
    files = sorted(
        (p for p in root.rglob("*") if p.is_file() and p.suffix in (".py", ".sql", ".json")
         and "__pycache__" not in p.parts),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    for p in files:
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode("utf-8") + b"\0")
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"<unreadable>")
        h.update(b"\0")
    return h.hexdigest()


def _app_under_test_info() -> dict:
    """Какой код реально импортирует стенд: app -> app-under-test (или иначе) и его SHA.

    Стенд импортирует пакет app через sys.path (/opt/guardianbot-testing), поэтому
    отчёт фиксирует: куда указывает ссылка TESTING_ROOT/app, где лежит .sha и что
    считает git/README. Решение «код соответствует HEAD» принимает release check,
    здесь — только факты (файл .sha, хэш содержимого, реальный путь пакета).
    """
    app_path = TESTING_ROOT / "app"
    info: dict = {
        "app_path": str(app_path),
        "app_is_symlink": bool(app_path.is_symlink()),
        "app_link_target": "",
        "code_dir": "",
        "code_sha": "",
        "sha_source": "",
        "content_sha256": "",
    }
    if app_path.is_symlink():
        try:
            info["app_link_target"] = os.readlink(app_path)
        except OSError:
            info["app_link_target"] = ""
    try:
        code_dir = app_path.resolve()
    except OSError:
        code_dir = app_path
    info["code_dir"] = str(code_dir)
    base = code_dir
    # .sha должен лежать рядом с каталогом кода (app-under-test/.sha) или внутри него.
    # Файл /opt/guardianbot/.sha НЕ берём: это production-каталог (только чтение, другая версия кода).
    for cand in (base / ".sha", base.parent / ".sha"):
        if cand.is_file():
            info["code_sha"] = _sha_file(cand)
            info["sha_source"] = str(cand)
            break
    info["content_sha256"] = _tree_sha256(base)
    # Список файлов кода (для отчёта/сверки с репозиторием; не влияет на импорт).
    info["code_files"] = len([
        p for p in base.rglob("*") if p.is_file() and p.suffix in (".py", ".sql", ".json")
        and "__pycache__" not in p.parts
    ]) if base.is_dir() else 0
    try:
        import app as _app  # noqa: F401 — фактически импортированный пакет стенда

        info["imported_package"] = str(getattr(_app, "__file__", "") or "")
    except Exception:  # noqa: BLE001
        info["imported_package"] = ""
    return info


def main() -> int:
    started = time.monotonic()
    suite = _discover()
    stream = sys.stdout
    runner = unittest.TextTestRunner(stream=stream, verbosity=2, descriptions=True)
    result = runner.run(suite)
    elapsed = time.monotonic() - started

    net_selftests, net_other, dotenv_selftests, dotenv_other = _split_events()

    summary = {
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "ok": result.wasSuccessful(),
        "elapsed_sec": round(elapsed, 3),
        "network_blocked_events": net_selftests,
        "network_blocked_unexpected": net_other,
        "dotenv_calls_selftests": [list(c) for c in dotenv_selftests],
        "dotenv_calls_unexpected": [list(c) for c in dotenv_other],
    }
    # Какой код реально импортирует стенд (заполняется после run; на импорт app.* не влияет).
    try:
        summary["app_under_test"] = _app_under_test_info()
    except Exception as exc:  # noqa: BLE001 — отчёт не должен падать из-за метаданных
        summary["app_under_test"] = {"error": f"{type(exc).__name__}: {exc}"}
    import json

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    # Не затираем прошлые прогоны: пишем с меткой времени.
    stamp = time.strftime("%Y%m%d_%H%M%S")
    (REPORTS_DIR / f"functional_run_{stamp}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (REPORTS_DIR / "functional_last.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n=== FUNCTIONAL SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    # Любой сетевой вызов или dotenv-вызов вне намеренных self-tests -> провал прогона.
    if net_other:
        print(f"ERROR: network was attempted during the run: {net_other}", file=sys.stderr)
        return 3
    if dotenv_other:
        print(f"ERROR: dotenv was called during the run: {dotenv_other}", file=sys.stderr)
        return 4

    # --check: дополнительная проверка-инвариант стенда (см. tests/functional/checks/).
    if "--check" in sys.argv[1:]:
        checks = TESTS_DIR / "checks"
        ok = True
        for path in sorted(checks.glob("check_*.py")):
            print(f"\n=== CHECK {path.name} ===")
            # stdout проверок попадает в общий лог прогона (run_functional.sh --check > log).
            proc = subprocess.run([sys.executable, str(path)], cwd="/tmp")
            if proc.returncode != 0:
                ok = False
        return 0 if ok else 5
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

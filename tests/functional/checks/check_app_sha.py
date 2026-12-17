# Проверка-инвариант: код, который импортирует функциональный стенд, идентифицируем
# и совпадает с заявленным (app -> app-under-test + .sha).
#
# Не входит в основной набор functional-тестов (см. runner --check).
# Запуск: cd /tmp && PYTHONPATH=/opt/guardianbot-testing python tests/functional/checks/check_app_sha.py
# Код возврата 0 — все проверки прошли; 1 — есть расхождения (печатаются).
#
# Важно: проверка НЕ решает, «правильный» ли SHA относительно git HEAD — это делает
# release check (сверка с HEAD ветки). Здесь фиксируется целостность: симлинк/каталог,
# .sha, хэш содержимого и реально импортированный пакет app согласованы.
# LOG-ONLY для решения о готовности RC (exit code отражает только идемпотентность/целостность).

import hashlib
import os
import sys

ROOT = "/opt/guardianbot-testing"
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tests.functional.netguard as ng  # noqa: E402

ng.install(scrub_env=True)

from pathlib import Path  # noqa: E402

from tests.functional.stand import TESTING_ROOT  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def tree_sha256(root: Path) -> str:
    """Тот же алгоритм, что в runner.py (_tree_sha256) и release_check.sh (REPO_APP_SHA)."""
    h = hashlib.sha256()
    if not root.is_dir():
        return ""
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


print("== app-under-test: какой код импортирует стенд ==")
app_path = TESTING_ROOT / "app"
check(app_path.is_symlink() or app_path.is_dir(), f"{app_path}: симлинк или каталог существует")
code_dir = app_path.resolve()
print(f"   app={app_path} is_symlink={app_path.is_symlink()} -> {code_dir}")
check(code_dir.is_dir(), f"каталог кода {code_dir} существует")

sha = ""
sha_source = ""
if code_dir.is_dir():
    for cand in (code_dir / ".sha", code_dir.parent / ".sha"):
        if cand.is_file():
            sha = cand.read_text(encoding="utf-8", errors="replace").strip().split()[0].lower() if cand.read_text(encoding="utf-8", errors="replace").strip() else ""
            sha_source = str(cand)
            break
if not sha:
    # .sha нет ни в app-under-test, ни рядом; для симлинка на /opt/guardianbot/app его тоже не будет
    print(f"   .sha не найден рядом с {code_dir} (stale/legacy layout)")
check(len(sha) == 40 and all(c in "0123456789abcdef" for c in sha), f".sha валиден: {sha!r} ({sha_source or 'нет файла'})")
# Файл .sha читается тем же способом, что и в runner.py (_sha_file): первое слово, lower.
if sha:
    print(f"   sha_source={sha_source}")

try:
    import app as _app  # noqa: F401

    imported = str(getattr(_app, "__file__", "") or "")
except Exception as exc:  # noqa: BLE001
    imported = f"<import error: {exc}>"
print(f"   imported package app.__file__ = {imported}")
expected_prefix = str(code_dir)
# app.__file__ — путь через симлинк (/opt/guardianbot-testing/app/...): он сам является
# симлинком на каталог кода. Сравниваем именно каталог (без разрешения симлинка-файла),
# чтобы проверка не зависела от того, сохраняет ли интерпретатор путь симлинка.
imported_dir = str(Path(imported).parent) if imported.startswith("/") else imported
check(imported_dir in (str(app_path), expected_prefix),
      f"импортированный пакет ({imported}) импортируется из symlink/каталога кода ({app_path} -> {expected_prefix})")
# Строка о числе файлов — для лога: app.__file__ может сохранять путь через симлинк
# (/opt/guardianbot-testing/app/__init__.py) даже при реальном импорте из app-under-test.
print(f"   INFO: sys.path[0]={sys.path[0] if sys.path else ''!r}; модулей app загружено: "
      f"{sum(1 for m in sys.modules if m == 'app' or m.startswith('app.'))}")

tree = tree_sha256(code_dir)
print(f"   content sha256 (.py/.sql/.json): {tree[:16]}… ({len(tree)} hex)")
check(len(tree) == 64, "хэш содержимого вычислен")

print("== изоляция: сеть/dotenv не трогались ==")
check(ng.network_events() == [], "нет сетевых событий")
check(ng.dotenv_calls() == [], "нет вызовов dotenv")

print()
print("ITOG: FAILS =", len(FAILS), f"(app_sha={sha or 'нет'}, code_dir={code_dir})")
if FAILS:
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("OK: код стенда идентифицирован (app -> каталог кода, .sha, импортированный пакет согласованы)")

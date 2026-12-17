"""Локальный запуск unit-тестов репозитория без aiogram/БД (для release_check.sh)."""
from __future__ import annotations

import argparse
import io
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

MODULES = [
    "tests.test_accounting",
    "tests.test_config",
    "tests.test_moderation",
    "tests.test_stage3_extra",
    "tests.test_stage3_fixes",
    "tests.test_text_mention",
    "tests.test_url_detection",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    ap.add_argument("modules", nargs="*", help="модули-пути вместо стандартного списка (например, tests/quality/test_ops_prototype.py)")
    args = ap.parse_args()
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    per_module: dict[str, int] = {}
    for name in (args.modules or MODULES):
        dotted = name.replace("tests/", "tests.").replace("/", ".").removesuffix(".py")
        mod = __import__(dotted, fromlist=["x"])
        s = loader.loadTestsFromModule(mod)
        per_module[name] = s.countTestCases()
        suite.addTest(s)
    buf = io.StringIO()
    res = unittest.TextTestRunner(stream=buf, verbosity=0).run(suite)
    report = {
        "tests": res.testsRun,
        "ok": res.testsRun - len(res.failures) - len(res.errors) - len(res.skipped),
        "failures": len(res.failures),
        "errors": len(res.errors),
        "skipped": len(res.skipped),
        "per_module": per_module,
        "bad": [str(t) for t, _ in res.failures + res.errors],
    }
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"unit tests: run={report['tests']} ok={report['ok']} failures={report['failures']} errors={report['errors']}")
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())

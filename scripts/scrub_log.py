"""Strip host-specific paths and any connection string out of a log file.

Usage: python scripts/scrub_log.py docs/checks/verify.log

Reuses the exact scrubbing used by run_tests.py, so the two logs cannot drift.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _scrubber():
    spec = importlib.util.spec_from_file_location("run_tests", ROOT / "scripts" / "run_tests.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.scrub


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python scripts/scrub_log.py <logfile>")
        return 2
    scrub = _scrubber()
    path = pathlib.Path(sys.argv[1])
    original = path.read_text(encoding="utf-8")
    cleaned = scrub(original)
    path.write_text(cleaned, encoding="utf-8")
    changed = sum(1 for a, b in zip(original.splitlines(), cleaned.splitlines()) if a != b)
    print(f"scrubbed {changed} line(s) in {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

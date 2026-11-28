"""Run the test suite and write the raw output to docs/checks/pytest.log.

Usage:
  ACAD_TEST_DATABASE_URL=postgresql+psycopg://user:<password>@host:5432/db \
  ACAD_TEST_SCHEMA=acad_1868 python scripts/run_tests.py

The log keeps the raw pytest output plus the exact exit code, so every number in
the delivery text can be read back from a file instead of being typed by hand.
Local absolute paths are replaced with placeholders before the log is written.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ROOT / 'docs' / 'checks'
LOG = CHECKS / 'pytest.log'


def scrub(text: str) -> str:
    text = text.replace(str(ROOT), '<repo root>')
    text = text.replace(str(Path(sys.executable)), 'python')
    text = text.replace(str(Path(sys.executable).parent), '<python env>')
    text = re.sub(r'[A-Za-z]:\\\\Users\\\\[^\\\\\s]+', '<home>', text)
    return text


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    cmd = [sys.executable, '-m', 'pytest', '-v', '--tb=short', 'tests']
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding='utf-8', errors='replace')
    lines = [
        'command: python -m pytest -v --tb=short tests',
        'cwd: <repo root>',
        'started (UTC): ' + started,
        'python: ' + platform.python_version() + ' on ' + platform.platform(),
        'schema: ' + (env.get('ACAD_TEST_SCHEMA') or '<random per run>'),
        '',
        '----- stdout -----',
        scrub(proc.stdout.rstrip()),
        '',
        '----- stderr -----',
        scrub(proc.stderr.rstrip()),
        '',
        'EXIT_CODE=' + str(proc.returncode),
    ]
    LOG.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(proc.stdout)
    print('EXIT_CODE=' + str(proc.returncode))
    print('log written to docs/checks/pytest.log')
    return proc.returncode


if __name__ == '__main__':
    sys.exit(main())

"""Run the test suite and write the raw output to docs/checks/pytest.log.

Usage:
  ACAD_TEST_DATABASE_URL=postgresql+psycopg://user:<password>@host:5432/db \
  ACAD_TEST_SCHEMA=acad_1868 python scripts/run_tests.py

The log keeps the raw pytest output plus the exact exit code, so every number in
the delivery text can be read back from a file instead of being typed by hand.
Host paths and any connection string are replaced with placeholders before the
log is written, so the file can be committed as-is.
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

# scheme://user:secret@host/db  ->  <dsn>
DSN_RE = re.compile(r"[a-z0-9+]+://[^\s'\"]+:[^\s'\"@]+@[^\s'\"]+")
# Windows drive paths, with the user home collapsed first
HOME_RE = re.compile(r"[A-Za-z]:\\Users\\[^\s]+")
PATH_RE = re.compile(r"[A-Za-z]:\\[^\s:]+")
POSIX_PATH_RE = re.compile(r"/home/[^\s:]+")


def scrub(text: str) -> str:
    """Remove host paths and any connection string before this log is committed."""
    text = text.replace(str(ROOT), '<repo root>')
    text = text.replace(str(Path(sys.executable)), 'python')
    text = text.replace(str(Path(sys.executable).parent), '<python env>')
    text = DSN_RE.sub('<dsn>', text)
    text = HOME_RE.sub('<home>', text)
    text = PATH_RE.sub('<local path>', text)
    text = POSIX_PATH_RE.sub('<local path>', text)
    return text


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    # -s keeps the tests' own print() output in the log, so the numbers quoted in
    # the delivery notes can be checked directly against this file.
    cmd = [sys.executable, '-m', 'pytest', '-v', '--tb=short', '-s', 'tests']
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding='utf-8', errors='replace')
    lines = [
        'command: python -m pytest -v --tb=short -s tests',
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

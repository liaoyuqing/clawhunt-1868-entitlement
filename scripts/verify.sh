#!/usr/bin/env bash
# 一条命令跑完整套验证：迁移 up/down/up、schema 自省、pytest、反向对照。
#
# 前置：
#   export ACAD_DATABASE_URL='postgresql+psycopg://postgres:<password>@127.0.0.1:5433/example_db'
# 没有现成库时先用 docker-compose.yml 起一个（见 README 第 2 节）。
#
# 本脚本只在自己命名的 schema 里建对象，结束时把它们删掉。
set -uo pipefail

if [ -z "${ACAD_DATABASE_URL:-}" ]; then
  echo "ACAD_DATABASE_URL is not set; see README section 2" >&2
  exit 2
fi

export ACAD_TEST_DATABASE_URL="${ACAD_TEST_DATABASE_URL:-$ACAD_DATABASE_URL}"
export PYTHONIOENCODING=utf-8
LOG=docs/checks/verify.log
mkdir -p docs/checks
: > "$LOG"

fail=0
step() {
  echo "" | tee -a "$LOG"
  echo "== $* ==" | tee -a "$LOG"
}

step "1/5 alembic upgrade head + introspect + downgrade base + upgrade head"
python scripts/run_checks.py 2>&1 | tee -a "$LOG"; [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1

step "2/5 pytest -v tests"
python scripts/run_tests.py 2>&1 | tee -a "$LOG"; [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1

step "3/5 negative control (deliberately wrong definitions)"
python scripts/negative_control.py 2>&1 | tee -a "$LOG"; [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1

step "4/5 scrub local absolute paths out of the log"
python - "$LOG" <<'PY'
import pathlib, re, sys
path = pathlib.Path(sys.argv[1])
text = path.read_text(encoding='utf-8')
text = re.sub(r'[A-Za-z]:\\Users\\[^\\\s]+', '<home>', text)
text = re.sub(r'[A-Za-z]:\\[^\s:]+', '<local path>', text)
path.write_text(text, encoding='utf-8')
PY

step "5/5 summary"
if [ "$fail" -eq 0 ]; then
  echo "VERIFY_OK" | tee -a "$LOG"
else
  echo "VERIFY_FAILED" | tee -a "$LOG"
fi
echo "full log: $LOG"
exit "$fail"

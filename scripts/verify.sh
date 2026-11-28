#!/usr/bin/env bash
# 一条命令跑完整套验证：迁移 up/down/up、schema 自省、pytest、反向对照。
#
# 两种用法：
#   A. 已经有 PostgreSQL：
#      export ACAD_DATABASE_URL='postgresql+psycopg://postgres:<password>@127.0.0.1:5432/example_db'
#      bash scripts/verify.sh
#   B. 机器上只有 Docker：什么都不用设，直接
#      bash scripts/verify.sh
#      脚本会自己用 docker-compose.yml 起一个 postgres:16（数据在 tmpfs），跑完 down -v 拆掉。
#
# 只在自己命名的 schema 里建对象，结束时删掉；不会碰库里别的东西。
set -uo pipefail

LOG=docs/checks/verify.log
mkdir -p docs/checks
: > "$LOG"
fail=0
COMPOSE_STARTED=0

step() {
  echo "" | tee -a "$LOG"
  echo "== $* ==" | tee -a "$LOG"
}

cleanup() {
  if [ "$COMPOSE_STARTED" -eq 1 ]; then
    echo "" | tee -a "$LOG"
    echo "== teardown: docker compose down -v ==" | tee -a "$LOG"
    docker compose down -v >>"$LOG" 2>&1 || true
  fi
}
trap cleanup EXIT

if [ -z "${ACAD_DATABASE_URL:-}" ]; then
  step "0/5 没有 ACAD_DATABASE_URL，尝试用 Docker 起一个临时 PostgreSQL 16"
  if ! command -v docker >/dev/null 2>&1; then
    echo "这台机器既没有 ACAD_DATABASE_URL，也没有 docker。" >&2
    echo "请先 export ACAD_DATABASE_URL（见 README 第 2 节），或装 Docker 后重跑。" >&2
    exit 2
  fi
  export POSTGRES_PASSWORD="acad_verify_$(date +%s)_$$"
  docker compose up -d --wait >>"$LOG" 2>&1 || {
    echo "docker compose up 失败，见 $LOG" >&2
    exit 1
  }
  COMPOSE_STARTED=1
  export ACAD_DATABASE_URL="postgresql+psycopg://postgres:${POSTGRES_PASSWORD}@127.0.0.1:5433/example_db"
  echo "临时库已就绪（postgres:16，端口 5433，数据在内存里）" | tee -a "$LOG"
fi

export ACAD_TEST_DATABASE_URL="${ACAD_TEST_DATABASE_URL:-$ACAD_DATABASE_URL}"
export PYTHONIOENCODING=utf-8

step "1/5 alembic upgrade head + introspect + downgrade base + upgrade head"
python scripts/run_checks.py 2>&1 | tee -a "$LOG"; [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1

step "2/5 pytest -v tests"
python scripts/run_tests.py 2>&1 | tee -a "$LOG"; [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1

step "3/5 negative control (deliberately wrong definitions)"
python scripts/negative_control.py 2>&1 | tee -a "$LOG"; [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1

step "4/5 scrub local absolute paths and any DSN out of the log"
python scripts/scrub_log.py "$LOG" | tee -a "$LOG"

step "5/5 summary"
if [ "$fail" -eq 0 ]; then
  echo "VERIFY_OK" | tee -a "$LOG"
else
  echo "VERIFY_FAILED" | tee -a "$LOG"
fi
echo "full log: $LOG"
exit "$fail"

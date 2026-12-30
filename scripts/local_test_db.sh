#!/usr/bin/env bash
# Local disposable PostgreSQL for the PostgreSQLTests (same user/db/password as CI, 127.0.0.1 only, NEVER production).
# One-time: python -m venv ~/pgvenv && ~/pgvenv/Scripts/python -m pip install pgserver
# Usage: scripts/local_test_db.sh start|stop|status|url   (then: export TEST_DATABASE_URL="$(scripts/local_test_db.sh url)")
set -e
H="${HOME}"
B="$H/pgvenv/Lib/site-packages/pgserver/pginstall/bin"
D="$H/pgdata_ci"
PORT=54329
export PGPASSWORD=disposable-ci-password
case "${1:-status}" in
  start)
    if [ ! -d "$D" ]; then
      echo disposable-ci-password > "$H/pw.txt"
      "$B/initdb.exe" -D "$D" -U gptstudio_ci --pwfile="$H/pw.txt" -A md5 -E UTF8 --locale=C >/dev/null
    fi
    "$B/pg_ctl.exe" -D "$D" status >/dev/null 2>&1 || { ("$B/pg_ctl.exe" -D "$D" -o "-p $PORT" -l "$H/pg.log" -w start >/dev/null 2>&1 </dev/null &); sleep 6; }
    "$B/createdb.exe" -h 127.0.0.1 -p $PORT -U gptstudio_ci gptstudio_test 2>/dev/null || true
    DATABASE_URL="$(bash "$0" url)" python -m alembic upgrade head >/dev/null 2>&1 && echo "migrated" ;;
  stop) "$B/pg_ctl.exe" -D "$D" stop -m fast ;;
  url) echo "postgresql+asyncpg://gptstudio_ci:disposable-ci-password@127.0.0.1:$PORT/gptstudio_test" ;;
  *) "$B/pg_ctl.exe" -D "$D" status ;;
esac

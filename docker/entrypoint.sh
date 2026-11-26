#!/bin/sh
set -e

wait_for_db() {
  python - <<'PY'
import os, sys, time
import psycopg
for _ in range(60):
    try:
        psycopg.connect(host=os.environ["POSTGRES_HOST"], port=os.environ.get("POSTGRES_PORT", "5432"),
                        dbname=os.environ.get("POSTGRES_DB", "stp"), user=os.environ.get("POSTGRES_USER", "stp"),
                        password=os.environ.get("POSTGRES_PASSWORD", ""), connect_timeout=3).close()
        sys.exit(0)
    except Exception as exc:
        print("waiting for database:", exc, flush=True)
        time.sleep(2)
sys.exit("database not reachable")
PY
}

case "$1" in
  web)
    wait_for_db
    python manage.py migrate --noinput
    python manage.py createcachetable
    python manage.py bootstrap_admin
    exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 --no-control-socket \
      --workers "${WEB_CONCURRENCY:-3}" --timeout 60 --access-logfile - --forwarded-allow-ips="*"
    ;;
  scheduler)
    wait_for_db
    # the web container owns migrations; wait until they are applied
    until python manage.py migrate --check >/dev/null 2>&1; do echo "waiting for migrations"; sleep 3; done
    exec python manage.py run_scheduler
    ;;
  *)
    exec "$@"
    ;;
esac

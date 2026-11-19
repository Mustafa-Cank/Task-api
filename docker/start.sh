#!/bin/sh
# runs the migrations, then starts the server
set -e

# uvicorn only takes lowercase names. check it before the migrations, so a typo
# stops here with a clear message instead of after alembic has already run
log_level=$(printf '%s' "${LOG_LEVEL:-info}" | tr '[:upper:]' '[:lower:]')
case "$log_level" in
    critical | error | warning | info | debug | trace) ;;
    *)
        echo "LOG_LEVEL must be one of: critical, error, warning, info, debug, trace" >&2
        exit 1
        ;;
esac

alembic upgrade head

# exec, so uvicorn takes over this process and gets the stop signal directly.
# the log config gives every line a timestamp and level
exec uvicorn app.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --log-config docker/logging.json \
    --log-level "$log_level"

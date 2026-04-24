#!/bin/sh
# start-migrate.sh
# Migration script for Docker Swarm with database readiness check
# Waits for database to become available, then runs migrations

set -e

DB_HOST=${DB_HOST:-forecast-db}
DB_PORT=${DB_PORT:-5432}
DB_USER=${DB_USER:-forecast_user}
DB_NAME=${DB_NAME:-forecast_db}

MAX_ATTEMPTS=30
ATTEMPT=1
WAIT_SECONDS=2

echo "🔄 Waiting for database at $DB_HOST:$DB_PORT..."

while [ $ATTEMPT -le $MAX_ATTEMPTS ]; do
    if python - "$DB_HOST" "$DB_PORT" <<'PY'
import socket
import sys

host = sys.argv[1]
port = int(sys.argv[2])
try:
    with socket.create_connection((host, port), timeout=2):
        pass
except OSError:
    sys.exit(1)
PY
    then
        echo "✅ Database is reachable!"
        break
    fi

    if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
        echo "❌ Database connection failed after $MAX_ATTEMPTS attempts ($((MAX_ATTEMPTS * WAIT_SECONDS))s timeout)"
        exit 1
    fi

    echo "⏳ Attempt $ATTEMPT/$MAX_ATTEMPTS - Retrying in ${WAIT_SECONDS}s..."
    sleep "$WAIT_SECONDS"
    ATTEMPT=$((ATTEMPT + 1))
done

echo "📊 Starting database migration for forecast-service..."
python manage.py migrate --noinput

echo "✅ Migration completed successfully."
exit 0

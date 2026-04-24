#!/bin/sh
# start-migrate.sh
# Migration script for Docker Swarm with database readiness check
# Waits for database to become available, then runs migrations

set -e

DB_HOST=${DB_HOST:-auth-db}
DB_PORT=${DB_PORT:-5432}
DB_USER=${DB_USER:-auth_user}
DB_NAME=${DB_NAME:-auth_db}

MAX_ATTEMPTS=30
ATTEMPT=1
WAIT_SECONDS=2

echo "🔍 Verifying bundled shared package for auth-service migrations..."
python - <<'PY'
import importlib.util
from pathlib import Path

shared_dir = Path("/app/shared")
shared_files = sorted(path.name for path in shared_dir.iterdir()) if shared_dir.exists() else []
print(f"shared dir exists={shared_dir.exists()} files={shared_files}")
print(f"shared.kafka_producer importable={importlib.util.find_spec('shared.kafka_producer') is not None}")
PY

echo "🔄 Waiting for database at $DB_HOST:$DB_PORT..."

while [ $ATTEMPT -le $MAX_ATTEMPTS ]; do
    if nc -z "$DB_HOST" "$DB_PORT" 2>/dev/null; then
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

echo "📊 Starting database migration for auth-service..."
python manage.py migrate --noinput

echo "✅ Migration completed successfully."
exit 0

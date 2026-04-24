#!/bin/sh
# start-migrate.sh
# Migration script for solutions-service with database readiness check

set -e

DB_HOST=${DB_HOST:-solutions-db}
DB_PORT=${DB_PORT:-5432}
DB_USER=${DB_USER:-solutions_user}
DB_NAME=${DB_NAME:-solutions_db}

MAX_ATTEMPTS=30
ATTEMPT=1
WAIT_SECONDS=2

echo "Waiting for database at $DB_HOST:$DB_PORT..."

while [ $ATTEMPT -le $MAX_ATTEMPTS ]; do
    if nc -z "$DB_HOST" "$DB_PORT" 2>/dev/null; then
        echo "Database is reachable!"
        break
    fi

    if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
        echo "Database connection failed after $MAX_ATTEMPTS attempts ($((MAX_ATTEMPTS * WAIT_SECONDS))s timeout)"
        exit 1
    fi

    echo "Attempt $ATTEMPT/$MAX_ATTEMPTS - Retrying in ${WAIT_SECONDS}s..."
    sleep "$WAIT_SECONDS"
    ATTEMPT=$((ATTEMPT + 1))
done

echo "Starting database migration for solutions-service..."
python manage.py migrate --noinput

echo "Migration completed successfully."
exit 0

#!/bin/sh
# start-migrate.sh - Wait for the database, then run Django migrations.

set -e

DB_HOST=${DB_HOST:-whatif-db}
DB_PORT=${DB_PORT:-5432}
MAX_ATTEMPTS=30
ATTEMPT=1
WAIT_SECONDS=2

echo "Waiting for database at $DB_HOST:$DB_PORT..."

while [ $ATTEMPT -le $MAX_ATTEMPTS ]; do
    if nc -z "$DB_HOST" "$DB_PORT" 2>/dev/null; then
        echo "Database is reachable."
        break
    fi

    if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
        echo "Database connection failed after $MAX_ATTEMPTS attempts."
        exit 1
    fi

    echo "Attempt $ATTEMPT/$MAX_ATTEMPTS - retrying in ${WAIT_SECONDS}s..."
    sleep "$WAIT_SECONDS"
    ATTEMPT=$((ATTEMPT + 1))
done

echo "Running database migrations for whatif-service..."
python manage.py migrate --noinput

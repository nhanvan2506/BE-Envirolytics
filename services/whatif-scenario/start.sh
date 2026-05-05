#!/bin/sh
# start.sh - App server only. Database migrations are handled by whatif-migrate.

set -e

echo "Starting whatif-service application server..."

if [ "$DEBUG" = "True" ]; then
    exec python manage.py runserver 0.0.0.0:${APP_PORT:-8007}
else
    exec gunicorn config.wsgi:application \
        --bind 0.0.0.0:${APP_PORT:-8007} \
        --workers 3 \
        --worker-class sync \
        --timeout 120 \
        --access-logfile - \
        --error-logfile -
fi

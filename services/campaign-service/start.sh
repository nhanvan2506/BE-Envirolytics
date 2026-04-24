#!/bin/sh
# start.sh - App Server ONLY (no migrations)
# NOTE: Database migrations are handled by the separate campaign-migrate service
# This script only runs the application server (Django or Gunicorn)

echo "🚀 Starting campaign-service application server..."

# Auto-detect debug mode and run appropriate server
if [ "$DEBUG" = "True" ]; then
    echo "📝 Development mode: Running Django development server..."
    exec opentelemetry-instrument python manage.py runserver 0.0.0.0:${APP_PORT:-8001}
else
    echo "⚙️ Production mode: Running Gunicorn with logging enabled..."
    exec opentelemetry-instrument gunicorn apps.wsgi:application \
        --bind 0.0.0.0:${APP_PORT:-8001} \
        --workers 3 \
        --worker-class sync \
        --timeout 60 \
        --access-logfile - \
        --error-logfile - \
        --access-logformat '[%(h)s] %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" (Time: %(L)ss)'
fi

#!/bin/sh
# start.sh - App Server Only
# NOTE: Database migrations are handled by the separate weather-migrate service
# This script only runs the application server (Django or Gunicorn)

echo "🚀 Starting weather-service application server..."

# Auto-detect debug mode and run appropriate server
if [ "$DEBUG" = "True" ]; then
    echo "📝 Development mode: Running Django development server..."
    exec opentelemetry-instrument python manage.py runserver 0.0.0.0:${APP_PORT:-8004}
else
    echo "⚙️ Production mode: Running Gunicorn with logging enabled..."
    exec opentelemetry-instrument gunicorn apps.wsgi:application \
        --bind 0.0.0.0:${APP_PORT:-8004} \
        --workers 3 \
        --worker-class sync \
        --timeout 60 \
        --access-logfile - \
        --error-logfile - \
        --access-logformat '[%(h)s] %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" (Time: %(L)ss)'
fi

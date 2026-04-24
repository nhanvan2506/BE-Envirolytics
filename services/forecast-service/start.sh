#!/bin/sh
# start.sh - Forecast Service App Server ONLY (no migrations)
# NOTE: Database migrations are handled by the separate forecast-migrate service
# This script only runs the application server (Django or Gunicorn)

echo "🚀 Starting forecast-service application server..."

# Auto-detect debug mode and run appropriate server
if [ "$DEBUG" = "True" ]; then
    echo "📝 Development mode: Running Django development server..."
    exec opentelemetry-instrument python manage.py runserver 0.0.0.0:${APP_PORT:-8002}
else
    echo "⚙️ Production mode: Running Gunicorn..."
    exec opentelemetry-instrument gunicorn config.wsgi:application --bind 0.0.0.0:${APP_PORT:-8002} --workers 3 --worker-class sync --timeout 60
fi

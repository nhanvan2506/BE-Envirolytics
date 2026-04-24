#!/bin/sh
# start.sh - App Server Only
# NOTE: Database migrations are handled by the separate auth-migrate service
# This script only runs the application server (Django or Gunicorn)

echo "🚀 Starting auth-service application server..."

echo "🔍 Verifying bundled shared package for auth-service..."
python - <<'PY'
import importlib.util
from pathlib import Path

shared_dir = Path("/app/shared")
shared_files = sorted(path.name for path in shared_dir.iterdir()) if shared_dir.exists() else []
print(f"shared dir exists={shared_dir.exists()} files={shared_files}")
print(f"shared.kafka_producer importable={importlib.util.find_spec('shared.kafka_producer') is not None}")
PY

echo "🔍 Verifying auth-service migrations are applied..."
if ! python manage.py migrate --check --noinput; then
    echo "❌ Unapplied auth-service migrations detected. Run the auth-migrate job or 'python manage.py migrate --noinput' before starting the server."
    exit 1
fi

# Auto-detect debug mode and run appropriate server
if [ "$DEBUG" = "True" ]; then
    echo "📝 Development mode: Running Django development server..."
    exec opentelemetry-instrument python manage.py runserver 0.0.0.0:${APP_PORT:-8000}
else
    echo "⚙️ Production mode: Running Gunicorn with logging enabled..."
    exec opentelemetry-instrument gunicorn apps.wsgi:application \
        --bind 0.0.0.0:${APP_PORT:-8000} \
        --workers 3 \
        --worker-class sync \
        --timeout 60 \
        --access-logfile - \
        --error-logfile - \
        --access-logformat '[%(h)s] %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" (Time: %(L)ss)'
fi

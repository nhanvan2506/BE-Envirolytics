#!/bin/sh
set -e

# Export all environment variables to a file for cron jobs to inherit.
printenv | sed 's/^\(.*\)$/export "\1"/g' > /app/.cron_env 2>/dev/null || true

exec "$@"

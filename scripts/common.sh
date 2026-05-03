#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE_FILE="${COMPOSE_FILE:-$REPO_ROOT/docker-compose.yaml}"

cd "$REPO_ROOT"

compose() {
    docker compose -f "$COMPOSE_FILE" "$@"
}

die() {
    echo "Error: $*" >&2
    exit 1
}

normalize_service() {
    case "${1:-}" in
        auth) echo "auth-service" ;;
        campaign) echo "campaign-service" ;;
        forecast) echo "forecast-service" ;;
        feedback) echo "feedback-service" ;;
        weather) echo "weather-service" ;;
        solutions) echo "solutions-service" ;;
        *) echo "$1" ;;
    esac
}

migration_service_for() {
    case "${1:-}" in
        auth|auth-service|auth-migrate|auth-audit-consumer|auth-snapshot-cron)
            echo "auth-migrate"
            ;;
        campaign|campaign-service|campaign-migrate)
            echo "campaign-migrate"
            ;;
        forecast|forecast-service|forecast-migrate|forecast-celery-worker|forecast-celery-beat)
            echo "forecast-migrate"
            ;;
        feedback|feedback-service|feedback-migrate)
            echo "feedback-migrate"
            ;;
        weather|weather-service|weather-migrate|weather-ingestion-consumer)
            echo "weather-migrate"
            ;;
        *)
            return 1
            ;;
    esac
}

database_service_for() {
    case "${1:-}" in
        auth|auth-service|auth-migrate|auth-audit-consumer|auth-snapshot-cron)
            echo "auth-db"
            ;;
        campaign|campaign-service|campaign-migrate)
            echo "campaign-db"
            ;;
        forecast|forecast-service|forecast-migrate|forecast-celery-worker|forecast-celery-beat)
            echo "forecast-db"
            ;;
        feedback|feedback-service|feedback-migrate)
            echo "feedback-db"
            ;;
        weather|weather-service|weather-migrate|weather-ingestion-consumer)
            echo "weather-db"
            ;;
        *)
            return 1
            ;;
    esac
}

app_service_for() {
    case "${1:-}" in
        auth|auth-migrate) echo "auth-service" ;;
        campaign|campaign-migrate) echo "campaign-service" ;;
        forecast|forecast-migrate) echo "forecast-service" ;;
        feedback|feedback-migrate) echo "feedback-service" ;;
        weather|weather-migrate) echo "weather-service" ;;
        solutions|solutions-migrate) echo "solutions-service" ;;
        *) normalize_service "$1" ;;
    esac
}

all_migration_targets() {
    echo "auth-service"
    echo "campaign-service"
    echo "forecast-service"
    echo "feedback-service"
    echo "weather-service"
}

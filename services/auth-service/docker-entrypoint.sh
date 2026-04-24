#!/bin/sh
set -e

# Export all environment variables to a file for cron jobs to inherit
printenv | sed 's/^\(.*\)$/export "\1"/g' > /app/.cron_env 2>/dev/null || true

wrap_shell_command() {
    OTEL_WRAPPED_COMMAND=$1
    shift
    export OTEL_WRAPPED_COMMAND
    exec /bin/sh -c '
python() {
    opentelemetry-instrument /usr/local/bin/python "$@"
}
python3() {
    opentelemetry-instrument /usr/local/bin/python3 "$@"
}
celery() {
    opentelemetry-instrument /usr/local/bin/celery "$@"
}
gunicorn() {
    opentelemetry-instrument /usr/local/bin/gunicorn "$@"
}
eval "$OTEL_WRAPPED_COMMAND"
' "$@"
}

command_name=${1##*/}

if [ "$#" -eq 1 ]; then
    case "$1" in
        *" "*)
            wrap_shell_command "$1"
            ;;
    esac
fi

if [ "$#" -ge 3 ] && { [ "$command_name" = "sh" ] || [ "$command_name" = "bash" ]; } && [ "$2" = "-c" ]; then
    shell_path=$1
    shift 2
    shell_command=$1
    shift

    OTEL_WRAPPED_COMMAND=$shell_command exec "$shell_path" -c '
python() {
    opentelemetry-instrument /usr/local/bin/python "$@"
}
python3() {
    opentelemetry-instrument /usr/local/bin/python3 "$@"
}
celery() {
    opentelemetry-instrument /usr/local/bin/celery "$@"
}
gunicorn() {
    opentelemetry-instrument /usr/local/bin/gunicorn "$@"
}
eval "$OTEL_WRAPPED_COMMAND"
' "$@"
fi

case "$command_name" in
    python|python3|celery|gunicorn)
        exec opentelemetry-instrument "$@"
        ;;
    *)
        exec "$@"
        ;;
esac

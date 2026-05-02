#!/bin/sh
set -e

command_name=${1##*/}

case "$command_name" in
    python|python3|celery|gunicorn)
        exec opentelemetry-instrument "$@"
        ;;
    *)
        exec "$@"
        ;;
esac

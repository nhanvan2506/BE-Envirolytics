# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

# Prevent Python from writing .pyc files
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install system deps
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    apt-get update && \
    apt-get install -y --no-install-recommends libpq-dev gcc git netcat-openbsd

# Install Python deps
COPY requirements.txt .
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --disable-pip-version-check -r requirements.txt

# Copy app code
COPY . .
RUN chmod +x /usr/local/bin/docker-entrypoint.sh /app/start.sh /app/start-migrate.sh

EXPOSE 8002

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["/app/start.sh"]

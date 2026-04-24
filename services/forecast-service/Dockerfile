FROM python:3.11-slim

# Prevent Python from writing .pyc files
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install system deps (optional but safe)
RUN apt-get update && apt-get install -y \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN pip install celery

# Install Python deps
COPY requirements.txt .
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN pip install --no-cache-dir -r requirements.txt

# Copy app code
COPY . .
RUN chmod +x /usr/local/bin/docker-entrypoint.sh /app/start.sh /app/start-migrate.sh

# Run server
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["/app/start.sh"]


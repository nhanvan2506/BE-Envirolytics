FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

COPY ./services/whatif-scenario/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY ./services/whatif-scenario /app
COPY ./shared /app/shared
COPY ./services/whatif-scenario/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod +x /usr/local/bin/docker-entrypoint.sh /app/start.sh /app/start-migrate.sh

EXPOSE 8007

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

CMD ["sh", "/app/start.sh"]

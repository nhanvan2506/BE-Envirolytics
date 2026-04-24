FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

COPY ./services/campaign-service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY ./services/campaign-service /app
COPY ./shared /app/shared
COPY ./services/campaign-service/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod +x /usr/local/bin/docker-entrypoint.sh /app/start.sh /app/start-migrate.sh

EXPOSE 8001

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

CMD ["/app/start.sh"]

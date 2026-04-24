FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

COPY ./services/solutions-service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY ./services/solutions-service /app
COPY ./shared /app/shared
COPY ./services/solutions-service/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod +x /usr/local/bin/docker-entrypoint.sh /app/start.sh /app/start-migrate.sh

EXPOSE 8006

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

CMD ["/app/start.sh"]

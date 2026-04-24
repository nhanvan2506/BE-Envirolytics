# Dùng Python 3.12
FROM python:3.12-slim

WORKDIR /app

# 1. Cài tool cơ bản
RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

# 2. Cài thư viện (Lưu ý đường dẫn này khớp với Context ../..)
COPY ./services/auth-service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# 3. Copy code từ root context để image chứa cả auth-service và shared package
COPY ./services/auth-service /app
COPY ./shared /app/shared
COPY ./services/auth-service/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod +x /usr/local/bin/docker-entrypoint.sh /app/start.sh /app/start-migrate.sh

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

CMD ["/app/start.sh"]

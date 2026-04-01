# Dùng Python 3.12
FROM python:3.12-slim

WORKDIR /app

# 1. Cài tool cơ bản
RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

# 2. Cài thư viện (Lưu ý đường dẫn này khớp với Context ../..)
COPY ./requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 3. Copy code và startup scripts
COPY . .
RUN chmod +x /app/start.sh /app/start-migrate.sh

EXPOSE 8002

# Default command: start app server
CMD ["/app/start.sh"]

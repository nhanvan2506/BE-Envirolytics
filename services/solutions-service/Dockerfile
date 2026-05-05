FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

COPY services/solutions-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir gunicorn==23.0.0

COPY services/solutions-service/manage.py ./
COPY services/solutions-service/config ./config
COPY services/solutions-service/core ./core
COPY services/solutions-service/guidelines.py ./
COPY services/solutions-service/search.py ./
COPY services/solutions-service/solution_model.py ./
COPY ./shared /app/shared

EXPOSE 8003

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8003", "--workers", "1", "--threads", "4", "--timeout", "300", "--access-logfile", "-", "--error-logfile", "-"]

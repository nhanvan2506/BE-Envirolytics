FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y libpq-dev gcc git netcat-openbsd && \
    rm -rf /var/lib/apt/lists/*

COPY ./requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    pip install --no-cache-dir gunicorn==23.0.0

COPY manage.py ./
COPY config ./config
COPY core ./core
COPY guidelines.py ./
COPY search.py ./
COPY solution_model.py ./
COPY shared ./shared

EXPOSE 8003

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8003", "--workers", "1", "--threads", "4", "--timeout", "300", "--access-logfile", "-", "--error-logfile", "-"]

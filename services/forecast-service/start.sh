#!/bin/sh
# start.sh

echo "1. Chạy Database Migrations..."
python manage.py migrate --noinput

echo "2. Khởi động Web Server..."
# Tự động chọn lệnh dựa vào biến DEBUG từ .env
if [ "$DEBUG" = "True" ]; then
    echo "Môi trường Dev: Đang chạy Django Runserver..."
    # Dùng exec để tiến trình này thay thế shell, giúp Docker bắt log chuẩn hơn
    exec python manage.py runserver 0.0.0.0:${APP_PORT:-8003}
else
    echo "Môi trường Production: Đang chạy Gunicorn..."
    # Khi lên Prod, chỉ cần sửa DEBUG=False trong Ansible, nó tự chuyển qua Gunicorn!
    exec gunicorn apps.wsgi:application --bind 0.0.0.0:${APP_PORT:-8003} --workers 3
fi
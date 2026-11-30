#!/usr/bin/env sh
set -eu

python manage.py migrate --noinput
python manage.py load_seed

exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120

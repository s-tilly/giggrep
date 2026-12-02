#!/usr/bin/env sh
set -eu

python manage.py migrate --noinput
python manage.py load_seed

exec gunicorn config.wsgi:application --bind "${GUNICORN_BIND:-0.0.0.0:8000}" --workers 2 --timeout 120

#!/bin/sh
set -e

# Only the API container migrates. Celery used to migrate too, and the
# django_migrations bootstrap is not locked, so parallel migrators race.
if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  echo "> Running migrations"
  python manage.py migrate --noinput

  echo "> Collecting static files"
  python manage.py collectstatic --noinput --clear
fi

exec "$@"

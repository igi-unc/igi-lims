#!/bin/sh
# Bring the schema up to date (idempotent), then serve. Any other command runs instead of the
# server, e.g. `flask --app app create-user ...` from a one-off Cloud Run job.
set -e
if [ "$#" -gt 0 ]; then
  exec "$@"
fi
flask --app app init-db
exec gunicorn --bind "0.0.0.0:${PORT:-8080}" --workers "${LIMS_WORKERS:-2}" --threads "${LIMS_THREADS:-4}" \
  --timeout 120 --access-logfile - app:app

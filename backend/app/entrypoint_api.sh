#!/usr/bin/env sh
set -eu

python -m app.migrate

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port 8000 \
  --workers "${WEB_CONCURRENCY:-2}" \
  --proxy-headers \
  --forwarded-allow-ips="*" \
  --no-access-log

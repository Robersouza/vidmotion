#!/usr/bin/env bash
# Restore an encrypted VidMotion PostgreSQL backup (.sql.gz.age) into an empty target DB.
# Usage:
#   TARGET_DATABASE_URL=postgresql://... BACKUP_AGE_IDENTITY_FILE=/path/to/key.txt \
#     ./scripts/restore.sh [s3_key_or_local_file]
set -euo pipefail

: "${TARGET_DATABASE_URL:?TARGET_DATABASE_URL is required (postgresql://...)}"
: "${BACKUP_AGE_IDENTITY_FILE:?BACKUP_AGE_IDENTITY_FILE is required (path to age private key)}"

PG_URL="${TARGET_DATABASE_URL/postgresql+asyncpg:\/\//postgresql:\/\/}"
BACKUP_S3_BUCKET="${BACKUP_S3_BUCKET:-backup}"
BACKUP_S3_REGION="${S3_REGION:-us-west-004}"
BACKUP_PREFIX="${BACKUP_PREFIX:-pg}"
SOURCE_ARG="${1:-}"

TMP_DIR="$(mktemp -d -t vidmotion_restore_XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT
LOCAL_ARCHIVE="${TMP_DIR}/restore.sql.gz.age"

if [[ -n "$SOURCE_ARG" && -f "$SOURCE_ARG" ]]; then
  echo "[restore] Using local encrypted archive: ${SOURCE_ARG}"
  cp "$SOURCE_ARG" "$LOCAL_ARCHIVE"
else
  : "${S3_ENDPOINT_URL:?S3_ENDPOINT_URL is required when restoring from S3/B2}"
  : "${S3_ACCESS_KEY_ID:?S3_ACCESS_KEY_ID is required}"
  : "${S3_SECRET_ACCESS_KEY:?S3_SECRET_ACCESS_KEY is required}"

  python3 - "$LOCAL_ARCHIVE" "$BACKUP_S3_BUCKET" "$BACKUP_S3_REGION" "$BACKUP_PREFIX" "$SOURCE_ARG" <<'PY'
import os
import sys
import boto3
from botocore.config import Config

out_path, bucket, region, prefix, explicit_key = sys.argv[1:6]
client = boto3.client(
    "s3",
    endpoint_url=os.environ["S3_ENDPOINT_URL"],
    region_name=region,
    aws_access_key_id=os.environ["S3_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["S3_SECRET_ACCESS_KEY"],
    config=Config(s3={"addressing_style": "path"}),
)

target_key = explicit_key
if not target_key:
    objs = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/"):
        objs.extend(page.get("Contents") or [])
    if not objs:
        raise SystemExit(f"No backups found in {bucket}/{prefix}/")
    objs.sort(key=lambda o: o["LastModified"], reverse=True)
    target_key = objs[0]["Key"]

print(f"[restore] Downloading {bucket}/{target_key}...")
client.download_file(bucket, target_key, out_path)
PY
fi

echo "[restore] Decrypting with age -> gunzip -> psql..."
age -d -i "$BACKUP_AGE_IDENTITY_FILE" "$LOCAL_ARCHIVE" \
  | gunzip -c \
  | psql --set ON_ERROR_STOP=1 "$PG_URL" >/dev/null

echo "[restore] Verifying restored row counts..."
psql "$PG_URL" -c "
SELECT table_name,
       (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::int AS row_count
FROM information_schema.tables
WHERE table_schema = 'public'
ORDER BY table_name;
"
echo "[restore] Completed successfully."

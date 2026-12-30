#!/usr/bin/env bash
# Daily PostgreSQL backup: pg_dump -> gzip -> age encryption -> S3/B2 bucket `backup` (7-day retention).
# Never logs credentials, keys, or signed URLs.
set -euo pipefail

: "${DATABASE_URL:?DATABASE_URL is required (postgresql://...)}"
: "${BACKUP_AGE_PUBLIC_KEY:?BACKUP_AGE_PUBLIC_KEY is required (age1...)}"
: "${S3_ENDPOINT_URL:?S3_ENDPOINT_URL is required}"
: "${S3_ACCESS_KEY_ID:?S3_ACCESS_KEY_ID is required}"
: "${S3_SECRET_ACCESS_KEY:?S3_SECRET_ACCESS_KEY is required}"

BACKUP_S3_BUCKET="${BACKUP_S3_BUCKET:-backup}"
BACKUP_S3_REGION="${S3_REGION:-us-west-004}"
BACKUP_PREFIX="${BACKUP_PREFIX:-pg}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"

# Convert SQLAlchemy asyncpg URL if needed
PG_URL="${DATABASE_URL/postgresql+asyncpg:\/\//postgresql:\/\/}"

TIMESTAMP="$(date -u +%Y%m%d-%H%M%S)"
FILENAME="vidmotion-${TIMESTAMP}.sql.gz.age"
OBJECT_KEY="${BACKUP_PREFIX}/${FILENAME}"
TMP_DIR="$(mktemp -d -t vidmotion_backup_XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT
ARCHIVE_PATH="${TMP_DIR}/${FILENAME}"

echo "[backup] Starting pg_dump -> gzip -> age -> ${BACKUP_S3_BUCKET}/${OBJECT_KEY}"

pg_dump --format=plain --no-owner --no-acl "$PG_URL" \
  | gzip -9 \
  | age -r "$BACKUP_AGE_PUBLIC_KEY" -o "$ARCHIVE_PATH"

SIZE_BYTES="$(wc -c < "$ARCHIVE_PATH" | tr -d ' ')"
echo "[backup] Encrypted archive created (${SIZE_BYTES} bytes). Uploading..."

python3 - "$ARCHIVE_PATH" "$BACKUP_S3_BUCKET" "$OBJECT_KEY" "$BACKUP_S3_REGION" "$BACKUP_PREFIX" "$BACKUP_RETENTION_DAYS" <<'PY'
import os
import sys
from datetime import datetime, timedelta, timezone
import boto3
from botocore.config import Config

archive_path, bucket, key, region, prefix, retention_days_s = sys.argv[1:7]
retention_days = max(1, int(retention_days_s))

client = boto3.client(
    "s3",
    endpoint_url=os.environ["S3_ENDPOINT_URL"],
    region_name=region,
    aws_access_key_id=os.environ["S3_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["S3_SECRET_ACCESS_KEY"],
    config=Config(s3={"addressing_style": "path"}),
)

with open(archive_path, "rb") as f:
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=f,
        ContentType="application/octet-stream",
    )

cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
paginator = client.get_paginator("list_objects_v2")
deleted = 0
for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/"):
    for obj in page.get("Contents") or []:
        last_mod = obj.get("LastModified")
        obj_key = obj.get("Key")
        if obj_key and obj_key != key and last_mod and last_mod < cutoff:
            client.delete_object(Bucket=bucket, Key=obj_key)
            deleted += 1

print(f"[backup] Uploaded {bucket}/{key}; pruned {deleted} backup(s) older than {retention_days}d.")
PY

#!/usr/bin/env bash
# M1 Gate verification script — run on the Ubuntu 24.04 VPS via SSH.
# Checks: container health/ports, memory budget (<600 MiB/container, <10 GiB total),
# Alembic migration & schema, real secrets (without leaking values), and clean logs.
#
# Usage:
#   bash scripts/gate_m1_vps.sh

set -euo pipefail

FAILED=0

find_container() {
  local svc="$1"
  docker ps --format '{{.ID}} {{.Names}}' | awk -v s="$svc" '$2 ~ ("^" s "[-_]") || $2 ~ ("[-_]" s "[-_]") || $2 == s {print $1; exit}'
}

echo "=== 1. Containers, Health & Published Ports ==="
docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'

for internal_svc in postgres redis worker; do
  cid="$(find_container "$internal_svc")"
  if [[ -z "$cid" ]]; then
    echo "[FAIL] Container not running for service: $internal_svc"
    FAILED=1
    continue
  fi
  ports="$(docker ps --filter "id=$cid" --format '{{.Ports}}')"
  if [[ "$ports" == *"->"* ]]; then
    echo "[FAIL] Internal service '$internal_svc' has a host-published port: $ports"
    FAILED=1
  else
    echo "[PASS] $internal_svc has no host-published port ($ports)"
  fi
done

echo
echo "=== 2. Memory Budget (< 600 MiB per container, < 10 GiB total) ==="
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}'

python3 - <<'PY' || FAILED=1
import re
import subprocess
import sys

out = subprocess.check_output(
    ["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}"],
    text=True,
)
unit_to_mib = {
    "B": 1 / (1024 * 1024),
    "KiB": 1 / 1024,
    "MiB": 1.0,
    "GiB": 1024.0,
    "KB": 1 / 1000,
    "MB": 1000 / 1024,
    "GB": 1000 * 1000 / 1024,
}
total_mib = 0.0
failed = False
for line in out.strip().splitlines():
    if not line:
        continue
    name, usage = line.split("|", 1)
    used_str = usage.split("/")[0].strip()
    m = re.match(r"^([0-9.]+)\s*([A-Za-z]+)$", used_str)
    if not m:
        continue
    mib = float(m.group(1)) * unit_to_mib.get(m.group(2), 1.0)
    total_mib += mib
    if any(tag in name for tag in ("api", "worker", "web", "postgres", "redis")):
        if mib > 600.0:
            print(f"[FAIL] {name} uses {mib:.1f} MiB (> 600 MiB)")
            failed = True
        else:
            print(f"[PASS] {name}: {mib:.1f} MiB (< 600 MiB)")

if total_mib > 10240.0:
    print(f"[FAIL] Total host container RAM {total_mib:.1f} MiB (> 10240 MiB)")
    failed = True
else:
    print(f"[PASS] Total host container RAM: {total_mib:.1f} MiB (< 10240 MiB)")

sys.exit(1 if failed else 0)
PY

echo
echo "=== 3. Postgres Schema & Alembic Migration ==="
PG_ID="$(find_container postgres)"
if [[ -n "$PG_ID" ]]; then
  docker exec "$PG_ID" sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dt" -c "SELECT version_num FROM alembic_version;"'
  TABLES="$(docker exec "$PG_ID" sh -c 'psql -tAc "SELECT tablename FROM pg_tables WHERE schemaname = '\''public'\'';" -U "$POSTGRES_USER" -d "$POSTGRES_DB"')"
  REV="$(docker exec "$PG_ID" sh -c 'psql -tAc "SELECT version_num FROM alembic_version LIMIT 1;" -U "$POSTGRES_USER" -d "$POSTGRES_DB"')"
  for tbl in users jobs alembic_version; do
    if echo "$TABLES" | grep -qx "$tbl"; then
      echo "[PASS] Table present: $tbl"
    else
      echo "[FAIL] Missing table: $tbl"
      FAILED=1
    fi
  done
  if [[ -n "$REV" ]]; then
    echo "[PASS] Alembic revision applied: $REV"
  else
    echo "[FAIL] alembic_version table is empty!"
    FAILED=1
  fi
else
  echo "[FAIL] Postgres container not found"
  FAILED=1
fi

echo
echo "=== 4. Real Secrets & Runtime Environment Check (values masked) ==="
API_ID="$(find_container api)"
if [[ -n "$API_ID" ]]; then
  docker exec "$API_ID" python - <<'PY' || FAILED=1
import os
import sys

failed = False
placeholders = ("replace-with", "changeme", "dev-only", "example.com")
checks = [
    ("SECRET_KEY", 32, True),
    ("POSTGRES_PASSWORD", 12, True),
    ("REDIS_PASSWORD", 12, True),
    ("S3_ENDPOINT_URL", 8, True),
    ("S3_BUCKET", 1, True),
    ("S3_ACCESS_KEY_ID", 8, True),
    ("S3_SECRET_ACCESS_KEY", 16, True),
    ("COOKIE_SECURE", 4, False),
    ("COOKIE_DOMAIN", 0, False),
    ("CORS_ORIGINS", 8, True),
]
for key, min_len, no_placeholder in checks:
    val = os.getenv(key, "")
    has_bad = no_placeholder and any(p in val for p in placeholders)
    ok = len(val) >= min_len and not has_bad
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {key:22s} len={len(val):3d} placeholder={has_bad}")
    if not ok:
        failed = True

sys.exit(1 if failed else 0)
PY
else
  echo "[FAIL] API container not found"
  FAILED=1
fi

echo
echo "=== 5. API & Worker Logs ==="
if [[ -n "$API_ID" ]]; then
  ERRS="$(docker logs --tail 100 "$API_ID" 2>&1 | grep -iE 'traceback|exception|"level":\s*"error"' || true)"
  if [[ -n "$ERRS" ]]; then
    echo "[WARN] Errors found in API logs:"
    echo "$ERRS"
  else
    echo "[PASS] Last 100 API log lines have no errors or tracebacks"
  fi
fi

WRK_ID="$(find_container worker)"
if [[ -n "$WRK_ID" ]]; then
  echo "--- Worker last 25 log lines ---"
  docker logs --tail 25 "$WRK_ID" 2>&1
  if docker exec "$WRK_ID" python -m app.healthcheck_worker; then
    echo "[PASS] Worker healthcheck (Redis + heartbeat + ffmpeg) passed"
  else
    echo "[FAIL] Worker healthcheck failed"
    FAILED=1
  fi
else
  echo "[FAIL] Worker container not found"
  FAILED=1
fi

echo
if [[ "$FAILED" -ne 0 ]]; then
  echo "M1 VPS GATE: FAILED"
  exit 1
fi
echo "M1 VPS GATE: ALL CHECKS PASSED"

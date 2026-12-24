#!/usr/bin/env python3
"""Live end-to-end verification script for all 7 Phase 1 acceptance criteria.

Usage:
    python scripts/verify_acceptance.py --api-url http://localhost:8000
"""

from __future__ import annotations

import argparse
import io
import math
from pathlib import Path
import re
import sys
import time
import uuid

import httpx
from PIL import Image


def make_test_jpeg(width: int = 640, height: int = 640) -> bytes:
    img = Image.new("RGB", (width, height), color=(40, 110, 210))
    exif = img.getexif()
    exif[271] = "AcceptanceCam"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, exif=exif.tobytes())
    return buf.getvalue()


def check_no_forbidden_prefix(repo_root: Path) -> None:
    forbidden = "s" + "k-"
    token_boundary_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(forbidden)}")
    ignored = {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".next",
        "__pycache__",
        ".pytest_cache",
    }
    lockfiles = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml"}
    hits: list[str] = []
    for path in repo_root.rglob("*"):
        if any(part in ignored for part in path.parts) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if path.name in lockfiles:
            if token_boundary_re.search(text):
                hits.append(str(path.relative_to(repo_root)))
        elif forbidden in text:
            hits.append(str(path.relative_to(repo_root)))
    if hits:
        raise AssertionError(f"Secret prefix check failed in: {hits}")


def run_acceptance(api_url: str) -> None:
    base_url = api_url.rstrip("/")
    repo_root = Path(__file__).resolve().parents[1]

    # 1. /health returns 200
    with httpx.Client(base_url=base_url, timeout=15.0) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200, f"/health failed: {r_health.text}"
        print("[PASS 1/7] GET /health -> 200 OK")

        # 2. Register, session persistence, logout, login
        email = f"accept-{uuid.uuid4().hex[:8]}@example.com"
        password = "AcceptancePassword123!"
        r_reg = client.post(
            "/v1/auth/register",
            json={"email": email, "password": password},
        )
        assert r_reg.status_code == 201, f"register failed: {r_reg.text}"

        r_me = client.get("/v1/me")
        assert r_me.status_code == 200 and r_me.json()["email"] == email

        csrf = client.cookies.get("vidmotion_csrf")
        assert csrf, "CSRF cookie missing after register"

        r_logout = client.post("/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        assert r_logout.status_code == 200, f"logout failed: {r_logout.text}"
        assert client.get("/v1/me").status_code == 401

        r_login = client.post(
            "/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert r_login.status_code == 200, f"login failed: {r_login.text}"
        assert client.get("/v1/me").status_code == 200
        csrf = client.cookies.get("vidmotion_csrf")
        assert csrf, "CSRF cookie missing after login"
        print("[PASS 2/7] Register, login, logout, and session persistence")

        # 3. Valid upload stored in bucket; invalid upload -> 422
        r_bad = client.post(
            "/v1/uploads",
            headers={"X-CSRF-Token": csrf},
            files={"file": ("invalid.jpg", b"not-an-image", "image/jpeg")},
        )
        assert r_bad.status_code == 422, f"expected 422, got {r_bad.status_code}"

        r_up = client.post(
            "/v1/uploads",
            headers={"X-CSRF-Token": csrf},
            files={"file": ("valid.jpg", make_test_jpeg(), "image/jpeg")},
        )
        assert r_up.status_code == 201, f"upload failed: {r_up.text}"
        source_key = r_up.json()["key"]
        print(f"[PASS 3/7] Upload stored ({source_key}); invalid upload returned 422")

        # 4. POST /v1/jobs creates queued job; paginated list shows it
        r_job = client.post(
            "/v1/jobs",
            headers={"X-CSRF-Token": csrf},
            json={"source_key": source_key},
        )
        assert r_job.status_code == 201, f"job create failed: {r_job.text}"
        job_id = r_job.json()["job_id"]

        r_list = client.get("/v1/jobs?page=1&limit=10")
        assert r_list.status_code == 200
        items = r_list.json()["items"]
        matched = [i for i in items if i["id"] == job_id]
        assert matched and matched[0]["status"] == "queued"
        source_url = matched[0]["source_url"]
        print(f"[PASS 4/7] Job {job_id} queued and visible in paginated list")

        # 5. DELETE /v1/jobs/{id} deletes both S3 object and DB row
        r_del = client.delete(
            f"/v1/jobs/{job_id}",
            headers={"X-CSRF-Token": csrf},
        )
        assert r_del.status_code == 204, f"delete failed: {r_del.text}"
        assert client.get(f"/v1/jobs/{job_id}").status_code == 404
        r_obj = httpx.get(source_url, timeout=10.0)
        assert r_obj.status_code in (403, 404), (
            f"Expected deleted object (404/403), got {r_obj.status_code}"
        )
        print("[PASS 5/7] DELETE /v1/jobs/{id} removed both object and database row")

    # 6. Secret prefix check
    check_no_forbidden_prefix(repo_root)
    print("[PASS 6/7] Repository clean of leaked secret prefixes")

    # 7. Enqueue p95 < 300 ms across 20 jobs (5 users x 4 jobs to stay within 5/hr/user)
    sample_jpg = make_test_jpeg(512, 512)
    latencies_ms: list[float] = []
    for idx in range(5):
        with httpx.Client(base_url=base_url, timeout=15.0) as bench_client:
            bench_email = f"bench-{idx}-{uuid.uuid4().hex[:8]}@example.com"
            r_reg = bench_client.post(
                "/v1/auth/register",
                json={"email": bench_email, "password": "BenchPassword123!"},
            )
            assert r_reg.status_code == 201
            bench_csrf = bench_client.cookies.get("vidmotion_csrf")
            assert bench_csrf

            r_up = bench_client.post(
                "/v1/uploads",
                headers={"X-CSRF-Token": bench_csrf},
                files={"file": ("bench.jpg", sample_jpg, "image/jpeg")},
            )
            assert r_up.status_code == 201
            bench_key = r_up.json()["key"]

            for _ in range(4):
                t0 = time.perf_counter()
                r_j = bench_client.post(
                    "/v1/jobs",
                    headers={"X-CSRF-Token": bench_csrf},
                    json={"source_key": bench_key},
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                assert r_j.status_code == 201, r_j.text
                latencies_ms.append(elapsed_ms)

    sorted_ms = sorted(latencies_ms)
    p50 = sorted_ms[len(sorted_ms) // 2]
    p95 = sorted_ms[max(0, math.ceil(0.95 * len(sorted_ms)) - 1)]
    assert p95 < 300.0, f"p95 {p95:.1f}ms >= 300ms"
    print(f"[PASS 7/7] 20-job enqueue latency: p50={p50:.1f}ms, p95={p95:.1f}ms (< 300ms)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify VidMotion Phase 1 acceptance")
    parser.add_argument(
        "--api-url",
        default="http://localhost:8000",
        help="Base URL of the running VidMotion API",
    )
    args = parser.parse_args()
    try:
        run_acceptance(args.api_url)
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()

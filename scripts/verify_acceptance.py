#!/usr/bin/env python3
"""Live end-to-end verification script for Phase 1 / M1 gate acceptance criteria.

Tests:
1. GET /health -> 200
2. Register, session persistence (/v1/me), logout, login
3. CSRF double-submit enforcement (403 without header), invalid upload -> 422, valid upload -> S3 key
4. 4 concurrent POST /v1/jobs -> queued + visible in paginated GET /v1/jobs
5. Live SSE stream (GET /v1/jobs/{id}/events) emits initial queued status event
6. DELETE /v1/jobs/{id} removes both S3 object and DB row
7. Repo secret prefix check + 20-job enqueue latency p95 < 300 ms

Usage:
    python scripts/verify_acceptance.py --api-url https://api.seudominio.com
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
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

    with httpx.Client(base_url=base_url, timeout=20.0) as client:
        # 1. /health returns 200
        r_health = client.get("/health")
        assert r_health.status_code == 200, f"/health failed: {r_health.text}"
        print("[PASS 1/8] GET /health -> 200 OK")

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
        print("[PASS 2/8] Register, login, logout, and session persistence")

        # 3. CSRF enforcement (403), invalid upload (422), valid upload (201)
        r_no_csrf = client.post(
            "/v1/uploads",
            files={"file": ("no-csrf.jpg", make_test_jpeg(), "image/jpeg")},
        )
        assert r_no_csrf.status_code == 403, (
            f"expected 403 without CSRF header, got {r_no_csrf.status_code}"
        )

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
        print(
            f"[PASS 3/8] CSRF 403 enforced; invalid upload 422; valid upload stored ({source_key})"
        )

        # 4. 4 simultaneous jobs + paginated list verification
        cookies_snapshot = dict(client.cookies)

        def _create_one_job(_: int) -> str:
            with httpx.Client(
                base_url=base_url,
                cookies=cookies_snapshot,
                timeout=20.0,
            ) as worker_client:
                resp = worker_client.post(
                    "/v1/jobs",
                    headers={"X-CSRF-Token": csrf},
                    json={"source_key": source_key},
                )
                assert resp.status_code == 201, f"job create failed: {resp.text}"
                return str(resp.json()["job_id"])

        with ThreadPoolExecutor(max_workers=4) as pool:
            concurrent_job_ids = list(pool.map(_create_one_job, range(4)))

        r_list = client.get("/v1/jobs?page=1&limit=10")
        assert r_list.status_code == 200
        items = r_list.json()["items"]
        items_by_id = {item["id"]: item for item in items}
        for jid in concurrent_job_ids:
            assert jid in items_by_id and items_by_id[jid]["status"] == "queued"
        job_id = concurrent_job_ids[0]
        print(
            f"[PASS 4/8] 4 concurrent jobs queued and visible in paginated list ({job_id})"
        )

        # 5. Live SSE stream emits initial queued status event
        first_sse_payload: dict | None = None
        with client.stream("GET", f"/v1/jobs/{job_id}/events", timeout=10.0) as sse:
            assert sse.status_code == 200, f"SSE failed: {sse.status_code}"
            assert sse.headers.get("content-type", "").startswith("text/event-stream")
            for line in sse.iter_lines():
                if line.startswith("data: "):
                    first_sse_payload = json.loads(line[len("data: ") :])
                    break
        assert first_sse_payload is not None
        assert first_sse_payload["job_id"] == job_id
        assert first_sse_payload["status"] == "queued"
        print("[PASS 5/8] SSE /v1/jobs/{id}/events emitted queued status event")

        # 6. DELETE /v1/jobs/{id} removes both S3 object and DB row
        # Upload a dedicated single-reference photo+job so DELETE must also purge S3 object.
        r_up_del = client.post(
            "/v1/uploads",
            headers={"X-CSRF-Token": csrf},
            files={"file": ("to-delete.jpg", make_test_jpeg(), "image/jpeg")},
        )
        assert r_up_del.status_code == 201
        del_key = r_up_del.json()["key"]

        r_job_del = client.post(
            "/v1/jobs",
            headers={"X-CSRF-Token": csrf},
            json={"source_key": del_key},
        )
        assert r_job_del.status_code == 201
        del_job_id = r_job_del.json()["job_id"]

        source_url = client.get(f"/v1/jobs/{del_job_id}").json()["source_url"]
        r_del = client.delete(
            f"/v1/jobs/{del_job_id}",
            headers={"X-CSRF-Token": csrf},
        )
        assert r_del.status_code == 204, f"delete failed: {r_del.text}"
        assert client.get(f"/v1/jobs/{del_job_id}").status_code == 404
        r_obj = httpx.get(source_url, timeout=15.0)
        assert r_obj.status_code in (403, 404), (
            f"Expected deleted object (404/403), got {r_obj.status_code}"
        )
        print("[PASS 6/8] DELETE /v1/jobs/{id} removed both S3 object and database row")

    # 7. Secret prefix check
    check_no_forbidden_prefix(repo_root)
    print("[PASS 7/8] Repository clean of leaked secret prefixes")

    # 8. Enqueue p95 < 300 ms across 20 jobs (5 users x 4 jobs to stay within 5/hr/user)
    sample_jpg = make_test_jpeg(512, 512)
    latencies_ms: list[float] = []
    for idx in range(5):
        with httpx.Client(base_url=base_url, timeout=20.0) as bench_client:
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
    print(f"[PASS 8/8] 20-job enqueue latency: p50={p50:.1f}ms, p95={p95:.1f}ms (< 300ms)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify VidMotion Phase 1 / M1 gate")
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

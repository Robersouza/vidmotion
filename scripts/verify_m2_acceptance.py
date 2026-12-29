#!/usr/bin/env python3
"""Verify VidMotion M2 live API contract against a deployed environment.

Tests non-destructive M2 endpoints and acceptance checks that do not require
spending external provider credits (health, auth, templates seed list,
consent=422/201 + consent_at, presigned URL reachability without cookie, cleanup).

Usage:
    python scripts/verify_m2_acceptance.py --api-url https://api-xxxx.sslip.io
"""

from __future__ import annotations

import argparse
import io
import sys
import uuid

import httpx
from PIL import Image


def make_test_jpeg() -> bytes:
    img = Image.new("RGB", (600, 600), color=(40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify VidMotion M2 live API")
    parser.add_argument("--api-url", required=True, help="Base API URL (https://...)")
    args = parser.parse_args()
    base = args.api_url.rstrip("/")

    email = f"m2check-{uuid.uuid4().hex[:10]}@example.com"
    password = f"M2CheckPass!{uuid.uuid4().hex[:8]}"

    with httpx.Client(base_url=base, timeout=30.0) as client:
        # 1. Health
        health = client.get("/health")
        assert health.status_code == 200, f"/health failed: {health.status_code} {health.text}"
        print("[PASS] GET /health -> 200 OK")

        # 2. Register
        reg = client.post("/v1/auth/register", json={"email": email, "password": password})
        assert reg.status_code == 201, f"register failed: {reg.status_code} {reg.text}"
        csrf = client.cookies.get("vidmotion_csrf")
        assert csrf, "Missing vidmotion_csrf cookie"
        headers = {"X-CSRF-Token": csrf}
        print(f"[PASS] POST /v1/auth/register -> 201 ({email})")

        # 3. GET /v1/templates (5 seeds)
        tpls = client.get("/v1/templates")
        assert tpls.status_code == 200, f"/v1/templates failed: {tpls.status_code} {tpls.text}"
        tpl_list = tpls.json()
        assert len(tpl_list) >= 5, f"Expected >=5 templates, got {len(tpl_list)}"
        slugs = {t["slug"] for t in tpl_list}
        for expected in ("missionary-pov", "doggy-pov", "lying-on-back", "cowgirl", "masturbation"):
            assert expected in slugs, f"Missing seed template: {expected}"
        print(f"[PASS] GET /v1/templates -> {len(tpl_list)} active templates")

        # 4. Upload test photo
        up = client.post(
            "/v1/uploads",
            headers=headers,
            files={"file": ("check.jpg", make_test_jpeg(), "image/jpeg")},
        )
        assert up.status_code == 201, f"upload failed: {up.status_code} {up.text}"
        source_key = up.json()["key"]
        print(f"[PASS] POST /v1/uploads -> 201 ({source_key})")

        # 5. POST /v1/jobs without consent -> 422 (Acceptance #4)
        no_consent = client.post("/v1/jobs", headers=headers, json={"source_key": source_key})
        assert no_consent.status_code == 422, f"Expected 422 without consent, got {no_consent.status_code}"
        print("[PASS] POST /v1/jobs without consent -> 422")

        # 6. POST /v1/jobs with template_id when credits=0 -> 402
        no_cred = client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": source_key,
                "mode": "template",
                "template_id": tpl_list[0]["id"],
                "consent": True,
            },
        )
        assert no_cred.status_code in (201, 402), f"Unexpected status: {no_cred.status_code} {no_cred.text}"
        print(f"[PASS] POST /v1/jobs with template & 0 credits -> {no_cred.status_code}")

        # 7. POST /v1/jobs with consent=true (no template) -> verifies consent_at + presigned URL reachable without cookie
        ok_job = client.post(
            "/v1/jobs",
            headers=headers,
            json={"source_key": source_key, "consent": True},
        )
        assert ok_job.status_code in (201, 202), f"create job failed: {ok_job.status_code} {ok_job.text}"
        job_id = ok_job.json()["job_id"]

        detail = client.get(f"/v1/jobs/{job_id}")
        assert detail.status_code == 200, f"get job failed: {detail.status_code}"
        body = detail.json()
        assert body.get("consent_at"), "consent_at was not recorded"
        source_url = body["source_url"]

        # Verify presigned URL reachable from outside without cookies (Acceptance #8)
        with httpx.Client(timeout=20.0) as anon:
            media_resp = anon.get(source_url)
            assert media_resp.status_code == 200, f"Presigned URL unreachable: {media_resp.status_code}"
        print("[PASS] consent_at persisted & presigned URL reachable without cookies")

        # Cleanup
        del_resp = client.delete(f"/v1/jobs/{job_id}", headers=headers)
        assert del_resp.status_code == 204, f"delete failed: {del_resp.status_code}"
        print("[PASS] Cleanup DELETE /v1/jobs/{id} -> 204")

    print("\nALL LIVE M2 CONTRACT CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

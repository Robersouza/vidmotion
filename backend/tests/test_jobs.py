from __future__ import annotations

import asyncio
import json

from httpx import ASGITransport, AsyncClient

from app.redis_client import publish_job_event
from tests.conftest import make_jpeg_bytes, register_and_get_csrf


async def _upload_sample(client: AsyncClient, csrf: str) -> str:
    resp = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("photo.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["key"])


async def test_job_lifecycle_pagination_and_delete(
    client: AsyncClient,
    app_env: dict,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="jobs@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Upload 3 photos and create 3 queued jobs
    created_ids: list[str] = []
    keys: list[str] = []
    for _ in range(3):
        key = await _upload_sample(client, csrf)
        keys.append(key)
        resp = await client.post(
            "/v1/jobs",
            headers=headers,
            json={"source_key": key, "consent": True},
        )
        assert resp.status_code == 201, resp.text
        created_ids.append(resp.json()["job_id"])

    # Verify arq received all 3 jobs
    assert len(app_env["arq_pool"].enqueued) == 3
    assert app_env["arq_pool"].enqueued[0]["function"] == "process_job"

    # Paginated list (page 1, limit 2)
    page1 = await client.get("/v1/jobs?page=1&limit=2")
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["total"] == 3
    assert len(body1["items"]) == 2
    assert body1["has_next"] is True
    assert body1["next_cursor"] is not None
    for item in body1["items"]:
        assert item["status"] == "queued"
        assert "X-Amz-Expires=900" in item["source_url"]

    # Cursor pagination for remaining item
    page2_cursor = await client.get(
        f"/v1/jobs?limit=2&cursor={body1['next_cursor']}"
    )
    assert page2_cursor.status_code == 200
    body2 = page2_cursor.json()
    assert len(body2["items"]) == 1
    assert body2["has_next"] is False
    seen_ids = {i["id"] for i in body1["items"] + body2["items"]}
    assert seen_ids == set(created_ids)

    # Fetch single job
    target_id = created_ids[0]
    target_key = keys[0]
    detail = await client.get(f"/v1/jobs/{target_id}")
    assert detail.status_code == 200
    assert detail.json()["id"] == target_id
    assert detail.json()["status"] == "queued"
    assert detail.json()["source_key"] == target_key

    # Delete without CSRF fails
    bad_del = await client.delete(f"/v1/jobs/{target_id}")
    assert bad_del.status_code == 403

    # Delete removes BOTH S3 object and DB row
    assert await app_env["storage"].head_object(key=target_key) is True
    del_resp = await client.delete(f"/v1/jobs/{target_id}", headers=headers)
    assert del_resp.status_code == 204
    assert await app_env["storage"].head_object(key=target_key) is False

    after_del = await client.get(f"/v1/jobs/{target_id}")
    assert after_del.status_code == 404


async def test_job_idor_protection_and_rate_limit_5_per_hour(
    app_env: dict,
) -> None:
    transport = ASGITransport(app=app_env["app"])
    async with (
        AsyncClient(transport=transport, base_url="http://testserver") as client_a,
        AsyncClient(transport=transport, base_url="http://testserver") as client_b,
    ):
        _, csrf_a = await register_and_get_csrf(client_a, email="usera@example.com")
        _, csrf_b = await register_and_get_csrf(client_b, email="userb@example.com")

        key_a = await _upload_sample(client_a, csrf_a)

        # User B cannot create a job using User A's uploaded key
        idor_create = await client_b.post(
            "/v1/jobs",
            headers={"X-CSRF-Token": csrf_b},
            json={"source_key": key_a, "consent": True},
        )
        assert idor_create.status_code == 403

        # User A creates 5 jobs (rate limit = 5/hour)
        job_ids = []
        for _ in range(5):
            resp = await client_a.post(
                "/v1/jobs",
                headers={"X-CSRF-Token": csrf_a},
                json={"source_key": key_a, "consent": True},
            )
            assert resp.status_code == 201, resp.text
            job_ids.append(resp.json()["job_id"])

        # 6th job within the hour -> 429
        limited = await client_a.post(
            "/v1/jobs",
            headers={"X-CSRF-Token": csrf_a},
            json={"source_key": key_a, "consent": True},
        )
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1

        # User B cannot read or delete User A's job
        assert (await client_b.get(f"/v1/jobs/{job_ids[0]}")).status_code == 404
        assert (
            await client_b.delete(
                f"/v1/jobs/{job_ids[0]}",
                headers={"X-CSRF-Token": csrf_b},
            )
        ).status_code == 404


async def test_job_sse_streams_initial_and_live_events(
    client: AsyncClient,
    app_env: dict,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="sse@example.com")
    key = await _upload_sample(client, csrf)

    create_resp = await client.post(
        "/v1/jobs",
        headers={"X-CSRF-Token": csrf},
        json={"source_key": key, "consent": True},
    )
    job_id = create_resp.json()["job_id"]

    async def publish_terminal_soon() -> None:
        await asyncio.sleep(0.15)
        await publish_job_event(
            app_env["redis"],
            job_id=job_id,
            payload={"job_id": job_id, "status": "deleted", "error_code": None},
        )

    publisher = asyncio.create_task(publish_terminal_soon())
    received_events: list[dict] = []

    async with client.stream("GET", f"/v1/jobs/{job_id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                received_events.append(json.loads(line[len("data: ") :]))
                if len(received_events) >= 2:
                    break

    await publisher
    assert len(received_events) == 2
    assert received_events[0]["job_id"] == job_id
    assert received_events[0]["status"] == "queued"
    assert received_events[1]["status"] == "deleted"

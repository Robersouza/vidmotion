from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select

from app.models import User


async def test_register_rejects_short_password(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/auth/register",
        json={"email": "short@example.com", "password": "too_short"},
    )
    assert resp.status_code == 422


async def test_register_login_session_persistence_and_logout(
    client: AsyncClient,
    app_env: dict,
) -> None:
    # 1. Register
    reg = await client.post(
        "/v1/auth/register",
        json={"email": "User@Example.com", "password": "SuperSecretPassword123"},
    )
    assert reg.status_code == 201
    user_payload = reg.json()
    assert user_payload["email"] == "user@example.com"
    assert user_payload["credits"] == 0
    assert "id" in user_payload
    assert "password_hash" not in user_payload

    # Verify Argon2id hash stored in DB
    async with app_env["session_factory"]() as db:
        row = (await db.execute(select(User))).scalar_one()
        assert row.password_hash.startswith("$argon2id$")

    # Verify Set-Cookie attributes (HttpOnly on session, SameSite=lax)
    set_cookies = reg.headers.get_list("set-cookie")
    session_cookie_header = next(
        c for c in set_cookies if c.startswith("vidmotion_session=")
    )
    csrf_cookie_header = next(
        c for c in set_cookies if c.startswith("vidmotion_csrf=")
    )
    assert "httponly" in session_cookie_header.lower()
    assert "samesite=lax" in session_cookie_header.lower()
    assert "httponly" not in csrf_cookie_header.lower()
    assert "samesite=lax" in csrf_cookie_header.lower()

    # 2. Duplicate registration (case-insensitive) -> 409
    dup = await client.post(
        "/v1/auth/register",
        json={"email": "USER@example.com", "password": "AnotherPassword123"},
    )
    assert dup.status_code == 409

    # 3. Session persists across /v1/me calls
    me1 = await client.get("/v1/me")
    assert me1.status_code == 200
    assert me1.json() == user_payload

    me2 = await client.get("/v1/me")
    assert me2.status_code == 200
    assert me2.json() == user_payload

    # 4. Logout without CSRF fails with 403
    bad_logout = await client.post("/v1/auth/logout")
    assert bad_logout.status_code == 403

    # 5. Logout with valid CSRF token succeeds and invalidates session
    csrf_token = client.cookies.get("vidmotion_csrf")
    assert csrf_token
    logout_resp = await client.post(
        "/v1/auth/logout",
        headers={"X-CSRF-Token": csrf_token},
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"status": "logged_out"}

    me_after_logout = await client.get("/v1/me")
    assert me_after_logout.status_code == 401

    # 6. Login with wrong password -> 401
    bad_login = await client.post(
        "/v1/auth/login",
        json={"email": "user@example.com", "password": "WrongPassword123"},
    )
    assert bad_login.status_code == 401

    # 7. Login with unknown email -> 401
    unknown_login = await client.post(
        "/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword123"},
    )
    assert unknown_login.status_code == 401

    # 8. Login with correct password -> 200 and session works again
    good_login = await client.post(
        "/v1/auth/login",
        json={"email": "USER@Example.com", "password": "SuperSecretPassword123"},
    )
    assert good_login.status_code == 200
    assert good_login.json() == user_payload

    me_after_login = await client.get("/v1/me")
    assert me_after_login.status_code == 200
    assert me_after_login.json() == user_payload


async def test_secure_cookie_flag_when_enabled(app_env: dict) -> None:
    app_env["settings"].cookie_secure = True
    from httpx import ASGITransport

    transport = ASGITransport(app=app_env["app"])
    async with AsyncClient(transport=transport, base_url="https://api.example.com") as tls_client:
        resp = await tls_client.post(
            "/v1/auth/register",
            json={"email": "tls@example.com", "password": "TlsPassword12345"},
        )
        assert resp.status_code == 201
        set_cookies = resp.headers.get_list("set-cookie")
        session_cookie = next(
            c for c in set_cookies if c.startswith("vidmotion_session=")
        )
        assert "secure" in session_cookie.lower()
        assert "httponly" in session_cookie.lower()
        assert "samesite=lax" in session_cookie.lower()

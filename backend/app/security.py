from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Response

from app.config import Settings

# OWASP-aligned Argon2id parameters sized safely for a 512 MB API container.
_password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,  # 64 MiB
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Used to equalize timing when a login targets an unknown email address.
_DUMMY_HASH = _password_hasher.hash("vidmotion-dummy-timing-guard-password")


def _hash_sync(password: str) -> str:
    return _password_hasher.hash(password)


def _verify_sync(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hash_sync, password)


async def verify_password(password_hash: str, password: str) -> bool:
    return await asyncio.to_thread(_verify_sync, password_hash, password)


async def verify_dummy_password(password: str) -> None:
    await asyncio.to_thread(_verify_sync, _DUMMY_HASH, password)


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _password_hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def generate_session_token() -> str:
    return secrets.token_urlsafe(32)


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(raw_token: str, secret_key: str) -> str:
    return hmac.new(
        secret_key.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_csrf_tokens(cookie_token: str | None, header_token: str | None) -> bool:
    if not cookie_token or not header_token:
        return False
    return hmac.compare_digest(cookie_token, header_token)


def set_auth_cookies(
    response: Response,
    *,
    session_token: str,
    csrf_token: str,
    settings: Settings,
) -> None:
    cookie_kwargs: dict[str, object] = {
        "max_age": settings.session_ttl_seconds,
        "path": "/",
        "secure": settings.cookie_secure,
        "samesite": "lax",
    }
    if settings.cookie_domain:
        cookie_kwargs["domain"] = settings.cookie_domain

    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        httponly=True,
        **cookie_kwargs,  # type: ignore[arg-type]
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        **cookie_kwargs,  # type: ignore[arg-type]
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    cookie_kwargs: dict[str, object] = {
        "path": "/",
        "secure": settings.cookie_secure,
        "samesite": "lax",
    }
    if settings.cookie_domain:
        cookie_kwargs["domain"] = settings.cookie_domain

    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        **cookie_kwargs,  # type: ignore[arg-type]
    )
    response.delete_cookie(
        key=settings.csrf_cookie_name,
        httponly=False,
        **cookie_kwargs,  # type: ignore[arg-type]
    )

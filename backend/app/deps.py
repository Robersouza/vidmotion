from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
import uuid

from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import User
from app.redis_client import get_session
from app.security import hash_session_token, verify_csrf_tokens
from app.storage import StorageProtocol


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        yield session


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


def get_arq_pool(request: Request) -> Any:
    return request.app.state.arq_pool


def get_storage(request: Request) -> StorageProtocol:
    return request.app.state.storage


def get_deepstrip(request: Request) -> Any | None:
    return getattr(request.app.state, "deepstrip", None)


def get_age_gate(request: Request) -> Any | None:
    return getattr(request.app.state, "age_gate", None)


def get_mercadopago(request: Request) -> Any | None:
    return getattr(request.app.state, "mercadopago", None)


def get_email_sender(request: Request) -> Any | None:
    return getattr(request.app.state, "email_sender", None)


def get_video_prober(request: Request) -> Any | None:
    return getattr(request.app.state, "video_prober", None)


def require_csrf(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> None:
    cookie_token = request.cookies.get(settings.csrf_cookie_name)
    header_token = request.headers.get(settings.csrf_header_name)
    if not verify_csrf_tokens(cookie_token, header_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token.",
        )


async def authenticate_user_from_request(
    request: Request,
    settings: Settings,
    redis: Redis,
    db: AsyncSession,
) -> User:
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    token_hash = hash_session_token(raw_token, settings.secret_key)
    session_data = await get_session(redis, token_hash=token_hash)
    if not session_data:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid.",
        )

    try:
        user_id = uuid.UUID(str(session_data["user_id"]))
    except (ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session invalid.",
        ) from exc

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found.",
        )

    return user


async def get_current_user(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis: Redis = Depends(get_redis),
    db: AsyncSession = Depends(get_db_session),
) -> User:
    return await authenticate_user_from_request(request, settings, redis, db)

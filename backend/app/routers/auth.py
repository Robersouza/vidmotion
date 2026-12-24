from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_redis,
    require_csrf,
)
from app.models import User
from app.redis_client import delete_session, store_session
from app.schemas import LoginRequest, LogoutResponse, RegisterRequest, UserPublic
from app.security import (
    clear_auth_cookies,
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    password_needs_rehash,
    set_auth_cookies,
    verify_dummy_password,
    verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["auth"])


@router.post(
    "/auth/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    response: Response,
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
) -> UserPublic:
    existing = await db.execute(
        select(User.id).where(func.lower(User.email) == payload.email)
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    password_hash = await hash_password(payload.password)
    user = User(email=payload.email, password_hash=password_hash)
    db.add(user)
    try:
        await db.commit()
        await db.refresh(user)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    session_token = generate_session_token()
    csrf_token = generate_csrf_token()
    token_hash = hash_session_token(session_token, settings.secret_key)
    await store_session(
        redis,
        token_hash=token_hash,
        user_id=str(user.id),
        ttl_seconds=settings.session_ttl_seconds,
    )
    set_auth_cookies(
        response,
        session_token=session_token,
        csrf_token=csrf_token,
        settings=settings,
    )

    logger.info("User registered", extra={"user_id": str(user.id)})
    return UserPublic.model_validate(user)


@router.post("/auth/login", response_model=UserPublic)
async def login(
    payload: LoginRequest,
    response: Response,
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
) -> UserPublic:
    result = await db.execute(
        select(User).where(func.lower(User.email) == payload.email)
    )
    user = result.scalar_one_or_none()

    if user is None:
        await verify_dummy_password(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    valid = await verify_password(user.password_hash, payload.password)
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if password_needs_rehash(user.password_hash):
        user.password_hash = await hash_password(payload.password)
        await db.commit()

    session_token = generate_session_token()
    csrf_token = generate_csrf_token()
    token_hash = hash_session_token(session_token, settings.secret_key)
    await store_session(
        redis,
        token_hash=token_hash,
        user_id=str(user.id),
        ttl_seconds=settings.session_ttl_seconds,
    )
    set_auth_cookies(
        response,
        session_token=session_token,
        csrf_token=csrf_token,
        settings=settings,
    )

    logger.info("User logged in", extra={"user_id": str(user.id)})
    return UserPublic.model_validate(user)


@router.post(
    "/auth/logout",
    response_model=LogoutResponse,
    dependencies=[Depends(require_csrf)],
)
async def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    redis: Redis = Depends(get_redis),
) -> LogoutResponse:
    raw_token = request.cookies.get(settings.session_cookie_name)
    if raw_token:
        token_hash = hash_session_token(raw_token, settings.secret_key)
        await delete_session(redis, token_hash=token_hash)

    clear_auth_cookies(response, settings)
    logger.info("User logged out", extra={"user_id": str(current_user.id)})
    return LogoutResponse()


@router.get("/me", response_model=UserPublic)
async def me(current_user: User = Depends(get_current_user)) -> UserPublic:
    return UserPublic.model_validate(current_user)

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import func, select, update

from app.config import get_settings
from app.deps import DB, CurrentUser
from app.models import AuthSession, Role, User, Workspace, WorkspaceMember
from app.redis import rate_limit_hit
from app.schemas import AuthOut, LoginIn, PasswordChange, RegisterIn, StatusOut, UserOut, UserUpdate
from app.security import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    create_access_token,
    hash_password,
    hash_token,
    new_opaque_token,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
users_router = APIRouter(prefix="/api/users", tags=["users"])

AVATAR_COLORS = ["#6366f1", "#ec4899", "#14b8a6", "#f59e0b", "#ef4444", "#8b5cf6", "#0ea5e9", "#22c55e", "#f97316"]


async def _auth_rate_limit(request: Request, key: str) -> None:
    ip = request.client.host if request.client else "unknown"
    ok, retry = await rate_limit_hit(f"auth:{key}:{ip}", get_settings().rate_limit_auth_per_minute)
    if not ok:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts", headers={"Retry-After": str(retry)})


def _set_cookies(response: Response, access: str, refresh: str | None) -> None:
    s = get_settings()
    response.set_cookie(ACCESS_COOKIE, access, httponly=True, secure=s.cookie_secure, samesite="lax",
                        max_age=s.access_token_ttl_minutes * 60, path="/")
    if refresh is not None:
        response.set_cookie(REFRESH_COOKIE, refresh, httponly=True, secure=s.cookie_secure, samesite="strict",
                            max_age=s.refresh_token_ttl_days * 86400, path="/api/auth")


async def _start_session(db, user: User, request: Request, response: Response) -> str:
    refresh = new_opaque_token()
    sess = AuthSession(
        user_id=user.id, token_hash=hash_token(refresh),
        user_agent=(request.headers.get("user-agent") or "")[:400],
        expires_at=datetime.now(UTC) + timedelta(days=get_settings().refresh_token_ttl_days),
    )
    db.add(sess)
    await db.flush()
    access = create_access_token(user.id, sess.id)
    _set_cookies(response, access, refresh)
    return access


@router.post("/register", response_model=AuthOut, status_code=201)
async def register(body: RegisterIn, request: Request, response: Response, db: DB):
    await _auth_rate_limit(request, "register")
    if not get_settings().allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled")
    email = body.email.lower()
    if (await db.execute(select(User.id).where(func.lower(User.email) == email))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    user = User(email=email, name=body.name.strip(), password_hash=hash_password(body.password),
                avatar_color=random.choice(AVATAR_COLORS))
    db.add(user)
    await db.flush()
    # Every user gets a personal workspace
    ws = Workspace(name=f"{user.name}'s workspace", created_by=user.id)
    db.add(ws)
    await db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=Role.owner))
    access = await _start_session(db, user, request, response)
    await db.commit()
    return AuthOut(user=UserOut.model_validate(user), access_token=access)


@router.post("/login", response_model=AuthOut)
async def login(body: LoginIn, request: Request, response: Response, db: DB):
    await _auth_rate_limit(request, "login")
    user = (await db.execute(select(User).where(func.lower(User.email) == body.email.lower()))).scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash) or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    access = await _start_session(db, user, request, response)
    await db.commit()
    return AuthOut(user=UserOut.model_validate(user), access_token=access)


@router.post("/refresh", response_model=AuthOut)
async def refresh(request: Request, response: Response, db: DB):
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No refresh token")
    sess = (await db.execute(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))).scalar_one_or_none()
    now = datetime.now(UTC)
    if sess is None or sess.revoked_at is not None or sess.expires_at < now:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired")
    user = await db.get(User, sess.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired")
    # Rotate refresh token
    new_refresh = new_opaque_token()
    sess.token_hash = hash_token(new_refresh)
    sess.expires_at = now + timedelta(days=get_settings().refresh_token_ttl_days)
    access = create_access_token(user.id, sess.id)
    _set_cookies(response, access, new_refresh)
    await db.commit()
    return AuthOut(user=UserOut.model_validate(user), access_token=access)


@router.post("/logout", response_model=StatusOut)
async def logout(request: Request, response: Response, db: DB):
    token = request.cookies.get(REFRESH_COOKIE)
    if token:
        sess = (await db.execute(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))).scalar_one_or_none()
        if sess:
            sess.revoked_at = datetime.now(UTC)
            await db.commit()
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")
    return StatusOut()


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser):
    return user


@users_router.patch("/me", response_model=UserOut)
async def update_me(body: UserUpdate, user: CurrentUser, db: DB):
    if body.name is not None:
        user.name = body.name.strip()
    if body.avatar_color is not None:
        user.avatar_color = body.avatar_color
    await db.commit()
    return user


@users_router.post("/me/password", response_model=StatusOut)
async def change_password(body: PasswordChange, request: Request, user: CurrentUser, db: DB):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    # Sign out every other session (e.g. a stolen one); keep the caller's.
    await db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None),
               AuthSession.id != request.state.session_id)
        .values(revoked_at=datetime.now(UTC))
    )
    await db.commit()
    return StatusOut()

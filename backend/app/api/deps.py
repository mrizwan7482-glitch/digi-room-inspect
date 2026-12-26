from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Depends, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import now_utc
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import constant_time_equals, digest_token
from app.models import Assignment, Property, SessionRecord, User


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: SessionRecord


def verify_origin(request: Request) -> None:
    """Verify Origin/Referer header on state-changing requests (including login)."""
    settings = get_settings()
    origin = request.headers.get("origin")
    if not origin:
        referer = request.headers.get("referer")
        if referer:
            parts = referer.split("/")
            if len(parts) >= 3:
                origin = "/".join(parts[:3])
    # Allow non-browser test clients that send neither Origin nor Referer in dev/test
    if not origin:
        if settings.app_env in {"development", "test"}:
            return
        raise AppError("INVALID_ORIGIN", "Missing request origin header.", status.HTTP_403_FORBIDDEN)
    if origin.rstrip("/") not in settings.allowed_origins:
        raise AppError("INVALID_ORIGIN", "Request origin is not allowed.", status.HTTP_403_FORBIDDEN)


def get_current_auth(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthContext:
    settings = get_settings()
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        raise AppError("UNAUTHENTICATED", "Sign in to continue.", status.HTTP_401_UNAUTHORIZED)

    digest = digest_token(raw_token)
    session_rec = db.scalar(select(SessionRecord).where(SessionRecord.token_digest == digest))
    now = now_utc()
    if session_rec is None or session_rec.revoked_at is not None:
        raise AppError("UNAUTHENTICATED", "Session is no longer valid.", status.HTTP_401_UNAUTHORIZED)
    if session_rec.expires_at <= now:
        raise AppError("UNAUTHENTICATED", "Session has expired.", status.HTTP_401_UNAUTHORIZED)
    idle_limit = timedelta(minutes=settings.session_idle_minutes)
    if session_rec.last_seen_at + idle_limit <= now:
        session_rec.revoked_at = now
        db.commit()
        raise AppError("UNAUTHENTICATED", "Session timed out due to inactivity.", status.HTTP_401_UNAUTHORIZED)

    user = db.get(User, session_rec.user_id)
    if user is None or not user.active:
        session_rec.revoked_at = now
        db.commit()
        raise AppError("UNAUTHENTICATED", "Account is inactive.", status.HTTP_401_UNAUTHORIZED)

    session_rec.last_seen_at = now
    db.flush()
    return AuthContext(user=user, session=session_rec)


def require_csrf(
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
) -> AuthContext:
    verify_origin(request)
    token = request.headers.get("x-csrf-token", "")
    if not token or not constant_time_equals(token, auth.session.csrf_secret):
        raise AppError("INVALID_CSRF", "Missing or invalid CSRF token.", status.HTTP_403_FORBIDDEN)
    return auth


def require_admin(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
    if auth.user.role != "ADMIN":
        raise AppError("FORBIDDEN", "Administrator access required.", status.HTTP_403_FORBIDDEN)
    return auth


def require_admin_csrf(auth: AuthContext = Depends(require_csrf)) -> AuthContext:
    if auth.user.role != "ADMIN":
        raise AppError("FORBIDDEN", "Administrator access required.", status.HTTP_403_FORBIDDEN)
    return auth


def require_supervisor_csrf(auth: AuthContext = Depends(require_csrf)) -> AuthContext:
    if auth.user.role != "SUPERVISOR":
        raise AppError("FORBIDDEN", "Supervisor access required.", status.HTTP_403_FORBIDDEN)
    return auth


def get_authorized_property(
    db: Session,
    user: User,
    property_id: uuid.UUID,
) -> Property:
    """Return property if authorized; 404 for cross-property/inaccessible resources."""
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    if user.role == "ADMIN":
        return prop
    active = db.scalar(
        select(Assignment.id).where(
            Assignment.property_id == property_id,
            Assignment.user_id == user.id,
            Assignment.revoked_at.is_(None),
        )
    )
    if active is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    return prop

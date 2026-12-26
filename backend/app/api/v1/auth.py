from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth, require_csrf, verify_origin
from app.core.clock import now_utc
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import normalize_email, rate_limiter
from app.models import User
from app.schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    ResendVerificationRequest,
    SetPasswordRequest,
    VerifyEmailRequest,
    to_user_dict,
)
from app.services.audit import record_audit
from app.services.auth import (
    authenticate_user,
    create_session,
    issue_account_token,
    redeem_account_token,
    revoke_session,
    set_user_password,
)
from app.services.email import send_account_email

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_key(request: Request, suffix: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{host}:{suffix}"


def _set_session_cookie(response: Response, raw_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
        max_age=settings.session_absolute_hours * 3600,
    )


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    verify_origin(request)
    settings = get_settings()
    if settings.rate_limit_enabled:
        norm = normalize_email(payload.email)
        if not rate_limiter.allow(_client_key(request, f"login:{norm}"), limit=15, window_seconds=300):
            raise AppError(
                "RATE_LIMITED",
                "Too many sign-in attempts. Wait a few minutes and try again.",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )

    user = authenticate_user(db, payload.email, payload.password)
    if user is None:
        raise AppError(
            "INVALID_CREDENTIALS",
            "Email or password is incorrect.",
            status.HTTP_401_UNAUTHORIZED,
        )

    raw_token, session_rec = create_session(db, user)
    record_audit(
        db,
        actor=user,
        action="auth.login",
        entity_kind="user",
        entity_id=user.id,
    )
    db.commit()
    _set_session_cookie(response, raw_token)
    return {
        "user": to_user_dict(user),
        "csrf_token": session_rec.csrf_secret,
    }


@router.get("/me")
def get_me(auth: AuthContext = Depends(get_current_auth), db: Session = Depends(get_db)) -> dict:
    db.commit()
    return {
        "user": to_user_dict(auth.user),
        "csrf_token": auth.session.csrf_secret,
    }


@router.post("/logout")
def logout(
    response: Response,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    revoke_session(db, auth.session)
    record_audit(
        db,
        actor=auth.user,
        action="auth.logout",
        entity_kind="user",
        entity_id=auth.user.id,
    )
    db.commit()
    response.delete_cookie(key=settings.session_cookie_name, path="/")
    return {"ok": True}


@router.post("/verify-email")
def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    verify_origin(request)
    tok = redeem_account_token(db, payload.token, {"VERIFY_EMAIL"})
    user = db.get(User, tok.user_id)
    assert user is not None
    user.verified_at = now_utc()
    record_audit(
        db,
        actor=user,
        action="auth.email_verified",
        entity_kind="user",
        entity_id=user.id,
    )
    db.commit()
    return {"ok": True, "email": user.email, "verified": True}


@router.post("/resend-verification")
def resend_verification(
    payload: ResendVerificationRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    verify_origin(request)
    settings = get_settings()
    norm = normalize_email(payload.email)
    if settings.rate_limit_enabled and not rate_limiter.allow(
        _client_key(request, f"verify:{norm}"), limit=5, window_seconds=300
    ):
        raise AppError("RATE_LIMITED", "Too many requests. Please wait.", status.HTTP_429_TOO_MANY_REQUESTS)

    user = db.scalar(select(User).where(User.email == norm, User.active.is_(True)))
    if user is not None and user.verified_at is None:
        raw = issue_account_token(db, user, "VERIFY_EMAIL")
        db.commit()
        link = f"{settings.public_base_url.rstrip('/')}/verify-email?token={raw}"
        send_account_email(
            user.email,
            "Verify your Digi Room Inspect email",
            f"Hello {user.name},\n\nVerify your email address using this single-use link:\n{link}\n",
        )
    return {"ok": True, "message": "If the account needs verification, a link has been sent."}


@router.post("/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    verify_origin(request)
    settings = get_settings()
    norm = normalize_email(payload.email)
    if settings.rate_limit_enabled and not rate_limiter.allow(
        _client_key(request, f"forgot:{norm}"), limit=5, window_seconds=300
    ):
        raise AppError("RATE_LIMITED", "Too many requests. Please wait.", status.HTTP_429_TOO_MANY_REQUESTS)

    user = db.scalar(select(User).where(User.email == norm, User.active.is_(True)))
    if user is not None:
        raw = issue_account_token(db, user, "RESET")
        db.commit()
        link = f"{settings.public_base_url.rstrip('/')}/set-password?token={raw}"
        send_account_email(
            user.email,
            "Reset your Digi Room Inspect password",
            f"Hello {user.name},\n\nSet a new password using this single-use link:\n{link}\n",
        )
    return {"ok": True, "message": "If an active account matches that email, a reset link has been sent."}


@router.post("/set-password")
def set_password(
    payload: SetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    verify_origin(request)
    tok = redeem_account_token(db, payload.token, {"INVITE", "RESET"})
    user = db.get(User, tok.user_id)
    assert user is not None
    # Redeeming an invitation also verifies the invited email address
    set_user_password(db, user, payload.password, mark_verified=(tok.purpose == "INVITE"))
    record_audit(
        db,
        actor=user,
        action="auth.password_set",
        entity_kind="user",
        entity_id=user.id,
        details={"purpose": tok.purpose},
    )
    db.commit()
    return {"ok": True, "message": "Password updated. You can now sign in."}

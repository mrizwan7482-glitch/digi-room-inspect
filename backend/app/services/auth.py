from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi import status
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.clock import now_utc
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import (
    digest_token,
    generate_token,
    hash_password,
    normalize_email,
    verify_password,
)
from app.models import (
    AccountToken,
    Assignment,
    Inspection,
    SessionRecord,
    Shift,
    User,
)
from app.services.audit import record_audit


def create_session(db: Session, user: User) -> tuple[str, SessionRecord]:
    settings = get_settings()
    now = now_utc()
    raw_token = generate_token(32)
    csrf_secret = generate_token(32)
    record = SessionRecord(
        user_id=user.id,
        token_digest=digest_token(raw_token),
        csrf_secret=csrf_secret,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(hours=settings.session_absolute_hours),
    )
    db.add(record)
    db.flush()
    return raw_token, record


def revoke_session(db: Session, session_record: SessionRecord) -> None:
    if session_record.revoked_at is None:
        session_record.revoked_at = now_utc()
        db.flush()


def revoke_all_user_sessions(db: Session, user_id: uuid.UUID) -> None:
    now = now_utc()
    db.execute(
        update(SessionRecord)
        .where(SessionRecord.user_id == user_id, SessionRecord.revoked_at.is_(None))
        .values(revoked_at=now)
    )


def issue_account_token(
    db: Session, user: User, purpose: str, *, ttl_hours: int | None = None
) -> str:
    settings = get_settings()
    now = now_utc()
    # Invalidate previous unused tokens for the same user + purpose
    db.execute(
        update(AccountToken)
        .where(
            AccountToken.user_id == user.id,
            AccountToken.purpose == purpose,
            AccountToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    if ttl_hours is None:
        if purpose == "INVITE":
            ttl_hours = settings.invite_token_hours
        elif purpose == "RESET":
            ttl_hours = settings.reset_token_hours
        else:
            ttl_hours = settings.verify_token_hours
    raw_token = generate_token(32)
    tok = AccountToken(
        user_id=user.id,
        purpose=purpose,
        token_digest=digest_token(raw_token),
        email_snapshot=normalize_email(user.email),
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.add(tok)
    db.flush()
    return raw_token


def redeem_account_token(db: Session, raw_token: str, allowed_purposes: set[str]) -> AccountToken:
    now = now_utc()
    digest = digest_token(raw_token.strip())
    tok = db.scalar(
        select(AccountToken)
        .where(AccountToken.token_digest == digest)
        .with_for_update()
    )
    if tok is None or tok.purpose not in allowed_purposes:
        raise AppError("INVALID_TOKEN", "Link is invalid or expired.", status.HTTP_400_BAD_REQUEST)
    if tok.used_at is not None or tok.expires_at <= now:
        raise AppError("INVALID_TOKEN", "Link is invalid or expired.", status.HTTP_400_BAD_REQUEST)
    user = db.get(User, tok.user_id)
    if user is None:
        raise AppError("INVALID_TOKEN", "Link is invalid or expired.", status.HTTP_400_BAD_REQUEST)
    if normalize_email(user.email) != tok.email_snapshot:
        raise AppError(
            "INVALID_TOKEN",
            "Account email has changed; request a new link.",
            status.HTTP_400_BAD_REQUEST,
        )
    tok.used_at = now
    db.flush()
    return tok


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    norm = normalize_email(email)
    user = db.scalar(select(User).where(User.email == norm))
    if user is None or not user.active or not user.password_hash:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def set_user_password(db: Session, user: User, new_password: str, *, mark_verified: bool = False) -> None:
    if len(new_password) < 8:
        raise AppError(
            "WEAK_PASSWORD",
            "Password must be at least 8 characters long.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"password": "Minimum 8 characters required"},
        )
    user.password_hash = hash_password(new_password)
    if mark_verified and user.verified_at is None:
        user.verified_at = now_utc()
    revoke_all_user_sessions(db, user.id)
    db.flush()


def release_user_active_work(
    db: Session,
    user: User,
    *,
    property_id: uuid.UUID | None,
    reason: str,
    actor: User | None,
) -> dict[str, int]:
    """Release open drafts and close open shift(s) when a supervisor loses access."""
    now = now_utc()
    draft_q = select(Inspection).where(
        Inspection.supervisor_id == user.id,
        Inspection.state == "DRAFT",
    )
    shift_q = select(Shift).where(
        Shift.supervisor_id == user.id,
        Shift.ended_at.is_(None),
    )
    if property_id is not None:
        draft_q = draft_q.where(Inspection.property_id == property_id)
        shift_q = shift_q.where(Shift.property_id == property_id)

    drafts = db.scalars(draft_q.with_for_update()).all()
    for d in drafts:
        d.state = "DISCARDED"
        d.discarded_at = now
        d.discard_reason = reason
        d.version += 1
        record_audit(
            db,
            actor=actor,
            property_id=d.property_id,
            action="inspection.draft_released",
            entity_kind="inspection",
            entity_id=d.id,
            details={"reason": reason, "supervisor_id": str(user.id)},
        )

    shifts = db.scalars(shift_q.with_for_update()).all()
    for s in shifts:
        s.ended_at = now
        s.close_reason = reason
        record_audit(
            db,
            actor=actor,
            property_id=s.property_id,
            action="shift.admin_closed",
            entity_kind="shift",
            entity_id=s.id,
            details={"reason": reason, "supervisor_id": str(user.id)},
        )

    db.flush()
    return {"drafts_released": len(drafts), "shifts_closed": len(shifts)}


def has_active_assignment(db: Session, property_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    row = db.scalar(
        select(Assignment.id).where(
            Assignment.property_id == property_id,
            Assignment.user_id == user_id,
            Assignment.revoked_at.is_(None),
        )
    )
    return row is not None

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_admin, require_admin_csrf
from app.core.clock import now_utc
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import (
    decrypt_supervisor_password,
    encrypt_supervisor_password,
    hash_password,
    normalize_email,
)
from app.models import (
    AccountToken,
    Annotation,
    Assignment,
    AuditEvent,
    ChecklistVersion,
    Delivery,
    IdempotencyKey,
    Inspection,
    Property,
    Report,
    ReportRecipient,
    Roster,
    SessionRecord,
    Shift,
    User,
)
from app.schemas import (
    UserAssignmentsReplaceRequest,
    UserCreateRequest,
    UserUpdateRequest,
    to_user_dict,
)
from app.services.audit import record_audit
from app.services.auth import (
    issue_account_token,
    release_user_active_work,
    revoke_all_user_sessions,
)
from app.services.email import EmailDeliveryError, OutboundEmail, send_account_email, send_email

router = APIRouter(prefix="/users", tags=["users"])


@router.get("")
def list_users(
    include_super_admin: bool = False,
    auth: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    q = select(User).where(~User.email.startswith("__deleted__")).order_by(User.role.asc(), User.name.asc())
    if not auth.user.is_super_admin and not include_super_admin:
        q = q.where(User.is_super_admin.is_(False))
    users = db.scalars(q).all()
    assignments = db.scalars(
        select(Assignment).where(Assignment.revoked_at.is_(None))
    ).all()
    props = {p.id: p for p in db.scalars(select(Property)).all()}
    assigned_map: dict[uuid.UUID, list[dict]] = {}
    for a in assignments:
        p = props.get(a.property_id)
        if p:
            assigned_map.setdefault(a.user_id, []).append(
                {"property_id": str(p.id), "code": p.code, "name": p.name}
            )
    open_shifts = {
        s.supervisor_id: str(s.id)
        for s in db.scalars(select(Shift).where(Shift.ended_at.is_(None))).all()
    }
    draft_counts = dict(
        db.execute(
            select(Inspection.supervisor_id, func.count(Inspection.id))
            .where(Inspection.state == "DRAFT")
            .group_by(Inspection.supervisor_id)
        ).all()
    )

    items = []
    for u in users:
        d = to_user_dict(u)
        d["assignments"] = assigned_map.get(u.id, [])
        d["open_shift_id"] = open_shifts.get(u.id)
        d["open_drafts_count"] = int(draft_counts.get(u.id, 0))
        if u.role == "SUPERVISOR" and u.password_enc:
            d["supervisor_password"] = decrypt_supervisor_password(u.password_enc)
        else:
            d["supervisor_password"] = None
        items.append(d)
    return {"items": items}


def _normalize_identifier(value: str, role: str) -> str:
    cleaned = value.strip()
    if role == "ADMIN":
        from app.schemas import _validate_app_email

        try:
            return _validate_app_email(cleaned)
        except ValueError as exc:
            raise AppError(
                "INVALID_EMAIL",
                f"Enter a valid email address for Admin: {exc}",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"email": "Valid email required"},
            ) from exc
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise AppError(
            "INVALID_USERNAME",
            "Username cannot be blank or contain spaces.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"email": "Valid username required"},
        )
    return normalize_email(cleaned)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    if payload.role == "ADMIN" and not auth.user.is_super_admin:
        raise AppError(
            "FORBIDDEN",
            "Only the Super Admin can create Admin accounts.",
            status.HTTP_403_FORBIDDEN,
        )
    norm = _normalize_identifier(payload.email, payload.role)
    existing = db.scalar(select(User).where(User.email == norm))
    if existing is not None:
        raise AppError(
            "EMAIL_EXISTS",
            "An account with this username or email already exists.",
            status.HTTP_409_CONFLICT,
            {"email": "Already in use"},
        )
    user = User(
        name=payload.name.strip(),
        email=norm,
        role=payload.role,
        active=True,
        password_hash=hash_password(payload.password) if payload.password else None,
        password_enc=(
            encrypt_supervisor_password(payload.password)
            if payload.password and payload.role == "SUPERVISOR"
            else None
        ),
    )
    db.add(user)
    db.flush()
    raw_token = None
    if not payload.password and payload.role == "ADMIN":
        raw_token = issue_account_token(db, user, "INVITE")
    record_audit(
        db,
        actor=auth.user,
        action="user.created",
        entity_kind="user",
        entity_id=user.id,
        details={"role": user.role, "email": user.email},
    )
    db.commit()

    if raw_token:
        settings = get_settings()
        link = f"{settings.public_base_url.rstrip('/')}/set-password?token={raw_token}"
        send_account_email(
            user.email,
            "You are invited to Digi Room Inspect",
            f"Hello {user.name},\n\nSet your password to activate your account:\n{link}\n",
        )
    return {"user": to_user_dict(user)}


@router.patch("/{user_id}")
def update_user(
    user_id: uuid.UUID,
    payload: UserUpdateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise AppError("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
    if user.role == "ADMIN" and not auth.user.is_super_admin:
        raise AppError(
            "FORBIDDEN",
            "Only the Super Admin can modify Admin accounts.",
            status.HTTP_403_FORBIDDEN,
        )

    email_changed = False
    if payload.name is not None:
        cleaned = payload.name.strip()
        if not cleaned:
            raise AppError(
                "INVALID_NAME",
                "Name cannot be blank.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"name": "Required"},
            )
        user.name = cleaned
    if payload.email is not None:
        norm = _normalize_identifier(payload.email, user.role)
        if norm != user.email:
            conflict = db.scalar(select(User).where(User.email == norm, User.id != user.id))
            if conflict is not None:
                raise AppError(
                    "EMAIL_EXISTS",
                    "Another account already uses that username or email.",
                    status.HTTP_409_CONFLICT,
                    {"email": "Already in use"},
                )
            user.email = norm
            # Require fresh verification after an email change
            user.verified_at = None
            email_changed = True
            revoke_all_user_sessions(db, user.id)
    if payload.password is not None:
        user.password_hash = hash_password(payload.password)
        if user.role == "SUPERVISOR":
            user.password_enc = encrypt_supervisor_password(payload.password)
        record_audit(
            db,
            actor=auth.user,
            action="user.password_updated",
            entity_kind="user",
            entity_id=user.id,
        )

    released = {"drafts_released": 0, "shifts_closed": 0}
    if payload.active is not None and payload.active != user.active:
        if not payload.active and user.id == auth.user.id:
            raise AppError(
                "CANNOT_DEACTIVATE_SELF",
                "You cannot deactivate your own account.",
                status.HTTP_409_CONFLICT,
            )
        user.active = payload.active
        if not payload.active:
            revoke_all_user_sessions(db, user.id)
            released = release_user_active_work(
                db,
                user,
                property_id=None,
                reason="Account deactivated by administrator",
                actor=auth.user,
            )

    record_audit(
        db,
        actor=auth.user,
        action="user.updated",
        entity_kind="user",
        entity_id=user.id,
        details={"active": user.active, "email_changed": email_changed, **released},
    )
    db.commit()

    if email_changed and user.active:
        settings = get_settings()
        raw = issue_account_token(db, user, "VERIFY_EMAIL")
        db.commit()
        link = f"{settings.public_base_url.rstrip('/')}/verify-email?token={raw}"
        send_account_email(
            user.email,
            "Verify your updated Digi Room Inspect email",
            f"Hello {user.name},\n\nVerify your new email address:\n{link}\n",
        )

    return {"user": to_user_dict(user), "released": released}


@router.delete("/{user_id}")
def delete_user(
    user_id: uuid.UUID,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(User, user_id)
    if user is None or user.email.startswith("__deleted__"):
        raise AppError("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
    if user.id == auth.user.id:
        raise AppError(
            "CANNOT_DELETE_SELF",
            "You cannot delete your own account.",
            status.HTTP_409_CONFLICT,
        )
    if user.is_super_admin:
        raise AppError(
            "FORBIDDEN",
            "The Super Admin account cannot be deleted.",
            status.HTTP_403_FORBIDDEN,
        )
    if user.role == "ADMIN" and not auth.user.is_super_admin:
        raise AppError(
            "FORBIDDEN",
            "Only the Super Admin can delete Admin accounts.",
            status.HTTP_403_FORBIDDEN,
        )

    old_email = user.email
    old_role = user.role
    release_user_active_work(
        db,
        user,
        property_id=None,
        reason="Account deleted by administrator",
        actor=auth.user,
    )
    revoke_all_user_sessions(db, user.id)
    db.execute(delete(AccountToken).where(AccountToken.user_id == user.id))
    db.execute(delete(IdempotencyKey).where(IdempotencyKey.user_id == user.id))
    db.execute(delete(SessionRecord).where(SessionRecord.user_id == user.id))

    # Delete report_recipients that have no historical deliveries; disable the rest
    rec_ids = list(
        db.scalars(select(ReportRecipient.id).where(ReportRecipient.admin_user_id == user.id)).all()
    )
    has_deliveries = False
    if rec_ids:
        used_recs = set(
            db.scalars(select(Delivery.recipient_id).where(Delivery.recipient_id.in_(rec_ids))).all()
        )
        unused_recs = [rid for rid in rec_ids if rid not in used_recs]
        if unused_recs:
            db.execute(delete(ReportRecipient).where(ReportRecipient.id.in_(unused_recs)))
        if used_recs:
            has_deliveries = True
            for rec in db.scalars(select(ReportRecipient).where(ReportRecipient.id.in_(used_recs))).all():
                rec.enabled = False

    # Delete assignments if user has no historical references; otherwise revoke active ones
    has_history = any(
        [
            has_deliveries,
            db.scalar(select(Inspection.id).where(Inspection.supervisor_id == user.id).limit(1)) is not None,
            db.scalar(select(Shift.id).where(Shift.supervisor_id == user.id).limit(1)) is not None,
            db.scalar(select(Annotation.id).where(Annotation.author_id == user.id).limit(1)) is not None,
            db.scalar(select(Report.id).where(Report.requested_by == user.id).limit(1)) is not None,
            db.scalar(select(ChecklistVersion.id).where(ChecklistVersion.created_by == user.id).limit(1)) is not None,
            db.scalar(
                select(Roster.id).where(or_(Roster.excluded_by == user.id, Roster.access_flagged_by == user.id)).limit(1)
            ) is not None,
            db.scalar(select(AuditEvent.id).where(AuditEvent.actor_id == user.id).limit(1)) is not None,
            db.scalar(
                select(Assignment.id).where(or_(Assignment.assigned_by == user.id, Assignment.revoked_by == user.id)).limit(1)
            ) is not None,
        ]
    )

    if not has_history:
        db.execute(delete(Assignment).where(Assignment.user_id == user.id))
        db.delete(user)
        mode = "hard_deleted"
    else:
        now = now_utc()
        for a in db.scalars(
            select(Assignment).where(Assignment.user_id == user.id, Assignment.revoked_at.is_(None))
        ).all():
            a.revoked_at = now
            a.revoked_by = auth.user.id
        user.email = f"__deleted__{user.id.hex[:12]}@{user.id.hex[:6]}.local"
        user.active = False
        user.password_hash = None
        user.password_enc = None
        user.verified_at = None
        mode = "archived_and_freed"

    record_audit(
        db,
        actor=auth.user,
        action="user.deleted",
        entity_kind="user",
        entity_id=user_id,
        details={"old_email": old_email, "role": old_role, "mode": mode},
    )
    db.commit()
    return {"ok": True, "mode": mode}


@router.put("/{user_id}/assignments")
def replace_user_assignments(
    user_id: uuid.UUID,
    payload: UserAssignmentsReplaceRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise AppError("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
    if user.role != "SUPERVISOR":
        raise AppError(
            "INVALID_ROLE",
            "Property assignments apply only to supervisor accounts.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    desired = set(payload.property_ids)
    if desired:
        valid_props = db.scalars(select(Property).where(Property.id.in_(desired))).all()
        if len(valid_props) != len(desired):
            raise AppError(
                "INVALID_PROPERTY",
                "One or more selected properties do not exist.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

    current_rows = db.scalars(
        select(Assignment).where(
            Assignment.user_id == user.id,
            Assignment.revoked_at.is_(None),
        )
    ).all()
    current_ids = {r.property_id for r in current_rows}
    now = now_utc()
    released_summary = []

    for row in current_rows:
        if row.property_id not in desired:
            row.revoked_at = now
            row.revoked_by = auth.user.id
            rel = release_user_active_work(
                db,
                user,
                property_id=row.property_id,
                reason="Property assignment revoked by administrator",
                actor=auth.user,
            )
            released_summary.append({"property_id": str(row.property_id), **rel})

    for pid in desired - current_ids:
        db.add(
            Assignment(
                property_id=pid,
                user_id=user.id,
                assigned_by=auth.user.id,
                assigned_at=now,
            )
        )

    record_audit(
        db,
        actor=auth.user,
        action="user.assignments_updated",
        entity_kind="user",
        entity_id=user.id,
        details={
            "added": [str(p) for p in desired - current_ids],
            "removed": [str(p) for p in current_ids - desired],
        },
    )
    db.commit()
    return {
        "user_id": str(user.id),
        "property_ids": [str(p) for p in desired],
        "released": released_summary,
    }


@router.post("/{user_id}/invite")
def resend_invite(
    user_id: uuid.UUID,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise AppError("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
    if user.role == "ADMIN" and not auth.user.is_super_admin:
        raise AppError(
            "FORBIDDEN",
            "Only the Super Admin can send password reset links to Admin accounts.",
            status.HTTP_403_FORBIDDEN,
        )
    if not user.active:
        raise AppError("ACCOUNT_INACTIVE", "Reactivate the account before sending an invite.", status.HTTP_409_CONFLICT)

    purpose = "INVITE" if not user.password_hash else "RESET"
    raw = issue_account_token(db, user, purpose)
    record_audit(
        db,
        actor=auth.user,
        action="user.invite_sent",
        entity_kind="user",
        entity_id=user.id,
        details={"purpose": purpose},
    )
    db.commit()

    settings = get_settings()
    link = f"{settings.public_base_url.rstrip('/')}/set-password?token={raw}"
    send_account_email(
        user.email,
        "Your Digi Room Inspect access link",
        f"Hello {user.name},\n\nUse this single-use link to set your password:\n{link}\n",
    )
    return {"ok": True}


@router.post("/{user_id}/send-verification")
def send_verification_email(
    user_id: uuid.UUID,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise AppError("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
    if user.role == "ADMIN" and not auth.user.is_super_admin and user.id != auth.user.id:
        raise AppError(
            "FORBIDDEN",
            "Only the Super Admin can send verification emails for other Admins.",
            status.HTTP_403_FORBIDDEN,
        )
    if not user.active:
        raise AppError(
            "ACCOUNT_INACTIVE",
            "Reactivate the account before sending a verification link.",
            status.HTTP_409_CONFLICT,
        )
    if user.verified_at is not None:
        return {"ok": True, "already_verified": True}

    raw = issue_account_token(db, user, "VERIFY_EMAIL")
    settings = get_settings()
    link = f"{settings.public_base_url.rstrip('/')}/verify-email?token={raw}"
    try:
        msg_id = send_email(
            OutboundEmail(
                to_address=user.email,
                subject="Verify your Digi Room Inspect email",
                text_body=(
                    f"Hello {user.name},\n\n"
                    f"Verify your email address using this single-use link:\n{link}\n"
                ),
            )
        )
    except EmailDeliveryError as exc:
        db.rollback()
        raise AppError(
            "SMTP_ERROR",
            f"Could not send verification email: {exc}",
            status.HTTP_502_BAD_GATEWAY,
        ) from exc

    record_audit(
        db,
        actor=auth.user,
        action="user.verification_sent",
        entity_kind="user",
        entity_id=user.id,
        details={"message_id": msg_id},
    )
    db.commit()
    return {"ok": True, "message_id": msg_id}

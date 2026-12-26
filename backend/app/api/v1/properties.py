from __future__ import annotations

import csv
import io
import uuid
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    AuthContext,
    get_authorized_property,
    get_current_auth,
    require_admin_csrf,
)
from app.core.clock import local_date_for, now_utc
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import normalize_room_number
from app.models import (
    Assignment,
    ChecklistVersion,
    Inspection,
    Property,
    PropertyVersion,
    ReportRecipient,
    Room,
    RoomType,
    Roster,
    Shift,
    User,
)
from app.schemas import (
    AssignmentsReplaceRequest,
    ChecklistCreateRequest,
    PropertyCreateRequest,
    PropertyUpdateRequest,
    RecipientsReplaceRequest,
    RoomCreateRequest,
    RoomImportConfirmRequest,
    RoomUpdateRequest,
    TestEmailRequest,
)
from app.services.audit import record_audit
from app.services.auth import release_user_active_work
from app.services.checklist import (
    create_initial_checklist_version,
    ensure_room_types_seeded,
    expand_checklist,
)
from app.services.dashboard import natural_room_sort_key
from app.services.email import EmailDeliveryError, OutboundEmail, send_email
from app.services.roster import ensure_roster_for_date, record_room_version, room_snapshot_dict

router = APIRouter(tags=["properties"])

# In-memory short-lived preview store (validated again atomically on confirm)
_CSV_PREVIEWS: dict[uuid.UUID, dict[str, Any]] = {}


def _prop_dict(p: Property) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "code": p.code,
        "name": p.name,
        "kind": p.kind,
        "address": p.address,
        "timezone": p.timezone,
        "send_at_local": p.send_at_local,
        "reports_enabled": p.reports_enabled,
        "active": p.active,
        "activated_date": p.activated_date.isoformat(),
        "version": p.version,
        "local_date": local_date_for(now_utc(), p.timezone).isoformat(),
    }


def _room_dict(r: Room, rt: RoomType, today_local) -> dict[str, Any]:
    is_active = r.inactive_from is None or today_local < r.inactive_from
    return {
        "id": str(r.id),
        "property_id": str(r.property_id),
        "number": r.number,
        "wing": r.wing,
        "floor": r.floor,
        "room_type_id": str(rt.id),
        "room_type_code": rt.code,
        "room_type_label": rt.label,
        "features": dict(r.features_json),
        "active_from": r.active_from.isoformat(),
        "inactive_from": r.inactive_from.isoformat() if r.inactive_from else None,
        "active": is_active,
    }


@router.get("/room-types")
def list_room_types(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    rts = ensure_room_types_seeded(db)
    db.commit()
    rts_sorted = sorted(rts, key=lambda r: r.sort_order)
    return {
        "items": [
            {
                "id": str(r.id),
                "code": r.code,
                "label": r.label,
                "feature_defaults": dict(r.feature_defaults),
            }
            for r in rts_sorted
        ]
    }


@router.get("/properties")
def list_properties(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    active_shift = None
    open_draft = None
    if auth.user.role == "ADMIN":
        props = db.scalars(select(Property).order_by(Property.name.asc())).all()
    else:
        props = db.scalars(
            select(Property)
            .join(Assignment, Assignment.property_id == Property.id)
            .where(
                Assignment.user_id == auth.user.id,
                Assignment.revoked_at.is_(None),
                Property.active.is_(True),
            )
            .order_by(Property.name.asc())
        ).all()
        open_s = db.scalar(
            select(Shift).where(Shift.supervisor_id == auth.user.id, Shift.ended_at.is_(None))
        )
        if open_s is not None:
            s_prop = db.get(Property, open_s.property_id)
            active_shift = {
                "id": str(open_s.id),
                "property_id": str(open_s.property_id),
                "property_name": s_prop.name if s_prop else "",
                "property_code": s_prop.code if s_prop else "",
                "started_at": open_s.started_at.isoformat(),
            }
        draft_row = db.scalar(
            select(Inspection)
            .where(Inspection.supervisor_id == auth.user.id, Inspection.state == "DRAFT")
            .order_by(Inspection.started_at.desc())
            .limit(1)
        )
        if draft_row is not None:
            d_prop = db.get(Property, draft_row.property_id)
            open_draft = {
                "id": str(draft_row.id),
                "property_id": str(draft_row.property_id),
                "property_name": d_prop.name if d_prop else "",
                "property_code": d_prop.code if d_prop else "",
                "room_number": (draft_row.room_snapshot or {}).get("number", ""),
            }
    return {
        "items": [_prop_dict(p) for p in props],
        "active_shift": active_shift,
        "open_draft": open_draft,
    }


@router.post("/properties", status_code=status.HTTP_201_CREATED)
def create_property(
    payload: PropertyCreateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    code = payload.code.strip().upper()
    existing = db.scalar(select(Property).where(Property.code == code))
    if existing is not None:
        raise AppError(
            "CODE_EXISTS",
            "A property with this code already exists.",
            status.HTTP_409_CONFLICT,
            {"code": "Code already in use"},
        )
    if payload.reports_enabled:
        raise AppError(
            "RECIPIENT_REQUIRED",
            "Add at least one active verified Admin recipient before enabling automatic daily mail.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"reports_enabled": "Configure a verified recipient first"},
        )

    ensure_room_types_seeded(db)
    today_local = local_date_for(now_utc(), payload.timezone)
    prop = Property(
        code=code,
        name=payload.name.strip(),
        kind=payload.kind,
        address=payload.address.strip(),
        timezone=payload.timezone,
        send_at_local=payload.send_at_local,
        reports_enabled=False,
        active=True,
        activated_date=today_local,
        version=1,
    )
    db.add(prop)
    db.flush()

    db.add(
        PropertyVersion(
            property_id=prop.id,
            effective_from=today_local,
            settings_json={
                "name": prop.name,
                "timezone": prop.timezone,
                "send_at_local": prop.send_at_local,
                "reports_enabled": prop.reports_enabled,
            },
        )
    )
    create_initial_checklist_version(db, prop.id, auth.user.id)
    ensure_roster_for_date(db, prop, today_local)
    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="property.created",
        entity_kind="property",
        entity_id=prop.id,
        details={"code": prop.code, "timezone": prop.timezone},
    )
    db.commit()
    return {"property": _prop_dict(prop)}


@router.get("/properties/{property_id}")
def get_property(
    property_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    return {"property": _prop_dict(prop)}


@router.patch("/properties/{property_id}")
def update_property(
    property_id: uuid.UUID,
    payload: PropertyUpdateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)

    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise AppError(
                "INVALID_NAME",
                "Property name cannot be blank.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"name": "Required"},
            )
        prop.name = cleaned_name
    if payload.kind is not None:
        prop.kind = payload.kind
    if payload.address is not None:
        prop.address = payload.address.strip()
    if payload.timezone is not None:
        prop.timezone = payload.timezone
    if payload.send_at_local is not None:
        prop.send_at_local = payload.send_at_local
    if payload.reports_enabled is not None:
        prop.reports_enabled = payload.reports_enabled
    if payload.active is not None:
        prop.active = payload.active

    prop.version += 1
    today_local = local_date_for(now_utc(), prop.timezone)
    db.add(
        PropertyVersion(
            property_id=prop.id,
            effective_from=today_local,
            settings_json={
                "name": prop.name,
                "timezone": prop.timezone,
                "send_at_local": prop.send_at_local,
                "reports_enabled": prop.reports_enabled,
            },
        )
    )
    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="property.updated",
        entity_kind="property",
        entity_id=prop.id,
        details={"reports_enabled": prop.reports_enabled, "active": prop.active, "send_at_local": prop.send_at_local},
    )
    db.commit()
    return {"property": _prop_dict(prop)}


@router.get("/properties/{property_id}/assignments")
def list_assignments(
    property_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    if auth.user.role != "ADMIN":
        raise AppError("FORBIDDEN", "Administrator access required.", status.HTTP_403_FORBIDDEN)
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    rows = db.scalars(
        select(Assignment).where(
            Assignment.property_id == prop.id,
            Assignment.revoked_at.is_(None),
        )
    ).all()
    return {
        "property_id": str(prop.id),
        "version": prop.version,
        "supervisor_ids": [str(r.user_id) for r in rows],
    }


@router.put("/properties/{property_id}/assignments")
def replace_assignments(
    property_id: uuid.UUID,
    payload: AssignmentsReplaceRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.scalar(select(Property).where(Property.id == property_id).with_for_update())
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    if prop.version != payload.version:
        raise AppError(
            "VERSION_CONFLICT",
            "Property assignments changed concurrently. Reload and try again.",
            status.HTTP_409_CONFLICT,
        )

    desired = set(payload.supervisor_ids)
    if desired:
        valid_users = db.scalars(
            select(User).where(User.id.in_(desired), User.role == "SUPERVISOR")
        ).all()
        if len(valid_users) != len(desired):
            raise AppError(
                "INVALID_SUPERVISOR",
                "One or more selected users are not supervisors.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

    current_rows = db.scalars(
        select(Assignment).where(
            Assignment.property_id == prop.id,
            Assignment.revoked_at.is_(None),
        )
    ).all()
    current_ids = {r.user_id for r in current_rows}
    now = now_utc()

    revoked_summary = []
    for row in current_rows:
        if row.user_id not in desired:
            row.revoked_at = now
            row.revoked_by = auth.user.id
            user = db.get(User, row.user_id)
            if user:
                rel = release_user_active_work(
                    db,
                    user,
                    property_id=prop.id,
                    reason="Property assignment revoked by administrator",
                    actor=auth.user,
                )
                revoked_summary.append({"user_id": str(user.id), **rel})

    for uid in desired - current_ids:
        db.add(
            Assignment(
                property_id=prop.id,
                user_id=uid,
                assigned_by=auth.user.id,
                assigned_at=now,
            )
        )

    prop.version += 1
    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="property.assignments_updated",
        entity_kind="property",
        entity_id=prop.id,
        details={
            "added": [str(u) for u in desired - current_ids],
            "removed": [str(u) for u in current_ids - desired],
        },
    )
    db.commit()
    return {
        "property_id": str(prop.id),
        "version": prop.version,
        "supervisor_ids": [str(u) for u in desired],
        "released": revoked_summary,
    }


@router.get("/properties/{property_id}/recipients")
def list_recipients(
    property_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    if auth.user.role != "ADMIN":
        raise AppError("FORBIDDEN", "Administrator access required.", status.HTTP_403_FORBIDDEN)
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    rows = db.execute(
        select(ReportRecipient, User)
        .join(User, User.id == ReportRecipient.admin_user_id)
        .where(ReportRecipient.property_id == prop.id, ReportRecipient.enabled.is_(True))
    ).all()
    return {
        "property_id": str(prop.id),
        "items": [
            {
                "id": str(rec.id),
                "admin_user_id": str(u.id),
                "name": u.name,
                "email": u.email,
                "verified": u.verified_at is not None,
                "active": u.active,
            }
            for rec, u in rows
        ],
    }


@router.put("/properties/{property_id}/recipients")
def replace_recipients(
    property_id: uuid.UUID,
    payload: RecipientsReplaceRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)

    desired = set(payload.admin_user_ids)
    if desired:
        admins = db.scalars(
            select(User).where(
                User.id.in_(desired),
                User.role == "ADMIN",
                User.active.is_(True),
            )
        ).all()
        if len(admins) != len(desired):
            raise AppError(
                "INVALID_RECIPIENT",
                "Report recipients must be active Admin accounts.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        unverified = [a.email for a in admins if a.verified_at is None]
        if unverified:
            raise AppError(
                "RECIPIENT_UNVERIFIED",
                f"Verify email in Users before assigning report delivery to: {', '.join(unverified)}.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"admin_user_ids": "Email verification required for report recipients"},
            )

    existing = db.scalars(
        select(ReportRecipient).where(ReportRecipient.property_id == prop.id)
    ).all()
    by_user = {r.admin_user_id: r for r in existing}
    for uid, rec in by_user.items():
        rec.enabled = uid in desired
    for uid in desired - set(by_user.keys()):
        db.add(ReportRecipient(property_id=prop.id, admin_user_id=uid, enabled=True))

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="property.recipients_updated",
        entity_kind="property",
        entity_id=prop.id,
        details={"admin_user_ids": [str(u) for u in desired]},
    )
    db.commit()
    return {"ok": True, "admin_user_ids": [str(u) for u in desired]}


@router.post("/properties/{property_id}/test-email")
def send_test_email(
    property_id: uuid.UUID,
    payload: TestEmailRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)

    rec = db.execute(
        select(ReportRecipient, User)
        .join(User, User.id == ReportRecipient.admin_user_id)
        .where(
            ReportRecipient.property_id == prop.id,
            ReportRecipient.admin_user_id == payload.recipient_user_id,
            ReportRecipient.enabled.is_(True),
            User.active.is_(True),
            User.role == "ADMIN",
            User.verified_at.is_not(None),
        )
    ).first()
    if rec is None:
        raise AppError(
            "INVALID_RECIPIENT",
            "Select an active, verified Admin recipient assigned to this property.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    _, user = rec
    settings = get_settings()
    try:
        msg_id = send_email(
            OutboundEmail(
                to_address=user.email,
                subject=f"[TEST] {prop.name} | Daily room inspection sample",
                text_body=(
                    f"This is a sample test email for {prop.name} ({prop.code}).\n"
                    f"Open Digi Room Inspect: {settings.public_base_url.rstrip('/')}/admin/reports\n"
                ),
            )
        )
    except EmailDeliveryError as exc:
        raise AppError(
            "SMTP_ERROR",
            f"Test email failed: {exc}",
            status.HTTP_502_BAD_GATEWAY,
        ) from exc

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="property.test_email_sent",
        entity_kind="property",
        entity_id=prop.id,
        details={"recipient_user_id": str(user.id), "message_id": msg_id},
    )
    db.commit()
    return {"ok": True, "message_id": msg_id}


# --- Rooms & CSV import ---
@router.get("/properties/{property_id}/rooms")
def list_rooms(
    property_id: uuid.UUID,
    search: str | None = Query(default=None),
    floor: str | None = Query(default=None),
    wing: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    today_local = local_date_for(now_utc(), prop.timezone)
    q = select(Room).where(Room.property_id == prop.id)
    if not include_archived:
        q = q.where((Room.inactive_from.is_(None)) | (Room.inactive_from > today_local))
    if floor:
        q = q.where(Room.floor == floor)
    if wing:
        q = q.where(Room.wing == wing)
    rooms = db.scalars(q).all()
    rts = {rt.id: rt for rt in db.scalars(select(RoomType)).all()}
    if search:
        s = search.strip().lower()
        rooms = [
            r
            for r in rooms
            if s in r.number.lower() or s in r.floor.lower() or s in (r.wing or "").lower()
        ]
    rooms.sort(key=lambda r: natural_room_sort_key(r.floor, r.number, r.wing))
    return {"items": [_room_dict(r, rts[r.room_type_id], today_local) for r in rooms]}


@router.post("/properties/{property_id}/rooms", status_code=status.HTTP_201_CREATED)
def create_room(
    property_id: uuid.UUID,
    payload: RoomCreateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    rt = db.get(RoomType, payload.room_type_id)
    if rt is None:
        raise AppError("INVALID_ROOM_TYPE", "Room type not found.", status.HTTP_422_UNPROCESSABLE_ENTITY)

    clean_num = " ".join(payload.number.strip().split())
    norm = normalize_room_number(clean_num)
    dup = db.scalar(
        select(Room.id).where(Room.property_id == prop.id, Room.number_norm == norm)
    )
    if dup is not None:
        raise AppError(
            "DUPLICATE_ROOM",
            f"Room '{clean_num}' already exists in this property.",
            status.HTTP_409_CONFLICT,
            {"number": "Duplicate room number"},
        )

    today_local = local_date_for(now_utc(), prop.timezone)
    active_from = today_local if payload.include_today else (today_local + timedelta(days=1))
    features = payload.features.model_dump() if payload.features else dict(rt.feature_defaults)

    wing_clean = " ".join((payload.wing or "").strip().split()) or None
    room = Room(
        property_id=prop.id,
        number=clean_num,
        number_norm=norm,
        wing=wing_clean,
        floor=payload.floor.strip(),
        room_type_id=rt.id,
        features_json=features,
        active_from=active_from,
    )
    db.add(room)
    db.flush()
    record_room_version(db, room, rt, active_from)

    if payload.include_today:
        ensure_roster_for_date(db, prop, today_local)

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="room.created",
        entity_kind="room",
        entity_id=room.id,
        details={"number": room.number, "include_today": payload.include_today},
    )
    db.commit()
    return {"room": _room_dict(room, rt, today_local)}


@router.patch("/properties/{property_id}/rooms/{room_id}")
def update_room(
    property_id: uuid.UUID,
    room_id: uuid.UUID,
    payload: RoomUpdateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    room = db.scalar(select(Room).where(Room.id == room_id, Room.property_id == property_id))
    if prop is None or room is None:
        raise AppError("NOT_FOUND", "Room not found.", status.HTTP_404_NOT_FOUND)

    today_local = local_date_for(now_utc(), prop.timezone)
    tomorrow = today_local + timedelta(days=1)

    if payload.number is not None:
        clean_num = " ".join(payload.number.strip().split())
        if not clean_num:
            raise AppError(
                "INVALID_NUMBER",
                "Room number cannot be blank.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"number": "Required"},
            )
        norm = normalize_room_number(clean_num)
        dup = db.scalar(
            select(Room.id).where(
                Room.property_id == prop.id,
                Room.number_norm == norm,
                Room.id != room.id,
            )
        )
        if dup is not None:
            raise AppError(
                "DUPLICATE_ROOM",
                f"Room '{clean_num}' already exists in this property.",
                status.HTTP_409_CONFLICT,
                {"number": "Duplicate room number"},
            )
        room.number = clean_num
        room.number_norm = norm

    if payload.wing is not None:
        room.wing = " ".join(payload.wing.strip().split()) or None
    if payload.floor is not None:
        clean_floor = payload.floor.strip()
        if not clean_floor:
            raise AppError(
                "INVALID_FLOOR",
                "Floor cannot be blank.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"floor": "Required"},
            )
        room.floor = clean_floor
    if payload.room_type_id is not None:
        rt_new = db.get(RoomType, payload.room_type_id)
        if rt_new is None:
            raise AppError("INVALID_ROOM_TYPE", "Room type not found.", status.HTTP_422_UNPROCESSABLE_ENTITY)
        room.room_type_id = rt_new.id
    if payload.features is not None:
        room.features_json = payload.features.model_dump()

    if payload.active is False:
        # Archived room stays on today's roster until explicitly excluded; inactive tomorrow
        room.inactive_from = tomorrow if tomorrow > room.active_from else (room.active_from + timedelta(days=1))
    elif payload.active is True:
        room.inactive_from = None

    rt = db.get(RoomType, room.room_type_id)
    assert rt is not None
    record_room_version(db, room, rt, tomorrow if payload.active is False else today_local)

    # Refresh today's roster snapshot immediately when no draft or submitted visit exists yet
    if payload.active is not False:
        today_roster = db.scalar(
            select(Roster).where(
                Roster.property_id == prop.id,
                Roster.room_id == room.id,
                Roster.work_date == today_local,
            )
        )
        if today_roster is not None:
            has_visit_or_draft = db.scalar(
                select(Inspection.id).where(
                    Inspection.roster_id == today_roster.id,
                    Inspection.state.in_(["DRAFT", "SUBMITTED"]),
                ).limit(1)
            )
            if has_visit_or_draft is None:
                today_roster.room_snapshot = room_snapshot_dict(room, rt)

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="room.updated",
        entity_kind="room",
        entity_id=room.id,
        details={"number": room.number, "active": payload.active},
    )
    db.commit()
    return {"room": _room_dict(room, rt, today_local)}


@router.post("/properties/{property_id}/rooms/import-preview")
def import_rooms_preview(
    property_id: uuid.UUID,
    file: UploadFile = File(...),
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)

    raw = file.file.read()
    try:
        text_content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError("INVALID_CSV", "Upload a UTF-8 CSV file.", status.HTTP_422_UNPROCESSABLE_ENTITY) from exc

    reader = csv.DictReader(io.StringIO(text_content))
    existing_norms = {
        r.number_norm
        for r in db.scalars(select(Room).where(Room.property_id == prop.id)).all()
    }
    rt_by_code = {rt.code.upper(): rt for rt in ensure_room_types_seeded(db)}
    db.commit()

    seen_in_file: set[str] = set()
    rows_out = []
    valid_rows = []
    errors = []

    for idx, row in enumerate(reader, start=2):
        num = " ".join(str(row.get("number", "")).strip().split())
        wing_val = " ".join(str(row.get("wing", "") or "").strip().split()) or None
        floor = str(row.get("floor", "1")).strip() or "1"
        type_code = str(row.get("room_type", "")).strip().upper()
        norm = normalize_room_number(num) if num else ""
        row_errors = []

        if not num:
            row_errors.append("Room number is required")
        elif norm in existing_norms:
            row_errors.append("Already exists in this property")
        elif norm in seen_in_file:
            row_errors.append("Duplicate within CSV file")

        rt = rt_by_code.get(type_code)
        if rt is None:
            row_errors.append(f"Unknown room_type '{type_code}'")

        features = dict(rt.feature_defaults) if rt else {}
        for int_field in ("bedrooms", "bathrooms"):
            val = row.get(int_field)
            if val is not None and str(val).strip() != "":
                try:
                    n = int(val)
                    if n < 1 or n > 10:
                        raise ValueError
                    features[int_field] = n
                except ValueError:
                    row_errors.append(f"Invalid {int_field} value")

        for bool_field in ("living_area", "kitchen", "balcony"):
            val = row.get(bool_field)
            if val is not None and str(val).strip() != "":
                low = str(val).strip().lower()
                if low in {"true", "1", "yes", "y"}:
                    features[bool_field] = True
                elif low in {"false", "0", "no", "n"}:
                    features[bool_field] = False
                else:
                    row_errors.append(f"Invalid {bool_field} value")

        if norm:
            seen_in_file.add(norm)

        entry = {
            "row_number": idx,
            "number": num,
            "wing": wing_val,
            "floor": floor,
            "room_type": type_code,
            "features": features,
            "errors": row_errors,
        }
        rows_out.append(entry)
        if row_errors:
            errors.append(entry)
        else:
            valid_rows.append(
                {
                    "number": num,
                    "number_norm": norm,
                    "wing": wing_val,
                    "floor": floor,
                    "room_type_id": str(rt.id),
                    "features": features,
                }
            )

    preview_id = uuid.uuid4()
    _CSV_PREVIEWS[preview_id] = {
        "property_id": str(prop.id),
        "user_id": str(auth.user.id),
        "rows": valid_rows,
        "expires_at": now_utc() + timedelta(minutes=30),
    }
    return {
        "preview_id": str(preview_id),
        "total_rows": len(rows_out),
        "valid_count": len(valid_rows),
        "error_count": len(errors),
        "rows": rows_out,
        "can_confirm": len(errors) == 0 and len(valid_rows) > 0,
    }


@router.post("/properties/{property_id}/rooms/import-confirm")
def import_rooms_confirm(
    property_id: uuid.UUID,
    payload: RoomImportConfirmRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    preview = _CSV_PREVIEWS.get(payload.preview_id)
    if (
        preview is None
        or preview["property_id"] != str(property_id)
        or preview["user_id"] != str(auth.user.id)
        or preview["expires_at"] <= now_utc()
    ):
        raise AppError("PREVIEW_EXPIRED", "CSV preview expired or not found. Upload again.", status.HTTP_404_NOT_FOUND)

    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)

    existing_norms = {
        r.number_norm
        for r in db.scalars(select(Room).where(Room.property_id == prop.id)).all()
    }
    for row in preview["rows"]:
        if row["number_norm"] in existing_norms:
            raise AppError(
                "DUPLICATE_ROOM",
                f"Room '{row['number']}' was added after preview. Re-upload CSV.",
                status.HTTP_409_CONFLICT,
            )

    today_local = local_date_for(now_utc(), prop.timezone)
    active_from = today_local if payload.include_today else (today_local + timedelta(days=1))
    rts = {str(rt.id): rt for rt in db.scalars(select(RoomType)).all()}

    created = 0
    for row in preview["rows"]:
        rt = rts[row["room_type_id"]]
        room = Room(
            property_id=prop.id,
            number=row["number"],
            number_norm=row["number_norm"],
            wing=row.get("wing"),
            floor=row["floor"],
            room_type_id=rt.id,
            features_json=row["features"],
            active_from=active_from,
        )
        db.add(room)
        db.flush()
        record_room_version(db, room, rt, active_from)
        created += 1

    if payload.include_today:
        ensure_roster_for_date(db, prop, today_local)

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="rooms.csv_imported",
        entity_kind="property",
        entity_id=prop.id,
        details={"count": created, "include_today": payload.include_today},
    )
    db.commit()
    _CSV_PREVIEWS.pop(payload.preview_id, None)
    return {"ok": True, "imported_count": created}


# --- Versioned checklists ---
@router.get("/properties/{property_id}/checklists")
def list_checklists(
    property_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    versions = db.scalars(
        select(ChecklistVersion)
        .where(ChecklistVersion.property_id == prop.id)
        .order_by(ChecklistVersion.version.desc())
    ).all()
    rts = ensure_room_types_seeded(db)
    db.commit()
    items = []
    for cv in versions:
        previews = {
            rt.code: len(expand_checklist(cv.definition_json, rt.feature_defaults, rt.code, cv.version)["items"])
            for rt in rts
        }
        items.append(
            {
                "id": str(cv.id),
                "version": cv.version,
                "published_at": cv.published_at.isoformat() if cv.published_at else None,
                "item_count": len(cv.definition_json.get("items", [])),
                "definition": cv.definition_json,
                "preview_counts": previews,
            }
        )
    return {"items": items}


@router.post("/properties/{property_id}/checklists", status_code=status.HTTP_201_CREATED)
def create_checklist_draft(
    property_id: uuid.UUID,
    payload: ChecklistCreateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = db.get(Property, property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)
    max_v = db.scalar(
        select(func.max(ChecklistVersion.version)).where(ChecklistVersion.property_id == prop.id)
    ) or 0
    seen_keys: set[str] = set()
    for it in payload.items:
        if it.key in seen_keys:
            raise AppError("DUPLICATE_KEY", f"Duplicate checklist key '{it.key}'.", status.HTTP_422_UNPROCESSABLE_ENTITY)
        seen_keys.add(it.key)

    cv = ChecklistVersion(
        property_id=prop.id,
        version=max_v + 1,
        definition_json={
            "schema_version": 1,
            "min_photos": 3,
            "max_photos": 5,
            "items": [it.model_dump() for it in payload.items],
        },
        published_at=None,
        created_by=auth.user.id,
    )
    db.add(cv)
    db.commit()
    return {
        "checklist": {
            "id": str(cv.id),
            "version": cv.version,
            "published_at": None,
            "definition": cv.definition_json,
        }
    }


@router.post("/properties/{property_id}/checklists/{checklist_id}/publish")
def publish_checklist(
    property_id: uuid.UUID,
    checklist_id: uuid.UUID,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    cv = db.scalar(
        select(ChecklistVersion).where(
            ChecklistVersion.id == checklist_id,
            ChecklistVersion.property_id == property_id,
        )
    )
    if cv is None:
        raise AppError("NOT_FOUND", "Checklist version not found.", status.HTTP_404_NOT_FOUND)
    if cv.published_at is not None:
        raise AppError("ALREADY_PUBLISHED", "Published checklist versions cannot be modified.", status.HTTP_409_CONFLICT)

    cv.published_at = now_utc()
    record_audit(
        db,
        actor=auth.user,
        property_id=property_id,
        action="checklist.published",
        entity_kind="checklist_version",
        entity_id=cv.id,
        details={"version": cv.version},
    )
    db.commit()
    return {"ok": True, "version": cv.version, "published_at": cv.published_at.isoformat()}

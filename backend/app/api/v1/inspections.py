from __future__ import annotations

import uuid
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    AuthContext,
    get_authorized_property,
    get_current_auth,
    require_admin_csrf,
    require_csrf,
    require_supervisor_csrf,
)
from app.core.clock import local_date_for, now_utc
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import AppError
from app.models import (
    Annotation,
    Answer,
    ChecklistVersion,
    Inspection,
    Issue,
    Photo,
    Property,
    Room,
    Roster,
    Shift,
)
from app.schemas import (
    AnnotationCreateRequest,
    InspectionDiscardRequest,
    InspectionPatchRequest,
    InspectionStartRequest,
    InspectionSubmitRequest,
    MoveToTodayRequest,
)
from app.services.audit import record_audit
from app.services.checklist import (
    ALLOWED_VIEW_CODES,
    _group_area_view,
    assign_photo_sequence_labels,
    expand_checklist,
    format_photo_area_type,
    format_photo_location_label,
    get_active_checklist_version,
    resolve_photo_outcome,
)
from app.services.images import process_uploaded_photo
from app.services.inspections import submit_inspection
from app.services.roster import ensure_roster_for_date
from app.services.storage import get_storage

router = APIRouter(tags=["inspections"])


def _serialize_photo(
    insp_id: uuid.UUID,
    room_snapshot: dict[str, Any] | None,
    p: Photo,
    checklist_snapshot: dict[str, Any] | None = None,
    answers: list[Any] | None = None,
) -> dict[str, Any]:
    outcome_status, defect_note = resolve_photo_outcome(
        checklist_snapshot,
        answers or [],
        p.view_code,
        p.area_label,
    )
    return {
        "id": str(p.id),
        "capture_id": str(p.capture_id),
        "view_code": p.view_code,
        "area_label": p.area_label,
        "area_type": format_photo_area_type(p.view_code, p.area_label),
        "display_label": format_photo_location_label(room_snapshot, p.view_code, p.area_label),
        "outcome_status": outcome_status,
        "defect_note": defect_note,
        "width": p.width,
        "height": p.height,
        "byte_count": p.byte_count,
        "state": p.state,
        "received_at": p.received_at.isoformat(),
        "url": f"/api/v1/inspections/{insp_id}/photos/{p.id}" if p.state == "READY" else None,
        "thumb_url": f"/api/v1/inspections/{insp_id}/photos/{p.id}?size=thumb" if p.state == "READY" else None,
    }


def _with_photo_sequence_labels(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    labels = assign_photo_sequence_labels([str(it.get("display_label") or "") for it in items])
    for it, lbl in zip(items, labels, strict=True):
        it["display_label"] = lbl
    return items


def _serialize_inspection(db: Session, insp: Inspection, prop: Property) -> dict[str, Any]:
    answers = db.scalars(select(Answer).where(Answer.inspection_id == insp.id)).all()
    photos = db.scalars(
        select(Photo)
        .where(Photo.inspection_id == insp.id, Photo.state != "DELETED")
        .order_by(Photo.received_at.asc(), Photo.id.asc())
    ).all()
    annotations = db.scalars(
        select(Annotation)
        .where(Annotation.inspection_id == insp.id)
        .order_by(Annotation.created_at.asc())
    ).all()

    prev_findings: list[dict[str, Any]] = []
    if insp.parent_id:
        parent = db.get(Inspection, insp.parent_id)
        if parent:
            p_fails = db.scalars(
                select(Answer).where(Answer.inspection_id == parent.id, Answer.result == "FAIL")
            ).all()
            p_items = {it["item_key"]: it for it in (parent.checklist_snapshot or {}).get("items", [])}
            for pf in p_fails:
                it = p_items.get(pf.item_key, {})
                prev_findings.append(
                    {
                        "item_key": pf.item_key,
                        "group": it.get("group", ""),
                        "label": it.get("label", pf.item_key),
                        "note": pf.note,
                        "submitted_at": parent.submitted_at.isoformat() if parent.submitted_at else None,
                    }
                )

    return {
        "id": str(insp.id),
        "reference": str(insp.id)[:8].upper(),
        "property_id": str(insp.property_id),
        "property_code": prop.code,
        "property_name": prop.name,
        "room_id": str(insp.room_id),
        "roster_id": str(insp.roster_id),
        "shift_id": str(insp.shift_id),
        "supervisor_id": str(insp.supervisor_id),
        "supervisor_name": insp.supervisor_name,
        "parent_id": str(insp.parent_id) if insp.parent_id else None,
        "work_date": insp.work_date.isoformat(),
        "room_snapshot": insp.room_snapshot,
        "checklist_snapshot": insp.checklist_snapshot,
        "state": insp.state,
        "outcome": insp.outcome,
        "remarks": insp.remarks,
        "started_at": insp.started_at.isoformat(),
        "submitted_at": insp.submitted_at.isoformat() if insp.submitted_at else None,
        "discarded_at": insp.discarded_at.isoformat() if insp.discarded_at else None,
        "discard_reason": insp.discard_reason,
        "version": insp.version,
        "repeat_reason": insp.repeat_reason,
        "answers": [
            {"item_key": a.item_key, "result": a.result, "note": a.note}
            for a in answers
        ],
        "photos": _with_photo_sequence_labels(
            [
                _serialize_photo(insp.id, insp.room_snapshot, p, insp.checklist_snapshot, answers)
                for p in photos
            ]
        ),
        "annotations": [
            {
                "id": str(ann.id),
                "author_name": ann.author_name,
                "body": ann.body,
                "created_at": ann.created_at.isoformat(),
            }
            for ann in annotations
        ],
        "previous_findings": prev_findings,
    }


def _load_authorized_inspection(
    db: Session, auth: AuthContext, inspection_id: uuid.UUID
) -> tuple[Inspection, Property]:
    insp = db.get(Inspection, inspection_id)
    if insp is None:
        raise AppError("NOT_FOUND", "Inspection not found.", status.HTTP_404_NOT_FOUND)
    prop = get_authorized_property(db, auth.user, insp.property_id)
    return insp, prop


@router.get("/properties/{property_id}/inspections")
def list_inspections(
    property_id: uuid.UUID,
    room_id: uuid.UUID | None = Query(default=None),
    outcome: str | None = Query(default=None),
    state: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    supervisor_id: uuid.UUID | None = Query(default=None),
    failed_item_key: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    q = select(Inspection).where(Inspection.property_id == prop.id)
    if room_id:
        q = q.where(Inspection.room_id == room_id)
    if outcome:
        q = q.where(Inspection.outcome == outcome)
    if state:
        q = q.where(Inspection.state == state)
    if date_from:
        q = q.where(Inspection.work_date >= date_from)
    if date_to:
        q = q.where(Inspection.work_date <= date_to)
    if supervisor_id:
        q = q.where(Inspection.supervisor_id == supervisor_id)
    if failed_item_key:
        q = q.join(Answer, Answer.inspection_id == Inspection.id).where(
            Answer.item_key == failed_item_key, Answer.result == "FAIL"
        )

    rows = db.scalars(
        q.order_by(Inspection.submitted_at.desc().nulls_first(), Inspection.started_at.desc()).limit(limit)
    ).all()

    items = []
    for ins in rows:
        failed_keys = [
            a.item_key
            for a in db.scalars(
                select(Answer).where(Answer.inspection_id == ins.id, Answer.result == "FAIL")
            ).all()
        ]
        photo_count = len(
            db.scalars(
                select(Photo.id).where(Photo.inspection_id == ins.id, Photo.state == "READY")
            ).all()
        )
        items.append(
            {
                "id": str(ins.id),
                "reference": str(ins.id)[:8].upper(),
                "property_id": str(ins.property_id),
                "room_id": str(ins.room_id),
                "room_number": (ins.room_snapshot or {}).get("number", ""),
                "room_type_label": (ins.room_snapshot or {}).get("room_type_label", ""),
                "work_date": ins.work_date.isoformat(),
                "state": ins.state,
                "outcome": ins.outcome,
                "supervisor_name": ins.supervisor_name,
                "supervisor_id": str(ins.supervisor_id),
                "started_at": ins.started_at.isoformat(),
                "submitted_at": ins.submitted_at.isoformat() if ins.submitted_at else None,
                "parent_id": str(ins.parent_id) if ins.parent_id else None,
                "failed_items": failed_keys,
                "photo_count": photo_count,
                "remarks": ins.remarks,
            }
        )
    return {"items": items}


def _build_checklist_context(
    db: Session,
    prop: Property,
    roster: Roster,
    room: Room,
    requested_parent_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID | None, ChecklistVersion, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    parent_id = requested_parent_id
    if parent_id is None:
        open_issue = db.scalar(
            select(Issue)
            .join(Inspection, Inspection.id == Issue.latest_failed_visit)
            .where(
                Issue.property_id == prop.id,
                Issue.room_id == room.id,
                Issue.resolved_at.is_(None),
                Inspection.work_date == roster.work_date,
            )
        )
        if open_issue is not None:
            parent_id = open_issue.latest_failed_visit
    else:
        parent = db.scalar(
            select(Inspection).where(
                Inspection.id == parent_id,
                Inspection.property_id == prop.id,
                Inspection.room_id == room.id,
                Inspection.state == "SUBMITTED",
            )
        )
        if parent is None:
            raise AppError(
                "INVALID_PARENT",
                "Referenced previous visit not found for this room.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

    cv = get_active_checklist_version(db, prop.id)
    room_snap = dict(roster.room_snapshot or {})
    room_snap["number"] = room.number
    room_snap["floor"] = room.floor
    room_snap["wing"] = room.wing
    if room.features_json:
        room_snap["features"] = dict(room.features_json)
    excluded_sub_rooms = [
        str(e.get("sub_room", "")).strip()
        for e in (room_snap.get("excluded_sub_rooms") or [])
        if isinstance(e, dict) and e.get("sub_room")
    ]
    expanded = expand_checklist(
        cv.definition_json,
        room_snap.get("features", {}),
        room_snap.get("room_type_code", ""),
        cv.version,
        excluded_sub_rooms=excluded_sub_rooms,
    )
    previous_findings: list[dict[str, Any]] = []
    if parent_id is not None:
        parent_insp = db.get(Inspection, parent_id)
        failed_ans = db.scalars(
            select(Answer).where(
                Answer.inspection_id == parent_id,
                Answer.result == "FAIL",
            )
        ).all()
        failed_keys = {a.item_key for a in failed_ans}
        if failed_keys:
            filtered_items = [
                it for it in expanded["items"] if it["item_key"] in failed_keys
            ]
            expanded["items"] = filtered_items
            needed_slots: set[str] = set()
            for it in filtered_items:
                group_view = _group_area_view(str(it.get("group", "")))
                if group_view:
                    needed_slots.add(group_view)
                k = it["item_key"]
                if k.startswith("bed."):
                    needed_slots.add("BEDROOM")
                elif k.startswith("bath."):
                    needed_slots.add("BATHROOM")
                elif k.startswith("living."):
                    needed_slots.add("LIVING")
                elif k.startswith("kitchen."):
                    needed_slots.add("KITCHEN")
            orig_reqs = expanded.get("photo_policy", {}).get("requirements", [])
            filtered_reqs = [r for r in orig_reqs if r.get("slot") in needed_slots]
            expanded["photo_policy"] = {
                "min_photos": len(filtered_reqs),
                "max_photos": 25,
                "requirements": filtered_reqs,
            }
        if parent_insp is not None:
            p_items = {
                it["item_key"]: it
                for it in (parent_insp.checklist_snapshot or {}).get("items", [])
            }
            for fa in failed_ans:
                it_meta = p_items.get(fa.item_key, {})
                previous_findings.append(
                    {
                        "item_key": fa.item_key,
                        "group": it_meta.get("group", ""),
                        "label": it_meta.get("label", fa.item_key),
                        "note": fa.note,
                    }
                )
    return parent_id, cv, room_snap, expanded, previous_findings


@router.get("/properties/{property_id}/roster/{roster_id}/preview")
def preview_inspection(
    property_id: uuid.UUID,
    roster_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    roster = db.scalar(
        select(Roster).where(Roster.id == roster_id, Roster.property_id == prop.id)
    )
    if roster is None:
        raise AppError("NOT_FOUND", "Roster row not found.", status.HTTP_404_NOT_FOUND)
    if roster.excluded_at is not None:
        raise AppError("ROOM_EXCLUDED", "This room is excluded from today's roster.", status.HTTP_409_CONFLICT)

    room = db.scalar(select(Room).where(Room.id == roster.room_id))
    if room is None:
        raise AppError("NOT_FOUND", "Room not found.", status.HTTP_404_NOT_FOUND)

    existing_draft = db.scalar(
        select(Inspection).where(
            Inspection.property_id == prop.id,
            Inspection.room_id == room.id,
            Inspection.state == "DRAFT",
        )
    )
    if existing_draft is not None:
        if existing_draft.supervisor_id == auth.user.id:
            return {"inspection": _serialize_inspection(db, existing_draft, prop)}
        raise AppError(
            "DRAFT_IN_PROGRESS",
            f"Inspection in progress by {existing_draft.supervisor_name}.",
            status.HTTP_409_CONFLICT,
            {"supervisor_name": existing_draft.supervisor_name},
        )

    parent_id, _cv, room_snap, expanded, previous_findings = _build_checklist_context(
        db, prop, roster, room
    )
    return {
        "inspection": {
            "id": "new",
            "reference": "NEW",
            "property_id": str(prop.id),
            "property_code": prop.code,
            "property_name": prop.name,
            "room_id": str(room.id),
            "room_number": room_snap.get("number", ""),
            "roster_id": str(roster.id),
            "shift_id": None,
            "parent_id": str(parent_id) if parent_id else None,
            "work_date": roster.work_date.isoformat(),
            "state": "DRAFT",
            "outcome": None,
            "remarks": None,
            "supervisor_id": str(auth.user.id),
            "supervisor_name": auth.user.name,
            "started_at": now_utc().isoformat(),
            "submitted_at": None,
            "version": 0,
            "room_snapshot": room_snap,
            "checklist_snapshot": expanded,
            "answers": [],
            "photos": [],
            "annotations": [],
            "previous_findings": previous_findings,
        }
    }


@router.post("/properties/{property_id}/inspections", status_code=status.HTTP_201_CREATED)
def start_inspection(
    property_id: uuid.UUID,
    payload: InspectionStartRequest,
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    if payload.shift_id is not None:
        shift = db.scalar(
            select(Shift)
            .where(Shift.id == payload.shift_id, Shift.property_id == prop.id)
            .with_for_update()
        )
        if shift is None or shift.supervisor_id != auth.user.id or shift.ended_at is not None:
            raise AppError(
                "INVALID_SHIFT",
                "Open a shift at this property before starting an inspection.",
                status.HTTP_409_CONFLICT,
            )
    else:
        # Silently reuse an open shift at this property, switch cleanly from another property,
        # or create a new shift automatically so supervisors can tap a room immediately.
        shift = db.scalar(
            select(Shift)
            .where(Shift.supervisor_id == auth.user.id, Shift.ended_at.is_(None))
            .with_for_update()
        )
        if shift is not None and shift.property_id != prop.id:
            other_draft = db.scalar(
                select(Inspection).where(
                    Inspection.shift_id == shift.id,
                    Inspection.state == "DRAFT",
                ).limit(1)
            )
            if other_draft is not None:
                other_prop = db.get(Property, shift.property_id)
                other_name = other_prop.name if other_prop else "another property"
                other_room = (other_draft.room_snapshot or {}).get("number", "?")
                raise AppError(
                    "OPEN_DRAFT_OTHER_PROPERTY",
                    f"Finish or discard your open draft for Room {other_room} at {other_name} before inspecting {prop.name}.",
                    status.HTTP_409_CONFLICT,
                    {
                        "inspection_id": str(other_draft.id),
                        "room_number": other_room,
                        "property_id": str(shift.property_id),
                    },
                )
            shift.ended_at = now_utc()
            shift.close_reason = f"Auto-switched to {prop.code}"
            db.flush()
            shift = None
        if shift is None:
            shift = Shift(
                property_id=prop.id,
                supervisor_id=auth.user.id,
                supervisor_name_snapshot=auth.user.name,
                started_at=now_utc(),
            )
            db.add(shift)
            db.flush()

    roster = db.scalar(
        select(Roster)
        .where(Roster.id == payload.roster_id, Roster.property_id == prop.id)
        .with_for_update()
    )
    if roster is None:
        raise AppError("NOT_FOUND", "Roster row not found.", status.HTTP_404_NOT_FOUND)
    if roster.excluded_at is not None:
        raise AppError("ROOM_EXCLUDED", "This room is excluded from today's roster.", status.HTTP_409_CONFLICT)

    room = db.scalar(select(Room).where(Room.id == roster.room_id).with_for_update())
    if room is None:
        raise AppError("NOT_FOUND", "Room not found.", status.HTTP_404_NOT_FOUND)

    # Check existing active draft for this room
    existing_draft = db.scalar(
        select(Inspection).where(
            Inspection.property_id == prop.id,
            Inspection.room_id == room.id,
            Inspection.state == "DRAFT",
        )
    )
    if existing_draft is not None:
        if existing_draft.supervisor_id == auth.user.id:
            return {"inspection": _serialize_inspection(db, existing_draft, prop)}
        raise AppError(
            "DRAFT_IN_PROGRESS",
            f"Inspection in progress by {existing_draft.supervisor_name}.",
            status.HTTP_409_CONFLICT,
            {"supervisor_name": existing_draft.supervisor_name},
        )

    parent_id, cv, room_snap, expanded, _ = _build_checklist_context(
        db, prop, roster, room, payload.parent_id
    )

    insp = Inspection(
        property_id=prop.id,
        room_id=room.id,
        roster_id=roster.id,
        shift_id=shift.id,
        supervisor_id=auth.user.id,
        parent_id=parent_id,
        template_id=cv.id,
        work_date=roster.work_date,
        room_snapshot=room_snap,
        checklist_snapshot=expanded,
        supervisor_name=auth.user.name,
        state="DRAFT",
        started_at=now_utc(),
        version=1,
        repeat_reason=payload.repeat_reason.strip() if payload.repeat_reason else None,
    )
    db.add(insp)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        other = db.scalar(
            select(Inspection).where(
                Inspection.property_id == prop.id,
                Inspection.room_id == room.id,
                Inspection.state == "DRAFT",
            )
        )
        who = other.supervisor_name if other else "another supervisor"
        raise AppError(
            "DRAFT_IN_PROGRESS",
            f"Inspection in progress by {who}.",
            status.HTTP_409_CONFLICT,
            {"supervisor_name": who},
        ) from exc

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="inspection.started",
        entity_kind="inspection",
        entity_id=insp.id,
        details={"room_number": room_snap.get("number", ""), "parent_id": str(parent_id) if parent_id else None},
    )
    db.commit()
    return {"inspection": _serialize_inspection(db, insp, prop)}


@router.get("/inspections/{inspection_id}")
def get_inspection(
    inspection_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    insp, prop = _load_authorized_inspection(db, auth, inspection_id)
    return {"inspection": _serialize_inspection(db, insp, prop)}


@router.patch("/inspections/{inspection_id}")
def patch_inspection(
    inspection_id: uuid.UUID,
    payload: InspectionPatchRequest,
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    insp_meta, prop = _load_authorized_inspection(db, auth, inspection_id)
    insp = db.scalar(select(Inspection).where(Inspection.id == insp_meta.id).with_for_update())
    assert insp is not None
    if insp.state != "DRAFT":
        raise AppError("IMMUTABLE", "Submitted or discarded visits cannot be edited.", status.HTTP_409_CONFLICT)
    if insp.supervisor_id != auth.user.id:
        raise AppError("FORBIDDEN", "Only the draft owner can edit this inspection.", status.HTTP_403_FORBIDDEN)
    if insp.version != payload.version:
        raise AppError(
            "VERSION_CONFLICT",
            "Draft was updated elsewhere. Reload to get the latest version.",
            status.HTTP_409_CONFLICT,
            {"version": str(insp.version)},
        )

    valid_keys = {it["item_key"] for it in (insp.checklist_snapshot or {}).get("items", [])}
    existing = {
        a.item_key: a
        for a in db.scalars(select(Answer).where(Answer.inspection_id == insp.id)).all()
    }
    for patch_item in payload.answers:
        if patch_item.item_key not in valid_keys:
            raise AppError(
                "INVALID_ITEM_KEY",
                f"Unknown checklist item '{patch_item.item_key}'.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        cur = existing.get(patch_item.item_key)
        if patch_item.result is None:
            if cur is not None:
                db.delete(cur)
        elif cur is None:
            ans = Answer(
                inspection_id=insp.id,
                item_key=patch_item.item_key,
                result=patch_item.result,
                note=patch_item.note.strip() if patch_item.note else None,
            )
            db.add(ans)
            existing[patch_item.item_key] = ans
        else:
            cur.result = patch_item.result
            cur.note = patch_item.note.strip() if patch_item.note else None

    if payload.remarks is not None:
        insp.remarks = payload.remarks.strip() or None

    insp.version += 1
    db.commit()
    return {
        "version": insp.version,
        "saved_at": now_utc().isoformat(),
        "inspection": _serialize_inspection(db, insp, prop),
    }


@router.post("/inspections/{inspection_id}/discard")
def discard_inspection(
    inspection_id: uuid.UUID,
    payload: InspectionDiscardRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    insp_meta, prop = _load_authorized_inspection(db, auth, inspection_id)
    insp = db.scalar(select(Inspection).where(Inspection.id == insp_meta.id).with_for_update())
    assert insp is not None
    if insp.state != "DRAFT":
        raise AppError("INVALID_STATE", "Only drafts can be discarded.", status.HTTP_409_CONFLICT)
    if auth.user.role == "SUPERVISOR" and insp.supervisor_id != auth.user.id:
        raise AppError("FORBIDDEN", "Only the owning supervisor or an Admin can release this draft.", status.HTTP_403_FORBIDDEN)

    insp.state = "DISCARDED"
    insp.discarded_at = now_utc()
    insp.discard_reason = payload.reason.strip()
    insp.version += 1
    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="inspection.discarded",
        entity_kind="inspection",
        entity_id=insp.id,
        details={"reason": insp.discard_reason},
    )
    db.commit()
    return {"ok": True, "state": insp.state}


@router.post("/inspections/{inspection_id}/move-to-today")
def move_draft_to_today(
    inspection_id: uuid.UUID,
    payload: MoveToTodayRequest,
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    insp_meta, prop = _load_authorized_inspection(db, auth, inspection_id)
    insp = db.scalar(select(Inspection).where(Inspection.id == insp_meta.id).with_for_update())
    assert insp is not None
    if insp.state != "DRAFT" or insp.supervisor_id != auth.user.id:
        raise AppError("FORBIDDEN", "Cannot move this draft.", status.HTTP_403_FORBIDDEN)
    if insp.version != payload.version:
        raise AppError("VERSION_CONFLICT", "Reload draft before continuing.", status.HTTP_409_CONFLICT)

    today = local_date_for(now_utc(), prop.timezone)
    ensure_roster_for_date(db, prop, today)
    new_roster = db.scalar(
        select(Roster).where(
            Roster.property_id == prop.id,
            Roster.room_id == insp.room_id,
            Roster.work_date == today,
        )
    )
    if new_roster is None or new_roster.excluded_at is not None:
        raise AppError("ROOM_NOT_ELIGIBLE", "Room is not eligible on today's roster.", status.HTTP_409_CONFLICT)

    insp.roster_id = new_roster.id
    insp.work_date = today
    insp.version += 1
    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="inspection.moved_to_today",
        entity_kind="inspection",
        entity_id=insp.id,
        details={"new_work_date": today.isoformat()},
    )
    db.commit()
    return {"inspection": _serialize_inspection(db, insp, prop)}


@router.post("/inspections/{inspection_id}/annotations", status_code=status.HTTP_201_CREATED)
def add_annotation(
    inspection_id: uuid.UUID,
    payload: AnnotationCreateRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    insp = db.get(Inspection, inspection_id)
    if insp is None:
        raise AppError("NOT_FOUND", "Inspection not found.", status.HTTP_404_NOT_FOUND)
    if insp.state != "SUBMITTED":
        raise AppError("INVALID_STATE", "Annotations can only be added to submitted visits.", status.HTTP_409_CONFLICT)

    ann = Annotation(
        inspection_id=insp.id,
        author_id=auth.user.id,
        author_name=auth.user.name,
        body=payload.body.strip(),
        created_at=now_utc(),
    )
    db.add(ann)
    record_audit(
        db,
        actor=auth.user,
        property_id=insp.property_id,
        action="inspection.annotated",
        entity_kind="inspection",
        entity_id=insp.id,
    )
    db.commit()
    return {
        "annotation": {
            "id": str(ann.id),
            "author_name": ann.author_name,
            "body": ann.body,
            "created_at": ann.created_at.isoformat(),
        }
    }


@router.post("/inspections/{inspection_id}/photos", status_code=status.HTTP_201_CREATED)
def upload_photo(
    inspection_id: uuid.UUID,
    file: UploadFile = File(...),
    capture_id: uuid.UUID = Form(...),
    view_code: str = Form(...),
    version: int = Form(...),
    area_label: str | None = Form(default=None),
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    vc = view_code.strip().upper()
    if vc not in ALLOWED_VIEW_CODES:
        raise AppError("INVALID_VIEW_CODE", f"Unsupported view_code '{vc}'.", status.HTTP_422_UNPROCESSABLE_ENTITY)

    insp_meta, prop = _load_authorized_inspection(db, auth, inspection_id)
    if insp_meta.supervisor_id != auth.user.id:
        raise AppError("FORBIDDEN", "Only the owning supervisor can upload photos.", status.HTTP_403_FORBIDDEN)

    # Idempotent retry for identical capture_id
    existing_cap = db.scalar(
        select(Photo).where(
            Photo.inspection_id == inspection_id,
            Photo.capture_id == capture_id,
            Photo.state == "READY",
        )
    )
    if existing_cap is not None:
        return {
            "version": insp_meta.version,
            "photo": _serialize_photo(insp_meta.id, insp_meta.room_snapshot, existing_cap),
        }

    settings = get_settings()
    raw_bytes = file.file.read(settings.max_photo_bytes + 1)
    received_at = now_utc()
    local_stamp = received_at.astimezone(ZoneInfo(prop.timezone)).strftime("%d/%m/%Y %I:%M %p %Z")
    clean_area = " ".join(area_label.split())[:80] if area_label and area_label.strip() else None
    location_label = format_photo_location_label(insp_meta.room_snapshot, vc, clean_area)
    watermark = f"{prop.code} · {location_label} · {local_stamp} · {auth.user.name}"
    processed = process_uploaded_photo(raw_bytes, file.content_type, watermark_text=watermark)

    storage = get_storage()
    photo_id = uuid.uuid4()
    base_key = f"properties/{prop.id}/visits/{insp_meta.id}/{photo_id}"
    full_key = f"{base_key}.jpg"
    thumb_key = f"{base_key}_thumb.jpg"

    # Write outside DB lock; clean up on commit failure
    storage.put_bytes(full_key, processed.full_bytes, "image/jpeg")
    storage.put_bytes(thumb_key, processed.thumb_bytes, "image/jpeg")

    try:
        insp = db.scalar(select(Inspection).where(Inspection.id == inspection_id).with_for_update())
        assert insp is not None
        if insp.state != "DRAFT":
            raise AppError("IMMUTABLE", "Cannot attach photos to a non-draft inspection.", status.HTTP_409_CONFLICT)
        if insp.version != version:
            raise AppError(
                "VERSION_CONFLICT",
                "Draft changed while uploading. Retry with the latest version.",
                status.HTTP_409_CONFLICT,
                {"version": str(insp.version)},
            )

        ready_photos = db.scalars(
            select(Photo).where(Photo.inspection_id == insp.id, Photo.state == "READY")
        ).all()
        if len(ready_photos) >= 25:
            raise AppError("PHOTO_LIMIT", "Maximum of 25 photos per visit reached.", status.HTTP_422_UNPROCESSABLE_ENTITY)
        if any(p.digest == processed.digest for p in ready_photos):
            raise AppError(
                "DUPLICATE_PHOTO",
                "This exact photo is already attached to this visit.",
                status.HTTP_409_CONFLICT,
            )

        photo = Photo(
            id=photo_id,
            inspection_id=insp.id,
            capture_id=capture_id,
            view_code=vc,
            area_label=clean_area,
            storage_key=full_key,
            thumb_key=thumb_key,
            digest=processed.digest,
            width=processed.width,
            height=processed.height,
            byte_count=len(processed.full_bytes),
            thumb_byte_count=len(processed.thumb_bytes),
            state="READY",
            received_at=received_at,
        )
        db.add(photo)
        insp.version += 1
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(full_key)
        storage.delete(thumb_key)
        raise

    return {
        "version": insp.version,
        "photo": _serialize_photo(insp.id, insp.room_snapshot, photo),
    }


@router.get("/inspections/{inspection_id}/photos/{photo_id}")
def get_photo(
    inspection_id: uuid.UUID,
    photo_id: uuid.UUID,
    size: str = Query(default="full"),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Response:
    insp, _ = _load_authorized_inspection(db, auth, inspection_id)
    photo = db.scalar(
        select(Photo).where(
            Photo.id == photo_id,
            Photo.inspection_id == insp.id,
            Photo.state == "READY",
        )
    )
    if photo is None:
        raise AppError("NOT_FOUND", "Photo not found.", status.HTTP_404_NOT_FOUND)
    key = photo.thumb_key if size == "thumb" else photo.storage_key
    try:
        data = get_storage().get_bytes(key)
    except FileNotFoundError as exc:
        raise AppError("NOT_FOUND", "Stored photo is unavailable.", status.HTTP_404_NOT_FOUND) from exc
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@router.delete("/inspections/{inspection_id}/photos/{photo_id}")
def delete_photo(
    inspection_id: uuid.UUID,
    photo_id: uuid.UUID,
    version: int = Query(...),
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    insp_meta, _ = _load_authorized_inspection(db, auth, inspection_id)
    insp = db.scalar(select(Inspection).where(Inspection.id == insp_meta.id).with_for_update())
    assert insp is not None
    if insp.state != "DRAFT" or insp.supervisor_id != auth.user.id:
        raise AppError("FORBIDDEN", "Cannot delete photo from this inspection.", status.HTTP_403_FORBIDDEN)
    if insp.version != version:
        raise AppError("VERSION_CONFLICT", "Reload draft before removing photo.", status.HTTP_409_CONFLICT)

    photo = db.scalar(
        select(Photo).where(
            Photo.id == photo_id,
            Photo.inspection_id == insp.id,
            Photo.state == "READY",
        )
    )
    if photo is None:
        raise AppError("NOT_FOUND", "Photo not found.", status.HTTP_404_NOT_FOUND)
    photo.state = "DELETED"
    insp.version += 1
    db.commit()
    return {"ok": True, "version": insp.version}


@router.post("/inspections/{inspection_id}/submit")
def submit_inspection_route(
    inspection_id: uuid.UUID,
    payload: InspectionSubmitRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    # Enforce active property membership before submission logic
    insp_meta, _ = _load_authorized_inspection(db, auth, inspection_id)
    receipt = submit_inspection(
        db,
        inspection_id=insp_meta.id,
        user=auth.user,
        version=payload.version,
        requested_outcome=payload.outcome,
        idempotency_key=idempotency_key,
    )
    return receipt

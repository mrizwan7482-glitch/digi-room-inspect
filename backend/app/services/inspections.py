from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import local_date_for, now_utc
from app.core.errors import AppError
from app.models import (
    Answer,
    IdempotencyKey,
    Inspection,
    Issue,
    Photo,
    Property,
    Room,
    Roster,
    Shift,
    User,
)
from app.services.audit import record_audit
from app.services.checklist import decide, passed_area_photo_requirements, required_photo_policy, validate_photo_views

MAX_NOTE_LENGTH = 500
MAX_REMARKS_LENGTH = 2000


def _request_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_receipt(db: Session, prop: Property, insp: Inspection) -> dict[str, Any]:
    answers = db.scalars(select(Answer).where(Answer.inspection_id == insp.id)).all()
    failed_items = sorted(a.item_key for a in answers if a.result == "FAIL")
    ready_photos = db.scalars(
        select(Photo).where(Photo.inspection_id == insp.id, Photo.state == "READY")
    ).all()
    return {
        "id": str(insp.id),
        "property_id": str(prop.id),
        "property_code": prop.code,
        "property_name": prop.name,
        "room_id": str(insp.room_id),
        "room_number": (insp.room_snapshot or {}).get("number", ""),
        "work_date": insp.work_date.isoformat(),
        "submitted_at": insp.submitted_at.isoformat() if insp.submitted_at else None,
        "supervisor": insp.supervisor_name,
        "state": insp.state,
        "outcome": insp.outcome,
        "failed_items": failed_items,
        "photo_count": len(ready_photos),
        "parent_id": str(insp.parent_id) if insp.parent_id else None,
        "reference": str(insp.id)[:8].upper(),
    }


def submit_inspection(
    db: Session,
    *,
    inspection_id: uuid.UUID,
    user: User,
    version: int,
    requested_outcome: str,
    idempotency_key: str | None,
) -> dict[str, Any]:
    if requested_outcome not in {"APPROVED", "REQUIRES_CORRECTION"}:
        raise AppError(
            "INVALID_OUTCOME",
            "Outcome must be APPROVED or REQUIRES_CORRECTION.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    req_hash = _request_hash(
        {
            "inspection_id": str(inspection_id),
            "version": version,
            "outcome": requested_outcome,
        }
    )

    if idempotency_key:
        existing_key = db.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user.id,
                IdempotencyKey.operation == "inspection.submit",
                IdempotencyKey.key == idempotency_key,
            )
        )
        if existing_key is not None:
            if existing_key.request_hash != req_hash:
                raise AppError(
                    "IDEMPOTENCY_CONFLICT",
                    "Idempotency-Key was already used with a different submission payload.",
                    status.HTTP_409_CONFLICT,
                )
            if existing_key.response_json is not None:
                return dict(existing_key.response_json)

    # First read inspection minimally to obtain parent IDs for consistent lock ordering
    meta = db.get(Inspection, inspection_id)
    if meta is None:
        raise AppError("NOT_FOUND", "Inspection not found.", status.HTTP_404_NOT_FOUND)

    # Consistent lock order: shift -> room -> roster -> inspection
    shift = db.scalar(select(Shift).where(Shift.id == meta.shift_id).with_for_update())
    room = db.scalar(select(Room).where(Room.id == meta.room_id).with_for_update())
    roster = db.scalar(select(Roster).where(Roster.id == meta.roster_id).with_for_update())
    insp = db.scalar(select(Inspection).where(Inspection.id == inspection_id).with_for_update())
    prop = db.get(Property, meta.property_id)

    if not (shift and room and roster and insp and prop):
        raise AppError("NOT_FOUND", "Inspection resources not found.", status.HTTP_404_NOT_FOUND)

    # Re-check if already submitted with matching idempotency key after acquiring lock
    if insp.state == "SUBMITTED":
        if idempotency_key:
            replay = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.user_id == user.id,
                    IdempotencyKey.operation == "inspection.submit",
                    IdempotencyKey.key == idempotency_key,
                )
            )
            if replay is not None and replay.request_hash == req_hash and replay.response_json:
                return dict(replay.response_json)
        raise AppError(
            "ALREADY_SUBMITTED",
            "This inspection has already been submitted.",
            status.HTTP_409_CONFLICT,
        )

    if insp.state != "DRAFT":
        raise AppError(
            "INVALID_STATE",
            f"Cannot submit an inspection in state {insp.state}.",
            status.HTTP_409_CONFLICT,
        )

    if insp.supervisor_id != user.id:
        raise AppError("FORBIDDEN", "Only the owning supervisor can submit this draft.", status.HTTP_403_FORBIDDEN)

    if shift.ended_at is not None:
        raise AppError(
            "SHIFT_CLOSED",
            "Your shift has been closed. Open a new shift to submit.",
            status.HTTP_409_CONFLICT,
        )

    if roster.excluded_at is not None:
        raise AppError(
            "ROOM_EXCLUDED",
            "This room was excluded from today's roster.",
            status.HTTP_409_CONFLICT,
        )

    if insp.version != version:
        raise AppError(
            "VERSION_CONFLICT",
            "This draft was updated elsewhere. Reload and review before submitting.",
            status.HTTP_409_CONFLICT,
            {"version": f"Expected {insp.version}, got {version}"},
        )

    now = now_utc()
    today_local = local_date_for(now, prop.timezone)
    if insp.work_date != today_local:
        raise AppError(
            "DAY_ROLLED_OVER",
            "Local midnight has passed since this draft started. Confirm moving it to today's roster.",
            status.HTTP_409_CONFLICT,
            {"work_date": f"Draft is for {insp.work_date.isoformat()}, today is {today_local.isoformat()}"},
        )

    # Validate checklist answers strictly
    snapshot_items = (insp.checklist_snapshot or {}).get("items", [])
    expected_map = {item["item_key"]: item for item in snapshot_items}
    saved_answers = db.scalars(select(Answer).where(Answer.inspection_id == insp.id)).all()
    answer_map: dict[str, Answer] = {}
    fields: dict[str, str] = {}

    for ans in saved_answers:
        if ans.item_key in answer_map:
            fields[ans.item_key] = "Duplicate answer recorded"
        elif ans.item_key not in expected_map:
            fields[ans.item_key] = "Unexpected checklist item"
        answer_map[ans.item_key] = ans

    ordered_results: list[str] = []
    for key, item in expected_map.items():
        ans = answer_map.get(key)
        if ans is None:
            fields[key] = "Choose a result"
            continue
        if ans.result not in {"PASS", "FAIL", "NA"}:
            fields[key] = "Invalid result"
            continue
        if ans.result == "NA" and not item.get("optional", False):
            fields[key] = "N/A is only allowed on optional checks"
            continue
        trimmed_note = (ans.note or "").strip()
        if ans.result == "FAIL" and not trimmed_note:
            fields[key] = "Add an actionable failure note"
            continue
        if ans.result == "NA" and not trimmed_note:
            fields[key] = "Add a reason for N/A"
            continue
        if len(trimmed_note) > MAX_NOTE_LENGTH:
            fields[key] = f"Note must be at most {MAX_NOTE_LENGTH} characters"
            continue
        ordered_results.append(ans.result)

    remarks = (insp.remarks or "").strip()
    if len(remarks) > MAX_REMARKS_LENGTH:
        fields["remarks"] = f"Remarks must be at most {MAX_REMARKS_LENGTH} characters"

    # Validate evidence photos
    photos = db.scalars(
        select(Photo).where(Photo.inspection_id == insp.id, Photo.state != "DELETED")
    ).all()
    pending_photos = [p for p in photos if p.state == "PENDING"]
    ready_photos = [p for p in photos if p.state == "READY"]
    if pending_photos:
        fields["photos"] = "Wait for all photo uploads to finish before submitting"
    else:
        features = (insp.room_snapshot or {}).get("features", {})
        room_type_code = (insp.room_snapshot or {}).get("room_type_code", "")
        snap_reqs = (insp.checklist_snapshot or {}).get("photo_policy", {}).get("requirements")
        base_reqs = snap_reqs if (insp.parent_id is not None and snap_reqs is not None) else required_photo_policy(features, room_type_code)["requirements"]
        has_fail = any(r == "FAIL" for r in ordered_results)
        if has_fail:
            answer_results = {key: answer_map[key].result for key in expected_map if key in answer_map}
            effective_reqs = passed_area_photo_requirements(snapshot_items, answer_results, base_reqs)
        else:
            effective_reqs = base_reqs
        missing_views = validate_photo_views(
            [p.view_code for p in ready_photos],
            features,
            room_type_code,
            has_fail=False,
            requirements=effective_reqs,
        )
        if missing_views:
            fields["photos"] = "; ".join(missing_views)

    if fields:
        raise AppError(
            "INSPECTION_INCOMPLETE",
            "Complete all required checklist items, notes, and photos before submitting.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            fields,
        )

    try:
        snap_reqs = (insp.checklist_snapshot or {}).get("photo_policy", {}).get("requirements")
        min_req = len(snap_reqs) if (insp.parent_id is not None and snap_reqs is not None) else 2
        computed_outcome = decide(
            ordered_results,
            len(ready_photos),
            min_required_photos=min_req,
        )
    except ValueError as exc:
        raise AppError(
            "INSPECTION_INCOMPLETE",
            str(exc),
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"checklist": str(exc)},
        ) from exc

    if requested_outcome != computed_outcome:
        raise AppError(
            "OUTCOME_MISMATCH",
            f"Submitted answers require outcome {computed_outcome}, not {requested_outcome}.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"outcome": f"Expected {computed_outcome}"},
        )

    # Finalize inspection atomically
    insp.state = "SUBMITTED"
    insp.outcome = computed_outcome
    insp.remarks = remarks or None
    insp.submitted_at = now
    insp.version += 1

    # Maintain room issue lifecycle
    open_issue = db.scalar(
        select(Issue)
        .where(
            Issue.property_id == prop.id,
            Issue.room_id == room.id,
            Issue.resolved_at.is_(None),
        )
        .with_for_update()
    )
    if computed_outcome == "REQUIRES_CORRECTION":
        if open_issue is None:
            open_issue = Issue(
                property_id=prop.id,
                room_id=room.id,
                opened_by_visit=insp.id,
                latest_failed_visit=insp.id,
                opened_at=now,
            )
            db.add(open_issue)
        else:
            open_issue.latest_failed_visit = insp.id
    elif open_issue is not None:
        open_issue.resolved_by_visit = insp.id
        open_issue.resolved_at = now

    db.flush()

    receipt = build_receipt(db, prop, insp)

    record_audit(
        db,
        actor=user,
        property_id=prop.id,
        action="inspection.submitted",
        entity_kind="inspection",
        entity_id=insp.id,
        details={
            "outcome": computed_outcome,
            "room_id": str(room.id),
            "work_date": insp.work_date.isoformat(),
            "photo_count": receipt["photo_count"],
            "failed_count": len(receipt["failed_items"]),
        },
    )

    if idempotency_key:
        idem = IdempotencyKey(
            user_id=user.id,
            operation="inspection.submit",
            key=idempotency_key,
            request_hash=req_hash,
            resource_id=insp.id,
            response_json=receipt,
            expires_at=now + timedelta(days=7),
        )
        db.add(idem)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idempotency_key:
            replay = db.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.user_id == user.id,
                    IdempotencyKey.operation == "inspection.submit",
                    IdempotencyKey.key == idempotency_key,
                )
            )
            if replay is not None and replay.request_hash == req_hash and replay.response_json:
                return dict(replay.response_json)
        raise AppError(
            "SUBMIT_CONFLICT",
            "Could not finalize inspection due to a concurrent update.",
            status.HTTP_409_CONFLICT,
        ) from exc

    return receipt

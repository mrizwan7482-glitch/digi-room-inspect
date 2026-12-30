from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.api.deps import (
    AuthContext,
    get_authorized_property,
    get_current_auth,
    require_admin,
    require_csrf,
    require_supervisor_csrf,
)
from app.core.clock import local_date_for, now_utc
from app.core.database import get_db
from app.core.errors import AppError
from app.models import (
    Answer,
    Assignment,
    AuditEvent,
    Delivery,
    Inspection,
    Issue,
    Property,
    Report,
    Roster,
    Shift,
)
from app.schemas import RosterBulkExcludeRequest, RosterUpdateRequest, ShiftCloseRequest
from app.services.audit import record_audit
from app.services.dashboard import (
    compute_recurring_issues,
    get_property_dashboard,
    natural_room_sort_key,
)
from app.services.reports import get_or_create_shift_report
from app.services.roster import ensure_roster_for_date

router = APIRouter(tags=["operations"])


@router.get("/dashboard")
def portfolio_dashboard(
    work_date: date | None = Query(default=None, alias="date"),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    if auth.user.role == "ADMIN":
        props = db.scalars(select(Property).where(Property.active.is_(True)).order_by(Property.name.asc())).all()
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

    items = []
    totals = {
        "due": 0,
        "inspected": 0,
        "approved": 0,
        "requires_correction": 0,
        "pending": 0,
        "excluded": 0,
        "submitted_visits": 0,
        "open_issues": 0,
    }
    for p in props:
        d = get_property_dashboard(db, p, work_date)
        target_date = date.fromisoformat(d["work_date"])
        # Attach selected date's daily report & email result for Admin overview
        last_rep = db.scalar(
            select(Report)
            .where(
                Report.property_id == p.id,
                Report.kind == "DAILY",
                Report.work_date == target_date,
            )
            .order_by(Report.revision.desc())
            .limit(1)
        )
        last_email_state = None
        if last_rep:
            last_del = db.scalar(
                select(Delivery)
                .where(Delivery.report_id == last_rep.id)
                .order_by(Delivery.created_at.desc())
                .limit(1)
            )
            last_email_state = last_del.state if last_del else None
        d["last_report_state"] = last_rep.state if last_rep else None
        d["last_email_state"] = last_email_state
        items.append(d)
        for k in totals:
            totals[k] += d[k]

    db.commit()
    due = totals["due"]
    insp = totals["inspected"]
    return {
        "totals": {
            **totals,
            "completion_pct": round((insp / due) * 100, 1) if due > 0 else None,
            "approval_rate_pct": round((totals["approved"] / insp) * 100, 1) if insp > 0 else None,
        },
        "properties": items,
    }


@router.get("/properties/{property_id}/dashboard")
def property_dashboard(
    property_id: uuid.UUID,
    work_date: date | None = Query(default=None, alias="date"),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    data = get_property_dashboard(db, prop, work_date)
    db.commit()
    return data


@router.get("/properties/{property_id}/roster")
def get_roster(
    property_id: uuid.UUID,
    work_date: date | None = Query(default=None, alias="date"),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    today = local_date_for(now_utc(), prop.timezone)
    target_date = work_date or today
    if target_date <= today and target_date >= prop.activated_date:
        rows = ensure_roster_for_date(db, prop, target_date)
    else:
        rows = list(
            db.scalars(
                select(Roster).where(Roster.property_id == prop.id, Roster.work_date == target_date)
            ).all()
        )
    db.commit()

    roster_ids = [r.id for r in rows]
    room_ids = [r.room_id for r in rows]

    latest_submitted: dict[uuid.UUID, Inspection] = {}
    active_drafts: dict[uuid.UUID, Inspection] = {}
    visit_counts: dict[uuid.UUID, int] = {}
    if roster_ids:
        all_ins = db.scalars(
            select(Inspection)
            .where(Inspection.roster_id.in_(roster_ids), Inspection.state.in_(["SUBMITTED", "DRAFT"]))
            .order_by(Inspection.submitted_at.desc().nulls_last(), Inspection.id.desc())
        ).all()
        for ins in all_ins:
            if ins.state == "DRAFT":
                active_drafts[ins.room_id] = ins
            elif ins.state == "SUBMITTED":
                visit_counts[ins.roster_id] = visit_counts.get(ins.roster_id, 0) + 1
                if ins.roster_id not in latest_submitted:
                    latest_submitted[ins.roster_id] = ins

    open_issues_by_room: dict[uuid.UUID, Issue] = {}
    if room_ids:
        for iss in db.scalars(
            select(Issue)
            .join(Inspection, Inspection.id == Issue.latest_failed_visit)
            .where(
                Issue.property_id == prop.id,
                Issue.room_id.in_(room_ids),
                Issue.resolved_at.is_(None),
                Inspection.work_date == target_date,
            )
        ).all():
            open_issues_by_room[iss.room_id] = iss

    items: list[dict[str, Any]] = []
    for r in rows:
        rs = r.room_snapshot or {}
        sub = latest_submitted.get(r.id)
        dr = active_drafts.get(r.room_id)
        iss = open_issues_by_room.get(r.room_id)
        room_status = "EXCLUDED" if r.excluded_at else (sub.outcome if sub else "PENDING")
        items.append(
            {
                "id": str(r.id),
                "property_id": str(r.property_id),
                "room_id": str(r.room_id),
                "work_date": r.work_date.isoformat(),
                "room_number": rs.get("number", ""),
                "wing": rs.get("wing") or None,
                "floor": rs.get("floor", ""),
                "room_type_code": rs.get("room_type_code", ""),
                "room_type_label": rs.get("room_type_label", ""),
                "features": rs.get("features", {}),
                "status": room_status,
                "excluded": r.excluded_at is not None,
                "exclusion_reason": r.exclusion_reason,
                "excluded_sub_rooms": rs.get("excluded_sub_rooms") or [],
                "access_note": r.access_note,
                "access_flagged_at": r.access_flagged_at.isoformat() if r.access_flagged_at else None,
                "submitted_visits_count": visit_counts.get(r.id, 0),
                "latest_inspection": (
                    {
                        "id": str(sub.id),
                        "outcome": sub.outcome,
                        "supervisor_name": sub.supervisor_name,
                        "submitted_at": sub.submitted_at.isoformat() if sub.submitted_at else None,
                    }
                    if sub
                    else None
                ),
                "active_draft": (
                    {
                        "id": str(dr.id),
                        "supervisor_id": str(dr.supervisor_id),
                        "supervisor_name": dr.supervisor_name,
                        "started_at": dr.started_at.isoformat(),
                        "is_mine": dr.supervisor_id == auth.user.id,
                    }
                    if dr
                    else None
                ),
                "open_issue": (
                    {
                        "id": str(iss.id),
                        "opened_at": iss.opened_at.isoformat(),
                        "latest_failed_visit": str(iss.latest_failed_visit),
                    }
                    if iss
                    else None
                ),
            }
        )

    items.sort(key=lambda x: natural_room_sort_key(x["floor"], x["room_number"], x.get("wing")))
    totals = get_property_dashboard(db, prop, target_date)
    return {"work_date": target_date.isoformat(), "totals": totals, "items": items}


@router.patch("/properties/{property_id}/roster/{roster_id}")
def update_roster(
    property_id: uuid.UUID,
    roster_id: uuid.UUID,
    payload: RosterUpdateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    row = db.scalar(
        select(Roster)
        .where(Roster.id == roster_id, Roster.property_id == prop.id)
        .with_for_update()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Roster entry not found.", status.HTTP_404_NOT_FOUND)

    now = now_utc()
    today = local_date_for(now, prop.timezone)
    if (
        row.work_date < today
        and (
            payload.exclude_sub_rooms
            or payload.restore_sub_rooms
            or payload.excluded is not None
        )
    ):
        raise AppError(
            "PAST_ROSTER_READONLY",
            "Past day exclusions cannot be modified.",
            status.HTTP_409_CONFLICT,
        )

    if payload.exclude_sub_rooms:
        reason = (payload.exclusion_reason or "").strip()
        if not reason:
            raise AppError(
                "REASON_REQUIRED",
                "Provide a reason when excluding rooms.",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                {"exclusion_reason": "Required"},
            )
        sub_exists = db.scalar(
            select(Inspection.id).where(
                Inspection.roster_id == row.id,
                Inspection.state == "SUBMITTED",
            ).limit(1)
        )
        if sub_exists is not None:
            raise AppError(
                "HAS_SUBMISSION",
                "Cannot exclude a room that already has a submitted visit for this day.",
                status.HTTP_409_CONFLICT,
            )
        draft_exists = db.scalar(
            select(Inspection.id).where(
                Inspection.roster_id == row.id,
                Inspection.state == "DRAFT",
            ).limit(1)
        )
        if draft_exists is not None:
            raise AppError(
                "HAS_DRAFT",
                "Discard or submit the active draft before excluding rooms.",
                status.HTTP_409_CONFLICT,
            )
        snap = dict(row.room_snapshot or {})
        features = dict(snap.get("features") or {})
        configured_subs = [str(s).strip() for s in (features.get("sub_rooms") or []) if str(s).strip()]
        existing_entries = list(snap.get("excluded_sub_rooms") or [])
        by_sub = {str(e["sub_room"]).upper(): dict(e) for e in existing_entries if isinstance(e, dict) and e.get("sub_room")}
        for sub_name in payload.exclude_sub_rooms:
            cleaned_sub = sub_name.strip()
            if cleaned_sub:
                by_sub[cleaned_sub.upper()] = {"sub_room": cleaned_sub, "reason": reason}
        updated_entries = list(by_sub.values())
        snap["excluded_sub_rooms"] = updated_entries
        row.room_snapshot = snap
        flag_modified(row, "room_snapshot")
        summary = ", ".join(f"{e['sub_room']} ({e['reason']})" for e in updated_entries)
        row.access_note = f"Partial exclude: {summary}"
        # If every sub-room in a multi-room flat is now excluded, exclude the whole flat
        if configured_subs and all(s.upper() in by_sub for s in configured_subs):
            row.excluded_at = now
            row.excluded_by = auth.user.id
            row.exclusion_reason = summary
        record_audit(
            db,
            actor=auth.user,
            property_id=prop.id,
            action="roster.sub_room_excluded",
            entity_kind="roster",
            entity_id=row.id,
            details={"sub_rooms": payload.exclude_sub_rooms, "reason": reason},
        )

    if payload.restore_sub_rooms:
        restore_set = {s.strip().upper() for s in payload.restore_sub_rooms if s and s.strip()}
        snap = dict(row.room_snapshot or {})
        existing_entries = list(snap.get("excluded_sub_rooms") or [])
        remaining = [
            e
            for e in existing_entries
            if isinstance(e, dict) and str(e.get("sub_room", "")).strip().upper() not in restore_set
        ]
        snap["excluded_sub_rooms"] = remaining
        row.room_snapshot = snap
        flag_modified(row, "room_snapshot")
        row.excluded_at = None
        row.excluded_by = None
        row.exclusion_reason = None
        if remaining:
            summary = ", ".join(f"{e['sub_room']} ({e['reason']})" for e in remaining)
            row.access_note = f"Partial exclude: {summary}"
        elif (row.access_note or "").startswith("Partial exclude:"):
            row.access_note = None
        record_audit(
            db,
            actor=auth.user,
            property_id=prop.id,
            action="roster.sub_room_restored",
            entity_kind="roster",
            entity_id=row.id,
            details={"restored_sub_rooms": payload.restore_sub_rooms},
        )

    if payload.excluded is not None:
        if payload.excluded:
            reason = (payload.exclusion_reason or "").strip()
            if not reason:
                raise AppError(
                    "REASON_REQUIRED",
                    "Provide a reason when excluding a room.",
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    {"exclusion_reason": "Required"},
                )
            # Only allow exclusion before any submitted visit that day and after releasing any draft
            sub_exists = db.scalar(
                select(Inspection.id).where(
                    Inspection.roster_id == row.id,
                    Inspection.state == "SUBMITTED",
                ).limit(1)
            )
            if sub_exists is not None:
                raise AppError(
                    "HAS_SUBMISSION",
                    "Cannot exclude a room that already has a submitted visit for this day.",
                    status.HTTP_409_CONFLICT,
                )
            draft_exists = db.scalar(
                select(Inspection.id).where(
                    Inspection.roster_id == row.id,
                    Inspection.state == "DRAFT",
                ).limit(1)
            )
            if draft_exists is not None:
                raise AppError(
                    "HAS_DRAFT",
                    "Release the active draft before excluding this room.",
                    status.HTTP_409_CONFLICT,
                )
            row.excluded_at = now
            row.excluded_by = auth.user.id
            row.exclusion_reason = reason
            action = "roster.excluded"
        else:
            row.excluded_at = None
            row.excluded_by = None
            row.exclusion_reason = None
            snap = dict(row.room_snapshot or {})
            if snap.pop("excluded_sub_rooms", None) is not None:
                row.room_snapshot = snap
                flag_modified(row, "room_snapshot")
                if (row.access_note or "").startswith("Partial exclude:"):
                    row.access_note = None
            action = "roster.restored"
        record_audit(
            db,
            actor=auth.user,
            property_id=prop.id,
            action=action,
            entity_kind="roster",
            entity_id=row.id,
            details={"reason": row.exclusion_reason, "work_date": row.work_date.isoformat()},
        )

    if payload.access_note is not None:
        note = payload.access_note.strip()
        row.access_note = note or None
        if note:
            row.access_flagged_at = now
            row.access_flagged_by = auth.user.id
            record_audit(
                db,
                actor=auth.user,
                property_id=prop.id,
                action="roster.access_flagged",
                entity_kind="roster",
                entity_id=row.id,
                details={"work_date": row.work_date.isoformat()},
            )

    if payload.clear_access_flag and auth.user.role == "ADMIN":
        row.access_flagged_at = None
        row.access_flagged_by = None

    db.commit()
    return {
        "id": str(row.id),
        "excluded": row.excluded_at is not None,
        "exclusion_reason": row.exclusion_reason,
        "access_note": row.access_note,
    }


@router.post("/properties/{property_id}/roster/bulk-exclude")
def bulk_exclude_roster(
    property_id: uuid.UUID,
    payload: RosterBulkExcludeRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    reason = payload.exclusion_reason.strip()
    if not reason:
        raise AppError(
            "REASON_REQUIRED",
            "Provide a reason when excluding rooms.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"exclusion_reason": "Required"},
        )

    sub_map: dict[uuid.UUID, list[str]] = {}
    for t in payload.targets:
        sub_map[t.roster_id] = [s.strip() for s in t.sub_rooms if s and s.strip()]
    for rid in payload.roster_ids:
        sub_map.setdefault(rid, [])

    if not sub_map:
        raise AppError(
            "INVALID_SELECTION",
            "Select at least one room to exclude.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    rows = db.scalars(
        select(Roster)
        .where(Roster.property_id == prop.id, Roster.id.in_(list(sub_map.keys())))
        .with_for_update()
    ).all()
    if not rows:
        raise AppError("NOT_FOUND", "No matching roster entries found.", status.HTTP_404_NOT_FOUND)

    row_ids = [r.id for r in rows]
    blocked_roster_ids = set(
        db.scalars(
            select(Inspection.roster_id).where(
                Inspection.roster_id.in_(row_ids),
                Inspection.state.in_(["SUBMITTED", "DRAFT"]),
            )
        ).all()
    )

    now = now_utc()
    today = local_date_for(now, prop.timezone)
    excluded_ids: list[str] = []
    skipped_count = 0
    for row in rows:
        if row.work_date < today or row.excluded_at is not None or row.id in blocked_roster_ids:
            skipped_count += 1
            continue
        subs = sub_map.get(row.id, [])
        if subs:
            snap = dict(row.room_snapshot or {})
            features = dict(snap.get("features") or {})
            configured_subs = [str(s).strip() for s in (features.get("sub_rooms") or []) if str(s).strip()]
            existing_entries = list(snap.get("excluded_sub_rooms") or [])
            by_sub = {
                str(e["sub_room"]).upper(): dict(e)
                for e in existing_entries
                if isinstance(e, dict) and e.get("sub_room")
            }
            for s in subs:
                by_sub[s.upper()] = {"sub_room": s, "reason": reason}
            updated_entries = list(by_sub.values())
            snap["excluded_sub_rooms"] = updated_entries
            row.room_snapshot = snap
            flag_modified(row, "room_snapshot")
            summary = ", ".join(f"{e['sub_room']} ({e['reason']})" for e in updated_entries)
            row.access_note = f"Partial exclude: {summary}"
            if configured_subs and all(cs.upper() in by_sub for cs in configured_subs):
                row.excluded_at = now
                row.excluded_by = auth.user.id
                row.exclusion_reason = summary
            record_audit(
                db,
                actor=auth.user,
                property_id=prop.id,
                action="roster.sub_room_excluded",
                entity_kind="roster",
                entity_id=row.id,
                details={"sub_rooms": subs, "reason": reason, "bulk": True},
            )
        else:
            row.excluded_at = now
            row.excluded_by = auth.user.id
            row.exclusion_reason = reason
            record_audit(
                db,
                actor=auth.user,
                property_id=prop.id,
                action="roster.excluded",
                entity_kind="roster",
                entity_id=row.id,
                details={"reason": reason, "work_date": row.work_date.isoformat(), "bulk": True},
            )
        excluded_ids.append(str(row.id))

    db.commit()
    return {
        "excluded_count": len(excluded_ids),
        "skipped_count": skipped_count,
        "excluded_ids": excluded_ids,
    }


@router.get("/properties/{property_id}/shifts")
def list_shifts(
    property_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    q = select(Shift).where(Shift.property_id == prop.id)
    if auth.user.role == "SUPERVISOR":
        q = q.where(Shift.supervisor_id == auth.user.id)
    shifts = db.scalars(q.order_by(Shift.started_at.desc()).limit(50)).all()
    items = []
    for s in shifts:
        visits_count = len(
            db.scalars(
                select(Inspection.id).where(
                    Inspection.shift_id == s.id, Inspection.state == "SUBMITTED"
                )
            ).all()
        )
        drafts_count = len(
            db.scalars(
                select(Inspection.id).where(
                    Inspection.shift_id == s.id, Inspection.state == "DRAFT"
                )
            ).all()
        )
        rep = db.scalar(
            select(Report)
            .where(Report.shift_id == s.id, Report.kind == "SHIFT")
            .order_by(Report.revision.desc())
            .limit(1)
        )
        items.append(
            {
                "id": str(s.id),
                "property_id": str(s.property_id),
                "supervisor_id": str(s.supervisor_id),
                "supervisor_name": s.supervisor_name_snapshot,
                "started_at": s.started_at.isoformat(),
                "ended_at": s.ended_at.isoformat() if s.ended_at else None,
                "close_reason": s.close_reason,
                "submitted_visits": visits_count,
                "open_drafts": drafts_count,
                "report": (
                    {"id": str(rep.id), "state": rep.state, "filename": rep.filename}
                    if rep
                    else None
                ),
            }
        )
    return {"items": items}


@router.post("/properties/{property_id}/shifts", status_code=status.HTTP_201_CREATED)
def start_shift(
    property_id: uuid.UUID,
    auth: AuthContext = Depends(require_supervisor_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    existing = db.scalar(
        select(Shift).where(Shift.supervisor_id == auth.user.id, Shift.ended_at.is_(None))
    )
    if existing is not None:
        if existing.property_id == prop.id:
            return {
                "shift": {
                    "id": str(existing.id),
                    "property_id": str(existing.property_id),
                    "started_at": existing.started_at.isoformat(),
                    "ended_at": None,
                }
            }
        other_prop = db.get(Property, existing.property_id)
        other_name = other_prop.name if other_prop else "another property"
        raise AppError(
            "SHIFT_ALREADY_OPEN",
            f"End your active shift at {other_name} before starting a shift at {prop.name}.",
            status.HTTP_409_CONFLICT,
            {"property_id": str(existing.property_id)},
        )

    shift = Shift(
        property_id=prop.id,
        supervisor_id=auth.user.id,
        supervisor_name_snapshot=auth.user.name,
        started_at=now_utc(),
    )
    db.add(shift)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError("SHIFT_ALREADY_OPEN", "You already have an open shift.", status.HTTP_409_CONFLICT) from exc

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="shift.started",
        entity_kind="shift",
        entity_id=shift.id,
    )
    db.commit()
    return {
        "shift": {
            "id": str(shift.id),
            "property_id": str(shift.property_id),
            "started_at": shift.started_at.isoformat(),
            "ended_at": None,
        }
    }


@router.post("/shifts/{shift_id}/close")
def close_shift(
    shift_id: uuid.UUID,
    payload: ShiftCloseRequest | None = None,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    shift = db.scalar(select(Shift).where(Shift.id == shift_id).with_for_update())
    if shift is None:
        raise AppError("NOT_FOUND", "Shift not found.", status.HTTP_404_NOT_FOUND)
    if auth.user.role == "SUPERVISOR" and shift.supervisor_id != auth.user.id:
        raise AppError("NOT_FOUND", "Shift not found.", status.HTTP_404_NOT_FOUND)
    prop = get_authorized_property(db, auth.user, shift.property_id)
    if shift.ended_at is not None:
        raise AppError("SHIFT_CLOSED", "This shift is already closed.", status.HTTP_409_CONFLICT)

    open_drafts = db.scalars(
        select(Inspection).where(Inspection.shift_id == shift.id, Inspection.state == "DRAFT")
    ).all()
    if open_drafts:
        raise AppError(
            "OPEN_DRAFTS",
            f"Submit or discard {len(open_drafts)} open draft(s) before ending your shift.",
            status.HTTP_409_CONFLICT,
            {"drafts": f"{len(open_drafts)} draft(s) remaining"},
        )

    shift.ended_at = now_utc()
    shift.close_reason = (payload.reason.strip() if payload and payload.reason else "Closed by user")
    report = get_or_create_shift_report(db, prop, shift, requested_by=auth.user.id)
    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="shift.closed",
        entity_kind="shift",
        entity_id=shift.id,
        details={"report_id": str(report.id), "reason": shift.close_reason},
    )
    db.commit()
    return {
        "shift": {
            "id": str(shift.id),
            "ended_at": shift.ended_at.isoformat(),
            "close_reason": shift.close_reason,
        },
        "report": {"id": str(report.id), "state": report.state, "filename": report.filename},
    }


@router.get("/properties/{property_id}/issues")
def list_issues(
    property_id: uuid.UUID,
    include_resolved: bool = Query(default=False),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    q = select(Issue).where(Issue.property_id == prop.id)
    if not include_resolved:
        q = q.where(Issue.resolved_at.is_(None))
    issues = db.scalars(q.order_by(Issue.opened_at.desc()).limit(100)).all()
    items = []
    for iss in issues:
        failed_visit = db.get(Inspection, iss.latest_failed_visit)
        failed_ans = (
            db.scalars(
                select(Answer).where(
                    Answer.inspection_id == iss.latest_failed_visit, Answer.result == "FAIL"
                )
            ).all()
            if failed_visit
            else []
        )
        items.append(
            {
                "id": str(iss.id),
                "property_id": str(iss.property_id),
                "room_id": str(iss.room_id),
                "room_number": (failed_visit.room_snapshot or {}).get("number", "") if failed_visit else "",
                "room_type_label": (failed_visit.room_snapshot or {}).get("room_type_label", "") if failed_visit else "",
                "opened_by_visit": str(iss.opened_by_visit),
                "latest_failed_visit": str(iss.latest_failed_visit),
                "resolved_by_visit": str(iss.resolved_by_visit) if iss.resolved_by_visit else None,
                "opened_at": iss.opened_at.isoformat(),
                "resolved_at": iss.resolved_at.isoformat() if iss.resolved_at else None,
                "supervisor_name": failed_visit.supervisor_name if failed_visit else "",
                "failed_items": [
                    {"item_key": a.item_key, "note": a.note} for a in failed_ans
                ],
            }
        )
    return {"items": items}


@router.get("/properties/{property_id}/recurring-issues")
def list_recurring_issues(
    property_id: uuid.UUID,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    return {"items": compute_recurring_issues(db, prop.id, date_from, date_to)}


@router.get("/audit-events")
def list_audit_events(
    property_id: uuid.UUID | None = Query(default=None),
    action: str | None = Query(default=None),
    actor: str | None = Query(default=None),
    occurred_from: datetime | None = Query(default=None),
    occurred_to: datetime | None = Query(default=None),
    limit: int = Query(default=80, ge=1, le=200),
    auth: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    q = select(AuditEvent)
    if property_id is not None:
        q = q.where(AuditEvent.property_id == property_id)
    if action and action.strip():
        q = q.where(AuditEvent.action.ilike(f"%{action.strip()}%"))
    if actor and actor.strip():
        q = q.where(AuditEvent.actor_label.ilike(f"%{actor.strip()}%"))
    if occurred_from is not None:
        start_dt = occurred_from if occurred_from.tzinfo else occurred_from.replace(tzinfo=UTC)
        q = q.where(AuditEvent.occurred_at >= start_dt)
    if occurred_to is not None:
        end_dt = occurred_to if occurred_to.tzinfo else occurred_to.replace(tzinfo=UTC)
        q = q.where(AuditEvent.occurred_at <= end_dt)
    events = db.scalars(q.order_by(AuditEvent.occurred_at.desc()).limit(limit)).all()
    return {
        "items": [
            {
                "id": str(e.id),
                "actor_label": e.actor_label,
                "property_id": str(e.property_id) if e.property_id else None,
                "action": e.action,
                "entity_kind": e.entity_kind,
                "entity_id": e.entity_id,
                "details": e.details_json,
                "occurred_at": e.occurred_at.isoformat(),
            }
            for e in events
        ]
    }

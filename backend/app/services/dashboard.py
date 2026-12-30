from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.clock import local_date_for, now_utc
from app.models import (
    Answer,
    Inspection,
    Issue,
    Property,
)
from app.services.roster import ensure_roster_for_date


def natural_room_sort_key(floor: str, number: str, wing: str | None = None) -> tuple:
    def _split(val: str) -> tuple:
        parts = re.split(r"(\d+)", str(val or ""))
        return tuple((0, int(p)) if p.isdigit() else (1, p.upper()) for p in parts if p)

    return (_split(wing or ""), _split(floor), _split(number))


def compute_property_totals(
    db: Session,
    property_id: uuid.UUID,
    work_date: date,
    *,
    cutoff_utc: datetime | None = None,
) -> dict[str, Any]:
    """Use the exact Section 9 LATERAL query starting from roster."""
    cutoff_filter = "AND i.submitted_at <= :cutoff_utc" if cutoff_utc is not None else ""
    sql = text(
        f"""
        WITH current_rooms AS (
            SELECT r.id, v.outcome
            FROM roster AS r
            LEFT JOIN LATERAL (
                SELECT i.outcome
                FROM inspections AS i
                WHERE i.roster_id = r.id
                  AND i.state = 'SUBMITTED'
                  {cutoff_filter}
                ORDER BY i.submitted_at DESC, i.id DESC
                LIMIT 1
            ) AS v ON TRUE
            WHERE r.property_id = :property_id
              AND r.work_date = :work_date
              AND r.excluded_at IS NULL
        )
        SELECT count(*) AS due,
               count(outcome) AS inspected,
               count(*) FILTER (WHERE outcome = 'APPROVED') AS approved,
               count(*) FILTER (WHERE outcome = 'REQUIRES_CORRECTION') AS correction,
               count(*) FILTER (WHERE outcome IS NULL) AS pending
        FROM current_rooms
        """
    )
    params: dict[str, Any] = {"property_id": property_id, "work_date": work_date}
    if cutoff_utc is not None:
        params["cutoff_utc"] = cutoff_utc
    row = db.execute(sql, params).mappings().one()

    excluded = db.scalar(
        text(
            """
            SELECT count(*)
            FROM roster AS r
            WHERE r.property_id = :property_id
              AND r.work_date = :work_date
              AND (
                r.excluded_at IS NOT NULL
                OR (
                  jsonb_typeof(r.room_snapshot->'excluded_sub_rooms') = 'array'
                  AND jsonb_array_length(r.room_snapshot->'excluded_sub_rooms') > 0
                )
              )
            """
        ),
        {"property_id": property_id, "work_date": work_date},
    ) or 0

    visit_q = select(func.count(Inspection.id)).where(
        Inspection.property_id == property_id,
        Inspection.work_date == work_date,
        Inspection.state == "SUBMITTED",
    )
    if cutoff_utc is not None:
        visit_q = visit_q.where(Inspection.submitted_at <= cutoff_utc)
    submitted_visits = db.scalar(visit_q) or 0

    # Open issues for the selected date (or up to cutoff_utc when building a report snapshot)
    if cutoff_utc is None:
        open_issues = db.scalar(
            select(func.count(Issue.id))
            .join(Inspection, Inspection.id == Issue.latest_failed_visit)
            .where(
                Issue.property_id == property_id,
                Issue.resolved_at.is_(None),
                Inspection.work_date == work_date,
            )
        ) or 0
    else:
        open_issues = db.scalar(
            select(func.count(Issue.id)).where(
                Issue.property_id == property_id,
                Issue.opened_at <= cutoff_utc,
                (Issue.resolved_at.is_(None)) | (Issue.resolved_at > cutoff_utc),
            )
        ) or 0

    due = int(row["due"])
    inspected = int(row["inspected"])
    approved = int(row["approved"])
    correction = int(row["correction"])
    pending = int(row["pending"])

    return {
        "due": due,
        "inspected": inspected,
        "approved": approved,
        "requires_correction": correction,
        "pending": pending,
        "excluded": int(excluded),
        "submitted_visits": int(submitted_visits),
        "open_issues": int(open_issues),
        "completion_pct": round((inspected / due) * 100, 1) if due > 0 else None,
        "approval_rate_pct": round((approved / inspected) * 100, 1) if inspected > 0 else None,
    }


def compute_recurring_issues(
    db: Session,
    property_id: uuid.UUID,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[dict[str, Any]]:
    """Count distinct affected room-days by stable failed item key and total failed visits."""
    q = (
        select(
            Answer.item_key,
            Inspection.room_id,
            Inspection.work_date,
            Inspection.room_snapshot,
            Inspection.checklist_snapshot,
            Inspection.id.label("inspection_id"),
            Inspection.submitted_at,
        )
        .join(Inspection, Inspection.id == Answer.inspection_id)
        .where(
            Inspection.property_id == property_id,
            Inspection.state == "SUBMITTED",
            Answer.result == "FAIL",
        )
    )
    if date_from is not None:
        q = q.where(Inspection.work_date >= date_from)
    if date_to is not None:
        q = q.where(Inspection.work_date <= date_to)

    rows = db.execute(q).mappings().all()

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        item_key = r["item_key"]
        room_id = str(r["room_id"])
        room_number = (r["room_snapshot"] or {}).get("number", "?")
        label = item_key
        for it in (r["checklist_snapshot"] or {}).get("items", []):
            if it.get("item_key") == item_key:
                label = it.get("label", item_key)
                break
        k = (room_id, item_key)
        entry = grouped.get(k)
        if entry is None:
            entry = {
                "room_id": room_id,
                "room_number": room_number,
                "item_key": item_key,
                "item_label": label,
                "room_days": set(),
                "failed_visits": set(),
                "latest_failed_at": r["submitted_at"],
            }
            grouped[k] = entry
        entry["room_days"].add((room_id, r["work_date"]))
        entry["failed_visits"].add(str(r["inspection_id"]))
        if r["submitted_at"] and (
            entry["latest_failed_at"] is None or r["submitted_at"] > entry["latest_failed_at"]
        ):
            entry["latest_failed_at"] = r["submitted_at"]

    result = [
        {
            "room_id": v["room_id"],
            "room_number": v["room_number"],
            "item_key": v["item_key"],
            "item_label": v["item_label"],
            "affected_room_days": len(v["room_days"]),
            "failed_visits": len(v["failed_visits"]),
            "latest_failed_at": v["latest_failed_at"].isoformat() if v["latest_failed_at"] else None,
        }
        for v in grouped.values()
    ]
    result.sort(key=lambda x: (-x["affected_room_days"], -x["failed_visits"], x["room_number"], x["item_key"]))
    return result


def get_property_dashboard(
    db: Session,
    prop: Property,
    work_date: date | None = None,
) -> dict[str, Any]:
    target_date = work_date or local_date_for(now_utc(), prop.timezone)
    today = local_date_for(now_utc(), prop.timezone)
    if target_date <= today and target_date >= prop.activated_date:
        ensure_roster_for_date(db, prop, target_date)
    totals = compute_property_totals(db, prop.id, target_date)
    return {
        "property_id": str(prop.id),
        "property_code": prop.code,
        "property_name": prop.name,
        "timezone": prop.timezone,
        "work_date": target_date.isoformat(),
        **totals,
    }

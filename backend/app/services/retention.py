from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import now_utc
from app.core.config import get_settings
from app.core.logging import get_logger
from app.models import (
    Delivery,
    Inspection,
    Issue,
    Photo,
    Property,
    Report,
)
from app.services.audit import record_audit
from app.services.storage import get_storage

logger = get_logger("retention")


def _daily_report_safely_archived(db: Session, prop: Property, work_date: Any) -> bool:
    """True only when a READY daily PDF exists (and email ACCEPTED if auto-mail is enabled)."""
    rep = db.scalar(
        select(Report)
        .where(
            Report.property_id == prop.id,
            Report.kind == "DAILY",
            Report.work_date == work_date,
            Report.state == "READY",
        )
        .order_by(Report.revision.desc())
        .limit(1)
    )
    if rep is None or not rep.storage_key:
        return False

    if prop.reports_enabled:
        accepted = db.scalar(
            select(Delivery.id).where(
                Delivery.report_id == rep.id,
                Delivery.state == "ACCEPTED",
            ).limit(1)
        )
        if accepted is None:
            return False

    return True


def _shift_report_ready_or_absent(db: Session, shift_id: uuid.UUID) -> bool:
    """Ensure no queued/generating shift PDF still needs these thumbnails."""
    pending = db.scalar(
        select(Report.id).where(
            Report.kind == "SHIFT",
            Report.shift_id == shift_id,
            Report.state.in_(["QUEUED", "GENERATING"]),
        ).limit(1)
    )
    return pending is None


def run_photo_retention_cleanup(
    db: Session,
    *,
    retention_days: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Delete raw JPEG files older than retention_days while keeping all PDFs intact.

    Safeguards before expiring photos on a SUBMITTED visit:
      1. Visit submitted_at is strictly older than retention_days.
      2. A READY DAILY PDF exists for that property & work_date.
      3. If property.reports_enabled is True, at least one email delivery is ACCEPTED.
      4. No SHIFT PDF for that visit's shift is still QUEUED or GENERATING.
      5. No unresolved Issue currently references this visit as its latest failed visit.
    Also removes abandoned photos on DISCARDED drafts older than draft_orphan_grace_hours.
    """
    settings = get_settings()
    days = settings.photo_retention_days if retention_days is None else retention_days
    if days <= 0:
        return {"skipped": True, "reason": "PHOTO_RETENTION_DAYS <= 0", "expired_photos": 0, "discarded_photos": 0, "bytes_freed": 0}

    now = now_utc()
    photo_cutoff = now - timedelta(days=days)
    draft_cutoff = now - timedelta(hours=settings.draft_orphan_grace_hours)
    storage = get_storage()

    # Cache per (property_id, work_date) daily-report safety checks
    daily_safe_cache: dict[tuple[uuid.UUID, Any], bool] = {}
    shift_safe_cache: dict[uuid.UUID, bool] = {}
    prop_cache: dict[uuid.UUID, Property | None] = {}

    open_issue_visits = set(
        db.scalars(
            select(Issue.latest_failed_visit).where(Issue.resolved_at.is_(None))
        ).all()
    )

    expired_photos = 0
    bytes_freed = 0
    skipped_unsafe = 0
    freed_by_prop: dict[uuid.UUID, int] = {}

    # 1. Submitted visits older than retention_days
    candidates = db.execute(
        select(Photo, Inspection)
        .join(Inspection, Inspection.id == Photo.inspection_id)
        .where(
            Photo.state == "READY",
            Inspection.state == "SUBMITTED",
            Inspection.submitted_at < photo_cutoff,
        )
        .order_by(Inspection.submitted_at.asc())
    ).all()

    for photo, insp in candidates:
        if insp.id in open_issue_visits:
            skipped_unsafe += 1
            continue

        if insp.property_id not in prop_cache:
            prop_cache[insp.property_id] = db.get(Property, insp.property_id)
        prop = prop_cache[insp.property_id]
        if prop is None:
            skipped_unsafe += 1
            continue

        dk = (prop.id, insp.work_date)
        if dk not in daily_safe_cache:
            daily_safe_cache[dk] = _daily_report_safely_archived(db, prop, insp.work_date)
        if not daily_safe_cache[dk]:
            skipped_unsafe += 1
            continue

        if insp.shift_id not in shift_safe_cache:
            shift_safe_cache[insp.shift_id] = _shift_report_ready_or_absent(db, insp.shift_id)
        if not shift_safe_cache[insp.shift_id]:
            skipped_unsafe += 1
            continue

        freed = int(photo.byte_count or 0) + int(photo.thumb_byte_count or 0)
        if not dry_run:
            storage.delete(photo.storage_key)
            storage.delete(photo.thumb_key)
            photo.state = "EXPIRED"
        expired_photos += 1
        bytes_freed += freed
        freed_by_prop[prop.id] = freed_by_prop.get(prop.id, 0) + 1

    # 2. Abandoned photos on DISCARDED drafts older than grace period
    discarded_photos = 0
    discarded_candidates = db.execute(
        select(Photo, Inspection)
        .join(Inspection, Inspection.id == Photo.inspection_id)
        .where(
            Photo.state.in_(["READY", "PENDING", "DELETED"]),
            Inspection.state == "DISCARDED",
            Inspection.discarded_at.is_not(None),
            Inspection.discarded_at < draft_cutoff,
        )
    ).all()
    for photo, _insp in discarded_candidates:
        freed = int(photo.byte_count or 0) + int(photo.thumb_byte_count or 0)
        if not dry_run:
            storage.delete(photo.storage_key)
            storage.delete(photo.thumb_key)
            photo.state = "EXPIRED"
        discarded_photos += 1
        bytes_freed += freed

    if not dry_run and (expired_photos > 0 or discarded_photos > 0):
        for prop_id, count in freed_by_prop.items():
            record_audit(
                db,
                actor_label="system-retention",
                property_id=prop_id,
                action="photos.retention_expired",
                entity_kind="property",
                entity_id=prop_id,
                details={"expired_photos": count, "retention_days": days},
            )
        db.commit()
        logger.info(
            "photo_retention_cleanup_completed",
            extra={
                "structured": {
                    "action": "retention_cleanup",
                    "expired_photos": expired_photos,
                    "discarded_photos": discarded_photos,
                    "bytes_freed": bytes_freed,
                }
            },
        )
    elif dry_run:
        db.rollback()

    return {
        "dry_run": dry_run,
        "retention_days": days,
        "expired_photos": expired_photos,
        "discarded_photos": discarded_photos,
        "skipped_unsafe": skipped_unsafe,
        "bytes_freed": bytes_freed,
    }

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    AuthContext,
    get_authorized_property,
    get_current_auth,
    require_admin_csrf,
    require_csrf,
)
from app.core.clock import local_date_for, now_utc
from app.core.database import get_db
from app.core.errors import AppError
from app.models import (
    Delivery,
    Property,
    Report,
    ReportRecipient,
    Shift,
    User,
)
from app.schemas import (
    ReportCreateRequest,
    ReportResendRequest,
    ReportSendToAdminsRequest,
)
from app.services.audit import record_audit
from app.services.email import EmailDeliveryError, OutboundEmail, build_message_id, send_email
from app.services.reports import (
    IncompletePhotoUploadError,
    MissingEvidenceFileError,
    PhotoExpiredError,
    enqueue_job,
    get_or_create_daily_report,
    get_or_create_shift_report,
    prepare_report_email_payload,
    render_daily_pdf_on_demand,
)
from app.services.storage import get_storage

router = APIRouter(tags=["reports"])


def _report_dict(db: Session, rep: Report, prop: Property | None = None) -> dict[str, Any]:
    deliveries = db.scalars(
        select(Delivery)
        .where(Delivery.report_id == rep.id)
        .order_by(Delivery.send_no.desc(), Delivery.created_at.desc())
    ).all()
    return {
        "id": str(rep.id),
        "property_id": str(rep.property_id),
        "property_code": prop.code if prop else None,
        "property_name": prop.name if prop else None,
        "kind": rep.kind,
        "work_date": rep.work_date.isoformat() if rep.work_date else None,
        "shift_id": str(rep.shift_id) if rep.shift_id else None,
        "revision": rep.revision,
        "state": rep.state,
        "filename": rep.filename,
        "byte_count": rep.byte_count,
        "generated_at": rep.generated_at.isoformat() if rep.generated_at else None,
        "revision_reason": rep.revision_reason,
        "last_error": rep.last_error,
        "deliveries": [
            {
                "id": str(d.id),
                "recipient_id": str(d.recipient_id),
                "address_snapshot": d.address_snapshot,
                "send_no": d.send_no,
                "state": d.state,
                "attachment_mode": d.attachment_mode,
                "message_id": d.message_id,
                "attempts": d.attempts,
                "accepted_at": d.accepted_at.isoformat() if d.accepted_at else None,
                "last_error": d.last_error,
                "reason": d.reason,
            }
            for d in deliveries
        ],
    }


def _check_report_access(db: Session, auth: AuthContext, report: Report) -> Property:
    prop = get_authorized_property(db, auth.user, report.property_id)
    if auth.user.role == "SUPERVISOR":
        if report.kind != "SHIFT" or report.shift_id is None:
            raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)
        shift = db.get(Shift, report.shift_id)
        if shift is None or shift.supervisor_id != auth.user.id:
            raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)
    return prop


@router.get("/properties/{property_id}/reports")
def list_reports(
    property_id: uuid.UUID,
    kind: str | None = Query(default=None),
    work_date: date | None = Query(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    q = select(Report).where(Report.property_id == prop.id)
    if auth.user.role == "SUPERVISOR":
        shift_ids = select(Shift.id).where(
            Shift.property_id == prop.id, Shift.supervisor_id == auth.user.id
        )
        q = q.where(Report.kind == "SHIFT", Report.shift_id.in_(shift_ids))
    elif kind:
        q = q.where(Report.kind == kind.upper())
    if work_date is not None:
        q = q.where(Report.work_date == work_date)
    rows = db.scalars(q.order_by(Report.created_at.desc()).limit(100)).all()
    return {"items": [_report_dict(db, r, prop) for r in rows]}


@router.post("/properties/{property_id}/reports", status_code=status.HTTP_202_ACCEPTED)
def create_report(
    property_id: uuid.UUID,
    payload: ReportCreateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict:
    prop = get_authorized_property(db, auth.user, property_id)
    if payload.kind == "DAILY":
        if auth.user.role != "ADMIN":
            raise AppError("FORBIDDEN", "Only administrators can generate daily reports.", status.HTTP_403_FORBIDDEN)
        if payload.work_date is None:
            raise AppError("INVALID_SCOPE", "work_date is required for DAILY reports.", status.HTTP_422_UNPROCESSABLE_ENTITY)
        rep = get_or_create_daily_report(
            db,
            prop,
            payload.work_date,
            requested_by=auth.user.id,
            force_new_revision=payload.force_new_revision,
            revision_reason=payload.revision_reason,
        )
    else:
        if payload.shift_id is None:
            raise AppError("INVALID_SCOPE", "shift_id is required for SHIFT reports.", status.HTTP_422_UNPROCESSABLE_ENTITY)
        shift = db.scalar(
            select(Shift).where(Shift.id == payload.shift_id, Shift.property_id == prop.id)
        )
        if shift is None:
            raise AppError("NOT_FOUND", "Shift not found.", status.HTTP_404_NOT_FOUND)
        if auth.user.role == "SUPERVISOR" and shift.supervisor_id != auth.user.id:
            raise AppError("NOT_FOUND", "Shift not found.", status.HTTP_404_NOT_FOUND)
        if shift.ended_at is None:
            raise AppError("SHIFT_OPEN", "Close the shift before generating its final PDF.", status.HTTP_409_CONFLICT)
        rep = get_or_create_shift_report(
            db,
            prop,
            shift,
            requested_by=auth.user.id,
            force_new_revision=payload.force_new_revision,
            revision_reason=payload.revision_reason,
        )

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="report.requested",
        entity_kind="report",
        entity_id=rep.id,
        details={"kind": rep.kind, "revision": rep.revision},
    )
    db.commit()
    return {"report": _report_dict(db, rep, prop)}


@router.get("/reports/{report_id}")
def get_report(
    report_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    rep = db.get(Report, report_id)
    if rep is None:
        raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)
    prop = _check_report_access(db, auth, rep)
    return {"report": _report_dict(db, rep, prop)}


@router.get("/reports/{report_id}/download")
def download_report(
    report_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Response:
    rep = db.get(Report, report_id)
    if rep is None:
        raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)
    prop = _check_report_access(db, auth, rep)
    if rep.state != "READY" or not rep.storage_key:
        raise AppError("REPORT_NOT_READY", "Report PDF is not ready yet.", status.HTTP_409_CONFLICT)
    try:
        data = get_storage().get_bytes(rep.storage_key)
    except FileNotFoundError as exc:
        raise AppError("NOT_FOUND", "Stored report PDF is unavailable.", status.HTTP_404_NOT_FOUND) from exc

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="report.downloaded",
        entity_kind="report",
        entity_id=rep.id,
    )
    db.commit()
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{rep.filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/properties/{property_id}/daily-pdf")
def download_daily_pdf_on_demand(
    property_id: uuid.UUID,
    work_date: date | None = Query(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Response:
    prop = get_authorized_property(db, auth.user, property_id)
    today_local = local_date_for(now_utc(), prop.timezone)
    target_date = work_date or today_local
    oldest_allowed = today_local - timedelta(days=60)

    if target_date > today_local:
        raise AppError(
            "INVALID_SCOPE",
            "Cannot download a report for a future date.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if target_date < oldest_allowed:
        raise AppError(
            "DATE_OUT_OF_RANGE",
            "On-demand PDF downloads are available for the last 60 days only.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    try:
        pdf_bytes, filename = render_daily_pdf_on_demand(db, prop, target_date)
    except PhotoExpiredError as exc:
        raise AppError(
            "PHOTO_EXPIRED",
            str(exc),
            status.HTTP_409_CONFLICT,
        ) from exc
    except IncompletePhotoUploadError as exc:
        raise AppError(
            "PHOTO_UPLOAD_INCOMPLETE",
            str(exc),
            status.HTTP_409_CONFLICT,
        ) from exc
    except MissingEvidenceFileError as exc:
        raise AppError(
            "EVIDENCE_FILE_MISSING",
            "One or more evidence photo files are missing from storage.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from exc

    record_audit(
        db,
        actor=auth.user,
        property_id=prop.id,
        action="report.downloaded",
        entity_kind="property",
        entity_id=prop.id,
        details={
            "scope": "on_demand_daily",
            "work_date": target_date.isoformat(),
            "filename": filename,
        },
    )
    db.commit()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/reports/{report_id}/resend", status_code=status.HTTP_202_ACCEPTED)
def resend_report(
    report_id: uuid.UUID,
    payload: ReportResendRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    rep = db.get(Report, report_id)
    if rep is None:
        raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)
    if rep.kind != "DAILY":
        raise AppError("INVALID_KIND", "Only daily reports are emailed.", status.HTTP_422_UNPROCESSABLE_ENTITY)
    if rep.state != "READY":
        raise AppError("REPORT_NOT_READY", "Wait until the PDF is ready before sending.", status.HTTP_409_CONFLICT)

    q = (
        select(ReportRecipient, User)
        .join(User, User.id == ReportRecipient.admin_user_id)
        .where(
            ReportRecipient.property_id == rep.property_id,
            ReportRecipient.enabled.is_(True),
            User.active.is_(True),
            User.role == "ADMIN",
            User.verified_at.is_not(None),
        )
    )
    if payload.recipient_user_ids:
        q = q.where(User.id.in_(payload.recipient_user_ids))
    rows = db.execute(q).all()
    if not rows:
        raise AppError("NO_RECIPIENTS", "No active verified recipients selected for this property.", status.HTTP_422_UNPROCESSABLE_ENTITY)

    queued = []
    for rec, user in rows:
        max_send = db.scalar(
            select(func.max(Delivery.send_no)).where(
                Delivery.report_id == rep.id, Delivery.recipient_id == rec.id
            )
        ) or 0
        delivery = Delivery(
            report_id=rep.id,
            recipient_id=rec.id,
            address_snapshot=user.email,
            send_no=max_send + 1,
            reason=payload.reason.strip(),
            state="QUEUED",
            message_id=build_message_id(),
            attempts=0,
        )
        db.add(delivery)
        db.flush()
        enqueue_job(
            db,
            kind="SEND_DELIVERY",
            dedupe_key=f"delivery:{delivery.id}",
            payload={"delivery_id": str(delivery.id)},
        )
        queued.append(str(delivery.id))

    record_audit(
        db,
        actor=auth.user,
        property_id=rep.property_id,
        action="report.resend_requested",
        entity_kind="report",
        entity_id=rep.id,
        details={"reason": payload.reason.strip(), "count": len(queued)},
    )
    db.commit()
    return {"ok": True, "delivery_ids": queued}


@router.post("/reports/{report_id}/send-to-admins")
def send_report_to_admins(
    report_id: uuid.UUID,
    payload: ReportSendToAdminsRequest,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    rep = db.get(Report, report_id)
    if rep is None:
        raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)
    if rep.state != "READY":
        raise AppError(
            "REPORT_NOT_READY",
            "Wait until the PDF is ready before sending.",
            status.HTTP_409_CONFLICT,
        )
    prop = db.get(Property, rep.property_id)
    if prop is None:
        raise AppError("NOT_FOUND", "Property not found.", status.HTTP_404_NOT_FOUND)

    unique_ids = list(dict.fromkeys(payload.recipient_user_ids))
    admins = db.scalars(
        select(User).where(
            User.id.in_(unique_ids),
            User.role == "ADMIN",
            User.active.is_(True),
        )
    ).all()
    if len(admins) != len(unique_ids):
        raise AppError(
            "INVALID_RECIPIENT",
            "Selected recipients must be active Admin accounts.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    unverified = [a.email for a in admins if a.verified_at is None]
    if unverified:
        raise AppError(
            "RECIPIENT_UNVERIFIED",
            f"Verify email in Users before sending reports to: {', '.join(unverified)}.",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    note = (payload.note or "").strip() or None
    subject, text_body, html_body, attachment_bytes, attachment_filename, attachment_mode = (
        prepare_report_email_payload(rep, prop, note=note)
    )

    sent_emails: list[str] = []
    failed: list[dict[str, str]] = []
    for admin_user in admins:
        msg_id = build_message_id()
        try:
            send_email(
                OutboundEmail(
                    to_address=admin_user.email,
                    subject=subject,
                    text_body=text_body,
                    html_body=html_body,
                    attachment_bytes=attachment_bytes,
                    attachment_filename=attachment_filename,
                    message_id=msg_id,
                )
            )
            sent_emails.append(admin_user.email)
            record_audit(
                db,
                actor=auth.user,
                property_id=prop.id,
                action="report.sent_manually",
                entity_kind="report",
                entity_id=rep.id,
                details={
                    "recipient_email": admin_user.email,
                    "attachment_mode": attachment_mode,
                    "message_id": msg_id,
                    "note": note,
                },
            )
        except EmailDeliveryError as exc:
            failed.append({"email": admin_user.email, "error": str(exc)})

    db.commit()
    if failed and not sent_emails:
        raise AppError(
            "SMTP_ERROR",
            f"Could not send report email: {failed[0]['error']}",
            status.HTTP_502_BAD_GATEWAY,
        )
    return {
        "ok": True,
        "sent_to": sent_emails,
        "failed": failed,
        "attachment_mode": attachment_mode,
    }


@router.post("/reports/{report_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_report(
    report_id: uuid.UUID,
    auth: AuthContext = Depends(require_admin_csrf),
    db: Session = Depends(get_db),
) -> dict:
    rep = db.get(Report, report_id)
    if rep is None:
        raise AppError("NOT_FOUND", "Report not found.", status.HTTP_404_NOT_FOUND)

    retried = 0
    if rep.state == "FAILED":
        rep.state = "QUEUED"
        rep.last_error = None
        enqueue_job(
            db,
            kind="BUILD_REPORT",
            dedupe_key=f"retry-build:{rep.id}:{uuid.uuid4().hex[:8]}",
            payload={"report_id": str(rep.id)},
        )
        retried += 1
    else:
        failed_dels = db.scalars(
            select(Delivery).where(Delivery.report_id == rep.id, Delivery.state == "FAILED")
        ).all()
        for d in failed_dels:
            d.state = "QUEUED"
            d.last_error = None
            enqueue_job(
                db,
                kind="SEND_DELIVERY",
                dedupe_key=f"retry-del:{d.id}:{uuid.uuid4().hex[:8]}",
                payload={"delivery_id": str(d.id)},
            )
            retried += 1

    record_audit(
        db,
        actor=auth.user,
        property_id=rep.property_id,
        action="report.retried",
        entity_kind="report",
        entity_id=rep.id,
        details={"retried_count": retried},
    )
    db.commit()
    return {"ok": True, "retried": retried}

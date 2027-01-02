from __future__ import annotations

import base64
import contextlib
import threading
import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

try:
    import fcntl
except ImportError:  # Windows dev/test environment
    fcntl = None  # type: ignore[assignment]

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.clock import local_date_for, local_datetime_utc, local_day_bounds_utc, now_utc
from app.core.config import get_settings
from app.core.logging import get_logger
from app.models import (
    Annotation,
    Answer,
    DailyDispatch,
    Delivery,
    Inspection,
    Issue,
    Job,
    Photo,
    Property,
    Report,
    ReportRecipient,
    Roster,
    Shift,
    User,
)
from app.services.checklist import (
    assign_photo_sequence_labels,
    format_photo_area_type,
    format_photo_location_label,
    format_room_sub_rooms,
    resolve_photo_outcome,
)
from app.services.dashboard import compute_property_totals, natural_room_sort_key
from app.services.email import (
    EmailDeliveryError,
    OutboundEmail,
    build_message_id,
    estimate_encoded_size,
    send_email,
)
from app.services.roster import ensure_roster_for_date
from app.services.storage import get_storage

logger = get_logger("reports")

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)

RETRY_DELAYS_MINUTES = [1, 5, 15, 60]
_PDF_RENDER_LOCK = threading.Lock()


class ReportEvidenceError(RuntimeError):
    """Base error for missing or unusable inspection evidence photos."""


class PhotoExpiredError(ReportEvidenceError):
    """Evidence photo was deleted after retention cleanup (Photo.state == 'EXPIRED')."""


class IncompletePhotoUploadError(ReportEvidenceError):
    """Evidence photo upload never completed (Photo.state == 'PENDING')."""


class MissingEvidenceFileError(ReportEvidenceError):
    """READY photo record has no matching object in private storage."""

    def __init__(self, photo_id: str, visit_reference: str) -> None:
        self.photo_id = photo_id
        self.visit_reference = visit_reference
        super().__init__(f"Missing evidence photo {photo_id} for visit {visit_reference}")


@contextlib.contextmanager
def _chromium_render_lock() -> Iterator[None]:
    """Serialize Chromium PDF launches across threads and POSIX processes sharing storage."""
    with _PDF_RENDER_LOCK:
        if fcntl is None:
            yield
            return
        lock_dir = Path(get_settings().local_storage_root)
        lock_dir.mkdir(parents=True, exist_ok=True)
        with open(lock_dir / ".chromium_render.lock", "a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _fmt_local(dt: datetime | None, tz_name: str) -> str:
    if dt is None:
        return ""
    tz = ZoneInfo(tz_name)
    return dt.astimezone(tz).strftime("%d/%m/%Y %I:%M %p")


def _fmt_display_date(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def build_report_filename(prop: Property, kind: str, scope_label: str, revision: int) -> str:
    clean = scope_label.replace(" ", "_").replace(":", "")
    suffix = f"_{revision}" if revision > 1 else ""
    return f"{prop.code}_{clean}_{kind.lower()}{suffix}.pdf"


def enqueue_job(
    db: Session,
    *,
    kind: str,
    dedupe_key: str,
    payload: dict[str, Any],
    run_at: datetime | None = None,
) -> Job | None:
    when = run_at or now_utc()
    stmt = (
        pg_insert(Job)
        .values(
            id=uuid.uuid4(),
            kind=kind,
            dedupe_key=dedupe_key,
            payload=payload,
            state="QUEUED",
            run_at=when,
            attempts=0,
            max_attempts=5,
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
        .returning(Job.id)
    )
    job_id = db.execute(stmt).scalar_one_or_none()
    if job_id is None:
        return None
    db.flush()
    return db.get(Job, job_id)


def get_or_create_daily_report(
    db: Session,
    prop: Property,
    work_date: date,
    *,
    requested_by: uuid.UUID | None = None,
    force_new_revision: bool = False,
    revision_reason: str | None = None,
) -> Report:
    latest = db.scalar(
        select(Report)
        .where(
            Report.property_id == prop.id,
            Report.kind == "DAILY",
            Report.work_date == work_date,
        )
        .order_by(Report.revision.desc())
        .limit(1)
    )
    if latest is not None and not force_new_revision:
        if latest.state == "FAILED":
            latest.state = "QUEUED"
            latest.last_error = None
            enqueue_job(
                db,
                kind="BUILD_REPORT",
                dedupe_key=f"daily:{prop.id}:{work_date.isoformat()}:{latest.revision}:retry:{uuid.uuid4().hex[:8]}",
                payload={"report_id": str(latest.id)},
            )
            db.flush()
        return latest

    next_rev = (latest.revision + 1) if latest else 1
    filename = build_report_filename(prop, "DAILY", work_date.isoformat(), next_rev)
    rep = Report(
        property_id=prop.id,
        kind="DAILY",
        work_date=work_date,
        revision=next_rev,
        state="QUEUED",
        filename=filename,
        revision_reason=revision_reason,
        requested_by=requested_by,
    )
    db.add(rep)
    db.flush()

    enqueue_job(
        db,
        kind="BUILD_REPORT",
        dedupe_key=f"daily:{prop.id}:{work_date.isoformat()}:{next_rev}",
        payload={"report_id": str(rep.id)},
    )
    return rep


def get_or_create_shift_report(
    db: Session,
    prop: Property,
    shift: Shift,
    *,
    requested_by: uuid.UUID | None = None,
    force_new_revision: bool = False,
    revision_reason: str | None = None,
) -> Report:
    latest = db.scalar(
        select(Report)
        .where(
            Report.property_id == prop.id,
            Report.kind == "SHIFT",
            Report.shift_id == shift.id,
        )
        .order_by(Report.revision.desc())
        .limit(1)
    )
    if latest is not None and not force_new_revision:
        if latest.state == "FAILED":
            latest.state = "QUEUED"
            latest.last_error = None
            enqueue_job(
                db,
                kind="BUILD_REPORT",
                dedupe_key=f"shift:{shift.id}:{latest.revision}:retry:{uuid.uuid4().hex[:8]}",
                payload={"report_id": str(latest.id)},
            )
            db.flush()
        return latest

    next_rev = (latest.revision + 1) if latest else 1
    label = f"shift_{str(shift.id)[:8]}"
    filename = build_report_filename(prop, "SHIFT", label, next_rev)
    rep = Report(
        property_id=prop.id,
        kind="SHIFT",
        shift_id=shift.id,
        revision=next_rev,
        state="QUEUED",
        filename=filename,
        revision_reason=revision_reason,
        requested_by=requested_by,
    )
    db.add(rep)
    db.flush()

    enqueue_job(
        db,
        kind="BUILD_REPORT",
        dedupe_key=f"shift:{shift.id}:{next_rev}",
        payload={"report_id": str(rep.id)},
    )
    return rep


def _daily_included_inspection_filters(
    property_id: uuid.UUID,
    work_date: date,
    cutoff_utc: datetime,
) -> tuple[Any, ...]:
    """Return SQLAlchemy filters matching submitted visits included in a daily PDF."""
    return (
        Inspection.property_id == property_id,
        Inspection.work_date == work_date,
        Inspection.state == "SUBMITTED",
        Inspection.submitted_at <= cutoff_utc,
    )


def build_report_snapshot(db: Session, report: Report) -> dict[str, Any]:
    prop = db.get(Property, report.property_id)
    if prop is None:
        raise RuntimeError(f"Property {report.property_id} missing for report {report.id}")

    now = now_utc()
    if report.kind == "DAILY":
        assert report.work_date is not None
        work_date = report.work_date
        _, cutoff_utc = local_day_bounds_utc(work_date, prop.timezone)
        if work_date == local_date_for(now, prop.timezone):
            ensure_roster_for_date(db, prop, work_date)
        roster_rows = db.scalars(
            select(Roster).where(
                Roster.property_id == prop.id,
                Roster.work_date == work_date,
            )
        ).all()
        if not roster_rows:
            # Ensure once more from active rooms/versions if day wasn't created yet
            roster_rows = ensure_roster_for_date(db, prop, work_date)
        visits = db.scalars(
            select(Inspection)
            .where(*_daily_included_inspection_filters(prop.id, work_date, cutoff_utc))
            .order_by(Inspection.submitted_at.asc(), Inspection.id.asc())
        ).all()
        totals = compute_property_totals(db, prop.id, work_date, cutoff_utc=cutoff_utc)
        scope_label = _fmt_display_date(work_date)
    else:
        assert report.shift_id is not None
        shift = db.get(Shift, report.shift_id)
        if shift is None:
            raise RuntimeError(f"Shift {report.shift_id} missing for report {report.id}")
        cutoff_utc = shift.ended_at or now
        visits = db.scalars(
            select(Inspection)
            .where(
                Inspection.shift_id == shift.id,
                Inspection.state == "SUBMITTED",
            )
            .order_by(Inspection.submitted_at.asc(), Inspection.id.asc())
        ).all()
        roster_rows = []
        distinct_rooms: dict[uuid.UUID, Inspection] = {}
        for v in visits:
            distinct_rooms[v.room_id] = v
        approved = sum(1 for v in distinct_rooms.values() if v.outcome == "APPROVED")
        correction = sum(
            1 for v in distinct_rooms.values() if v.outcome == "REQUIRES_CORRECTION"
        )
        open_issues_count = (
            db.scalar(
                select(func.count(Issue.id)).where(
                    Issue.property_id == prop.id,
                    Issue.opened_at <= cutoff_utc,
                    (Issue.resolved_at.is_(None)) | (Issue.resolved_at > cutoff_utc),
                )
            )
            or 0
        )
        totals = {
            "distinct_rooms": len(distinct_rooms),
            "due": len(distinct_rooms),
            "inspected": len(distinct_rooms),
            "approved": approved,
            "requires_correction": correction,
            "pending": 0,
            "excluded": 0,
            "submitted_visits": len(visits),
            "open_issues": int(open_issues_count),
        }
        start_s = _fmt_local(shift.started_at, prop.timezone)
        end_s = _fmt_local(shift.ended_at, prop.timezone) if shift.ended_at else "open"
        scope_label = f"{start_s} to {end_s}"

    # Preload answers, photos, annotations for all visits in scope
    visit_ids = [v.id for v in visits]
    answers_by_visit: dict[uuid.UUID, list[Answer]] = {vid: [] for vid in visit_ids}
    photos_by_visit: dict[uuid.UUID, list[Photo]] = {vid: [] for vid in visit_ids}
    ann_by_visit: dict[uuid.UUID, list[Annotation]] = {vid: [] for vid in visit_ids}
    if visit_ids:
        for ans in db.scalars(select(Answer).where(Answer.inspection_id.in_(visit_ids))).all():
            answers_by_visit[ans.inspection_id].append(ans)
        for p in db.scalars(
            select(Photo)
            .where(Photo.inspection_id.in_(visit_ids), Photo.state == "READY")
            .order_by(Photo.received_at.asc(), Photo.id.asc())
        ).all():
            photos_by_visit[p.inspection_id].append(p)
        for ann in db.scalars(
            select(Annotation)
            .where(Annotation.inspection_id.in_(visit_ids), Annotation.created_at <= cutoff_utc)
            .order_by(Annotation.created_at.asc())
        ).all():
            ann_by_visit[ann.inspection_id].append(ann)

    # Index visits by room
    visits_by_room: dict[uuid.UUID, list[Inspection]] = {}
    for v in visits:
        visits_by_room.setdefault(v.room_id, []).append(v)

    excluded_user_ids = {r.excluded_by for r in roster_rows if r.excluded_by}
    user_map = (
        {
            u.id: u.name
            for u in db.scalars(select(User).where(User.id.in_(excluded_user_ids))).all()
        }
        if excluded_user_ids
        else {}
    )

    rooms_summary: list[dict[str, Any]] = []
    pending_rooms: list[str] = []
    excluded_rooms: list[dict[str, Any]] = []

    if report.kind == "DAILY":
        for r in roster_rows:
            rs = r.room_snapshot or {}
            num = str(rs.get("number", ""))
            sub_rooms = format_room_sub_rooms(rs)
            wing = rs.get("wing") or None
            floor = str(rs.get("floor", ""))
            rt_label = str(rs.get("room_type_label", ""))
            r_visits = visits_by_room.get(r.room_id, [])
            if r.excluded_at is not None:
                ex_by = user_map.get(r.excluded_by, "") if r.excluded_by else ""
                excluded_rooms.append(
                    {
                        "number": num,
                        "sub_rooms": sub_rooms,
                        "wing": wing,
                        "floor": floor,
                        "reason": r.exclusion_reason,
                        "excluded_by": ex_by,
                    }
                )
                rooms_summary.append(
                    {
                        "number": num,
                        "sub_rooms": sub_rooms,
                        "wing": wing,
                        "floor": floor,
                        "room_type_label": rt_label,
                        "status": "EXCLUDED",
                        "supervisor": None,
                        "submitted_at_local": None,
                        "failed_count": None,
                        "recheck_count": 0,
                        "short_note": r.exclusion_reason or "Excluded",
                    }
                )
            elif r_visits:
                latest = r_visits[-1]
                ans_list = answers_by_visit[latest.id]
                failed = [a for a in ans_list if a.result == "FAIL"]
                short_note = (
                    (failed[0].note or "")[:120]
                    if failed
                    else (latest.remarks or "")[:120]
                )
                rooms_summary.append(
                    {
                        "number": num,
                        "sub_rooms": sub_rooms,
                        "wing": wing,
                        "floor": floor,
                        "room_type_label": rt_label,
                        "status": latest.outcome,
                        "supervisor": latest.supervisor_name,
                        "submitted_at_local": _fmt_local(latest.submitted_at, prop.timezone),
                        "failed_count": len(failed),
                        "recheck_count": len(r_visits),
                        "short_note": short_note,
                        "latest_visit_id": str(latest.id),
                    }
                )
            else:
                pending_rooms.append(f"{num} ({', '.join(sub_rooms)})" if sub_rooms else num)
                rooms_summary.append(
                    {
                        "number": num,
                        "sub_rooms": sub_rooms,
                        "wing": wing,
                        "floor": floor,
                        "room_type_label": rt_label,
                        "status": "PENDING",
                        "supervisor": None,
                        "submitted_at_local": None,
                        "failed_count": None,
                        "recheck_count": 0,
                        "short_note": r.access_note or "",
                    }
                )
    else:
        for _room_id, r_visits in visits_by_room.items():
            latest = r_visits[-1]
            rs = latest.room_snapshot or {}
            sub_rooms = format_room_sub_rooms(rs)
            ans_list = answers_by_visit[latest.id]
            failed = [a for a in ans_list if a.result == "FAIL"]
            short_note = (failed[0].note or "")[:120] if failed else (latest.remarks or "")[:120]
            rooms_summary.append(
                {
                    "number": str(rs.get("number", "")),
                    "sub_rooms": sub_rooms,
                    "wing": rs.get("wing") or None,
                    "floor": str(rs.get("floor", "")),
                    "room_type_label": str(rs.get("room_type_label", "")),
                    "status": latest.outcome,
                    "supervisor": latest.supervisor_name,
                    "submitted_at_local": _fmt_local(latest.submitted_at, prop.timezone),
                    "failed_count": len(failed),
                    "recheck_count": len(r_visits),
                    "short_note": short_note,
                    "latest_visit_id": str(latest.id),
                }
            )

    rooms_summary.sort(key=lambda x: natural_room_sort_key(x["floor"], x["number"], x.get("wing")))
    pending_rooms.sort(key=lambda n: natural_room_sort_key("", n))
    excluded_rooms.sort(key=lambda x: natural_room_sort_key(x["floor"], x["number"], x.get("wing")))

    # Visit details
    visit_details: list[dict[str, Any]] = []
    supervisors = sorted({v.supervisor_name for v in visits})
    reinspections = sum(1 for v in visits if v.parent_id is not None)

    for v in visits:
        rs = v.room_snapshot or {}
        cs_items = {
            item["item_key"]: item for item in (v.checklist_snapshot or {}).get("items", [])
        }
        ans_map = {a.item_key: a for a in answers_by_visit[v.id]}
        ordered_answers = []
        for item in sorted(cs_items.values(), key=lambda i: i.get("order", 0)):
            ans = ans_map.get(item["item_key"])
            ordered_answers.append(
                {
                    "item_key": item["item_key"],
                    "group": item.get("group", ""),
                    "label": item.get("label", item["item_key"]),
                    "result": ans.result if ans else "—",
                    "note": ans.note if ans else None,
                }
            )
        photos_data = []
        for p in photos_by_visit[v.id]:
            p_outcome, p_defect_note = resolve_photo_outcome(
                v.checklist_snapshot,
                answers_by_visit[v.id],
                p.view_code,
                p.area_label,
            )
            photos_data.append(
                {
                    "id": str(p.id),
                    "view_code": p.view_code,
                    "area_label": p.area_label,
                    "area_type": format_photo_area_type(p.view_code, p.area_label),
                    "display_label": format_photo_location_label(rs, p.view_code, p.area_label),
                    "outcome_status": p_outcome,
                    "defect_note": p_defect_note,
                    "thumb_key": p.thumb_key,
                    "storage_key": p.storage_key,
                    "width": p.width,
                    "height": p.height,
                    "received_at_local": _fmt_local(p.received_at, prop.timezone),
                }
            )
        seq_labels = assign_photo_sequence_labels([str(pd["display_label"]) for pd in photos_data])
        for pd, lbl in zip(photos_data, seq_labels, strict=True):
            pd["display_label"] = lbl
        visit_details.append(
            {
                "id": str(v.id),
                "reference": str(v.id)[:8].upper(),
                "parent_reference": str(v.parent_id)[:8].upper() if v.parent_id else None,
                "room_number": str(rs.get("number", "")),
                "sub_rooms": format_room_sub_rooms(rs),
                "room_type_label": str(rs.get("room_type_label", "")),
                "supervisor": v.supervisor_name,
                "outcome": v.outcome,
                "submitted_at_local": _fmt_local(v.submitted_at, prop.timezone),
                "remarks": v.remarks,
                "answers": ordered_answers,
                "photos": photos_data,
                "annotations": [
                    {
                        "author_name": ann.author_name,
                        "body": ann.body,
                        "created_at_local": _fmt_local(ann.created_at, prop.timezone),
                    }
                    for ann in ann_by_visit[v.id]
                ],
            }
        )

    # Open issues at cutoff
    issues = db.scalars(
        select(Issue)
        .where(
            Issue.property_id == prop.id,
            Issue.opened_at <= cutoff_utc,
            (Issue.resolved_at.is_(None)) | (Issue.resolved_at > cutoff_utc),
        )
        .order_by(Issue.opened_at.asc())
    ).all()
    open_issues_snap: list[dict[str, Any]] = []
    for iss in issues:
        failed_visit = db.get(Inspection, iss.latest_failed_visit)
        if failed_visit is None:
            continue
        failed_ans = db.scalars(
            select(Answer).where(
                Answer.inspection_id == failed_visit.id, Answer.result == "FAIL"
            )
        ).all()
        failed_items_map = {
            it["item_key"]: it for it in (failed_visit.checklist_snapshot or {}).get("items", [])
        }
        age_hours = round(max(0.0, (cutoff_utc - iss.opened_at).total_seconds() / 3600.0), 1)
        open_issues_snap.append(
            {
                "room_number": (failed_visit.room_snapshot or {}).get("number", ""),
                "sub_rooms": format_room_sub_rooms(failed_visit.room_snapshot),
                "opened_at_local": _fmt_local(iss.opened_at, prop.timezone),
                "age_hours": age_hours,
                "supervisor": failed_visit.supervisor_name,
                "failed_notes": [
                    {
                        "item_key": a.item_key,
                        "group": failed_items_map.get(a.item_key, {}).get("group", ""),
                        "label": failed_items_map.get(a.item_key, {}).get("label", a.item_key),
                        "note": a.note or "",
                    }
                    for a in failed_ans
                ],
            }
        )

    return {
        "report_id": str(report.id),
        "kind": report.kind,
        "revision": report.revision,
        "revision_reason": report.revision_reason,
        "scope_label": scope_label,
        "work_date": report.work_date.isoformat() if report.work_date else None,
        "generated_at_local": _fmt_local(now, prop.timezone),
        "property": {
            "id": str(prop.id),
            "code": prop.code,
            "name": prop.name,
            "kind": prop.kind,
            "kind_label": (
                "Hotel"
                if prop.kind == "HOTEL"
                else "Hotel & Service Apartment"
                if prop.kind == "MIXED"
                else "Service Apartment"
            ),
            "timezone": prop.timezone,
        },
        "supervisors": supervisors,
        "totals": totals,
        "reinspections": reinspections,
        "rooms": rooms_summary,
        "pending_rooms": pending_rooms,
        "excluded_rooms": excluded_rooms,
        "visits": visit_details,
        "open_issues": open_issues_snap,
    }


def _render_html_to_pdf(html: str) -> bytes:
    """Render self-contained HTML to A4 PDF using Playwright Chromium with outbound blocked."""
    from playwright.sync_api import sync_playwright

    with _chromium_render_lock(), sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-dev-shm-usage"],
        )
        try:
            page = browser.new_page()

            def _route_handler(route: Any) -> None:
                url = route.request.url
                if url.startswith("data:") or url == "about:blank":
                    route.continue_()
                else:
                    route.abort()

            page.route("**/*", _route_handler)
            page.set_content(html, wait_until="load")
            page.evaluate(
                """async () => {
                    if (document.fonts && document.fonts.ready) {
                        await document.fonts.ready;
                    }
                    const imgs = Array.from(document.images);
                    await Promise.all(imgs.map(img => img.complete ? Promise.resolve() :
                        new Promise(res => { img.onload = res; img.onerror = res; })));
                }"""
            )
            pdf_bytes = page.pdf(format="A4", print_background=True)
            return pdf_bytes
        finally:
            browser.close()


def _build_report_render_context(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Load private evidence thumbnails and embed them as data URIs for template rendering."""
    storage = get_storage()
    settings = get_settings()

    render_ctx = dict(snapshot)
    visits_with_images: list[dict[str, Any]] = []
    for v in snapshot.get("visits", []):
        vc = dict(v)
        photos_embedded = []
        for p in v.get("photos", []):
            try:
                raw = storage.get_bytes(p["thumb_key"])
            except FileNotFoundError as exc:
                raise MissingEvidenceFileError(str(p["id"]), str(v["reference"])) from exc
            pc = dict(p)
            pc["data_b64"] = base64.b64encode(raw).decode("ascii")
            photos_embedded.append(pc)
        base_labels = [
            str(pc.get("display_label") or f"{v.get('room_number', '')} · {pc.get('view_code', '')}")
            for pc in photos_embedded
        ]
        for pc, lbl in zip(photos_embedded, assign_photo_sequence_labels(base_labels), strict=True):
            pc["display_label"] = lbl
        vc["photos"] = photos_embedded
        visits_with_images.append(vc)

    render_ctx["visits"] = visits_with_images
    render_ctx["title"] = f"{snapshot['property']['name']} — {snapshot['kind']} Report"
    render_ctx["app_report_url"] = (
        f"{settings.public_base_url.rstrip('/')}/admin/reports/{snapshot['report_id']}"
    )
    return render_ctx


def render_report_pdfs(snapshot: dict[str, Any]) -> tuple[bytes, bytes]:
    """Render full + summary PDFs for a persisted Report record."""
    render_ctx = _build_report_render_context(snapshot)

    full_html = jinja_env.get_template("report_pdf.html").render(**render_ctx)
    summary_html = jinja_env.get_template("report_summary_pdf.html").render(**render_ctx)

    full_pdf = _render_html_to_pdf(full_html)
    summary_pdf = _render_html_to_pdf(summary_html)
    return full_pdf, summary_pdf


def render_daily_pdf_on_demand(
    db: Session,
    prop: Property,
    work_date: date,
) -> tuple[bytes, str]:
    """Render a daily PDF in memory without creating Report rows or storing files on disk."""
    _, cutoff_utc = local_day_bounds_utc(work_date, prop.timezone)
    unavailable_states = set(
        db.scalars(
            select(Photo.state)
            .join(Inspection, Inspection.id == Photo.inspection_id)
            .where(
                *_daily_included_inspection_filters(prop.id, work_date, cutoff_utc),
                Photo.state.in_(["EXPIRED", "PENDING"]),
            )
        ).all()
    )
    if "EXPIRED" in unavailable_states:
        raise PhotoExpiredError(
            "Evidence photos for this date have expired after retention cleanup."
        )
    if "PENDING" in unavailable_states:
        raise IncompletePhotoUploadError(
            "One or more evidence photos for this date did not finish uploading."
        )

    transient_report = SimpleNamespace(
        id="ON-DEMAND",
        property_id=prop.id,
        kind="DAILY",
        work_date=work_date,
        revision=1,
        revision_reason=None,
    )
    snapshot = build_report_snapshot(db, transient_report)  # type: ignore[arg-type]
    render_ctx = _build_report_render_context(snapshot)
    full_html = jinja_env.get_template("report_pdf.html").render(**render_ctx)
    pdf_bytes = _render_html_to_pdf(full_html)
    filename = build_report_filename(prop, "DAILY", work_date.isoformat(), 1)
    return pdf_bytes, filename


def execute_build_report(db: Session, report_id: uuid.UUID) -> Report:
    report = db.get(Report, report_id)
    if report is None:
        raise RuntimeError(f"Report {report_id} not found")
    if report.state == "READY" and report.storage_key:
        return report

    report.state = "GENERATING"
    report.last_error = None
    db.commit()

    try:
        snapshot = build_report_snapshot(db, report)
        full_pdf, summary_pdf = render_report_pdfs(snapshot)

        storage = get_storage()
        base_prefix = f"properties/{report.property_id}/reports/{report.id}/v{report.revision}"
        full_key = f"{base_prefix}/report.pdf"
        summary_key = f"{base_prefix}/summary.pdf"
        storage.put_bytes(full_key, full_pdf, "application/pdf")
        storage.put_bytes(summary_key, summary_pdf, "application/pdf")

        report.snapshot_json = snapshot
        report.storage_key = full_key
        report.summary_storage_key = summary_key
        report.byte_count = len(full_pdf)
        report.summary_byte_count = len(summary_pdf)
        report.generated_at = now_utc()
        report.state = "READY"
        report.last_error = None
        db.commit()
        return report
    except Exception as exc:
        db.rollback()
        rep = db.get(Report, report_id)
        if rep is not None:
            rep.state = "FAILED"
            rep.last_error = str(exc)[:1000]
            db.commit()
        raise


def schedule_due_daily_reports(db: Session) -> dict[str, int]:
    """Scan active properties for closed local days past send_at_local.

    Daily PDFs are always generated at send_at_local even when auto-email
    (reports_enabled) is off or no admin recipients are configured; email
    dispatches are only queued when reports_enabled is True.
    """
    now = now_utc()
    props = db.scalars(
        select(Property).where(Property.active.is_(True))
    ).all()

    reports_queued = 0
    dispatches_created = 0

    for prop in props:
        today_local = local_date_for(now, prop.timezone)
        yesterday_local = today_local - timedelta(days=1)
        if yesterday_local < prop.activated_date:
            continue

        # Check start date for catch-up scan
        if prop.last_scheduled_date is None:
            start_date = yesterday_local
        else:
            start_date = prop.last_scheduled_date + timedelta(days=1)

        d = start_date
        while d <= yesterday_local:
            # Dispatch happens on the FOLLOWING morning (d + 1) at prop.send_at_local
            send_at_utc = local_datetime_utc(d + timedelta(days=1), prop.send_at_local, prop.timezone)
            if now < send_at_utc:
                break

            ensure_roster_for_date(db, prop, d)

            # Reuse existing manual report revision or create v1
            report = get_or_create_daily_report(db, prop, d)
            if report.state == "QUEUED":
                reports_queued += 1

            if prop.reports_enabled:
                # Create unique automatic DailyDispatch once per (property_id, work_date)
                dispatch_stmt = (
                    pg_insert(DailyDispatch)
                    .values(
                        id=uuid.uuid4(),
                        property_id=prop.id,
                        work_date=d,
                        report_id=report.id,
                    )
                    .on_conflict_do_nothing(constraint="uq_daily_dispatch_prop_date")
                    .returning(DailyDispatch.id)
                )
                dispatch_id = db.execute(dispatch_stmt).scalar_one_or_none()
                if dispatch_id is not None:
                    dispatches_created += 1
                    enqueue_job(
                        db,
                        kind="DISPATCH_DAILY",
                        dedupe_key=f"dispatch:{prop.id}:{d.isoformat()}",
                        payload={"dispatch_id": str(dispatch_id), "report_id": str(report.id)},
                    )

            prop.last_scheduled_date = d
            d += timedelta(days=1)

    db.commit()
    return {"reports_queued": reports_queued, "dispatches_created": dispatches_created}


def execute_dispatch_daily(db: Session, dispatch_id: uuid.UUID, report_id: uuid.UUID) -> int:
    """Wait until report PDF is READY, then create per-recipient delivery rows & send jobs."""
    report = db.get(Report, report_id)
    if report is None:
        raise RuntimeError(f"Report {report_id} missing")
    if report.state in {"QUEUED", "GENERATING"}:
        # Defer until build finishes
        raise RuntimeError("REPORT_NOT_READY")
    if report.state != "READY":
        raise RuntimeError(f"Report {report_id} failed generation: {report.last_error}")

    recipients = db.execute(
        select(ReportRecipient, User)
        .join(User, User.id == ReportRecipient.admin_user_id)
        .where(
            ReportRecipient.property_id == report.property_id,
            ReportRecipient.enabled.is_(True),
            User.active.is_(True),
            User.role == "ADMIN",
            User.verified_at.is_not(None),
        )
    ).all()

    created = 0
    for rec, user in recipients:
        existing = db.scalar(
            select(Delivery).where(
                Delivery.report_id == report.id,
                Delivery.recipient_id == rec.id,
                Delivery.send_no == 1,
            )
        )
        if existing is not None:
            continue
        delivery = Delivery(
            report_id=report.id,
            recipient_id=rec.id,
            address_snapshot=user.email,
            send_no=1,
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
        created += 1

    db.commit()
    return created


def prepare_report_email_payload(
    report: Report,
    prop: Property,
    *,
    note: str | None = None,
) -> tuple[str, str, str, bytes | None, str | None, str]:
    """Build subject, text/html bodies, and attachment payload with size-budget fallback."""
    if report.state != "READY" or not report.storage_key:
        raise RuntimeError("REPORT_NOT_READY")

    settings = get_settings()
    storage = get_storage()
    snap = report.snapshot_json or {}
    totals = snap.get("totals", {})
    pending = snap.get("pending_rooms", [])
    excluded = snap.get("excluded_rooms", [])

    report_url = f"{settings.public_base_url.rstrip('/')}/admin/reports/{report.id}"
    full_bytes = storage.get_bytes(report.storage_key)

    attachment_bytes: bytes | None = None
    attachment_filename: str | None = None
    attachment_mode = "LINK_ONLY"
    attachment_sentence = (
        "The report PDF exceeded the email attachment limit. "
        "Sign in to download the complete PDF from Digi Room Inspect."
    )

    if estimate_encoded_size(full_bytes) <= settings.max_pdf_attachment_bytes:
        attachment_bytes = full_bytes
        attachment_filename = report.filename
        attachment_mode = "FULL_PDF"
        attachment_sentence = "The room-by-room inspection report is attached."
    elif report.summary_storage_key:
        summary_bytes = storage.get_bytes(report.summary_storage_key)
        if estimate_encoded_size(summary_bytes) <= settings.max_pdf_attachment_bytes:
            attachment_bytes = summary_bytes
            attachment_filename = report.filename.replace(".pdf", "_summary.pdf")
            attachment_mode = "SUMMARY_PDF"
            attachment_sentence = (
                "The full report exceeded the attachment limit, so a one-page summary is attached. "
                "Open the link below for the complete illustrated PDF."
            )

    display_date = snap.get(
        "scope_label", report.work_date.isoformat() if report.work_date else ""
    )
    kind_label = "Daily room inspection" if report.kind == "DAILY" else "Shift room inspection"
    subject = f"{prop.name} | {kind_label} | {display_date}"
    ctx = {
        "property_name": prop.name,
        "display_date": display_date,
        "inspected": totals.get("inspected", 0),
        "due": totals.get("due", 0),
        "approved": totals.get("approved", 0),
        "correction": totals.get("requires_correction", 0),
        "pending_text": ", ".join(pending) if pending else "None",
        "excluded_text": (
            ", ".join(f"{e['number']} ({e.get('reason') or 'excluded'})" for e in excluded)
            if excluded
            else "None"
        ),
        "submitted_visits": totals.get("submitted_visits", 0),
        "reinspections": snap.get("reinspections", 0),
        "attachment_sentence": attachment_sentence,
        "report_url": report_url,
        "report_id": str(report.id),
        "revision": report.revision,
    }
    text_body = jinja_env.get_template("daily_email.txt").render(**ctx)
    html_body = jinja_env.get_template("daily_email.html").render(**ctx)
    if note:
        text_body = f"Note: {note}\n\n{text_body}"
        from html import escape

        html_body = html_body.replace(
            "</body>",
            f'<p style="font-size:13px;color:#334155;"><strong>Note:</strong> {escape(note)}</p></body>',
        )
    return subject, text_body, html_body, attachment_bytes, attachment_filename, attachment_mode


def execute_send_delivery(db: Session, delivery_id: uuid.UUID) -> str:
    db.expire_all()
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise RuntimeError(f"Delivery {delivery_id} not found")
    if delivery.state in {"ACCEPTED", "CANCELLED", "UNKNOWN"}:
        return delivery.state

    report = db.get(Report, delivery.report_id)
    rec = db.get(ReportRecipient, delivery.recipient_id)
    user = db.get(User, rec.admin_user_id) if rec else None
    prop = db.get(Property, report.property_id) if report else None

    if not (report and rec and user and prop):
        delivery.state = "CANCELLED"
        delivery.last_error = "Report or recipient no longer exists"
        db.commit()
        return "CANCELLED"

    # Recheck recipient membership, active status, role, verification, and unchanged email
    if not rec.enabled:
        delivery.state = "CANCELLED"
        delivery.last_error = "Recipient removed from property report list"
        db.commit()
        return "CANCELLED"
    if not user.active or user.role != "ADMIN" or user.verified_at is None:
        delivery.state = "CANCELLED"
        delivery.last_error = "Recipient account is inactive or unverified"
        db.commit()
        return "CANCELLED"
    if user.email.lower() != delivery.address_snapshot.lower():
        delivery.state = "CANCELLED"
        delivery.last_error = "Recipient email address changed after scheduling"
        db.commit()
        return "CANCELLED"

    subject, text_body, html_body, attachment_bytes, attachment_filename, attachment_mode = (
        prepare_report_email_payload(report, prop)
    )

    delivery.state = "SENDING"
    delivery.attachment_mode = attachment_mode
    delivery.attempts += 1
    db.commit()

    try:
        accepted_id = send_email(
            OutboundEmail(
                to_address=user.email,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
                attachment_bytes=attachment_bytes,
                attachment_filename=attachment_filename,
                message_id=delivery.message_id,
            )
        )
        delivery.state = "ACCEPTED"
        delivery.message_id = accepted_id
        delivery.accepted_at = now_utc()
        delivery.last_error = None
        db.commit()
        return "ACCEPTED"
    except EmailDeliveryError as exc:
        if exc.uncertain:
            delivery.state = "UNKNOWN"
            delivery.last_error = str(exc)[:1000]
            db.commit()
            return "UNKNOWN"
        delivery.state = "FAILED"
        delivery.last_error = str(exc)[:1000]
        db.commit()
        raise

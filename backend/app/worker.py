from __future__ import annotations

import os
import signal
import socket
import time
import uuid
from datetime import timedelta

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.clock import local_date_for, now_utc
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.logging import configure_logging, get_logger
from app.models import Job, Property, WorkerHeartbeat
from app.services.reports import (
    RETRY_DELAYS_MINUTES,
    execute_build_report,
    execute_dispatch_daily,
    execute_send_delivery,
    schedule_due_daily_reports,
)
from app.services.retention import run_photo_retention_cleanup
from app.services.roster import ensure_roster_for_date

logger = get_logger("worker")

LEASE_SECONDS = 300


def record_heartbeat(db: Session, worker_id: str, status: str = "OK") -> None:
    now = now_utc()
    stmt = (
        pg_insert(WorkerHeartbeat)
        .values(worker_id=worker_id, last_seen_at=now, status=status)
        .on_conflict_do_update(
            index_elements=["worker_id"],
            set_={"last_seen_at": now, "status": status},
        )
    )
    db.execute(stmt)
    db.commit()


def ensure_all_today_rosters(db: Session) -> None:
    now = now_utc()
    props = db.scalars(select(Property).where(Property.active.is_(True))).all()
    for prop in props:
        today = local_date_for(now, prop.timezone)
        ensure_roster_for_date(db, prop, today)
    db.commit()


def recover_expired_leases(db: Session) -> int:
    now = now_utc()
    stuck = db.scalars(
        select(Job)
        .where(Job.state == "RUNNING", Job.lease_until.is_not(None), Job.lease_until < now)
        .with_for_update(skip_locked=True)
    ).all()
    for job in stuck:
        job.state = "QUEUED"
        job.lease_token = None
        job.lease_until = None
        job.last_error = "Recovered expired worker lease"
    db.commit()
    return len(stuck)


def claim_next_job(db: Session) -> tuple[uuid.UUID, str] | None:
    now = now_utc()
    priority = case(
        (Job.kind == "BUILD_REPORT", 1),
        (Job.kind == "DISPATCH_DAILY", 2),
        (Job.kind == "SEND_DELIVERY", 3),
        else_=9,
    )
    job = db.scalar(
        select(Job)
        .where(Job.state == "QUEUED", Job.run_at <= now)
        .order_by(priority.asc(), Job.run_at.asc(), Job.id.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None
    token = uuid.uuid4().hex
    job.state = "RUNNING"
    job.lease_token = token
    job.lease_until = now + timedelta(seconds=LEASE_SECONDS)
    job.attempts += 1
    db.commit()
    return job.id, token


def complete_job(db: Session, job_id: uuid.UUID, lease_token: str) -> None:
    job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
    if job is None or job.lease_token != lease_token:
        db.rollback()
        return
    job.state = "SUCCEEDED"
    job.lease_token = None
    job.lease_until = None
    job.last_error = None
    db.commit()


def fail_job(db: Session, job_id: uuid.UUID, lease_token: str, error_msg: str) -> None:
    job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
    if job is None or job.lease_token != lease_token:
        db.rollback()
        return
    job.lease_token = None
    job.lease_until = None
    job.last_error = error_msg[:1000]
    if "REPORT_NOT_READY" in error_msg:
        # Short wait for PDF build job to complete
        job.state = "QUEUED"
        job.attempts = max(0, job.attempts - 1)
        job.run_at = now_utc() + timedelta(seconds=5)
    elif job.attempts >= job.max_attempts:
        job.state = "FAILED"
    else:
        idx = min(job.attempts - 1, len(RETRY_DELAYS_MINUTES) - 1)
        delay_min = RETRY_DELAYS_MINUTES[max(0, idx)]
        job.state = "QUEUED"
        job.run_at = now_utc() + timedelta(minutes=delay_min)
    db.commit()


def process_one_job(db: Session) -> bool:
    claimed = claim_next_job(db)
    if claimed is None:
        return False
    job_id, lease_token = claimed
    job = db.get(Job, job_id)
    if job is None:
        return True
    payload = dict(job.payload or {})
    kind = job.kind
    try:
        if kind == "BUILD_REPORT":
            execute_build_report(db, uuid.UUID(payload["report_id"]))
        elif kind == "DISPATCH_DAILY":
            execute_dispatch_daily(
                db,
                uuid.UUID(payload["dispatch_id"]),
                uuid.UUID(payload["report_id"]),
            )
        elif kind == "SEND_DELIVERY":
            execute_send_delivery(db, uuid.UUID(payload["delivery_id"]))
        else:
            raise RuntimeError(f"Unknown job kind: {kind}")
        complete_job(db, job_id, lease_token)
        logger.info("job_succeeded", extra={"structured": {"job_id": str(job_id), "action": kind}})
    except Exception as exc:
        db.rollback()
        logger.warning(
            "job_failed",
            extra={"structured": {"job_id": str(job_id), "action": kind, "error": str(exc)[:200]}},
        )
        fail_job(db, job_id, lease_token, str(exc))
    return True


def run_worker_tick(db: Session, worker_id: str, *, max_jobs: int = 50) -> int:
    db.expire_all()
    record_heartbeat(db, worker_id)
    recover_expired_leases(db)
    ensure_all_today_rosters(db)
    schedule_due_daily_reports(db)
    processed = 0
    while processed < max_jobs and process_one_job(db):
        processed += 1
    return processed


def main() -> None:
    configure_logging()
    get_settings()
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    stop = False

    def _handle_stop(signum: int, frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info("worker_started", extra={"structured": {"worker_id": worker_id}})
    factory = get_session_factory()
    last_schedule = 0.0
    last_retention = 0.0

    while not stop:
        try:
            with factory() as db:
                now_mono = time.monotonic()
                if now_mono - last_schedule >= 60.0:
                    record_heartbeat(db, worker_id)
                    recover_expired_leases(db)
                    ensure_all_today_rosters(db)
                    schedule_due_daily_reports(db)
                    last_schedule = now_mono
                if now_mono - last_retention >= 86400.0 or last_retention == 0.0:
                    run_photo_retention_cleanup(db)
                    last_retention = now_mono
                worked = process_one_job(db)
            if not worked:
                time.sleep(2.0)
        except Exception as exc:
            logger.error("worker_loop_error", extra={"structured": {"error": str(exc)[:300]}})
            time.sleep(5.0)

    logger.info("worker_stopped", extra={"structured": {"worker_id": worker_id}})


if __name__ == "__main__":
    main()

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.clock import local_date_for, now_utc
from app.models import Property, Room, RoomType, RoomVersion, Roster


def room_snapshot_dict(room: Room, room_type: RoomType) -> dict[str, Any]:
    return {
        "room_id": str(room.id),
        "number": room.number,
        "wing": room.wing,
        "floor": room.floor,
        "room_type_id": str(room_type.id),
        "room_type_code": room_type.code,
        "room_type_label": room_type.label,
        "features": dict(room.features_json),
    }


def _find_room_snapshot_for_date(
    db: Session,
    room: Room,
    work_date: date,
    room_type_map: dict[uuid.UUID, RoomType],
) -> dict[str, Any]:
    """Use saved room_versions effective on work_date when reconstructing past rosters."""
    rv = db.scalar(
        select(RoomVersion)
        .where(
            RoomVersion.room_id == room.id,
            RoomVersion.effective_from <= work_date,
        )
        .order_by(RoomVersion.effective_from.desc(), RoomVersion.created_at.desc())
        .limit(1)
    )
    if rv is not None and (rv.effective_to is None or work_date < rv.effective_to):
        return dict(rv.snapshot_json)
    rt = room_type_map[room.room_type_id]
    return room_snapshot_dict(room, rt)


def ensure_roster_for_date(
    db: Session, prop: Property, work_date: date
) -> list[Roster]:
    """Idempotently ensure roster rows exist for all rooms active on work_date."""
    if work_date < prop.activated_date:
        return list(
            db.scalars(
                select(Roster).where(
                    Roster.property_id == prop.id, Roster.work_date == work_date
                )
            ).all()
        )

    rooms = db.scalars(
        select(Room).where(
            Room.property_id == prop.id,
            Room.active_from <= work_date,
            (Room.inactive_from.is_(None)) | (Room.inactive_from > work_date),
        )
    ).all()

    if rooms:
        room_type_ids = {r.room_type_id for r in rooms}
        room_types = {
            rt.id: rt
            for rt in db.scalars(select(RoomType).where(RoomType.id.in_(room_type_ids))).all()
        }
        values = []
        for room in rooms:
            snap = _find_room_snapshot_for_date(db, room, work_date, room_types)
            values.append(
                {
                    "id": uuid.uuid4(),
                    "property_id": prop.id,
                    "room_id": room.id,
                    "work_date": work_date,
                    "room_snapshot": snap,
                }
            )
        stmt = (
            pg_insert(Roster)
            .values(values)
            .on_conflict_do_nothing(
                constraint="uq_roster_prop_date_room"
            )
        )
        db.execute(stmt)
        db.flush()

    return list(
        db.scalars(
            select(Roster).where(
                Roster.property_id == prop.id, Roster.work_date == work_date
            )
        ).all()
    )


def ensure_today_roster(db: Session, prop: Property) -> date:
    today = local_date_for(now_utc(), prop.timezone)
    ensure_roster_for_date(db, prop, today)
    return today


def ensure_missing_rosters_through(db: Session, prop: Property, end_date: date) -> int:
    start = prop.activated_date
    if end_date < start:
        return 0
    created_days = 0
    d = start
    while d <= end_date:
        ensure_roster_for_date(db, prop, d)
        created_days += 1
        d += timedelta(days=1)
    return created_days


def record_room_version(
    db: Session,
    room: Room,
    room_type: RoomType,
    effective_from: date,
) -> RoomVersion:
    # Close any existing open version starting before effective_from
    existing = db.scalars(
        select(RoomVersion)
        .where(
            RoomVersion.room_id == room.id,
            RoomVersion.effective_to.is_(None),
        )
    ).all()
    for prev in existing:
        if prev.effective_from < effective_from:
            prev.effective_to = effective_from
        elif prev.effective_from == effective_from:
            prev.snapshot_json = room_snapshot_dict(room, room_type)
            db.flush()
            return prev

    rv = RoomVersion(
        property_id=room.id and room.property_id,
        room_id=room.id,
        effective_from=effective_from,
        effective_to=room.inactive_from,
        snapshot_json=room_snapshot_dict(room, room_type),
    )
    db.add(rv)
    db.flush()
    return rv

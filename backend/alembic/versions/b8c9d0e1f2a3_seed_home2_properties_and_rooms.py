"""seed predefined Home2 Apartments (H2SUITES) and Home2 Residency (H2RESIDENCY) inventory

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-27 01:15:00.000000
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

from app.seed_inventory import (
    PRODUCTION_PROPERTIES,
    PROPERTY_ROOM_SEED,
    SEED_ROOM_TYPES,
    default_checklist_definition,
    floor_from_room_number,
)

revision: str = "b8c9d0e1f2a3"
down_revision: str | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _build_room_snapshot(
    *,
    room_id: uuid.UUID,
    number: str,
    wing: str | None,
    floor: str,
    room_type_id: uuid.UUID,
    room_type_code: str,
    room_type_label: str,
    features: dict,
) -> dict:
    return {
        "room_id": str(room_id),
        "number": number,
        "wing": wing,
        "floor": floor,
        "room_type_id": str(room_type_id),
        "room_type_code": room_type_code,
        "room_type_label": room_type_label,
        "features": dict(features),
    }


def upgrade() -> None:
    conn = op.get_bind()
    now = datetime.now(UTC)

    # 1. Ensure all referenced room types exist without altering existing rows
    for rt_spec in SEED_ROOM_TYPES:
        conn.execute(
            sa.text(
                "INSERT INTO room_types (id, code, label, feature_defaults, sort_order) "
                "VALUES (:id, :code, :label, CAST(:feature_defaults AS jsonb), :sort_order) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {
                "id": str(uuid.uuid4()),
                "code": rt_spec["code"],
                "label": rt_spec["label"],
                "feature_defaults": json.dumps(rt_spec["feature_defaults"]),
                "sort_order": rt_spec["sort_order"],
            },
        )

    rt_rows = conn.execute(
        sa.text("SELECT id, code, label, feature_defaults FROM room_types")
    ).mappings().all()
    rt_by_code = {
        row["code"]: {
            "id": row["id"],
            "code": row["code"],
            "label": row["label"],
            "feature_defaults": dict(row["feature_defaults"]),
        }
        for row in rt_rows
    }
    rt_by_id = {rt["id"]: rt for rt in rt_by_code.values()}

    expected_by_code = {rt["code"]: dict(rt["feature_defaults"]) for rt in SEED_ROOM_TYPES}
    required_codes = set(expected_by_code.keys()) | {
        rt_code
        for groups in PROPERTY_ROOM_SEED.values()
        for rt_code, _entries in groups
    }
    for rt_code in sorted(required_codes):
        if rt_code not in rt_by_code:
            raise RuntimeError(f"Required room type '{rt_code}' is missing from room_types.")
        expected_defaults = expected_by_code.get(rt_code)
        if expected_defaults is None:
            raise RuntimeError(
                f"Room type '{rt_code}' is referenced by PROPERTY_ROOM_SEED "
                "but missing from SEED_ROOM_TYPES."
            )
        actual_defaults = dict(rt_by_code[rt_code]["feature_defaults"])
        if actual_defaults != expected_defaults:
            raise RuntimeError(
                f"Room type '{rt_code}' has incompatible feature_defaults: "
                f"expected {expected_defaults!r}, found {actual_defaults!r}."
            )

    checklist_json = json.dumps(default_checklist_definition())

    # 2. Idempotently ensure properties, versions, initial checklists, rooms, and today's roster
    for prop_spec in PRODUCTION_PROPERTIES:
        code = prop_spec["code"]
        existing_prop = conn.execute(
            sa.text(
                "SELECT id, name, timezone, send_at_local, reports_enabled, activated_date "
                "FROM properties WHERE code = :code"
            ),
            {"code": code},
        ).mappings().first()

        if existing_prop is None:
            prop_id = uuid.uuid4()
            prop_name = prop_spec["name"]
            prop_tz = prop_spec["timezone"]
            prop_send_at = prop_spec["send_at_local"]
            prop_reports_enabled = prop_spec["reports_enabled"]
            activated_date = now.astimezone(ZoneInfo(prop_tz)).date()

            conn.execute(
                sa.text(
                    "INSERT INTO properties "
                    "(id, code, name, kind, address, timezone, send_at_local, "
                    "reports_enabled, active, activated_date, version) "
                    "VALUES (:id, :code, :name, :kind, :address, :timezone, :send_at_local, "
                    ":reports_enabled, TRUE, :activated_date, 1)"
                ),
                {
                    "id": str(prop_id),
                    "code": code,
                    "name": prop_name,
                    "kind": prop_spec["kind"],
                    "address": prop_spec["address"],
                    "timezone": prop_tz,
                    "send_at_local": prop_send_at,
                    "reports_enabled": prop_reports_enabled,
                    "activated_date": activated_date,
                },
            )
        else:
            prop_id = existing_prop["id"]
            prop_name = existing_prop["name"]
            prop_tz = existing_prop["timezone"]
            prop_send_at = existing_prop["send_at_local"]
            prop_reports_enabled = existing_prop["reports_enabled"]
            activated_date = existing_prop["activated_date"]

        today_local = now.astimezone(ZoneInfo(prop_tz)).date()

        has_prop_ver = conn.execute(
            sa.text("SELECT 1 FROM property_versions WHERE property_id = :pid LIMIT 1"),
            {"pid": str(prop_id)},
        ).first()
        if has_prop_ver is None:
            conn.execute(
                sa.text(
                    "INSERT INTO property_versions "
                    "(id, property_id, effective_from, effective_to, settings_json) "
                    "VALUES (:id, :property_id, :effective_from, NULL, CAST(:settings_json AS jsonb))"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "property_id": str(prop_id),
                    "effective_from": activated_date,
                    "settings_json": json.dumps(
                        {
                            "name": prop_name,
                            "timezone": prop_tz,
                            "send_at_local": prop_send_at,
                            "reports_enabled": prop_reports_enabled,
                        }
                    ),
                },
            )

        has_checklist = conn.execute(
            sa.text("SELECT 1 FROM checklist_versions WHERE property_id = :pid LIMIT 1"),
            {"pid": str(prop_id)},
        ).first()
        if has_checklist is None:
            conn.execute(
                sa.text(
                    "INSERT INTO checklist_versions "
                    "(id, property_id, version, definition_json, published_at, created_by) "
                    "VALUES (:id, :property_id, 1, CAST(:definition_json AS jsonb), :published_at, NULL)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "property_id": str(prop_id),
                    "definition_json": checklist_json,
                    "published_at": now,
                },
            )

        existing_norms = set(
            conn.execute(
                sa.text("SELECT number_norm FROM rooms WHERE property_id = :pid"),
                {"pid": str(prop_id)},
            ).scalars().all()
        )

        for rt_code, entries in PROPERTY_ROOM_SEED.get(code, []):
            rt = rt_by_code[rt_code]
            for num, sub_rooms, wing, floor_override in entries:
                norm = num.strip().upper()
                if norm in existing_norms:
                    continue

                room_id = uuid.uuid4()
                floor = floor_override or floor_from_room_number(num)
                features = dict(rt["feature_defaults"])
                if sub_rooms:
                    features["sub_rooms"] = list(sub_rooms)

                conn.execute(
                    sa.text(
                        "INSERT INTO rooms "
                        "(id, property_id, number, number_norm, wing, floor, "
                        "room_type_id, features_json, active_from, inactive_from) "
                        "VALUES (:id, :property_id, :number, :number_norm, :wing, :floor, "
                        ":room_type_id, CAST(:features_json AS jsonb), :active_from, NULL)"
                    ),
                    {
                        "id": str(room_id),
                        "property_id": str(prop_id),
                        "number": num,
                        "number_norm": norm,
                        "wing": wing,
                        "floor": floor,
                        "room_type_id": str(rt["id"]),
                        "features_json": json.dumps(features),
                        "active_from": today_local,
                    },
                )
                existing_norms.add(norm)

                snapshot = _build_room_snapshot(
                    room_id=room_id,
                    number=num,
                    wing=wing,
                    floor=floor,
                    room_type_id=rt["id"],
                    room_type_code=rt["code"],
                    room_type_label=rt["label"],
                    features=features,
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO room_versions "
                        "(id, property_id, room_id, effective_from, effective_to, snapshot_json) "
                        "VALUES (:id, :property_id, :room_id, :effective_from, NULL, CAST(:snapshot_json AS jsonb))"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "property_id": str(prop_id),
                        "room_id": str(room_id),
                        "effective_from": today_local,
                        "snapshot_json": json.dumps(snapshot),
                    },
                )

        if today_local >= activated_date:
            active_rooms = conn.execute(
                sa.text(
                    "SELECT id, number, wing, floor, room_type_id, features_json "
                    "FROM rooms "
                    "WHERE property_id = :pid "
                    "AND active_from <= :today "
                    "AND (inactive_from IS NULL OR inactive_from > :today)"
                ),
                {"pid": str(prop_id), "today": today_local},
            ).mappings().all()

            for room_row in active_rooms:
                rv_row = conn.execute(
                    sa.text(
                        "SELECT snapshot_json, effective_to "
                        "FROM room_versions "
                        "WHERE room_id = :rid AND effective_from <= :today "
                        "ORDER BY effective_from DESC, created_at DESC "
                        "LIMIT 1"
                    ),
                    {"rid": str(room_row["id"]), "today": today_local},
                ).mappings().first()

                if rv_row is not None and (
                    rv_row["effective_to"] is None or today_local < rv_row["effective_to"]
                ):
                    snap = dict(rv_row["snapshot_json"])
                else:
                    rt = rt_by_id[room_row["room_type_id"]]
                    snap = _build_room_snapshot(
                        room_id=room_row["id"],
                        number=room_row["number"],
                        wing=room_row["wing"],
                        floor=room_row["floor"],
                        room_type_id=rt["id"],
                        room_type_code=rt["code"],
                        room_type_label=rt["label"],
                        features=dict(room_row["features_json"]),
                    )

                conn.execute(
                    sa.text(
                        "INSERT INTO roster (id, property_id, room_id, work_date, room_snapshot) "
                        "VALUES (:id, :property_id, :room_id, :work_date, CAST(:room_snapshot AS jsonb)) "
                        "ON CONFLICT ON CONSTRAINT uq_roster_prop_date_room DO NOTHING"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "property_id": str(prop_id),
                        "room_id": str(room_row["id"]),
                        "work_date": today_local,
                        "room_snapshot": json.dumps(snap),
                    },
                )


def downgrade() -> None:
    # Data-seed migration: intentionally non-destructive on downgrade to protect production records.
    pass

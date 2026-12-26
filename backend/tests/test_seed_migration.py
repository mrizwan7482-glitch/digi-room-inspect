from __future__ import annotations

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from alembic.config import Config
from sqlalchemy import select

from alembic import command
from app.core.config import PROJECT_ROOT
from app.models import (
    ChecklistVersion,
    Property,
    PropertyVersion,
    Room,
    RoomType,
    RoomVersion,
    Roster,
    User,
)
from app.seed_inventory import PROPERTY_ROOM_SEED, floor_from_room_number
from app.services.checklist import default_checklist_definition, ensure_room_types_seeded
from app.services.roster import record_room_version
from tests.conftest import seed_user


def _run_seed_migration(engine) -> None:
    alembic_cfg = Config(str(PROJECT_ROOT / "backend" / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(PROJECT_ROOT / "backend" / "alembic"))
    with engine.begin() as conn:
        alembic_cfg.attributes["connection"] = conn
        command.downgrade(alembic_cfg, "a7b8c9d0e1f2")
        command.upgrade(alembic_cfg, "head")


def test_seed_home2_migration_populates_and_is_idempotent(db_session, test_engine):
    _run_seed_migration(test_engine)
    db_session.expire_all()

    props = {
        p.code: p
        for p in db_session.scalars(
            select(Property).where(Property.code.in_(["H2SUITES", "H2RESIDENCY"]))
        ).all()
    }
    assert set(props.keys()) == {"H2SUITES", "H2RESIDENCY"}
    assert props["H2SUITES"].name == "Home2 Apartments"
    assert props["H2RESIDENCY"].name == "Home2 Residency"

    for _code, prop in props.items():
        assert prop.kind == "SERVICED_APARTMENT"
        assert prop.address == ""
        assert prop.timezone == "Asia/Kolkata"
        assert prop.send_at_local == "00:05"
        assert prop.reports_enabled is False
        assert prop.active is True
        assert prop.version == 1

        p_versions = db_session.scalars(
            select(PropertyVersion).where(PropertyVersion.property_id == prop.id)
        ).all()
        assert len(p_versions) == 1
        assert p_versions[0].effective_from == prop.activated_date
        assert p_versions[0].settings_json["name"] == prop.name
        assert p_versions[0].settings_json["timezone"] == "Asia/Kolkata"

        c_versions = db_session.scalars(
            select(ChecklistVersion).where(ChecklistVersion.property_id == prop.id)
        ).all()
        assert len(c_versions) == 1
        assert c_versions[0].version == 1
        assert c_versions[0].published_at is not None
        assert c_versions[0].created_by is None
        assert c_versions[0].definition_json == default_checklist_definition()

    rt_by_id = {rt.id: rt for rt in db_session.scalars(select(RoomType)).all()}
    expected_counts = {
        code: sum(len(entries) for _, entries in groups)
        for code, groups in PROPERTY_ROOM_SEED.items()
    }
    assert expected_counts == {"H2SUITES": 28, "H2RESIDENCY": 32}

    today_ist = datetime.now(UTC).astimezone(ZoneInfo("Asia/Kolkata")).date()
    snapshot_ids_first_run: dict[str, uuid.UUID] = {}

    for code, groups in PROPERTY_ROOM_SEED.items():
        prop = props[code]
        rooms = db_session.scalars(select(Room).where(Room.property_id == prop.id)).all()
        assert len(rooms) == expected_counts[code]
        rooms_by_norm = {r.number_norm: r for r in rooms}

        for rt_code, entries in groups:
            for num, sub_rooms, wing, floor_override in entries:
                norm = num.strip().upper()
                room = rooms_by_norm[norm]
                rt = rt_by_id[room.room_type_id]
                assert rt.code == rt_code
                assert room.number == num
                assert room.wing == wing
                assert room.floor == (floor_override or floor_from_room_number(num))
                assert room.features_json.get("sub_rooms", []) == sub_rooms
                if rt_code == "BHK3":
                    assert room.features_json["bathrooms"] == 3
                snapshot_ids_first_run[f"{code}:{norm}"] = room.id

                rvs = db_session.scalars(
                    select(RoomVersion).where(RoomVersion.room_id == room.id)
                ).all()
                assert len(rvs) == 1
                assert rvs[0].effective_from == room.active_from
                assert rvs[0].snapshot_json["room_type_code"] == rt_code
                assert rvs[0].snapshot_json["wing"] == wing
                assert rvs[0].snapshot_json["floor"] == room.floor

        roster_rows = db_session.scalars(
            select(Roster).where(Roster.property_id == prop.id, Roster.work_date == today_ist)
        ).all()
        assert len(roster_rows) == expected_counts[code]

    # Running migration a second time must be completely idempotent
    _run_seed_migration(test_engine)
    db_session.expire_all()

    for code in ("H2SUITES", "H2RESIDENCY"):
        prop = props[code]
        rooms = db_session.scalars(select(Room).where(Room.property_id == prop.id)).all()
        assert len(rooms) == expected_counts[code]
        for room in rooms:
            assert snapshot_ids_first_run[f"{code}:{room.number_norm}"] == room.id
            assert len(db_session.scalars(select(RoomVersion).where(RoomVersion.room_id == room.id)).all()) == 1
        assert len(db_session.scalars(select(PropertyVersion).where(PropertyVersion.property_id == prop.id)).all()) == 1
        assert len(db_session.scalars(select(ChecklistVersion).where(ChecklistVersion.property_id == prop.id)).all()) == 1
        assert len(db_session.scalars(select(Roster).where(Roster.property_id == prop.id, Roster.work_date == today_ist)).all()) == expected_counts[code]


def test_seed_home2_migration_preserves_existing_data(db_session, test_engine):
    admin = seed_user(
        db_session,
        name="Prod Admin",
        email_addr="prod_admin@home2.test",
        password="AdminPassword123!",
        role="ADMIN",
    )
    rts = {rt.code: rt for rt in ensure_room_types_seeded(db_session)}
    today_ist = datetime.now(UTC).astimezone(ZoneInfo("Asia/Kolkata")).date()

    # Pre-existing H2SUITES property with custom metadata and 1 existing room (F.102)
    existing_h2 = Property(
        code="H2SUITES",
        name="Custom Home2 Apartments",
        kind="MIXED",
        address="Existing Street 42",
        timezone="Asia/Kolkata",
        send_at_local="06:30",
        reports_enabled=True,
        active=True,
        activated_date=today_ist,
        version=2,
    )
    other_prop = Property(
        code="OTHER",
        name="Other Hotel",
        kind="HOTEL",
        address="Elsewhere",
        timezone="Asia/Kolkata",
        send_at_local="00:05",
        reports_enabled=False,
        active=True,
        activated_date=today_ist,
        version=1,
    )
    db_session.add_all([existing_h2, other_prop])
    db_session.flush()

    db_session.add(
        PropertyVersion(
            property_id=existing_h2.id,
            effective_from=today_ist,
            settings_json={
                "name": "Custom Home2 Apartments",
                "timezone": "Asia/Kolkata",
                "send_at_local": "06:30",
                "reports_enabled": True,
            },
        )
    )
    db_session.add(
        ChecklistVersion(
            property_id=existing_h2.id,
            version=1,
            definition_json=default_checklist_definition(),
            published_at=datetime.now(UTC),
            created_by=admin.id,
        )
    )

    custom_room = Room(
        property_id=existing_h2.id,
        number="F.102",
        number_norm="F.102",
        wing="Custom Wing",
        floor="9",
        room_type_id=rts["BHK2_STD"].id,
        features_json={"bedrooms": 2, "bathrooms": 2, "living_area": True, "kitchen": True, "balcony": False},
        active_from=today_ist,
    )
    db_session.add(custom_room)
    db_session.flush()
    record_room_version(db_session, custom_room, rts["BHK2_STD"], today_ist)
    db_session.commit()

    _run_seed_migration(test_engine)
    db_session.expire_all()

    # Existing user, OTHER property, and H2SUITES custom metadata/room are preserved
    assert db_session.get(User, admin.id) is not None
    assert db_session.scalar(select(Property).where(Property.code == "OTHER")) is not None

    refreshed_h2 = db_session.scalar(select(Property).where(Property.code == "H2SUITES"))
    assert refreshed_h2 is not None
    assert refreshed_h2.name == "Custom Home2 Apartments"
    assert refreshed_h2.address == "Existing Street 42"
    assert refreshed_h2.send_at_local == "06:30"
    assert refreshed_h2.kind == "MIXED"
    assert refreshed_h2.reports_enabled is True
    assert len(db_session.scalars(select(PropertyVersion).where(PropertyVersion.property_id == refreshed_h2.id)).all()) == 1
    assert len(db_session.scalars(select(ChecklistVersion).where(ChecklistVersion.property_id == refreshed_h2.id)).all()) == 1

    refreshed_room = db_session.get(Room, custom_room.id)
    assert refreshed_room is not None
    assert refreshed_room.wing == "Custom Wing"
    assert refreshed_room.floor == "9"
    assert refreshed_room.features_json["balcony"] is False

    # Missing 27 rooms for H2SUITES and all 32 rooms for H2RESIDENCY were inserted
    assert len(db_session.scalars(select(Room).where(Room.property_id == refreshed_h2.id)).all()) == 28
    h2res = db_session.scalar(select(Property).where(Property.code == "H2RESIDENCY"))
    assert h2res is not None
    assert len(db_session.scalars(select(Room).where(Room.property_id == h2res.id)).all()) == 32
    assert len(db_session.scalars(select(Roster).where(Roster.property_id == refreshed_h2.id, Roster.work_date == today_ist)).all()) == 28
    assert len(db_session.scalars(select(Roster).where(Roster.property_id == h2res.id, Roster.work_date == today_ist)).all()) == 32

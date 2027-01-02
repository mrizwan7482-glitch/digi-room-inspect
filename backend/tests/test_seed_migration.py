from __future__ import annotations

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.core.config import PROJECT_ROOT
from app.core.security import hash_password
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
from tests.conftest import _load_dotenv_map


def _build_alembic_config(engine_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "backend" / "alembic"))
    cfg.set_main_option("sqlalchemy.url", engine_url)
    return cfg


def _run_upgrade(engine, target: str = "head") -> None:
    cfg = _build_alembic_config(engine.url.render_as_string(hide_password=False))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, target)


def _run_downgrade(engine, target: str) -> None:
    cfg = _build_alembic_config(engine.url.render_as_string(hide_password=False))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture()
def isolated_migration_db(test_engine):
    """Create a dedicated temporary schema on the test database so Alembic cycles
    never touch the shared `public` schema or the application database."""
    env_map = _load_dotenv_map()
    app_db = env_map.get("POSTGRES_DB", "digi_room_inspect")
    if test_engine.url.database == app_db:
        raise RuntimeError(f"Refusing to run migration test against application database '{app_db}'")

    schema_name = f"mig_iso_{uuid.uuid4().hex[:12]}"
    with test_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))

    iso_engine = create_engine(
        test_engine.url,
        future=True,
        pool_pre_ping=True,
        connect_args={"options": f"-csearch_path={schema_name}"},
    )
    iso_session = None
    try:
        _run_upgrade(iso_engine, "a7b8c9d0e1f2")
        factory = sessionmaker(bind=iso_engine, autoflush=False, autocommit=False, expire_on_commit=False)
        iso_session = factory()
        yield iso_engine, iso_session
    finally:
        if iso_session is not None:
            iso_session.close()
        iso_engine.dispose()
        with test_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))


def test_seed_home2_migration_populates_and_is_idempotent(isolated_migration_db):
    iso_engine, db = isolated_migration_db

    _run_upgrade(iso_engine, "head")
    db.expire_all()

    props = {
        p.code: p
        for p in db.scalars(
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

        p_versions = db.scalars(
            select(PropertyVersion).where(PropertyVersion.property_id == prop.id)
        ).all()
        assert len(p_versions) == 1
        assert p_versions[0].effective_from == prop.activated_date
        assert p_versions[0].settings_json["name"] == prop.name
        assert p_versions[0].settings_json["timezone"] == "Asia/Kolkata"

        c_versions = db.scalars(
            select(ChecklistVersion).where(ChecklistVersion.property_id == prop.id)
        ).all()
        assert len(c_versions) == 1
        assert c_versions[0].version == 1
        assert c_versions[0].published_at is not None
        assert c_versions[0].created_by is None
        assert c_versions[0].definition_json == default_checklist_definition()

    rt_by_id = {rt.id: rt for rt in db.scalars(select(RoomType)).all()}
    expected_counts = {
        code: sum(len(entries) for _, entries in groups)
        for code, groups in PROPERTY_ROOM_SEED.items()
    }
    assert expected_counts == {"H2SUITES": 28, "H2RESIDENCY": 32}

    today_ist = datetime.now(UTC).astimezone(ZoneInfo("Asia/Kolkata")).date()
    snapshot_ids_first_run: dict[str, uuid.UUID] = {}

    for code, groups in PROPERTY_ROOM_SEED.items():
        prop = props[code]
        rooms = db.scalars(select(Room).where(Room.property_id == prop.id)).all()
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

                rvs = db.scalars(
                    select(RoomVersion).where(RoomVersion.room_id == room.id)
                ).all()
                assert len(rvs) == 1
                assert rvs[0].effective_from == room.active_from
                assert rvs[0].snapshot_json["room_type_code"] == rt_code
                assert rvs[0].snapshot_json["wing"] == wing
                assert rvs[0].snapshot_json["floor"] == room.floor

        roster_rows = db.scalars(
            select(Roster).where(Roster.property_id == prop.id, Roster.work_date == today_ist)
        ).all()
        assert len(roster_rows) == expected_counts[code]

    # Running downgrade + upgrade a second time must be completely idempotent
    _run_downgrade(iso_engine, "a7b8c9d0e1f2")
    _run_upgrade(iso_engine, "head")
    db.expire_all()

    for code in ("H2SUITES", "H2RESIDENCY"):
        prop = props[code]
        rooms = db.scalars(select(Room).where(Room.property_id == prop.id)).all()
        assert len(rooms) == expected_counts[code]
        for room in rooms:
            assert snapshot_ids_first_run[f"{code}:{room.number_norm}"] == room.id
            assert len(db.scalars(select(RoomVersion).where(RoomVersion.room_id == room.id)).all()) == 1
        assert len(db.scalars(select(PropertyVersion).where(PropertyVersion.property_id == prop.id)).all()) == 1
        assert len(db.scalars(select(ChecklistVersion).where(ChecklistVersion.property_id == prop.id)).all()) == 1
        assert len(db.scalars(select(Roster).where(Roster.property_id == prop.id, Roster.work_date == today_ist)).all()) == expected_counts[code]


def test_seed_home2_migration_preserves_existing_data(isolated_migration_db):
    iso_engine, db = isolated_migration_db

    admin = User(
        name="Prod Admin",
        email="prod_admin@home2.test",
        password_hash=hash_password("AdminPassword123!"),
        role="ADMIN",
        active=True,
        verified_at=datetime(2026, 12, 19, 7, 0, 0, tzinfo=UTC),
    )
    db.add(admin)
    db.flush()

    rts = {rt.code: rt for rt in ensure_room_types_seeded(db)}
    today_ist = datetime.now(UTC).astimezone(ZoneInfo("Asia/Kolkata")).date()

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
    db.add_all([existing_h2, other_prop])
    db.flush()

    db.add(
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
    db.add(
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
    db.add(custom_room)
    db.flush()
    record_room_version(db, custom_room, rts["BHK2_STD"], today_ist)
    db.commit()

    _run_upgrade(iso_engine, "head")
    db.expire_all()

    assert db.get(User, admin.id) is not None
    assert db.scalar(select(Property).where(Property.code == "OTHER")) is not None

    refreshed_h2 = db.scalar(select(Property).where(Property.code == "H2SUITES"))
    assert refreshed_h2 is not None
    assert refreshed_h2.name == "Custom Home2 Apartments"
    assert refreshed_h2.address == "Existing Street 42"
    assert refreshed_h2.send_at_local == "06:30"
    assert refreshed_h2.kind == "MIXED"
    assert refreshed_h2.reports_enabled is True
    assert len(db.scalars(select(PropertyVersion).where(PropertyVersion.property_id == refreshed_h2.id)).all()) == 1
    assert len(db.scalars(select(ChecklistVersion).where(ChecklistVersion.property_id == refreshed_h2.id)).all()) == 1

    refreshed_room = db.get(Room, custom_room.id)
    assert refreshed_room is not None
    assert refreshed_room.wing == "Custom Wing"
    assert refreshed_room.floor == "9"
    assert refreshed_room.features_json["balcony"] is False

    assert len(db.scalars(select(Room).where(Room.property_id == refreshed_h2.id)).all()) == 28
    h2res = db.scalar(select(Property).where(Property.code == "H2RESIDENCY"))
    assert h2res is not None
    assert len(db.scalars(select(Room).where(Room.property_id == h2res.id)).all()) == 32
    assert len(db.scalars(select(Roster).where(Roster.property_id == refreshed_h2.id, Roster.work_date == today_ist)).all()) == 28
    assert len(db.scalars(select(Roster).where(Roster.property_id == h2res.id, Roster.work_date == today_ist)).all()) == 32


def test_seed_home2_migration_rejects_incompatible_room_type(isolated_migration_db):
    iso_engine, db = isolated_migration_db

    # Seed room types at pre-seed revision, then simulate an incompatible BHK3 config
    rts = {rt.code: rt for rt in ensure_room_types_seeded(db)}
    rts["BHK3"].feature_defaults = {
        "bedrooms": 3,
        "bathrooms": 2,
        "living_area": True,
        "kitchen": True,
        "balcony": True,
    }
    db.commit()

    with pytest.raises(RuntimeError, match="Room type 'BHK3' has incompatible feature_defaults"):
        _run_upgrade(iso_engine, "head")

    db.expire_all()
    # Existing room_type record must NOT be overwritten and properties must NOT be seeded
    bhk3 = db.scalar(select(RoomType).where(RoomType.code == "BHK3"))
    assert bhk3 is not None
    assert bhk3.feature_defaults["bathrooms"] == 2
    assert db.scalars(select(Property)).all() == []


def test_photo_area_label_migration_upgrade_downgrade_and_trigger(isolated_migration_db):
    from app.models import Inspection, Photo, Shift

    iso_engine, db = isolated_migration_db

    # Advance to main's predecessor revision (b8c9d0e1f2a3)
    _run_upgrade(iso_engine, "b8c9d0e1f2a3")
    pre_cols = {c["name"] for c in inspect(iso_engine).get_columns("photos")}
    assert "area_label" not in pre_cols

    # Upgrade to c9d0e1f2a3b4 and verify area_label column + trigger definition
    _run_upgrade(iso_engine, "c9d0e1f2a3b4")
    post_cols = {c["name"]: c for c in inspect(iso_engine).get_columns("photos")}
    assert "area_label" in post_cols
    assert post_cols["area_label"]["nullable"] is True

    # Verify trigger enforces area_label immutability on SUBMITTED inspections while allowing READY -> EXPIRED
    prop = db.scalar(select(Property).where(Property.code == "H2SUITES"))
    assert prop is not None
    room = db.scalar(select(Room).where(Room.property_id == prop.id))
    assert room is not None
    cv = db.scalar(select(ChecklistVersion).where(ChecklistVersion.property_id == prop.id))
    assert cv is not None
    sup = User(
        name="Mig Sup",
        email="migsup",
        role="SUPERVISOR",
        password_hash=hash_password("MigPass123!"),
        active=True,
        verified_at=datetime.now(UTC),
    )
    db.add(sup)
    db.flush()

    roster = db.scalar(select(Roster).where(Roster.property_id == prop.id, Roster.room_id == room.id))
    assert roster is not None
    shift = Shift(
        property_id=prop.id,
        supervisor_id=sup.id,
        supervisor_name_snapshot=sup.name,
        started_at=datetime.now(UTC),
    )
    db.add(shift)
    db.flush()

    insp = Inspection(
        property_id=prop.id,
        room_id=room.id,
        roster_id=roster.id,
        shift_id=shift.id,
        supervisor_id=sup.id,
        template_id=cv.id,
        supervisor_name=sup.name,
        work_date=roster.work_date,
        room_snapshot=roster.room_snapshot,
        checklist_snapshot={"template_version": 1, "items": [], "photo_policy": {"min_photos": 2, "max_photos": 25, "requirements": []}},
        state="DRAFT",
        started_at=datetime.now(UTC),
    )
    db.add(insp)
    db.flush()

    photo = Photo(
        inspection_id=insp.id,
        capture_id=uuid.uuid4(),
        view_code="BEDROOM",
        area_label="Room 103",
        storage_key=f"mig/{uuid.uuid4()}.jpg",
        thumb_key=f"mig/{uuid.uuid4()}_thumb.jpg",
        digest=uuid.uuid4().hex,
        width=800,
        height=600,
        byte_count=1000,
        thumb_byte_count=300,
        state="READY",
        received_at=datetime.now(UTC),
    )
    photo2 = Photo(
        inspection_id=insp.id,
        capture_id=uuid.uuid4(),
        view_code="BATHROOM",
        area_label="Bathroom 103",
        storage_key=f"mig/{uuid.uuid4()}.jpg",
        thumb_key=f"mig/{uuid.uuid4()}_thumb.jpg",
        digest=uuid.uuid4().hex,
        width=800,
        height=600,
        byte_count=1000,
        thumb_byte_count=300,
        state="READY",
        received_at=datetime.now(UTC),
    )
    db.add_all([photo, photo2])
    db.flush()
    insp.state = "SUBMITTED"
    insp.outcome = "APPROVED"
    insp.submitted_at = datetime.now(UTC)
    db.commit()

    # Mutating area_label on a submitted photo must raise trigger exception
    with pytest.raises(DBAPIError, match="immutable"), iso_engine.begin() as conn:
        conn.execute(text("UPDATE photos SET area_label = 'Room 104' WHERE id = :pid"), {"pid": photo.id})

    # Retention expiry (READY -> EXPIRED) with unchanged area_label must succeed
    with iso_engine.begin() as conn:
        conn.execute(text("UPDATE photos SET state = 'EXPIRED' WHERE id = :pid"), {"pid": photo.id})

    # Downgrade back to b8c9d0e1f2a3 must restore the trigger and drop area_label cleanly
    _run_downgrade(iso_engine, "b8c9d0e1f2a3")
    down_cols = {c["name"] for c in inspect(iso_engine).get_columns("photos")}
    assert "area_label" not in down_cols

    # Verify downgraded trigger still allows READY -> EXPIRED cleanly without area_label
    with iso_engine.begin() as conn:
        conn.execute(text("UPDATE photos SET state = 'EXPIRED' WHERE id = :pid"), {"pid": photo2.id})

    # Re-upgrade back to head must succeed
    _run_upgrade(iso_engine, "head")
    re_cols = {c["name"] for c in inspect(iso_engine).get_columns("photos")}
    assert "area_label" in re_cols

from __future__ import annotations

import argparse
import contextlib
import getpass
import re
import sys

from sqlalchemy import delete, select, text

from app.core.clock import local_date_for, now_utc
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.security import hash_password, normalize_email
from app.models import (
    Annotation,
    Answer,
    Assignment,
    DailyDispatch,
    Delivery,
    Inspection,
    Issue,
    Job,
    Photo,
    Property,
    PropertyVersion,
    Report,
    ReportRecipient,
    Room,
    RoomVersion,
    Roster,
    Shift,
    User,
)
from app.services.auth import issue_account_token
from app.services.checklist import (
    create_initial_checklist_version,
    ensure_room_types_seeded,
)
from app.services.email import send_account_email
from app.services.roster import ensure_roster_for_date, record_room_version
from app.services.storage import get_storage


def cmd_create_admin(args: argparse.Namespace) -> None:
    name = args.name or input("Admin full name: ").strip()
    email_raw = args.email or input("Admin email: ").strip()
    email = normalize_email(email_raw)
    if not name or "@" not in email:
        print("Valid name and email are required.", file=sys.stderr)
        sys.exit(1)

    pw = getpass.getpass("Admin password (min 8 chars, hidden): ")
    pw_confirm = getpass.getpass("Confirm password: ")
    if pw != pw_confirm or len(pw) < 8:
        print("Passwords must match and be at least 8 characters.", file=sys.stderr)
        sys.exit(1)

    settings = get_settings()
    with get_session_factory()() as db:
        ensure_room_types_seeded(db)
        existing = db.scalar(select(User).where(User.email == email))
        if existing is not None:
            print(f"Account {email} already exists.", file=sys.stderr)
            sys.exit(1)
        has_super = db.scalar(select(User.id).where(User.is_super_admin.is_(True))) is not None
        user = User(
            name=name,
            email=email,
            password_hash=hash_password(pw),
            role="ADMIN",
            is_super_admin=not has_super,
            active=True,
        )
        db.add(user)
        db.flush()
        raw_verify = issue_account_token(db, user, "VERIFY_EMAIL")
        db.commit()

        verify_url = f"{settings.public_base_url.rstrip('/')}/verify-email?token={raw_verify}"
        sent = send_account_email(
            user.email,
            "Verify your Digi Room Inspect email",
            f"Hello {user.name},\n\nVerify your email using this single-use link:\n{verify_url}\n",
        )
        print(f"Created Admin account: {user.email}")
        if sent:
            print("Verification email dispatched to configured SMTP server.")
        else:
            print(
                "SMTP server not reachable in local dev; verify using token link from Mailpit "
                f"once running:\n{verify_url}"
            )


def cmd_seed_demo(_args: argparse.Namespace) -> None:
    settings = get_settings()
    if settings.app_env in {"staging", "production"}:
        print("Refusing to run seed-demo in staging/production.", file=sys.stderr)
        sys.exit(1)

    with get_session_factory()() as db:
        rts = {rt.code: rt for rt in ensure_room_types_seeded(db)}

        # Ensure owner test account (invitation sent via Mailpit, no hardcoded prod password)
        owner_email = "owner@example.test"
        owner = db.scalar(select(User).where(User.email == owner_email))
        if owner is None:
            owner = User(
                name="Demo Owner",
                email=owner_email,
                role="ADMIN",
                active=True,
                verified_at=now_utc() if settings.app_env == "development" else None,
            )
            db.add(owner)
            db.flush()
            tok = issue_account_token(db, owner, "INVITE")
            send_account_email(
                owner.email,
                "Digi Room Inspect — Demo Owner setup",
                f"Set your password:\n{settings.public_base_url.rstrip('/')}/set-password?token={tok}\n",
            )
            print(f"Created demo owner ({owner.email}) and queued invite via SMTP.")

        # Ensure supervisors Sam and Lee
        def ensure_sup(name: str, email: str) -> User:
            u = db.scalar(select(User).where(User.email == email))
            if u is None:
                u = User(name=name, email=email, role="SUPERVISOR", active=True)
                db.add(u)
                db.flush()
                tok = issue_account_token(db, u, "INVITE")
                send_account_email(
                    u.email,
                    "Digi Room Inspect — Supervisor invite",
                    f"Hello {u.name},\nSet your password:\n{settings.public_base_url.rstrip('/')}/set-password?token={tok}\n",
                )
                print(f"Created demo supervisor ({u.email}) and queued invite via SMTP.")
            return u

        sam = ensure_sup("Sam", "sam@example.test")
        lee = ensure_sup("Lee", "lee@example.test")

        # Ensure Garden Suites and Harbour Stay
        def ensure_prop(code: str, name: str, kind: str, address: str) -> Property:
            p = db.scalar(select(Property).where(Property.code == code))
            if p is None:
                today = local_date_for(now_utc(), settings.default_timezone)
                p = Property(
                    code=code,
                    name=name,
                    kind=kind,
                    address=address,
                    timezone=settings.default_timezone,
                    send_at_local=settings.default_report_send_time,
                    reports_enabled=bool(owner.verified_at),
                    active=True,
                    activated_date=today,
                    version=1,
                )
                db.add(p)
                db.flush()
                db.add(
                    PropertyVersion(
                        property_id=p.id,
                        effective_from=today,
                        settings_json={
                            "name": p.name,
                            "timezone": p.timezone,
                            "send_at_local": p.send_at_local,
                            "reports_enabled": p.reports_enabled,
                        },
                    )
                )
                create_initial_checklist_version(db, p.id, owner.id)
                print(f"Created property: {name} ({code})")
            return p

        garden = ensure_prop("GARDEN", "Garden Suites", "MIXED", "14 Park Avenue, Bengaluru")
        harbour = ensure_prop("HARBOUR", "Harbour Stay", "SERVICED_APARTMENT", "8 Quay Road, Kochi")

        # Ensure recipients
        for p in (garden, harbour):
            rec = db.scalar(
                select(ReportRecipient).where(
                    ReportRecipient.property_id == p.id,
                    ReportRecipient.admin_user_id == owner.id,
                )
            )
            if rec is None:
                db.add(ReportRecipient(property_id=p.id, admin_user_id=owner.id, enabled=True))

        # Ensure assignments (Sam -> Garden only, Lee -> Harbour only)
        def ensure_assign(p: Property, u: User) -> None:
            ex = db.scalar(
                select(Assignment).where(
                    Assignment.property_id == p.id,
                    Assignment.user_id == u.id,
                    Assignment.revoked_at.is_(None),
                )
            )
            if ex is None:
                db.add(Assignment(property_id=p.id, user_id=u.id, assigned_by=owner.id))

        ensure_assign(garden, sam)
        ensure_assign(harbour, lee)

        # Ensure Section 13 rooms
        def ensure_room(p: Property, number: str, floor: str, rt_code: str) -> Room:
            norm = number.strip().upper()
            r = db.scalar(
                select(Room).where(Room.property_id == p.id, Room.number_norm == norm)
            )
            if r is None:
                today = local_date_for(now_utc(), p.timezone)
                rt = rts[rt_code]
                r = Room(
                    property_id=p.id,
                    number=number,
                    number_norm=norm,
                    floor=floor,
                    room_type_id=rt.id,
                    features_json=dict(rt.feature_defaults),
                    active_from=today,
                )
                db.add(r)
                db.flush()
                record_room_version(db, r, rt, today)
            return r

        ensure_room(garden, "101", "1", "DELUXE")
        ensure_room(garden, "102", "1", "SUITE")
        ensure_room(garden, "201", "2", "BHK2")
        ensure_room(garden, "301", "3", "BHK3")
        ensure_room(garden, "302", "3", "STUDIO")
        ensure_room(harbour, "101", "1", "BHK1")

        today = local_date_for(now_utc(), settings.default_timezone)
        ensure_roster_for_date(db, garden, today)
        ensure_roster_for_date(db, harbour, today)
        db.commit()
        print("Seeded Garden Suites and Harbour Stay fixtures idempotently.")


def cmd_cleanup_photos(args: argparse.Namespace) -> None:
    from app.services.retention import run_photo_retention_cleanup

    with get_session_factory()() as db:
        result = run_photo_retention_cleanup(
            db,
            retention_days=args.days,
            dry_run=args.dry_run,
        )
    prefix = "[DRY RUN] " if result.get("dry_run") else ""
    mb = result.get("bytes_freed", 0) / (1024 * 1024)
    print(
        f"{prefix}Retention ({result.get('retention_days', 'off')} days): "
        f"expired={result.get('expired_photos', 0)}, "
        f"discarded={result.get('discarded_photos', 0)}, "
        f"skipped_unsafe={result.get('skipped_unsafe', 0)}, "
        f"freed={mb:.2f} MiB"
    )


def _floor_from_room_number(number: str) -> str:
    match = re.search(r"(\d+)", number)
    if not match:
        return "1"
    digits = match.group(1)
    if len(digits) >= 3:
        return digits[:-2]
    return "1"


# Entry tuple: (number, sub_rooms, wing_or_none, floor_override_or_none)
SeedRoomSpec = tuple[str, list[str], str | None, str | None]

PROPERTY_ROOM_SEED: dict[str, list[tuple[str, list[SeedRoomSpec]]]] = {
    "H2SUITES": [
        (
            "BHK2_STD",
            [
                ("F.102", ["103", "104"], "A Wing", None),
                ("F.202", ["203", "204"], "A Wing", None),
                ("F.302", ["303", "304"], "A Wing", None),
                ("F.402", ["403", "404"], "A Wing", None),
                ("F.502", ["503", "504"], "A Wing", None),
                ("F.602", ["603", "604"], "A Wing", None),
            ],
        ),
        (
            "BHK2_PREM",
            [
                ("F.101", ["101", "102"], "A Wing", None),
                ("F.201", ["201", "202"], "A Wing", None),
            ],
        ),
        (
            "BHK1",
            [
                ("R.302", [], "A Wing", None),
                ("R.402", [], "A Wing", None),
                ("R.502", [], "A Wing", None),
            ],
        ),
        (
            "SUITE",
            [
                ("R.301", [], "A Wing", None),
                ("R.401", [], "A Wing", None),
                ("R.501", [], "A Wing", None),
            ],
        ),
        (
            "DELUXE",
            [
                ("R.601", [], "A Wing", None),
                ("R.602", [], "A Wing", None),
            ],
        ),
        (
            "STUDIO",
            [
                (f"1{fl}0{unit}", [], "B Wing", str(fl))
                for fl in range(1, 7)
                for unit in (1, 2)
            ],
        ),
    ],
    "H2RESIDENCY": [
        (
            "BHK2",
            [
                ("F.102", ["102 A", "102 B"], None, None),
                ("F.201", ["201 A", "201 B"], None, None),
                ("F.301", ["301 A", "301 B"], None, None),
                ("F.302", ["302 A", "302 B"], None, None),
                ("F.401", ["401 A", "401 B"], None, None),
                ("F.501", ["501 A", "501 B"], None, None),
                ("F.602", ["602 A", "602 B"], None, None),
                ("F.701", ["701 A", "701 B"], None, None),
                ("F.702", ["702 A", "702 B"], None, None),
                ("F.802", ["802 A", "802 B"], None, None),
            ],
        ),
        (
            "BHK3",
            [
                ("F.803", ["803 A", "803 B", "803 C"], None, None),
                ("F.903", ["903 A", "903 B", "903 C"], None, None),
            ],
        ),
        (
            "STUDIO",
            [
                (n, [], None, None)
                for n in (
                    "R.203",
                    "R.204",
                    "R.205",
                    "R.303",
                    "R.304",
                    "R.305",
                    "R.403",
                    "R.404",
                    "R.405",
                    "R.503",
                    "R.504",
                    "R.505",
                    "R.603",
                    "R.604",
                    "R.605",
                    "R.1002",
                    "R.1003",
                )
            ],
        ),
        ("SUITE", [("R.1001", [], None, None)]),
        ("DELUXE", [("R.703 A", [], None, None), ("R.703 B", [], None, None)]),
    ],
}


def cmd_reset_seed_properties(args: argparse.Namespace) -> None:
    if not args.yes:
        confirm = input(
            "This will DELETE all rooms, rosters, inspections, photos, and reports for "
            "Home2 Apartments (H2SUITES) and Home2 Residency (H2RESIDENCY) and seed the "
            "new inventory. Type YES to continue: "
        ).strip()
        if confirm != "YES":
            print("Cancelled.")
            sys.exit(1)

    storage = get_storage()
    storage_keys_to_delete: list[str] = []

    with get_session_factory()() as db:
        rts = {rt.code: rt for rt in ensure_room_types_seeded(db)}
        props = list(
            db.scalars(
                select(Property).where(Property.code.in_(list(PROPERTY_ROOM_SEED.keys())))
            ).all()
        )
        if not props:
            print("No matching properties found (H2SUITES / H2RESIDENCY).", file=sys.stderr)
            sys.exit(1)

        prop_ids = [p.id for p in props]

        rep_ids = list(
            db.scalars(select(Report.id).where(Report.property_id.in_(prop_ids))).all()
        )
        for key_col in (Report.storage_key, Report.summary_storage_key):
            for k in db.scalars(select(key_col).where(Report.property_id.in_(prop_ids))).all():
                if k:
                    storage_keys_to_delete.append(k)

        insp_ids = list(
            db.scalars(select(Inspection.id).where(Inspection.property_id.in_(prop_ids))).all()
        )
        if insp_ids:
            for k in db.scalars(
                select(Photo.storage_key).where(Photo.inspection_id.in_(insp_ids))
            ).all():
                if k:
                    storage_keys_to_delete.append(k)
            for k in db.scalars(
                select(Photo.thumb_key).where(Photo.inspection_id.in_(insp_ids))
            ).all():
                if k:
                    storage_keys_to_delete.append(k)

        # Delete in strict FK dependency order
        if rep_ids:
            db.execute(delete(Delivery).where(Delivery.report_id.in_(rep_ids)))
            db.execute(delete(DailyDispatch).where(DailyDispatch.report_id.in_(rep_ids)))
            db.execute(delete(Report).where(Report.id.in_(rep_ids)))

        prop_id_strs = {str(pid) for pid in prop_ids}
        rep_id_strs = {str(rid) for rid in rep_ids}
        for job in db.scalars(select(Job)).all():
            payload = job.payload or {}
            if (
                str(payload.get("property_id", "")) in prop_id_strs
                or str(payload.get("report_id", "")) in rep_id_strs
            ):
                db.delete(job)

        db.execute(delete(Issue).where(Issue.property_id.in_(prop_ids)))
        if insp_ids:
            db.execute(text("ALTER TABLE annotations DISABLE TRIGGER trg_annotations_append_only"))
            db.execute(text("ALTER TABLE photos DISABLE TRIGGER trg_photos_immutable"))
            db.execute(text("ALTER TABLE answers DISABLE TRIGGER trg_answers_immutable"))
            db.execute(text("ALTER TABLE inspections DISABLE TRIGGER trg_inspections_immutable"))
            try:
                db.execute(delete(Annotation).where(Annotation.inspection_id.in_(insp_ids)))
                db.execute(delete(Photo).where(Photo.inspection_id.in_(insp_ids)))
                db.execute(delete(Answer).where(Answer.inspection_id.in_(insp_ids)))
                # Break parent_id self-references cleanly before deleting inspections
                db.execute(
                    Inspection.__table__.update()
                    .where(Inspection.property_id.in_(prop_ids))
                    .values(parent_id=None)
                )
                db.execute(delete(Inspection).where(Inspection.id.in_(insp_ids)))
            finally:
                db.execute(text("ALTER TABLE inspections ENABLE TRIGGER trg_inspections_immutable"))
                db.execute(text("ALTER TABLE answers ENABLE TRIGGER trg_answers_immutable"))
                db.execute(text("ALTER TABLE photos ENABLE TRIGGER trg_photos_immutable"))
                db.execute(text("ALTER TABLE annotations ENABLE TRIGGER trg_annotations_append_only"))

        db.execute(delete(Roster).where(Roster.property_id.in_(prop_ids)))
        db.execute(delete(Shift).where(Shift.property_id.in_(prop_ids)))
        db.execute(delete(RoomVersion).where(RoomVersion.property_id.in_(prop_ids)))
        db.execute(delete(Room).where(Room.property_id.in_(prop_ids)))

        seeded_counts: dict[str, int] = {}
        for p in props:
            p.last_scheduled_date = None
            today = local_date_for(now_utc(), p.timezone)
            count = 0
            for rt_code, entries in PROPERTY_ROOM_SEED.get(p.code, []):
                rt = rts[rt_code]
                for num, sub_rooms, wing, floor_override in entries:
                    norm = num.strip().upper()
                    features = dict(rt.feature_defaults)
                    if sub_rooms:
                        features["sub_rooms"] = list(sub_rooms)
                    room = Room(
                        property_id=p.id,
                        number=num,
                        number_norm=norm,
                        wing=wing,
                        floor=floor_override or _floor_from_room_number(num),
                        room_type_id=rt.id,
                        features_json=features,
                        active_from=today,
                    )
                    db.add(room)
                    db.flush()
                    record_room_version(db, room, rt, today)
                    count += 1
            ensure_roster_for_date(db, p, today)
            seeded_counts[p.name] = count

        db.commit()

    for key in storage_keys_to_delete:
        with contextlib.suppress(OSError):
            storage.delete(key)

    for pname, cnt in seeded_counts.items():
        print(f"Reset & seeded {pname}: {cnt} rooms (cleaned {len(storage_keys_to_delete)} files).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Digi Room Inspect management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_admin = sub.add_parser("create-admin", help="Bootstrap an Admin account")
    p_admin.add_argument("--name", default=None)
    p_admin.add_argument("--email", default=None)
    p_admin.set_defaults(func=cmd_create_admin)

    p_seed = sub.add_parser("seed-demo", help="Seed local Section 13 demo fixtures (dev only)")
    p_seed.set_defaults(func=cmd_seed_demo)

    p_clean = sub.add_parser("cleanup-photos", help="Expire raw photos older than retention window (keeps PDFs)")
    p_clean.add_argument("--days", type=int, default=None, help="Override PHOTO_RETENTION_DAYS")
    p_clean.add_argument("--dry-run", action="store_true", help="Preview without deleting files")
    p_clean.set_defaults(func=cmd_cleanup_photos)

    p_reset = sub.add_parser(
        "reset-seed-properties",
        help="Clear rooms/inspections/reports for H2SUITES & H2RESIDENCY and seed room inventory",
    )
    p_reset.add_argument("--yes", action="store_true", help="Confirm destructive reset without prompting")
    p_reset.set_defaults(func=cmd_reset_seed_properties)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.clock import local_date_for, now_utc, set_clock_override
from app.core.config import get_settings
from app.core.security import digest_token
from app.models import AuditEvent, Delivery, Report, ReportRecipient, SessionRecord
from app.worker import run_worker_tick
from tests.conftest import login_client, make_synthetic_jpeg, seed_user


def _setup_basic_property(db_session, make_client):
    admin = seed_user(db_session, name="Admin", email_addr="admin@example.test", password="AdminPassword123!", role="ADMIN")
    sup1 = seed_user(db_session, name="Sup1", email_addr="sup1@example.test", password="SupPassword123!", role="SUPERVISOR")
    sup2 = seed_user(db_session, name="Sup2", email_addr="sup2@example.test", password="SupPassword123!", role="SUPERVISOR")

    ac = make_client()
    _, ac_csrf = login_client(ac, "admin@example.test", "AdminPassword123!")
    rt_map = {rt["code"]: rt["id"] for rt in ac.get("/api/v1/room-types").json()["items"]}
    prop = ac.post(
        "/api/v1/properties",
        headers={"X-CSRF-Token": ac_csrf},
        json={"code": "TEST", "name": "Test Inn", "kind": "HOTEL", "timezone": "Asia/Kolkata", "send_at_local": "00:05"},
    ).json()["property"]
    ac.put(f"/api/v1/properties/{prop['id']}/recipients", headers={"X-CSRF-Token": ac_csrf}, json={"admin_user_ids": [str(admin.id)]})
    ac.patch(f"/api/v1/properties/{prop['id']}", headers={"X-CSRF-Token": ac_csrf}, json={"reports_enabled": True})
    ver = ac.get(f"/api/v1/properties/{prop['id']}/assignments").json()["version"]
    ac.put(
        f"/api/v1/properties/{prop['id']}/assignments",
        headers={"X-CSRF-Token": ac_csrf},
        json={"version": ver, "supervisor_ids": [str(sup1.id), str(sup2.id)]},
    )
    room = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "001", "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
    ).json()["room"]
    return admin, sup1, sup2, ac, ac_csrf, prop, room, rt_map


def test_duplicate_room_normalization_and_leading_zeros(db_session, make_client):
    _, _, _, ac, ac_csrf, prop, room, rt_map = _setup_basic_property(db_session, make_client)
    assert room["number"] == "001"
    dup = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": " 001 ", "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
    )
    assert dup.status_code == 409


def test_draft_concurrency_validation_idempotency_and_immutability(db_session, make_client):
    _, _, _, ac, ac_csrf, prop, _, _ = _setup_basic_property(db_session, make_client)
    c1 = make_client()
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    c2 = make_client()
    _, c2_csrf = login_client(c2, "sup2@example.test", "SupPassword123!")

    roster = c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    s1 = c1.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": c1_csrf}).json()["shift"]
    s2 = c2.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": c2_csrf}).json()["shift"]

    # Sup1 starts draft; Sup2 gets conflict with Sup1's name
    d1 = c1.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c1_csrf},
        json={"roster_id": roster[0]["id"], "shift_id": s1["id"]},
    )
    assert d1.status_code == 201
    insp = d1.json()["inspection"]

    d2 = c2.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c2_csrf},
        json={"roster_id": roster[0]["id"], "shift_id": s2["id"]},
    )
    assert d2.status_code == 409
    assert "Sup1" in d2.json()["message"]

    # Corrupted JPEG rejected
    bad = c1.post(
        f"/api/v1/inspections/{insp['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("bad.jpg", b"not-a-jpeg", "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "BEDROOM", "version": str(insp["version"])},
    )
    assert bad.status_code == 415

    # Upload 2 photos => reject submit
    ver = insp["version"]
    cap_id = str(uuid.uuid4())
    j1 = make_synthetic_jpeg("bed", (30, 80, 120))
    u1 = c1.post(
        f"/api/v1/inspections/{insp['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("1.jpg", j1, "image/jpeg")},
        data={"capture_id": cap_id, "view_code": "BEDROOM", "version": str(ver)},
    )
    assert u1.status_code == 201
    ver = u1.json()["version"]

    # Repeating identical capture_id is idempotent (no duplicate photo)
    u1_retry = c1.post(
        f"/api/v1/inspections/{insp['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("1.jpg", j1, "image/jpeg")},
        data={"capture_id": cap_id, "view_code": "BEDROOM", "version": str(ver)},
    )
    assert u1_retry.status_code == 201
    assert u1_retry.json()["photo"]["id"] == u1.json()["photo"]["id"]

    j2 = make_synthetic_jpeg("bath", (60, 110, 150))
    ver = c1.post(
        f"/api/v1/inspections/{insp['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("2.jpg", j2, "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "BATHROOM", "version": str(ver)},
    ).json()["version"]

    # Fill answers with one missing failure note + invalid N/A on mandatory item
    items = insp["checklist_snapshot"]["items"]
    answers = []
    for it in items:
        if it["item_key"] == "entry.doors_windows":
            answers.append({"item_key": it["item_key"], "result": "FAIL", "note": ""})
        elif it["item_key"] == "general.cleanliness":
            answers.append({"item_key": it["item_key"], "result": "NA", "note": "skip"})
        else:
            answers.append({"item_key": it["item_key"], "result": "PASS", "note": None})
    ver = c1.patch(
        f"/api/v1/inspections/{insp['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"version": ver, "answers": answers},
    ).json()["version"]

    bad_sub = c1.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "APPROVED"},
    )
    assert bad_sub.status_code == 422
    assert "entry.doors_windows" in bad_sub.json()["fields"]
    assert "general.cleanliness" in bad_sub.json()["fields"]
    assert "photos" not in bad_sub.json()["fields"]

    # Fix answers & add 3rd photo; test manipulated outcome rejected
    ver = c1.patch(
        f"/api/v1/inspections/{insp['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={
            "version": ver,
            "answers": [
                {"item_key": "entry.doors_windows", "result": "FAIL", "note": "Latch sticks"},
                {"item_key": "general.cleanliness", "result": "PASS", "note": None},
            ],
        },
    ).json()["version"]
    j3 = make_synthetic_jpeg("overview", (90, 140, 180))
    ver = c1.post(
        f"/api/v1/inspections/{insp['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("3.jpg", j3, "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "OVERVIEW", "version": str(ver)},
    ).json()["version"]

    wrong_outcome = c1.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "APPROVED"},
    )
    assert wrong_outcome.status_code == 422

    # Valid submission + idempotent replay
    idem = str(uuid.uuid4())
    ok1 = c1.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": idem},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert ok1.status_code == 200
    ok2 = c1.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": idem},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert ok2.status_code == 200
    assert ok1.json() == ok2.json()

    # DB immutability trigger prevents editing submitted inspection directly
    with pytest.raises(DBAPIError, match="immutable"):
        db_session.execute(
            text("UPDATE inspections SET outcome = 'APPROVED' WHERE id = :id"),
            {"id": insp["id"]},
        )
        db_session.commit()
    db_session.rollback()


def test_smtp_uncertain_and_recipient_removal(db_session, make_client, smtp_sink):
    admin, _, _, ac, ac_csrf, prop, _, _ = _setup_basic_property(db_session, make_client)
    # Advance to next morning so daily report + dispatch are queued
    set_clock_override(lambda: datetime(2026, 12, 19, 18, 35, 0, tzinfo=UTC))
    smtp_sink.fail_mode = "disconnect_after_data"
    run_worker_tick(db_session, "w1")
    _, ac_csrf = login_client(ac, "admin@example.test", "AdminPassword123!")

    reps = ac.get(f"/api/v1/properties/{prop['id']}/reports").json()["items"]
    assert len(reps) == 1
    # Report PDF remains downloadable even though SMTP disconnected!
    assert reps[0]["state"] == "READY"
    assert reps[0]["deliveries"][0]["state"] == "UNKNOWN"
    assert ac.get(f"/api/v1/reports/{reps[0]['id']}/download").status_code == 200

    # Test recipient removal cancels queued resend delivery
    smtp_sink.fail_mode = None
    resend = ac.post(
        f"/api/v1/reports/{reps[0]['id']}/resend",
        headers={"X-CSRF-Token": ac_csrf},
        json={"reason": "Verify recipient check"},
    )
    assert resend.status_code == 202
    rec = db_session.query(ReportRecipient).filter_by(property_id=uuid.UUID(prop["id"]), admin_user_id=admin.id).one()
    rec.enabled = False
    db_session.commit()
    run_worker_tick(db_session, "w1")
    rep_after = ac.get(f"/api/v1/reports/{reps[0]['id']}").json()["report"]
    assert any(d["state"] == "CANCELLED" for d in rep_after["deliveries"])
    assert len(smtp_sink.messages) == 0


def test_midnight_rollover_blocks_submit_until_moved(db_session, make_client):
    _, _, _, ac, ac_csrf, prop, _, _ = _setup_basic_property(db_session, make_client)
    c1 = make_client()
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    roster = c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    s1 = c1.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": c1_csrf}).json()["shift"]
    insp = c1.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c1_csrf},
        json={"roster_id": roster[0]["id"], "shift_id": s1["id"]},
    ).json()["inspection"]
    ver = insp["version"]
    # Move clock past midnight IST (2026-12-19 18:31 UTC = 2026-12-20 00:01 IST)
    set_clock_override(lambda: datetime(2026, 12, 19, 18, 31, 0, tzinfo=UTC))
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    sub = c1.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "APPROVED"},
    )
    assert sub.status_code == 409
    assert sub.json()["code"] == "DAY_ROLLED_OVER"
    moved = c1.post(
        f"/api/v1/inspections/{insp['id']}/move-to-today",
        headers={"X-CSRF-Token": c1_csrf},
        json={"version": ver},
    )
    assert moved.status_code == 200
    assert moved.json()["inspection"]["work_date"] == "2026-12-20"


def test_admin_edit_room_and_supervisor_details(db_session, make_client):
    _, sup1, _, ac, ac_csrf, prop, room, rt_map = _setup_basic_property(db_session, make_client)

    # Create a second room to test duplicate rename rejection
    ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "002", "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
    )
    dup_edit = ac.patch(
        f"/api/v1/properties/{prop['id']}/rooms/{room['id']}",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": " 002 "},
    )
    assert dup_edit.status_code == 409

    # Valid edit: rename, change wing, floor, room type, and features
    edited_room = ac.patch(
        f"/api/v1/properties/{prop['id']}/rooms/{room['id']}",
        headers={"X-CSRF-Token": ac_csrf},
        json={
            "number": "A-101",
            "wing": "A Wing",
            "floor": "2",
            "room_type_id": rt_map["BHK2"],
            "features": {
                "bedrooms": 2,
                "bathrooms": 2,
                "living_area": True,
                "kitchen": True,
                "balcony": True,
            },
        },
    )
    assert edited_room.status_code == 200, edited_room.text
    r_data = edited_room.json()["room"]
    assert r_data["number"] == "A-101"
    assert r_data["wing"] == "A Wing"
    assert r_data["floor"] == "2"
    assert r_data["room_type_code"] == "BHK2"
    assert r_data["features"]["balcony"] is True

    # Edit supervisor name & email: revokes existing sessions and clears verification
    sup_c = make_client()
    login_client(sup_c, "sup1@example.test", "SupPassword123!")
    assert sup_c.get("/api/v1/properties").status_code == 200

    edited_user = ac.patch(
        f"/api/v1/users/{sup1.id}",
        headers={"X-CSRF-Token": ac_csrf},
        json={"name": "Samir Patel", "email": "samir@example.test"},
    )
    assert edited_user.status_code == 200, edited_user.text
    u_data = edited_user.json()["user"]
    assert u_data["name"] == "Samir Patel"
    assert u_data["email"] == "samir@example.test"
    assert u_data["verified"] is False
    # Old session was revoked by email change
    assert sup_c.get("/api/v1/properties").status_code == 401

    # Re-login with new email and test user-centric property assignment update
    _, sup_csrf = login_client(sup_c, "samir@example.test", "SupPassword123!")
    assert len(sup_c.get("/api/v1/properties").json()["items"]) == 1

    unassign = ac.put(
        f"/api/v1/users/{sup1.id}/assignments",
        headers={"X-CSRF-Token": ac_csrf},
        json={"property_ids": []},
    )
    assert unassign.status_code == 200, unassign.text
    assert sup_c.get("/api/v1/properties").json()["items"] == []
    assert sup_csrf


def test_supervisor_multiple_properties_and_shift_switch(db_session, make_client):
    _, sup1, _, ac, ac_csrf, prop1, _, _ = _setup_basic_property(db_session, make_client)
    prop2 = ac.post(
        "/api/v1/properties",
        headers={"X-CSRF-Token": ac_csrf},
        json={"code": "SECOND", "name": "Second Stay", "kind": "HOTEL", "timezone": "Asia/Kolkata", "send_at_local": "00:05"},
    ).json()["property"]

    # Assign sup1 to BOTH properties via user-centric assignments endpoint
    assign = ac.put(
        f"/api/v1/users/{sup1.id}/assignments",
        headers={"X-CSRF-Token": ac_csrf},
        json={"property_ids": [prop1["id"], prop2["id"]]},
    )
    assert assign.status_code == 200, assign.text

    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, "sup1@example.test", "SupPassword123!")
    listing = sup_c.get("/api/v1/properties").json()
    assert len(listing["items"]) == 2
    assert listing["active_shift"] is None

    # Open shift at prop1
    s1 = sup_c.post(f"/api/v1/properties/{prop1['id']}/shifts", headers={"X-CSRF-Token": sup_csrf})
    assert s1.status_code == 201
    listing_open = sup_c.get("/api/v1/properties").json()
    assert listing_open["active_shift"]["property_id"] == prop1["id"]
    assert listing_open["active_shift"]["property_name"] == "Test Inn"

    # Attempting to open a second shift at prop2 fails clearly naming Test Inn
    conflict = sup_c.post(f"/api/v1/properties/{prop2['id']}/shifts", headers={"X-CSRF-Token": sup_csrf})
    assert conflict.status_code == 409
    assert "Test Inn" in conflict.json()["message"]

    # After closing prop1 shift, sup1 can open shift at prop2
    assert sup_c.post(f"/api/v1/shifts/{s1.json()['shift']['id']}/close", headers={"X-CSRF-Token": sup_csrf}, json={}).status_code == 200
    s2 = sup_c.post(f"/api/v1/properties/{prop2['id']}/shifts", headers={"X-CSRF-Token": sup_csrf})
    assert s2.status_code == 201
    assert sup_c.get("/api/v1/properties").json()["active_shift"]["property_id"] == prop2["id"]


def test_start_inspection_auto_manages_shift_without_shift_id(db_session, make_client):
    _, sup1, _, ac, ac_csrf, prop1, _, _ = _setup_basic_property(db_session, make_client)
    rt_map = {rt["code"]: rt["id"] for rt in ac.get("/api/v1/room-types").json()["items"]}
    prop2 = ac.post(
        "/api/v1/properties",
        headers={"X-CSRF-Token": ac_csrf},
        json={"code": "SECOND2", "name": "Second Inn", "kind": "HOTEL", "timezone": "Asia/Kolkata", "send_at_local": "00:05"},
    ).json()["property"]
    ac.post(
        f"/api/v1/properties/{prop2['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "201", "floor": "2", "room_type_id": rt_map["DELUXE"], "include_today": True},
    )
    ac.put(
        f"/api/v1/users/{sup1.id}/assignments",
        headers={"X-CSRF-Token": ac_csrf},
        json={"property_ids": [prop1["id"], prop2["id"]]},
    )

    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, "sup1@example.test", "SupPassword123!")

    # Start inspection at prop1 with NO shift_id => shift created silently
    r1 = sup_c.get(f"/api/v1/properties/{prop1['id']}/roster").json()["items"][0]
    insp1 = sup_c.post(
        f"/api/v1/properties/{prop1['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r1["id"]},
    )
    assert insp1.status_code == 201, insp1.text
    insp1_id = insp1.json()["inspection"]["id"]

    # Discard draft at prop1, then tap room at prop2 with NO shift_id => auto-switches shift silently
    sup_c.post(
        f"/api/v1/inspections/{insp1_id}/discard",
        headers={"X-CSRF-Token": sup_csrf},
        json={"reason": "Test switch"},
    )
    r2 = sup_c.get(f"/api/v1/properties/{prop2['id']}/roster").json()["items"][0]
    insp2 = sup_c.post(
        f"/api/v1/properties/{prop2['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r2["id"]},
    )
    assert insp2.status_code == 201, insp2.text
    assert insp2.json()["inspection"]["property_id"] == prop2["id"]



def test_manual_send_report_to_selected_admin(db_session, make_client, smtp_sink):
    _, _, _, ac, ac_csrf, prop, _, _ = _setup_basic_property(db_session, make_client)
    other_admin = seed_user(
        db_session,
        name="Ops Manager",
        email_addr="ops@example.test",
        password="OpsPassword123!",
        role="ADMIN",
        verified=True,
    )
    unverified_admin = seed_user(
        db_session,
        name="Unverified Admin",
        email_addr="unv@example.test",
        password="UnvPassword123!",
        role="ADMIN",
        verified=False,
    )

    # Create a ready daily report via worker
    set_clock_override(lambda: datetime(2026, 12, 19, 18, 35, 0, tzinfo=UTC))
    run_worker_tick(db_session, "w1")
    _, ac_csrf = login_client(ac, "admin@example.test", "AdminPassword123!")
    smtp_sink.clear()

    rep = ac.get(f"/api/v1/properties/{prop['id']}/reports").json()["items"][0]
    assert rep["state"] == "READY"

    # Unverified admin must be rejected
    bad = ac.post(
        f"/api/v1/reports/{rep['id']}/send-to-admins",
        headers={"X-CSRF-Token": ac_csrf},
        json={"recipient_user_ids": [str(unverified_admin.id)]},
    )
    assert bad.status_code == 422

    # Verified admin receives the PDF even without being on auto-mail recipient list
    ok = ac.post(
        f"/api/v1/reports/{rep['id']}/send-to-admins",
        headers={"X-CSRF-Token": ac_csrf},
        json={"recipient_user_ids": [str(other_admin.id)], "note": "Please review today."},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["sent_to"] == ["ops@example.test"]
    assert len(smtp_sink.messages) == 1
    assert smtp_sink.messages[0].rcpt_to == ["ops@example.test"]
    assert "Please review today." in smtp_sink.messages[0].raw_bytes.decode("utf-8", errors="ignore")


def test_photo_retention_cleanup_safety(db_session, make_client, smtp_sink):
    from datetime import timedelta

    from app.models import Photo
    from app.services.retention import run_photo_retention_cleanup
    from app.services.storage import get_storage

    _, _, _, ac, ac_csrf, prop, _, _ = _setup_basic_property(db_session, make_client)
    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, "sup1@example.test", "SupPassword123!")

    roster = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    shift = sup_c.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": sup_csrf}).json()["shift"]
    insp = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": roster[0]["id"], "shift_id": shift["id"]},
    ).json()["inspection"]

    answers = [{"item_key": it["item_key"], "result": "PASS", "note": None} for it in insp["checklist_snapshot"]["items"]]
    ver = sup_c.patch(
        f"/api/v1/inspections/{insp['id']}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"version": insp["version"], "answers": answers},
    ).json()["version"]

    photo_ids = []
    for idx, view in enumerate(["BEDROOM", "BATHROOM", "OVERVIEW"]):
        jpg = make_synthetic_jpeg(view, (40 + idx * 30, 80, 140))
        res = sup_c.post(
            f"/api/v1/inspections/{insp['id']}/photos",
            headers={"X-CSRF-Token": sup_csrf},
            files={"file": (f"{view}.jpg", jpg, "image/jpeg")},
            data={"capture_id": str(uuid.uuid4()), "view_code": view, "version": str(ver)},
        )
        assert res.status_code == 201
        ver = res.json()["version"]
        photo_ids.append(res.json()["photo"]["id"])

    sub = sup_c.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": sup_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "APPROVED"},
    )
    assert sub.status_code == 200
    storage = get_storage()
    photo_rows = db_session.query(Photo).filter_by(inspection_id=uuid.UUID(insp["id"])).all()
    assert len(photo_rows) == 3
    assert all(storage.exists(p.storage_key) and storage.exists(p.thumb_key) for p in photo_rows)

    # 1. Jump 8 days ahead BEFORE daily PDF/email ran => MUST NOT delete
    future = datetime(2026, 12, 19, 18, 35, 0, tzinfo=UTC) + timedelta(days=8)
    set_clock_override(lambda: future)
    blocked = run_photo_retention_cleanup(db_session, retention_days=7)
    assert blocked["expired_photos"] == 0
    assert blocked["skipped_unsafe"] == 3
    assert all(storage.exists(p.storage_key) for p in photo_rows)

    # 2. Run worker on the following morning (2026-12-20 00:05 IST) so 2026-12-19 daily PDF is READY & ACCEPTED
    set_clock_override(lambda: datetime(2026, 12, 19, 18, 35, 0, tzinfo=UTC))
    run_worker_tick(db_session, "w-ret")
    _, ac_csrf = login_client(ac, "admin@example.test", "AdminPassword123!")
    rep = ac.get(f"/api/v1/properties/{prop['id']}/reports").json()["items"][0]
    assert rep["state"] == "READY"
    assert rep["deliveries"][0]["state"] == "ACCEPTED"

    # Within 7 days => MUST NOT delete yet
    too_early = run_photo_retention_cleanup(db_session, retention_days=7)
    assert too_early["expired_photos"] == 0
    assert all(storage.exists(p.storage_key) for p in photo_rows)

    # 3. After 8 days, dry-run reports 3 eligible without deleting
    set_clock_override(lambda: future)
    preview = run_photo_retention_cleanup(db_session, retention_days=7, dry_run=True)
    assert preview["expired_photos"] == 3
    assert all(storage.exists(p.storage_key) for p in photo_rows)

    # 4. Real cleanup deletes raw JPEGs, flips state='EXPIRED', keeps PDF downloadable
    cleaned = run_photo_retention_cleanup(db_session, retention_days=7, dry_run=False)
    assert cleaned["expired_photos"] == 3
    db_session.expire_all()
    after_photos = db_session.query(Photo).filter_by(inspection_id=uuid.UUID(insp["id"])).all()
    assert all(p.state == "EXPIRED" for p in after_photos)
    assert all(not storage.exists(p.storage_key) and not storage.exists(p.thumb_key) for p in after_photos)
    login_client(ac, "admin@example.test", "AdminPassword123!")
    assert ac.get(f"/api/v1/reports/{rep['id']}/download").status_code == 200
    assert photo_ids
    # Immutability trigger still blocks modifying metadata even on EXPIRED photos
    with pytest.raises(DBAPIError, match="immutable"):
        db_session.execute(
            text("UPDATE photos SET view_code = 'DEFECT' WHERE id = :id"),
            {"id": after_photos[0].id},
        )
        db_session.commit()
    db_session.rollback()


def test_single_super_admin_permissions(db_session, make_client):
    super_admin = seed_user(
        db_session,
        name="Super Owner",
        email_addr="super@example.test",
        password="SuperPassword123!",
        role="ADMIN",
        verified=True,
    )
    super_admin.is_super_admin = True
    db_session.commit()

    # Partial unique index enforces at most ONE Super Admin in the database
    other_admin = seed_user(
        db_session,
        name="Manager Admin",
        email_addr="manager@example.test",
        password="ManagerPassword123!",
        role="ADMIN",
        verified=True,
    )
    other_admin.is_super_admin = True
    with pytest.raises(DBAPIError):
        db_session.commit()
    db_session.rollback()

    mgr_c = make_client()
    _, mgr_csrf = login_client(mgr_c, "manager@example.test", "ManagerPassword123!")

    # Regular Admin does NOT see Super Admin in GET /users user list
    mgr_list = mgr_c.get("/api/v1/users").json()["items"]
    assert all(u["email"] != "super@example.test" for u in mgr_list)

    # Regular Admin CANNOT edit, delete, or send reset link to the Super Admin account
    assert (
        mgr_c.patch(
            f"/api/v1/users/{super_admin.id}",
            headers={"X-CSRF-Token": mgr_csrf},
            json={"name": "Hacked"},
        ).status_code
        == 403
    )
    assert (
        mgr_c.delete(
            f"/api/v1/users/{super_admin.id}",
            headers={"X-CSRF-Token": mgr_csrf},
        ).status_code
        == 403
    )
    assert (
        mgr_c.post(
            f"/api/v1/users/{super_admin.id}/invite",
            headers={"X-CSRF-Token": mgr_csrf},
        ).status_code
        == 403
    )

    # Regular Admin CAN create both Supervisor and Admin accounts
    sup_r = mgr_c.post(
        "/api/v1/users",
        headers={"X-CSRF-Token": mgr_csrf},
        json={
            "name": "Floor Sup",
            "email": "floorsup",
            "role": "SUPERVISOR",
            "password": "SupPassword123!",
        },
    )
    assert sup_r.status_code == 201, sup_r.text

    mgr_created_admin = mgr_c.post(
        "/api/v1/users",
        headers={"X-CSRF-Token": mgr_csrf},
        json={
            "name": "Manager Created Admin",
            "email": "mgr_admin@example.test",
            "role": "ADMIN",
            "password": "AdminPassword123!",
        },
    )
    assert mgr_created_admin.status_code == 201, mgr_created_admin.text

    # Regular Admin CANNOT deactivate or delete their own account
    mgr_me = mgr_c.get("/api/v1/auth/me").json()["user"]
    self_deact = mgr_c.patch(
        f"/api/v1/users/{mgr_me['id']}",
        headers={"X-CSRF-Token": mgr_csrf},
        json={"active": False},
    )
    assert self_deact.status_code == 409
    assert self_deact.json()["code"] == "CANNOT_DEACTIVATE_SELF"
    self_del = mgr_c.delete(
        f"/api/v1/users/{mgr_me['id']}",
        headers={"X-CSRF-Token": mgr_csrf},
    )
    assert self_del.status_code == 409
    assert self_del.json()["code"] == "CANNOT_DELETE_SELF"

    # Super Admin CAN create, edit, and deactivate Admin accounts
    sup_c = make_client()
    me, sup_csrf = login_client(sup_c, "super@example.test", "SuperPassword123!")
    assert me["is_super_admin"] is True
    assert (
        sup_c.patch(
            f"/api/v1/users/{me['id']}",
            headers={"X-CSRF-Token": sup_csrf},
            json={"active": False},
        ).status_code
        == 409
    )
    assert (
        sup_c.delete(
            f"/api/v1/users/{me['id']}",
            headers={"X-CSRF-Token": sup_csrf},
        ).status_code
        == 409
    )

    created_admin = sup_c.post(
        "/api/v1/users",
        headers={"X-CSRF-Token": sup_csrf},
        json={
            "name": "Second Admin",
            "email": "second@example.test",
            "role": "ADMIN",
            "password": "SecondPassword123!",
        },
    )
    assert created_admin.status_code == 201, created_admin.text
    sec_id = created_admin.json()["user"]["id"]

    upd = sup_c.patch(
        f"/api/v1/users/{sec_id}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"active": False},
    )
    assert upd.status_code == 200 and upd.json()["user"]["active"] is False


def test_bulk_exclude_rooms(db_session, make_client):
    _, sup, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    for num in ("102", "103"):
        r = ac.post(
            f"/api/v1/properties/{prop['id']}/rooms",
            headers={"X-CSRF-Token": ac_csrf},
            json={"number": num, "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
        )
        assert r.status_code == 201

    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, sup.email, "SupPassword123!")
    roster_items = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    ids_to_exclude = [it["id"] for it in roster_items if it["room_number"] in {"001", "102"}]

    # Blank reason fails with 422
    bad = sup_c.post(
        f"/api/v1/properties/{prop['id']}/roster/bulk-exclude",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_ids": ids_to_exclude, "exclusion_reason": "   "},
    )
    assert bad.status_code == 422

    res = sup_c.post(
        f"/api/v1/properties/{prop['id']}/roster/bulk-exclude",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_ids": ids_to_exclude, "exclusion_reason": "Guest checked in / occupied"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["excluded_count"] == 2
    assert res.json()["skipped_count"] == 0

    after = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()
    assert after["totals"]["excluded"] == 2
    assert after["totals"]["due"] == 1

    # Supervisor can also restore/include an accidentally excluded room back to pending
    restored = sup_c.patch(
        f"/api/v1/properties/{prop['id']}/roster/{ids_to_exclude[0]}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"excluded": False},
    )
    assert restored.status_code == 200 and restored.json()["excluded"] is False
    after_restore = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()
    assert after_restore["totals"]["excluded"] == 1
    assert after_restore["totals"]["due"] == 2


def test_partial_sub_room_exclusion_and_checklist(db_session, make_client):
    _, sup, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    flat_r = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={
            "number": "F.102",
            "floor": "1",
            "room_type_id": rt_map["BHK2"],
            "include_today": True,
            "features": {
                "bedrooms": 2,
                "bathrooms": 2,
                "living_area": True,
                "kitchen": True,
                "balcony": True,
                "sub_rooms": ["103", "104"],
            },
        },
    )
    assert flat_r.status_code == 201, flat_r.text

    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, sup.email, "SupPassword123!")
    roster = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    flat_roster = next(it for it in roster if it["room_number"] == "F.102")

    # Exclude only sub-room 103 -> flat remains PENDING with partial exclude
    ex1 = sup_c.patch(
        f"/api/v1/properties/{prop['id']}/roster/{flat_roster['id']}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"exclude_sub_rooms": ["103"], "exclusion_reason": "Guest checked in"},
    )
    assert ex1.status_code == 200, ex1.text
    assert ex1.json()["excluded"] is False

    # Inspecting F.102 skips Room 103 and includes Room 104
    insp = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": flat_roster["id"]},
    )
    assert insp.status_code == 201, insp.text
    groups = [it["group"] for it in insp.json()["inspection"]["checklist_snapshot"]["items"]]
    assert "Room 103" not in groups
    assert "Bathroom 103" not in groups
    assert "Room 104" in groups
    assert "Bathroom 104" in groups

    # Discard draft, exclude 104 too (so both 103 and 104 are excluded), then restore only 103
    insp_id = insp.json()["inspection"]["id"]
    assert sup_c.post(f"/api/v1/inspections/{insp_id}/discard", headers={"X-CSRF-Token": sup_csrf}, json={"reason": "test"}).status_code == 200
    ex2 = sup_c.patch(
        f"/api/v1/properties/{prop['id']}/roster/{flat_roster['id']}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"exclude_sub_rooms": ["104"], "exclusion_reason": "Also occupied"},
    )
    assert ex2.status_code == 200 and ex2.json()["excluded"] is True

    rest_one = sup_c.patch(
        f"/api/v1/properties/{prop['id']}/roster/{flat_roster['id']}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"restore_sub_rooms": ["103"]},
    )
    assert rest_one.status_code == 200 and rest_one.json()["excluded"] is False
    row_after = next(
        it
        for it in sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
        if it["id"] == flat_roster["id"]
    )
    assert [e["sub_room"] for e in row_after["excluded_sub_rooms"]] == ["104"]


def test_delete_user_and_reuse_identifier(db_session, make_client):
    super_admin = seed_user(
        db_session,
        name="Super Owner",
        email_addr="super@example.test",
        password="SuperPassword123!",
        role="ADMIN",
        verified=True,
    )
    super_admin.is_super_admin = True
    mgr = seed_user(
        db_session,
        name="Manager",
        email_addr="mgr@example.test",
        password="ManagerPassword123!",
        role="ADMIN",
        verified=True,
    )
    sup = seed_user(
        db_session,
        name="Temp Sup",
        email_addr="temp_sup",
        password="SupPassword123!",
        role="SUPERVISOR",
    )
    db_session.commit()

    mgr_c = make_client()
    _, mgr_csrf = login_client(mgr_c, "mgr@example.test", "ManagerPassword123!")

    # Regular Admin CANNOT delete Super Admin or other Admins, CAN delete Supervisors
    assert mgr_c.delete(f"/api/v1/users/{super_admin.id}", headers={"X-CSRF-Token": mgr_csrf}).status_code == 403
    del_sup = mgr_c.delete(f"/api/v1/users/{sup.id}", headers={"X-CSRF-Token": mgr_csrf})
    assert del_sup.status_code == 200, del_sup.text

    # Reuse the exact same username for a new supervisor
    recreated = mgr_c.post(
        "/api/v1/users",
        headers={"X-CSRF-Token": mgr_csrf},
        json={
            "name": "New Sup",
            "email": "temp_sup",
            "role": "SUPERVISOR",
            "password": "SupPassword123!",
        },
    )
    assert recreated.status_code == 201, recreated.text

    # Super Admin CAN delete regular Admin and reuse their email
    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, "super@example.test", "SuperPassword123!")
    del_mgr = sup_c.delete(f"/api/v1/users/{mgr.id}", headers={"X-CSRF-Token": sup_csrf})
    assert del_mgr.status_code == 200, del_mgr.text

    re_mgr = sup_c.post(
        "/api/v1/users",
        headers={"X-CSRF-Token": sup_csrf},
        json={
            "name": "Manager 2",
            "email": "mgr@example.test",
            "role": "ADMIN",
            "password": "ManagerPassword123!",
        },
    )
    assert re_mgr.status_code == 201, re_mgr.text


def test_seven_day_session_lifecycle(db_session, make_client, monkeypatch):
    seed_user(
        db_session,
        name="Session Admin",
        email_addr="session_admin@example.test",
        password="AdminPassword123!",
        role="ADMIN",
    )

    monkeypatch.setenv("SESSION_ABSOLUTE_HOURS", "168")
    monkeypatch.setenv("SESSION_IDLE_MINUTES", "10080")
    get_settings.cache_clear()
    try:
        t0 = datetime(2026, 12, 19, 8, 30, 0, tzinfo=UTC)
        set_clock_override(lambda: t0)

        c = make_client()
        login_resp = c.post(
            "/api/v1/auth/login",
            json={"email": "session_admin@example.test", "password": "AdminPassword123!"},
        )
        assert login_resp.status_code == 200

        set_cookie = login_resp.headers.get("set-cookie", "")
        assert "Max-Age=604800" in set_cookie

        raw_cookie = c.cookies.get("dri_session")
        assert raw_cookie
        sess = db_session.query(SessionRecord).filter_by(token_digest=digest_token(raw_cookie)).one()
        assert sess.created_at == t0
        assert sess.last_seen_at == t0
        assert sess.expires_at == t0 + timedelta(hours=168)

        # Active session remains valid well into the 7-day window and refreshes last_seen_at
        t1 = t0 + timedelta(hours=100)
        set_clock_override(lambda: t1)
        assert c.get("/api/v1/auth/me").status_code == 200
        db_session.expire_all()
        sess = db_session.query(SessionRecord).filter_by(id=sess.id).one()
        assert sess.last_seen_at == t1

        t2 = t0 + timedelta(hours=167, minutes=55)
        set_clock_override(lambda: t2)
        assert c.get("/api/v1/auth/me").status_code == 200
        db_session.expire_all()
        sess = db_session.query(SessionRecord).filter_by(id=sess.id).one()
        assert sess.last_seen_at == t2

        # Rejected at absolute expiry (168h), even with activity 5 minutes earlier
        t3 = t0 + timedelta(hours=168)
        set_clock_override(lambda: t3)
        expired_resp = c.get("/api/v1/auth/me")
        assert expired_resp.status_code == 401
        assert expired_resp.json()["code"] == "UNAUTHENTICATED"

        # Idle timeout rejects inactive session before 168h absolute expiry
        monkeypatch.setenv("SESSION_IDLE_MINUTES", "60")
        get_settings.cache_clear()
        set_clock_override(lambda: t0)
        c_idle = make_client()
        login_client(c_idle, "session_admin@example.test", "AdminPassword123!")
        idle_cookie = c_idle.cookies.get("dri_session")
        assert idle_cookie

        set_clock_override(lambda: t0 + timedelta(minutes=59))
        assert c_idle.get("/api/v1/auth/me").status_code == 200

        t_idle_expired = t0 + timedelta(minutes=59 + 60)
        set_clock_override(lambda: t_idle_expired)
        idle_resp = c_idle.get("/api/v1/auth/me")
        assert idle_resp.status_code == 401
        assert "inactivity" in idle_resp.json()["message"].lower()
        db_session.expire_all()
        idle_sess = db_session.query(SessionRecord).filter_by(token_digest=digest_token(idle_cookie)).one()
        assert idle_sess.revoked_at == t_idle_expired

        # Revoked session via logout is rejected even if old cookie is replayed
        monkeypatch.setenv("SESSION_IDLE_MINUTES", "10080")
        get_settings.cache_clear()
        set_clock_override(lambda: t0)
        c_rev = make_client()
        _, rev_csrf = login_client(c_rev, "session_admin@example.test", "AdminPassword123!")
        rev_cookie = c_rev.cookies.get("dri_session")
        assert rev_cookie
        out_resp = c_rev.post("/api/v1/auth/logout", headers={"X-CSRF-Token": rev_csrf})
        assert out_resp.status_code == 200

        db_session.expire_all()
        rev_sess = db_session.query(SessionRecord).filter_by(token_digest=digest_token(rev_cookie)).one()
        assert rev_sess.revoked_at is not None

        c_replay = make_client()
        c_replay.cookies.set("dri_session", rev_cookie)
        replay_resp = c_replay.get("/api/v1/auth/me")
        assert replay_resp.status_code == 401
    finally:
        get_settings.cache_clear()


def test_supervisor_on_demand_pdf_60_day_window_and_audit(db_session, make_client):
    _, sup1, sup2, ac, ac_csrf, prop, _, _ = _setup_basic_property(db_session, make_client)
    other_prop = ac.post(
        "/api/v1/properties",
        headers={"X-CSRF-Token": ac_csrf},
        json={"code": "OTHER", "name": "Other Inn", "kind": "HOTEL", "timezone": "Asia/Kolkata", "send_at_local": "00:05"},
    ).json()["property"]

    sup_c = make_client()
    login_client(sup_c, "sup1@example.test", "SupPassword123!")

    today_ist = local_date_for(now_utc(), "Asia/Kolkata")

    # 1. Assigned supervisor downloads today's PDF on demand without creating Report rows
    r_today = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert r_today.status_code == 200
    assert r_today.headers["content-type"] == "application/pdf"
    assert r_today.content.startswith(b"%PDF-")
    assert "attachment;" in r_today.headers.get("content-disposition", "")
    assert db_session.query(Report).count() == 0

    # Download action is recorded in audit_events
    ev = (
        db_session.query(AuditEvent)
        .filter_by(actor_id=sup1.id, action="report.downloaded")
        .one()
    )
    assert ev.details_json["scope"] == "on_demand_daily"
    assert ev.details_json["work_date"] == today_ist.isoformat()

    # 2. Exactly 60 days ago is allowed; 61 days ago and future dates are rejected
    d_60 = (today_ist - timedelta(days=60)).isoformat()
    r_60 = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf?work_date={d_60}")
    assert r_60.status_code == 200
    assert r_60.content.startswith(b"%PDF-")
    assert db_session.query(Report).count() == 0

    d_61 = (today_ist - timedelta(days=61)).isoformat()
    r_61 = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf?work_date={d_61}")
    assert r_61.status_code == 422
    assert r_61.json()["code"] == "DATE_OUT_OF_RANGE"

    d_future = (today_ist + timedelta(days=1)).isoformat()
    r_future = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf?work_date={d_future}")
    assert r_future.status_code == 422
    assert r_future.json()["code"] == "INVALID_SCOPE"

    # 3. Unassigned property is denied with 404
    assert sup_c.get(f"/api/v1/properties/{other_prop['id']}/daily-pdf").status_code == 404

    # 4. Revoking the supervisor's assignment denies access immediately (404)
    ver = ac.get(f"/api/v1/properties/{prop['id']}/assignments").json()["version"]
    rev_res = ac.put(
        f"/api/v1/properties/{prop['id']}/assignments",
        headers={"X-CSRF-Token": ac_csrf},
        json={"version": ver, "supervisor_ids": [str(sup2.id)]},
    )
    assert rev_res.status_code == 200
    assert sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf").status_code == 404

    sup2_c = make_client()
    login_client(sup2_c, "sup2@example.test", "SupPassword123!")
    assert sup2_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf").status_code == 200


def test_supervisor_on_demand_pdf_photo_error_states(db_session, make_client):
    from app.models import Inspection, Photo, Property
    from app.services.reports import MissingEvidenceFileError, execute_build_report, get_or_create_daily_report
    from app.services.storage import get_storage

    _, _, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    room2 = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "002", "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
    ).json()["room"]

    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, "sup1@example.test", "SupPassword123!")

    roster = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    r_room1 = next(item for item in roster if item["room_number"] == "001")
    r_room2 = next(item for item in roster if item["room_id"] == room2["id"])
    shift = sup_c.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": sup_csrf}).json()["shift"]

    # Submit room 001 with complete READY evidence photos
    insp = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r_room1["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    answers = [{"item_key": it["item_key"], "result": "PASS", "note": None} for it in insp["checklist_snapshot"]["items"]]
    ver = sup_c.patch(
        f"/api/v1/inspections/{insp['id']}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"version": insp["version"], "answers": answers},
    ).json()["version"]
    for idx, view in enumerate(["BEDROOM", "BATHROOM", "OVERVIEW"]):
        jpg = make_synthetic_jpeg(view, (40 + idx * 30, 80, 140))
        up = sup_c.post(
            f"/api/v1/inspections/{insp['id']}/photos",
            headers={"X-CSRF-Token": sup_csrf},
            files={"file": (f"{view}.jpg", jpg, "image/jpeg")},
            data={"capture_id": str(uuid.uuid4()), "view_code": view, "version": str(ver)},
        )
        assert up.status_code == 201
        ver = up.json()["version"]
    sub = sup_c.post(
        f"/api/v1/inspections/{insp['id']}/submit",
        headers={"X-CSRF-Token": sup_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "APPROVED"},
    )
    assert sub.status_code == 200

    # Baseline download works when READY photos exist in storage
    ok_res = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert ok_res.status_code == 200

    # 1. Missing storage object on a READY photo raises EVIDENCE_FILE_MISSING (not PHOTO_EXPIRED)
    storage = get_storage()
    photos = db_session.query(Photo).filter_by(inspection_id=uuid.UUID(insp["id"])).all()
    missing_photo = photos[0]
    backup_thumb = storage.get_bytes(missing_photo.thumb_key)
    storage.delete(missing_photo.thumb_key)

    err_missing = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert err_missing.status_code == 500
    assert err_missing.json()["code"] == "EVIDENCE_FILE_MISSING"

    # Persisted report workflow still marks the report FAILED and re-raises MissingEvidenceFileError
    prop_obj = db_session.get(Property, uuid.UUID(prop["id"]))
    assert prop_obj is not None
    rep = get_or_create_daily_report(db_session, prop_obj, local_date_for(now_utc(), "Asia/Kolkata"))
    db_session.commit()
    with pytest.raises(MissingEvidenceFileError):
        execute_build_report(db_session, rep.id)
    db_session.refresh(rep)
    assert rep.state == "FAILED"
    assert "Missing evidence photo" in (rep.last_error or "")

    # Restore deleted thumbnail object before testing next states
    storage.put_bytes(missing_photo.thumb_key, backup_thumb, "image/jpeg")

    # 2. Incomplete photo upload (PENDING row on a submitted inspection) raises PHOTO_UPLOAD_INCOMPLETE
    draft2 = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r_room2["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    insp2 = db_session.get(Inspection, uuid.UUID(draft2["id"]))
    assert insp2 is not None
    pending_photo = Photo(
        inspection_id=insp2.id,
        capture_id=uuid.uuid4(),
        view_code="OVERVIEW",
        storage_key=f"pending/{uuid.uuid4()}.jpg",
        thumb_key=f"pending/{uuid.uuid4()}_thumb.jpg",
        digest=uuid.uuid4().hex,
        width=640,
        height=480,
        byte_count=1024,
        thumb_byte_count=256,
        state="PENDING",
        received_at=now_utc(),
    )
    db_session.add(pending_photo)
    db_session.flush()
    insp2.state = "SUBMITTED"
    insp2.outcome = "APPROVED"
    insp2.submitted_at = now_utc()
    db_session.commit()

    err_incomplete = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert err_incomplete.status_code == 409
    assert err_incomplete.json()["code"] == "PHOTO_UPLOAD_INCOMPLETE"

    # 3. Expired evidence photo (state == 'EXPIRED') raises PHOTO_EXPIRED
    missing_photo.state = "EXPIRED"
    db_session.commit()
    err_expired = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert err_expired.status_code == 409
    assert err_expired.json()["code"] == "PHOTO_EXPIRED"


def test_on_demand_pdf_identifier_and_cutoff_boundary(db_session, make_client):
    import io
    import re

    from pypdf import PdfReader

    from app.core.clock import local_day_bounds_utc
    from app.models import Inspection, Photo, Property
    from app.services.reports import execute_build_report, get_or_create_daily_report
    from app.services.storage import get_storage

    _, _, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    room2 = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "002", "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
    ).json()["room"]
    room3 = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "003", "floor": "1", "room_type_id": rt_map["DELUXE"], "include_today": True},
    ).json()["room"]

    sup_c = make_client()
    _, sup_csrf = login_client(sup_c, "sup1@example.test", "SupPassword123!")
    roster = sup_c.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
    r1 = next(item for item in roster if item["room_number"] == "001")
    r2 = next(item for item in roster if item["room_id"] == room2["id"])
    r3 = next(item for item in roster if item["room_id"] == room3["id"])
    shift = sup_c.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": sup_csrf}).json()["shift"]

    today_ist = local_date_for(now_utc(), "Asia/Kolkata")
    _, cutoff_utc = local_day_bounds_utc(today_ist, "Asia/Kolkata")

    # Room 001: normal submitted inspection before cutoff
    insp1 = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r1["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    answers1 = [{"item_key": it["item_key"], "result": "PASS", "note": None} for it in insp1["checklist_snapshot"]["items"]]
    ver1 = sup_c.patch(
        f"/api/v1/inspections/{insp1['id']}",
        headers={"X-CSRF-Token": sup_csrf},
        json={"version": insp1["version"], "answers": answers1},
    ).json()["version"]
    for idx, view in enumerate(["BEDROOM", "BATHROOM", "OVERVIEW"]):
        up = sup_c.post(
            f"/api/v1/inspections/{insp1['id']}/photos",
            headers={"X-CSRF-Token": sup_csrf},
            files={"file": (f"{view}.jpg", make_synthetic_jpeg(view, (40 + idx * 25, 90, 130)), "image/jpeg")},
            data={"capture_id": str(uuid.uuid4()), "view_code": view, "version": str(ver1)},
        )
        assert up.status_code == 201
        ver1 = up.json()["version"]
    assert sup_c.post(
        f"/api/v1/inspections/{insp1['id']}/submit",
        headers={"X-CSRF-Token": sup_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver1, "outcome": "APPROVED"},
    ).status_code == 200

    # Room 002: submitted exactly AT cutoff_utc with READY evidence
    draft2 = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r2["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    up2 = sup_c.post(
        f"/api/v1/inspections/{draft2['id']}/photos",
        headers={"X-CSRF-Token": sup_csrf},
        files={"file": ("OVERVIEW.jpg", make_synthetic_jpeg("AT_CUTOFF", (60, 100, 150)), "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "OVERVIEW", "version": str(draft2["version"])},
    )
    assert up2.status_code == 201
    at_cutoff_photo_id = uuid.UUID(up2.json()["photo"]["id"])
    insp2 = db_session.get(Inspection, uuid.UUID(draft2["id"]))
    assert insp2 is not None
    insp2.state = "SUBMITTED"
    insp2.outcome = "APPROVED"
    insp2.submitted_at = cutoff_utc
    db_session.commit()

    # Room 003: submitted strictly AFTER cutoff_utc with both PENDING and EXPIRED photos
    draft3 = sup_c.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sup_csrf},
        json={"roster_id": r3["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    insp3 = db_session.get(Inspection, uuid.UUID(draft3["id"]))
    assert insp3 is not None
    for st in ("PENDING", "EXPIRED"):
        db_session.add(
            Photo(
                inspection_id=insp3.id,
                capture_id=uuid.uuid4(),
                view_code="OVERVIEW",
                storage_key=f"after-cutoff/{uuid.uuid4()}.jpg",
                thumb_key=f"after-cutoff/{uuid.uuid4()}_thumb.jpg",
                digest=uuid.uuid4().hex,
                width=640,
                height=480,
                byte_count=1024,
                thumb_byte_count=256,
                state=st,
                received_at=cutoff_utc + timedelta(seconds=1),
            )
        )
    db_session.flush()
    insp3.state = "SUBMITTED"
    insp3.outcome = "APPROVED"
    insp3.submitted_at = cutoff_utc + timedelta(seconds=1)
    db_session.commit()

    # 1. Late inspection after cutoff must NOT block on-demand PDF; ON-DEMAND / Report ID are omitted
    res = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert res.status_code == 200
    on_demand_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(res.content)).pages)
    assert "ON-DEMAND" not in on_demand_text
    assert "Report ID" not in on_demand_text
    assert "Submitted visits" not in on_demand_text
    assert "Open issues at cutoff" not in on_demand_text
    assert "Test Inn" in on_demand_text
    assert not re.search(
        r"Report ID\s+[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        on_demand_text,
        re.IGNORECASE,
    )

    # 2. Persisted report PDF still shows its real Report UUID
    prop_obj = db_session.get(Property, uuid.UUID(prop["id"]))
    assert prop_obj is not None
    persisted_rep = get_or_create_daily_report(db_session, prop_obj, today_ist)
    db_session.commit()
    built_rep = execute_build_report(db_session, persisted_rep.id)
    assert built_rep.state == "READY" and built_rep.storage_key
    persisted_bytes = get_storage().get_bytes(built_rep.storage_key)
    persisted_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(persisted_bytes)).pages)
    assert str(built_rep.id) in persisted_text

    # 3. Evidence belonging to an inspection AT cutoff_utc IS included in validation
    at_cutoff_photo = db_session.get(Photo, at_cutoff_photo_id)
    assert at_cutoff_photo is not None
    at_cutoff_photo.state = "EXPIRED"
    db_session.commit()
    err_at_cutoff = sup_c.get(f"/api/v1/properties/{prop['id']}/daily-pdf")
    assert err_at_cutoff.status_code == 409
    assert err_at_cutoff.json()["code"] == "PHOTO_EXPIRED"


def test_daily_report_generated_at_dispatch_time_even_when_auto_mail_off(
    make_client,
    db_session: Session,
):
    from datetime import date

    from sqlalchemy import select

    from app.core.clock import set_clock_override
    from app.models import DailyDispatch, Property, Report
    from app.services.reports import schedule_due_daily_reports

    set_clock_override(lambda: datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC))
    seed_user(db_session, name="Admin", email_addr="admin@example.test", password="AdminPassword123!", role="ADMIN")
    ac = make_client()
    _, ac_csrf = login_client(ac, "admin@example.test", "AdminPassword123!")

    prop_res = ac.post(
        "/api/v1/properties",
        headers={"X-CSRF-Token": ac_csrf},
        json={
            "code": "NOEMAIL",
            "name": "No Email Hotel",
            "kind": "HOTEL",
            "timezone": "UTC",
            "send_at_local": "08:00",
            "reports_enabled": False,
        },
    )
    assert prop_res.status_code == 201, prop_res.text
    prop_id = uuid.UUID(prop_res.json()["property"]["id"])

    # Before 08:00 UTC on the next day (2026-12-19 07:30 UTC), nothing is generated yet
    set_clock_override(lambda: datetime(2026, 12, 19, 7, 30, 0, tzinfo=UTC))
    early = schedule_due_daily_reports(db_session)
    assert early["reports_queued"] == 0
    assert early["dispatches_created"] == 0

    # At/after 08:00 UTC on 2026-12-19, daily report for 2026-12-18 is generated without email dispatch
    set_clock_override(lambda: datetime(2026, 12, 19, 8, 5, 0, tzinfo=UTC))
    due = schedule_due_daily_reports(db_session)
    assert due["reports_queued"] == 1
    assert due["dispatches_created"] == 0

    report = db_session.scalar(select(Report).where(Report.property_id == prop_id, Report.kind == "DAILY"))
    assert report is not None
    assert report.work_date == date(2026, 12, 18)
    dispatch = db_session.scalar(select(DailyDispatch).where(DailyDispatch.property_id == prop_id))
    assert dispatch is None
    prop = db_session.get(Property, prop_id)
    assert prop is not None
    assert prop.last_scheduled_date == date(2026, 12, 18)


def test_submit_correction_requires_passed_area_photos(db_session: Session, make_client):
    _, sup1, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    deluxe_room = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "301", "floor": "3", "room_type_id": rt_map["DELUXE"]},
    )
    assert deluxe_room.status_code == 201, deluxe_room.text

    c1 = make_client()
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    roster = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]}
    shift = c1.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": c1_csrf}).json()["shift"]

    draft = c1.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c1_csrf},
        json={"roster_id": roster["301"]["id"], "shift_id": shift["id"]},
    ).json()["inspection"]

    answers = []
    for it in draft["checklist_snapshot"]["items"]:
        if it["item_key"] == "bath.1.condition":
            answers.append({"item_key": it["item_key"], "result": "FAIL", "note": "Leaking tap"})
        else:
            answers.append({"item_key": it["item_key"], "result": "PASS", "note": None})

    ver = c1.patch(
        f"/api/v1/inspections/{draft['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"version": draft["version"], "answers": answers},
    ).json()["version"]

    # Missing both BEDROOM and BATHROOM photos must fail with 422
    missing_photo_sub = c1.post(
        f"/api/v1/inspections/{draft['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert missing_photo_sub.status_code == 422
    assert "Room photo required" in missing_photo_sub.json()["fields"]["photos"]
    assert "Bathroom photo required" in missing_photo_sub.json()["fields"]["photos"]

    # Uploading only BEDROOM photo must STILL fail with 422 because failed Bathroom also requires its area photo
    j1 = make_synthetic_jpeg("bed", (40, 90, 130))
    ver = c1.post(
        f"/api/v1/inspections/{draft['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("1.jpg", j1, "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "BEDROOM", "version": str(ver)},
    ).json()["version"]

    still_missing_bath = c1.post(
        f"/api/v1/inspections/{draft['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert still_missing_bath.status_code == 422
    assert "Bathroom photo required" in still_missing_bath.json()["fields"]["photos"]

    # Uploading BATHROOM photo too allows REQUIRES_CORRECTION submission
    j2 = make_synthetic_jpeg("bath", (80, 110, 150))
    ver = c1.post(
        f"/api/v1/inspections/{draft['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("2.jpg", j2, "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "BATHROOM", "version": str(ver)},
    ).json()["version"]

    ok_sub = c1.post(
        f"/api/v1/inspections/{draft['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert ok_sub.status_code == 200, ok_sub.text
    assert ok_sub.json()["outcome"] == "REQUIRES_CORRECTION"


def test_yesterday_correction_ends_yesterday_and_starts_fresh_today(db_session: Session, make_client):
    from app.core.clock import set_clock_override

    set_clock_override(lambda: datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC))
    _, _, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    room_res = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "401", "floor": "4", "room_type_id": rt_map["DELUXE"]},
    )
    assert room_res.status_code == 201, room_res.text

    c1 = make_client()
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    day1_roster = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]}
    shift = c1.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": c1_csrf}).json()["shift"]

    draft = c1.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c1_csrf},
        json={"roster_id": day1_roster["401"]["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    full_item_count = len(draft["checklist_snapshot"]["items"])

    answers = [
        {
            "item_key": it["item_key"],
            "result": "FAIL" if it["item_key"] == "bed.1.condition" else "PASS",
            "note": "Stained sheet" if it["item_key"] == "bed.1.condition" else None,
        }
        for it in draft["checklist_snapshot"]["items"]
    ]
    ver = c1.patch(
        f"/api/v1/inspections/{draft['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"version": draft["version"], "answers": answers},
    ).json()["version"]
    for idx, view in enumerate(["BEDROOM", "BATHROOM"]):
        jpg = make_synthetic_jpeg(view, (50 + idx * 40, 90, 140))
        ver = c1.post(
            f"/api/v1/inspections/{draft['id']}/photos",
            headers={"X-CSRF-Token": c1_csrf},
            files={"file": (f"{view}.jpg", jpg, "image/jpeg")},
            data={"capture_id": str(uuid.uuid4()), "view_code": view, "version": str(ver)},
        ).json()["version"]

    sub = c1.post(
        f"/api/v1/inspections/{draft['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert sub.status_code == 200, sub.text

    # Same day (2026-12-18): shows REQUIRES_CORRECTION + open_issue, and preview opens reinspection
    same_day_roster = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]}
    assert same_day_roster["401"]["status"] == "REQUIRES_CORRECTION"
    assert same_day_roster["401"]["open_issue"] is not None
    same_day_preview = c1.get(f"/api/v1/properties/{prop['id']}/roster/{same_day_roster['401']['id']}/preview").json()["inspection"]
    assert same_day_preview["parent_id"] == draft["id"]
    assert len(same_day_preview["checklist_snapshot"]["items"]) == 1

    # Next day (2026-12-19): yesterday's correction ends in yesterday; room 401 is a fresh PENDING room
    set_clock_override(lambda: datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC))
    day2_resp = c1.get(f"/api/v1/properties/{prop['id']}/roster").json()
    day2_roster = {r["room_number"]: r for r in day2_resp["items"]}
    assert day2_resp["totals"]["requires_correction"] == 0
    assert day2_roster["401"]["status"] == "PENDING"
    assert day2_roster["401"]["open_issue"] is None
    assert day2_roster["401"]["latest_inspection"] is None

    day2_preview = c1.get(f"/api/v1/properties/{prop['id']}/roster/{day2_roster['401']['id']}/preview").json()["inspection"]
    assert day2_preview["parent_id"] is None
    assert day2_preview["previous_findings"] == []
    assert len(day2_preview["checklist_snapshot"]["items"]) == full_item_count

    # Viewing yesterday's date (2026-12-18) still shows yesterday's correction
    past_roster = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster?date=2026-12-18").json()["items"]}
    assert past_roster["401"]["status"] == "REQUIRES_CORRECTION"
    assert past_roster["401"]["open_issue"] is not None


def test_room_exclusion_is_scoped_to_that_day_only(db_session: Session, make_client):
    from app.core.clock import set_clock_override

    set_clock_override(lambda: datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC))
    _, _, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    flat = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={
            "number": "501",
            "floor": "5",
            "room_type_id": rt_map["BHK2"],
            "include_today": True,
            "features": {
                "bedrooms": 2,
                "bathrooms": 2,
                "living_area": True,
                "kitchen": True,
                "balcony": False,
                "sub_rooms": ["501A", "501B"],
            },
        },
    )
    assert flat.status_code == 201, flat.text

    c1 = make_client()
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    day1 = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]}

    # Day 1: exclude room 001 fully and sub-room 501A on room 501
    ex_full = c1.patch(
        f"/api/v1/properties/{prop['id']}/roster/{day1['001']['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"excluded": True, "exclusion_reason": "Guest occupied"},
    )
    assert ex_full.status_code == 200 and ex_full.json()["excluded"] is True

    ex_sub = c1.patch(
        f"/api/v1/properties/{prop['id']}/roster/{day1['501']['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"exclude_sub_rooms": ["501A"], "exclusion_reason": "VIP stay"},
    )
    assert ex_sub.status_code == 200

    # Day 2 (2026-12-19): exclusions from Day 1 do NOT carry over; both rooms start fresh
    set_clock_override(lambda: datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC))
    day2_resp = c1.get(f"/api/v1/properties/{prop['id']}/roster").json()
    day2 = {r["room_number"]: r for r in day2_resp["items"]}
    assert day2_resp["totals"]["excluded"] == 0
    assert day2["001"]["excluded"] is False
    assert day2["001"]["status"] == "PENDING"
    assert day2["001"]["exclusion_reason"] is None
    assert day2["501"]["excluded"] is False
    assert day2["501"]["excluded_sub_rooms"] == []
    assert day2["501"]["access_note"] is None

    # Day 1 remains excluded when viewed historically, and cannot be mutated on Day 2
    past_day1 = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster?date=2026-12-18").json()["items"]}
    assert past_day1["001"]["excluded"] is True
    assert [e["sub_room"] for e in past_day1["501"]["excluded_sub_rooms"]] == ["501A"]
    mutate_past = c1.patch(
        f"/api/v1/properties/{prop['id']}/roster/{day1['001']['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"excluded": False},
    )
    assert mutate_past.status_code == 409
    assert mutate_past.json()["code"] == "PAST_ROSTER_READONLY"


def test_list_reports_filters_by_work_date(db_session: Session, make_client):
    from datetime import date

    from app.core.clock import set_clock_override
    from app.models import Property
    from app.services.reports import get_or_create_daily_report

    set_clock_override(lambda: datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC))
    _, _, _, ac, _, prop, _, _ = _setup_basic_property(db_session, make_client)
    prop_obj = db_session.get(Property, uuid.UUID(prop["id"]))
    assert prop_obj is not None
    get_or_create_daily_report(db_session, prop_obj, date(2026, 12, 18))
    get_or_create_daily_report(db_session, prop_obj, date(2026, 12, 19))
    db_session.commit()

    all_res = ac.get(f"/api/v1/properties/{prop['id']}/reports")
    assert all_res.status_code == 200
    assert len(all_res.json()["items"]) == 2

    filtered_res = ac.get(f"/api/v1/properties/{prop['id']}/reports?work_date=2026-12-18")
    assert filtered_res.status_code == 200
    items = filtered_res.json()["items"]
    assert len(items) == 1
    assert items[0]["work_date"] == "2026-12-18"


def test_reinspection_requires_only_failed_area_photos(db_session: Session, make_client):
    from app.core.clock import set_clock_override

    set_clock_override(lambda: datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC))
    _, _, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    bhk1_res = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={"number": "601", "floor": "6", "room_type_id": rt_map["BHK1"], "include_today": True},
    )
    assert bhk1_res.status_code == 201, bhk1_res.text

    c1 = make_client()
    _, c1_csrf = login_client(c1, "sup1@example.test", "SupPassword123!")
    roster = {r["room_number"]: r for r in c1.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]}
    shift = c1.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": c1_csrf}).json()["shift"]

    # Initial visit: Room, Common hall, Kitchen PASS; only Bathroom FAIL
    draft1 = c1.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c1_csrf},
        json={"roster_id": roster["601"]["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    answers1 = [
        {
            "item_key": it["item_key"],
            "result": "FAIL" if it["item_key"] == "bath.1.condition" else "PASS",
            "note": "Drain blocked" if it["item_key"] == "bath.1.condition" else None,
        }
        for it in draft1["checklist_snapshot"]["items"]
    ]
    ver1 = c1.patch(
        f"/api/v1/inspections/{draft1['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"version": draft1["version"], "answers": answers1},
    ).json()["version"]
    for idx, view in enumerate(["BEDROOM", "BATHROOM", "LIVING", "KITCHEN"]):
        jpg = make_synthetic_jpeg(view, (40 + idx * 30, 80, 120))
        ver1 = c1.post(
            f"/api/v1/inspections/{draft1['id']}/photos",
            headers={"X-CSRF-Token": c1_csrf},
            files={"file": (f"{view}.jpg", jpg, "image/jpeg")},
            data={"capture_id": str(uuid.uuid4()), "view_code": view, "version": str(ver1)},
        ).json()["version"]
    sub1 = c1.post(
        f"/api/v1/inspections/{draft1['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver1, "outcome": "REQUIRES_CORRECTION"},
    )
    assert sub1.status_code == 200, sub1.text

    # Reinspect preview & start: photo_policy.requirements has ONLY BATHROOM (no BEDROOM/LIVING/KITCHEN)
    preview2 = c1.get(f"/api/v1/properties/{prop['id']}/roster/{roster['601']['id']}/preview").json()["inspection"]
    assert [it["item_key"] for it in preview2["checklist_snapshot"]["items"]] == ["bath.1.condition"]
    assert [r["slot"] for r in preview2["checklist_snapshot"]["photo_policy"]["requirements"]] == ["BATHROOM"]

    draft2 = c1.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": c1_csrf},
        json={"roster_id": roster["601"]["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    assert [r["slot"] for r in draft2["checklist_snapshot"]["photo_policy"]["requirements"]] == ["BATHROOM"]

    ver2 = c1.patch(
        f"/api/v1/inspections/{draft2['id']}",
        headers={"X-CSRF-Token": c1_csrf},
        json={"version": draft2["version"], "answers": [{"item_key": "bath.1.condition", "result": "PASS", "note": None}]},
    ).json()["version"]
    jpg_bath = make_synthetic_jpeg("bath-fixed", (100, 160, 200))
    ver2 = c1.post(
        f"/api/v1/inspections/{draft2['id']}/photos",
        headers={"X-CSRF-Token": c1_csrf},
        files={"file": ("bath.jpg", jpg_bath, "image/jpeg")},
        data={"capture_id": str(uuid.uuid4()), "view_code": "BATHROOM", "version": str(ver2)},
    ).json()["version"]
    sub2 = c1.post(
        f"/api/v1/inspections/{draft2['id']}/submit",
        headers={"X-CSRF-Token": c1_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver2, "outcome": "APPROVED"},
    )
    assert sub2.status_code == 200, sub2.text
    assert sub2.json()["outcome"] == "APPROVED"


def test_update_supervisor_username_does_not_send_verification_email(
    db_session: Session,
    make_client,
    monkeypatch,
):
    from app.api.v1 import users as users_api

    _, sup1, _, ac, ac_csrf, _, _, _ = _setup_basic_property(db_session, make_client)

    def _boom(*args, **kwargs):
        raise AssertionError("send_account_email must not be called for supervisor username changes")

    monkeypatch.setattr(users_api, "send_account_email", _boom)

    # Spaces in supervisor username return 422 with a clear message
    bad_space = ac.patch(
        f"/api/v1/users/{sup1.id}",
        headers={"X-CSRF-Token": ac_csrf},
        json={"email": "sup one"},
    )
    assert bad_space.status_code == 422
    assert bad_space.json()["code"] == "INVALID_USERNAME"

    # Valid supervisor username update succeeds without calling send_account_email
    ok = ac.patch(
        f"/api/v1/users/{sup1.id}",
        headers={"X-CSRF-Token": ac_csrf},
        json={"email": "sup1_renamed"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["user"]["email"] == "sup1_renamed"

    # Supervisor can log in with the new username
    c_new = make_client()
    login_client(c_new, "sup1_renamed", "SupPassword123!")


def test_audit_events_filters_by_actor_action_date_and_property(db_session: Session, make_client):
    admin, sup1, _, ac, _, prop, _, _ = _setup_basic_property(db_session, make_client)
    now = now_utc()
    yesterday = now - timedelta(days=1)

    db_session.add_all(
        [
            AuditEvent(
                actor_id=admin.id,
                actor_label="Admin User",
                property_id=prop["id"],
                action="report.downloaded",
                entity_kind="report",
                entity_id=str(uuid.uuid4()),
                details_json={"filename": "today.pdf"},
                occurred_at=now,
            ),
            AuditEvent(
                actor_id=sup1.id,
                actor_label="Sup1",
                property_id=None,
                action="auth.login",
                entity_kind="user",
                entity_id=str(sup1.id),
                details_json={},
                occurred_at=yesterday,
            ),
        ]
    )
    db_session.commit()

    by_actor = ac.get("/api/v1/audit-events", params={"actor": "sup1"}).json()["items"]
    assert len(by_actor) >= 1
    assert all("sup1" in item["actor_label"].lower() for item in by_actor)

    by_action_prop = ac.get(
        "/api/v1/audit-events",
        params={"action": "report.", "property_id": prop["id"]},
    ).json()["items"]
    assert len(by_action_prop) == 1
    assert by_action_prop[0]["action"] == "report.downloaded"

    day_start = (yesterday - timedelta(hours=1)).isoformat()
    day_end = (yesterday + timedelta(hours=1)).isoformat()
    by_range = ac.get(
        "/api/v1/audit-events",
        params={"occurred_from": day_start, "occurred_to": day_end, "action": "auth.login"},
    ).json()["items"]
    assert len(by_range) == 1
    assert by_range[0]["actor_label"] == "Sup1"


def test_dashboard_scopes_open_issues_and_last_email_by_date(db_session: Session, make_client):
    try:
        set_clock_override(lambda: datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC))
        _, sup1, _, ac, _, prop, room, _ = _setup_basic_property(db_session, make_client)

        sc = make_client()
        _, sc_csrf = login_client(sc, "sup1@example.test", "SupPassword123!")
        roster_day1 = sc.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]
        shift = sc.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": sc_csrf}).json()["shift"]
        draft = sc.post(
            f"/api/v1/properties/{prop['id']}/inspections",
            headers={"X-CSRF-Token": sc_csrf},
            json={"roster_id": roster_day1[0]["id"], "shift_id": shift["id"]},
        ).json()["inspection"]
        ver = draft["version"]
        for view in ("BEDROOM", "BATHROOM"):
            ver = sc.post(
                f"/api/v1/inspections/{draft['id']}/photos",
                headers={"X-CSRF-Token": sc_csrf},
                files={"file": (f"{view}.jpg", make_synthetic_jpeg(view, (40, 80, 120)), "image/jpeg")},
                data={"capture_id": str(uuid.uuid4()), "view_code": view, "version": str(ver)},
            ).json()["version"]
        answers = [
            {
                "item_key": it["item_key"],
                "result": "FAIL" if it["item_key"] == "bed.1.condition" else "PASS",
                "note": "Scratch on wall" if it["item_key"] == "bed.1.condition" else None,
            }
            for it in draft["checklist_snapshot"]["items"]
        ]
        ver = sc.patch(
            f"/api/v1/inspections/{draft['id']}",
            headers={"X-CSRF-Token": sc_csrf},
            json={"version": ver, "answers": answers},
        ).json()["version"]
        sub = sc.post(
            f"/api/v1/inspections/{draft['id']}/submit",
            headers={"X-CSRF-Token": sc_csrf, "Idempotency-Key": str(uuid.uuid4())},
            json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
        )
        assert sub.status_code == 200, sub.text

        rep = Report(
            property_id=uuid.UUID(prop["id"]),
            kind="DAILY",
            work_date=local_date_for(now_utc(), "Asia/Kolkata"),
            revision=1,
            state="READY",
            filename="TEST_2026-12-20_daily.pdf",
        )
        db_session.add(rep)
        db_session.flush()
        rec = db_session.scalar(
            select(ReportRecipient).where(ReportRecipient.property_id == uuid.UUID(prop["id"]))
        )
        assert rec is not None
        db_session.add(
            Delivery(
                report_id=rep.id,
                recipient_id=rec.id,
                send_no=1,
                address_snapshot="admin@example.test",
                state="ACCEPTED",
                message_id=f"msg-{uuid.uuid4()}@test",
            )
        )
        db_session.commit()

        # Next day (2026-12-21): today's overview should have 0 open issues and no email for today
        set_clock_override(lambda: datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC))
        dash_today = ac.get("/api/v1/dashboard").json()
        assert dash_today["totals"]["open_issues"] == 0
        assert dash_today["properties"][0]["work_date"] == "2026-12-21"
        assert dash_today["properties"][0]["open_issues"] == 0
        assert dash_today["properties"][0]["last_email_state"] is None

        # Filtering overview to 2026-12-20 shows that day's open issue and email status
        dash_past = ac.get("/api/v1/dashboard", params={"date": "2026-12-20"}).json()
        assert dash_past["totals"]["open_issues"] == 1
        assert dash_past["totals"]["requires_correction"] == 1
        assert dash_past["properties"][0]["open_issues"] == 1
        assert dash_past["properties"][0]["last_email_state"] == "ACCEPTED"
    finally:
        set_clock_override(None)


def test_photo_area_label_watermark_and_pdf_flat_sub_rooms(db_session: Session, make_client):
    from types import SimpleNamespace

    from app.services.reports import _build_report_render_context, build_report_snapshot, jinja_env

    _, sup1, _, ac, ac_csrf, prop, _, rt_map = _setup_basic_property(db_session, make_client)
    flat_res = ac.post(
        f"/api/v1/properties/{prop['id']}/rooms",
        headers={"X-CSRF-Token": ac_csrf},
        json={
            "number": "F.102",
            "floor": "1",
            "room_type_id": rt_map["BHK2"],
            "features": {
                "bedrooms": 2,
                "bathrooms": 2,
                "living_area": True,
                "kitchen": True,
                "sub_rooms": ["103", "104"],
            },
            "include_today": True,
        },
    )
    assert flat_res.status_code == 201, flat_res.text
    flat = flat_res.json()["room"]

    sc = make_client()
    _, sc_csrf = login_client(sc, "sup1@example.test", "SupPassword123!")
    roster = {r["room_number"]: r for r in sc.get(f"/api/v1/properties/{prop['id']}/roster").json()["items"]}
    shift = sc.post(f"/api/v1/properties/{prop['id']}/shifts", headers={"X-CSRF-Token": sc_csrf}).json()["shift"]
    draft = sc.post(
        f"/api/v1/properties/{prop['id']}/inspections",
        headers={"X-CSRF-Token": sc_csrf},
        json={"roster_id": roster[flat["number"]]["id"], "shift_id": shift["id"]},
    ).json()["inspection"]
    ver = draft["version"]

    uploads = [
        ("BEDROOM", "Room 103", (30, 80, 120)),
        ("BEDROOM", "Room 103", (90, 140, 180)),
        ("BATHROOM", "Bathroom 104", (40, 120, 80)),
        ("LIVING", "Common hall", (80, 60, 120)),
        ("KITCHEN", "Kitchen", (120, 80, 40)),
    ]
    uploaded_photos = []
    for view, area_lbl, color in uploads:
        up = sc.post(
            f"/api/v1/inspections/{draft['id']}/photos",
            headers={"X-CSRF-Token": sc_csrf},
            files={"file": (f"{view}.jpg", make_synthetic_jpeg(area_lbl, color), "image/jpeg")},
            data={
                "capture_id": str(uuid.uuid4()),
                "view_code": view,
                "area_label": area_lbl,
                "version": str(ver),
            },
        )
        assert up.status_code == 201, up.text
        ver = up.json()["version"]
        uploaded_photos.append(up.json()["photo"])

    assert uploaded_photos[0]["area_label"] == "Room 103"
    assert uploaded_photos[0]["display_label"] == "F.102 · Room 103"
    assert uploaded_photos[2]["area_label"] == "Bathroom 104"
    assert uploaded_photos[2]["display_label"] == "F.102 · Bathroom 104"

    draft_detail = sc.get(f"/api/v1/inspections/{draft['id']}").json()["inspection"]
    assert {p["display_label"] for p in draft_detail["photos"]} == {
        "F.102 · Room 103-a",
        "F.102 · Room 103-b",
        "F.102 · Bathroom 104",
        "F.102 · Common hall",
        "F.102 · Kitchen",
    }

    answers = [
        {
            "item_key": it["item_key"],
            "result": "FAIL" if it["item_key"] == "bath.2.condition" else "PASS",
            "note": "Mirror crack" if it["item_key"] == "bath.2.condition" else None,
        }
        for it in draft["checklist_snapshot"]["items"]
    ]
    ver = sc.patch(
        f"/api/v1/inspections/{draft['id']}",
        headers={"X-CSRF-Token": sc_csrf},
        json={"version": ver, "answers": answers},
    ).json()["version"]
    sub = sc.post(
        f"/api/v1/inspections/{draft['id']}/submit",
        headers={"X-CSRF-Token": sc_csrf, "Idempotency-Key": str(uuid.uuid4())},
        json={"version": ver, "outcome": "REQUIRES_CORRECTION"},
    )
    assert sub.status_code == 200, sub.text

    work_date = local_date_for(now_utc(), "Asia/Kolkata")
    transient = SimpleNamespace(
        id="TEST-SNAP",
        property_id=uuid.UUID(prop["id"]),
        kind="DAILY",
        work_date=work_date,
        revision=1,
        revision_reason=None,
    )
    snap = build_report_snapshot(db_session, transient)  # type: ignore[arg-type]
    flat_row = next(r for r in snap["rooms"] if r["number"] == "F.102")
    assert flat_row["sub_rooms"] == ["103", "104"]
    visit_snap = snap["visits"][0]
    assert visit_snap["sub_rooms"] == ["103", "104"]
    assert {p["display_label"] for p in visit_snap["photos"]} == {
        "F.102 · Room 103-a",
        "F.102 · Room 103-b",
        "F.102 · Bathroom 104",
        "F.102 · Common hall",
        "F.102 · Kitchen",
    }
    by_label = {p["display_label"]: p for p in visit_snap["photos"]}
    assert by_label["F.102 · Room 103-a"]["outcome_status"] == "PASS"
    assert by_label["F.102 · Room 103-a"]["area_type"] == "Room"
    assert by_label["F.102 · Room 103-b"]["outcome_status"] == "PASS"
    assert by_label["F.102 · Bathroom 104"]["outcome_status"] == "FAIL"
    assert by_label["F.102 · Bathroom 104"]["area_type"] == "Bathroom"
    assert by_label["F.102 · Bathroom 104"]["defect_note"] == "Mirror crack"

    render_ctx = _build_report_render_context(snap)
    rendered_html = jinja_env.get_template("report_pdf.html").render(**render_ctx)
    assert "Rooms: 103, 104" in rendered_html
    assert '<span class="photo-type-badge">F.102 · Room 103-a</span>' in rendered_html
    assert '<span class="photo-type-badge">F.102 · Room 103-b</span>' in rendered_html
    assert '<span class="photo-type-badge">F.102 · Bathroom 104</span>' in rendered_html
    assert '<span class="photo-caption-title">' not in rendered_html
    assert "photo-pass" in rendered_html
    assert "photo-fail" in rendered_html
    assert "Note: Mirror crack" in rendered_html
    assert "Test Inn · Hotel" in rendered_html

    # On-demand PDF and SERVICED_APARTMENT rendering: omit ON-DEMAND/Report ID and humanize property kind
    apt_ctx = dict(render_ctx)
    apt_ctx["report_id"] = "ON-DEMAND"
    apt_ctx["property"] = {**render_ctx["property"], "kind": "SERVICED_APARTMENT"}
    apt_ctx["property"].pop("kind_label", None)
    apt_html = jinja_env.get_template("report_pdf.html").render(**apt_ctx)
    assert "SERVICED_APARTMENT" not in apt_html
    assert "Test Inn · Service Apartment" in apt_html
    assert "ON-DEMAND" not in apt_html
    assert "Report ID" not in apt_html
    assert "Submitted visits" not in apt_html
    assert "Open issues at cutoff" not in apt_html



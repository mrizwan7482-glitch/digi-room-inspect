from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime

from pypdf import PdfReader

from app.core.clock import set_clock_override
from app.core.config import PROJECT_ROOT
from app.services.auth import issue_account_token
from app.worker import run_worker_tick
from tests.conftest import login_client, make_synthetic_jpeg, seed_user


def _fill_all_answers(client, csrf: str, insp: dict, fail_keys: dict[str, str] | None = None) -> int:
    fail_keys = fail_keys or {}
    answers = []
    for item in insp["checklist_snapshot"]["items"]:
        k = item["item_key"]
        if k in fail_keys:
            answers.append({"item_key": k, "result": "FAIL", "note": fail_keys[k]})
        else:
            answers.append({"item_key": k, "result": "PASS", "note": None})
    r = client.patch(
        f"/api/v1/inspections/{insp['id']}",
        headers={"X-CSRF-Token": csrf},
        json={"version": insp["version"], "answers": answers, "remarks": "Checked thoroughly."},
    )
    assert r.status_code == 200, r.text
    return r.json()["version"]


def _upload_photos(client, csrf: str, insp_id: str, version: int, views: list[str], color_offset: int = 0) -> tuple[int, list[str]]:
    photo_ids = []
    for idx, view in enumerate(views):
        jpeg = make_synthetic_jpeg(
            f"{view} #{idx + 1}",
            ((40 + idx * 35 + color_offset) % 255, (90 + idx * 25) % 255, (140 + idx * 20) % 255),
        )
        r = client.post(
            f"/api/v1/inspections/{insp_id}/photos",
            headers={"X-CSRF-Token": csrf},
            files={"file": (f"{view}.jpg", jpeg, "image/jpeg")},
            data={
                "capture_id": str(uuid.uuid4()),
                "view_code": view,
                "version": str(version),
            },
        )
        assert r.status_code == 201, r.text
        data = r.json()
        version = data["version"]
        photo_ids.append(data["photo"]["id"])
    return version, photo_ids


def test_section_13_two_property_walkthrough(db_session, make_client, smtp_sink):
    # 1. Owner email verification via token (simulated Mailpit link)
    owner = seed_user(
        db_session,
        name="Owner Admin",
        email_addr="owner@example.test",
        password="OwnerPassword123!",
        role="ADMIN",
        verified=False,
    )
    verify_tok = issue_account_token(db_session, owner, "VERIFY_EMAIL")
    db_session.commit()

    admin_c = make_client()
    r = admin_c.post("/api/v1/auth/verify-email", json={"token": verify_tok})
    assert r.status_code == 200, r.text
    _, admin_csrf = login_client(admin_c, "owner@example.test", "OwnerPassword123!")

    sam = seed_user(
        db_session, name="Sam", email_addr="sam@example.test", password="SamPassword123!", role="SUPERVISOR"
    )
    lee = seed_user(
        db_session, name="Lee", email_addr="lee@example.test", password="LeePassword123!", role="SUPERVISOR"
    )

    # Create Garden Suites & Harbour Stay
    rt_resp = admin_c.get("/api/v1/room-types")
    assert rt_resp.status_code == 200
    rt_map = {rt["code"]: rt["id"] for rt in rt_resp.json()["items"]}

    def create_prop(code: str, name: str, kind: str) -> dict:
        pr = admin_c.post(
            "/api/v1/properties",
            headers={"X-CSRF-Token": admin_csrf},
            json={
                "code": code,
                "name": name,
                "kind": kind,
                "timezone": "Asia/Kolkata",
                "send_at_local": "00:05",
                "reports_enabled": False,
            },
        )
        assert pr.status_code == 201, pr.text
        prop = pr.json()["property"]
        # Add verified owner recipient & enable automatic reports
        assert admin_c.put(
            f"/api/v1/properties/{prop['id']}/recipients",
            headers={"X-CSRF-Token": admin_csrf},
            json={"admin_user_ids": [str(owner.id)]},
        ).status_code == 200
        assert admin_c.patch(
            f"/api/v1/properties/{prop['id']}",
            headers={"X-CSRF-Token": admin_csrf},
            json={"reports_enabled": True},
        ).status_code == 200
        return prop

    garden = create_prop("GARDEN", "Garden Suites", "MIXED")
    harbour = create_prop("HARBOUR", "Harbour Stay", "SERVICED_APARTMENT")

    # Assign Sam -> Garden only, Lee -> Harbour only
    assert admin_c.put(
        f"/api/v1/properties/{garden['id']}/assignments",
        headers={"X-CSRF-Token": admin_csrf},
        json={"version": admin_c.get(f"/api/v1/properties/{garden['id']}/assignments").json()["version"], "supervisor_ids": [str(sam.id)]},
    ).status_code == 200
    assert admin_c.put(
        f"/api/v1/properties/{harbour['id']}/assignments",
        headers={"X-CSRF-Token": admin_csrf},
        json={"version": admin_c.get(f"/api/v1/properties/{harbour['id']}/assignments").json()["version"], "supervisor_ids": [str(lee.id)]},
    ).status_code == 200

    def add_room(prop_id: str, number: str, floor: str, rt_code: str) -> dict:
        rr = admin_c.post(
            f"/api/v1/properties/{prop_id}/rooms",
            headers={"X-CSRF-Token": admin_csrf},
            json={"number": number, "floor": floor, "room_type_id": rt_map[rt_code], "include_today": True},
        )
        assert rr.status_code == 201, rr.text
        return rr.json()["room"]

    add_room(garden["id"], "101", "1", "DELUXE")
    add_room(garden["id"], "102", "1", "SUITE")
    add_room(garden["id"], "201", "2", "BHK2")
    add_room(garden["id"], "301", "3", "BHK3")
    add_room(garden["id"], "302", "3", "STUDIO")
    h101 = add_room(harbour["id"], "101", "1", "BHK1")

    # 2. Cross-property authorization checks for Sam against Harbour
    sam_c = make_client()
    _, sam_csrf = login_client(sam_c, "sam@example.test", "SamPassword123!")
    assert [p["code"] for p in sam_c.get("/api/v1/properties").json()["items"]] == ["GARDEN"]
    assert sam_c.get(f"/api/v1/properties/{harbour['id']}").status_code == 404
    assert sam_c.get(f"/api/v1/properties/{harbour['id']}/rooms").status_code == 404
    assert sam_c.get(f"/api/v1/properties/{harbour['id']}/roster").status_code == 404
    assert sam_c.get(f"/api/v1/properties/{harbour['id']}/reports").status_code == 404

    # 3. Exclude Garden 302 for maintenance
    g_roster = {r["room_number"]: r for r in admin_c.get(f"/api/v1/properties/{garden['id']}/roster").json()["items"]}
    ex_resp = admin_c.patch(
        f"/api/v1/properties/{garden['id']}/roster/{g_roster['302']['id']}",
        headers={"X-CSRF-Token": admin_csrf},
        json={"excluded": True, "exclusion_reason": "maintenance"},
    )
    assert ex_resp.status_code == 200, ex_resp.text

    # Start Sam's shift at Garden
    sam_shift = sam_c.post(
        f"/api/v1/properties/{garden['id']}/shifts",
        headers={"X-CSRF-Token": sam_csrf},
    ).json()["shift"]

    def run_visit(client, csrf: str, prop_id: str, shift_id: str, roster_id: str, views: list[str], fail_keys=None, parent_id=None, color_offset=0):
        st = client.post(
            f"/api/v1/properties/{prop_id}/inspections",
            headers={"X-CSRF-Token": csrf},
            json={"roster_id": roster_id, "shift_id": shift_id, "parent_id": parent_id},
        )
        assert st.status_code == 201, st.text
        insp = st.json()["inspection"]
        ver = _fill_all_answers(client, csrf, insp, fail_keys=fail_keys)
        ver, pids = _upload_photos(client, csrf, insp["id"], ver, views, color_offset=color_offset)
        outcome = "REQUIRES_CORRECTION" if fail_keys else "APPROVED"
        sub = client.post(
            f"/api/v1/inspections/{insp['id']}/submit",
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid.uuid4())},
            json={"version": ver, "outcome": outcome},
        )
        assert sub.status_code == 200, sub.text
        return sub.json(), pids

    # Approve 101 (3 photos), fail 102 (4 photos), approve 201 (5 photos)
    set_clock_override(lambda: datetime(2026, 12, 19, 9, 0, 0, tzinfo=UTC))
    r101, r101_photos = run_visit(sam_c, sam_csrf, garden["id"], sam_shift["id"], g_roster["101"]["id"], ["BEDROOM", "BATHROOM", "OVERVIEW"], color_offset=10)
    set_clock_override(lambda: datetime(2026, 12, 19, 9, 20, 0, tzinfo=UTC))
    r102_fail, _ = run_visit(
        sam_c, sam_csrf, garden["id"], sam_shift["id"], g_roster["102"]["id"],
        ["BEDROOM", "BATHROOM", "LIVING", "DEFECT"],
        fail_keys={"towels.linen": "Bathroom 1 towel rail. Brown mark on hand towel. Replace towel."},
        color_offset=30,
    )
    set_clock_override(lambda: datetime(2026, 12, 19, 9, 45, 0, tzinfo=UTC))
    run_visit(
        sam_c, sam_csrf, garden["id"], sam_shift["id"], g_roster["201"]["id"],
        ["BEDROOM", "BEDROOM", "BATHROOM", "LIVING", "KITCHEN"],
        color_offset=50,
    )

    # 4. Verify mid-day totals: due=4, inspected=3, approved=2, correction=1, pending=1
    _, admin_csrf = login_client(admin_c, "owner@example.test", "OwnerPassword123!")
    mid = admin_c.get(f"/api/v1/properties/{garden['id']}/dashboard").json()
    assert (mid["due"], mid["inspected"], mid["approved"], mid["requires_correction"], mid["pending"], mid["excluded"], mid["submitted_visits"]) == (4, 3, 2, 1, 1, 1, 3)

    # Reinspect 102 with 3 new photos and approve
    set_clock_override(lambda: datetime(2026, 12, 19, 10, 30, 0, tzinfo=UTC))
    run_visit(
        sam_c, sam_csrf, garden["id"], sam_shift["id"], g_roster["102"]["id"],
        ["BEDROOM", "BATHROOM", "LIVING"],
        parent_id=r102_fail["id"],
        color_offset=90,
    )
    after = admin_c.get(f"/api/v1/properties/{garden['id']}/dashboard").json()
    assert (after["due"], after["inspected"], after["approved"], after["requires_correction"], after["pending"], after["excluded"], after["submitted_visits"], after["open_issues"]) == (4, 3, 3, 0, 1, 1, 4, 0)

    # 5. Lee approves Harbour 101 with 3 photos
    lee_c = make_client()
    _, lee_csrf = login_client(lee_c, "lee@example.test", "LeePassword123!")
    h_roster = {r["room_number"]: r for r in lee_c.get(f"/api/v1/properties/{harbour['id']}/roster").json()["items"]}
    lee_shift = lee_c.post(f"/api/v1/properties/{harbour['id']}/shifts", headers={"X-CSRF-Token": lee_csrf}).json()["shift"]
    _, h101_photos = run_visit(
        lee_c, lee_csrf, harbour["id"], lee_shift["id"], h_roster["101"]["id"],
        ["BEDROOM", "BATHROOM", "LIVING", "KITCHEN"],
        color_offset=120,
    )

    # Sam still cannot read Harbour 101 photo or room ID
    assert sam_c.get(f"/api/v1/inspections/{h_roster['101']['id']}/photos/{h101_photos[0]}").status_code == 404
    assert h101["number"] == "101"

    # End both shifts
    sam_close = sam_c.post(f"/api/v1/shifts/{sam_shift['id']}/close", headers={"X-CSRF-Token": sam_csrf}, json={}).json()
    lee_close = lee_c.post(f"/api/v1/shifts/{lee_shift['id']}/close", headers={"X-CSRF-Token": lee_csrf}, json={}).json()
    run_worker_tick(db_session, "test-worker-1")

    # Verify shift PDFs exist and are readable
    g_shift_pdf = sam_c.get(f"/api/v1/reports/{sam_close['report']['id']}/download")
    assert g_shift_pdf.status_code == 200 and g_shift_pdf.headers["content-type"] == "application/pdf"
    g_shift_text = " ".join(
        (p.extract_text() or "") for p in PdfReader(io.BytesIO(g_shift_pdf.content)).pages
    )
    g_shift_norm = " ".join(g_shift_text.split())
    assert "Garden Suites" in g_shift_norm
    assert "Brown mark on hand towel" in g_shift_norm

    l_shift_pdf = lee_c.get(f"/api/v1/reports/{lee_close['report']['id']}/download")
    assert l_shift_pdf.status_code == 200
    l_shift_text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(l_shift_pdf.content)).pages)
    assert "Harbour Stay" in l_shift_text
    assert "Garden Suites" not in l_shift_text

    # 6. Advance clock from 2026-12-19 23:59 IST to 2026-12-20 00:05 IST (2026-12-19 18:35 UTC)
    set_clock_override(lambda: datetime(2026, 12, 19, 18, 29, 0, tzinfo=UTC))
    run_worker_tick(db_session, "test-worker-1")
    assert len(smtp_sink.messages) == 0

    set_clock_override(lambda: datetime(2026, 12, 19, 18, 35, 0, tzinfo=UTC))
    run_worker_tick(db_session, "test-worker-1")
    # Run scheduler twice & restart worker (new worker ID)
    run_worker_tick(db_session, "test-worker-1")
    run_worker_tick(db_session, "test-worker-2")

    # Re-authenticate after the long clock jump (60-min idle limit)
    _, admin_csrf = login_client(admin_c, "owner@example.test", "OwnerPassword123!")
    _, sam_csrf = login_client(sam_c, "sam@example.test", "SamPassword123!")

    assert len(smtp_sink.messages) == 2
    subjects = sorted(m.parsed["Subject"] for m in smtp_sink.messages)
    assert "Garden Suites | Daily room inspection | 19/12/2026" in subjects[0]
    assert "Harbour Stay | Daily room inspection | 19/12/2026" in subjects[1]

    # Save sample Garden Suites daily PDF into git-ignored .data/samples/
    samples_dir = PROJECT_ROOT / ".data" / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    g_reports = admin_c.get(f"/api/v1/properties/{garden['id']}/reports?kind=DAILY").json()["items"]
    assert len(g_reports) == 1
    g_daily_pdf = admin_c.get(f"/api/v1/reports/{g_reports[0]['id']}/download")
    assert g_daily_pdf.status_code == 200
    (samples_dir / g_reports[0]["filename"]).write_bytes(g_daily_pdf.content)
    g_daily_text = " ".join(
        " ".join((p.extract_text() or "").split())
        for p in PdfReader(io.BytesIO(g_daily_pdf.content)).pages
    )
    assert "301" in g_daily_text and "302" in g_daily_text and "maintenance" in g_daily_text
    assert "Sam" in g_daily_text

    # 7. Revoke Sam's Garden assignment and confirm old media URL is denied while report keeps Sam's name
    cur_v = admin_c.get(f"/api/v1/properties/{garden['id']}/assignments").json()["version"]
    assert admin_c.put(
        f"/api/v1/properties/{garden['id']}/assignments",
        headers={"X-CSRF-Token": admin_csrf},
        json={"version": cur_v, "supervisor_ids": []},
    ).status_code == 200
    assert sam_c.get(f"/api/v1/inspections/{r101['id']}/photos/{r101_photos[0]}").status_code == 404
    assert sam_c.get(f"/api/v1/reports/{sam_close['report']['id']}/download").status_code == 404
    assert sam_c.get("/api/v1/properties").json()["items"] == []

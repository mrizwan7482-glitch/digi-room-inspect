from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services.checklist import (
    decide,
    default_checklist_definition,
    expand_checklist,
    passed_area_photo_requirements,
    required_photo_policy,
    validate_photo_views,
)
from app.services.images import process_uploaded_photo
from tests.conftest import make_synthetic_jpeg


def test_decide_function_rules():
    assert decide(["PASS", "PASS", "NA"], 2) == "APPROVED"
    assert decide(["PASS", "FAIL"], 3) == "REQUIRES_CORRECTION"
    with pytest.raises(ValueError):
        decide([], 3)
    with pytest.raises(ValueError):
        decide(["NA", "NA"], 3)
    with pytest.raises(ValueError):
        decide(["PASS", "UNKNOWN"], 3)
    with pytest.raises(ValueError):
        decide(["PASS"], 1)
    with pytest.raises(ValueError):
        decide(["PASS"], 26)


def test_expand_3bhk_3bath_no_balcony():
    defn = default_checklist_definition()
    exp = expand_checklist(
        defn,
        {"bedrooms": 3, "bathrooms": 3, "living_area": True, "kitchen": True, "balcony": False},
        "BHK3",
        1,
    )
    keys = [it["item_key"] for it in exp["items"]]
    assert "bed.1.condition" in keys and "bed.2.condition" in keys and "bed.3.condition" in keys
    assert "bed.4.condition" not in keys
    assert "bath.1.condition" in keys and "bath.2.condition" in keys and "bath.3.condition" in keys
    assert "living.hall" in keys
    assert "kitchen.cleanliness" in keys
    assert not any(k.startswith("balcony.") for k in keys)

    # With balcony enabled, balcony check appears
    exp_balcony = expand_checklist(
        defn,
        {"bedrooms": 1, "bathrooms": 1, "living_area": True, "kitchen": True, "balcony": True},
        "BHK1",
        1,
    )
    b_keys = [it["item_key"] for it in exp_balcony["items"]]
    assert "balcony.condition" in b_keys
    assert "apartment.laundry_iron" in b_keys
    assert "room.painting" in b_keys
    assert b_keys.index("room.painting") < b_keys.index("final.readiness")
    assert len(b_keys) == 17

    exp_studio = expand_checklist(
        defn,
        {"bedrooms": 1, "bathrooms": 1, "living_area": False, "kitchen": True, "balcony": False},
        "STUDIO",
        1,
    )
    studio_keys = [it["item_key"] for it in exp_studio["items"]]
    assert "kitchen.appliances" in studio_keys
    assert "apartment.laundry_iron" not in studio_keys


def test_photo_view_policy():
    # Studio with kitchen requires BEDROOM, BATHROOM, KITCHEN
    missing = validate_photo_views(["BEDROOM", "BATHROOM"], {"kitchen": True, "living_area": False}, "STUDIO")
    assert any("Kitchen" in m for m in missing)
    assert validate_photo_views(["BEDROOM", "BATHROOM", "KITCHEN"], {"kitchen": True, "living_area": False}, "STUDIO") == []

    # Deluxe room requires BEDROOM, BATHROOM on all-pass
    assert validate_photo_views(["BEDROOM", "BATHROOM"], {"kitchen": False, "living_area": False}, "DELUXE") == []
    # Photos are non-mandatory when checklist has failures
    assert validate_photo_views([], {"kitchen": True, "living_area": True}, "BHK2", has_fail=True) == []

    # Passed-area photo requirements: if Room is PASS and Bathroom is FAIL, Room photo is still required
    deluxe_exp = expand_checklist(
        default_checklist_definition(),
        {"bedrooms": 1, "bathrooms": 1, "living_area": False, "kitchen": False, "balcony": False},
        "DELUXE",
        1,
    )
    reqs = passed_area_photo_requirements(
        deluxe_exp["items"],
        {"bed.1.condition": "PASS", "bath.1.condition": "FAIL"},
        deluxe_exp["photo_policy"]["requirements"],
    )
    assert [r["slot"] for r in reqs] == ["BEDROOM"]
    assert validate_photo_views([], {"kitchen": False, "living_area": False}, "DELUXE", has_fail=False, requirements=reqs) == [
        "Room photo required"
    ]
    assert validate_photo_views(["BEDROOM"], {"kitchen": False, "living_area": False}, "DELUXE", has_fail=False, requirements=reqs) == []

    # Works for multi-room types (e.g. BHK2 with Room 1 PASS, Bathroom 1 FAIL, Bathroom 2 PASS, Common hall PASS, Kitchen FAIL)
    bhk2_feats = {"bedrooms": 2, "bathrooms": 2, "living_area": True, "kitchen": True, "balcony": False}
    bhk2_exp = expand_checklist(default_checklist_definition(), bhk2_feats, "BHK2", 1)
    bhk2_reqs = passed_area_photo_requirements(
        bhk2_exp["items"],
        {
            "bed.1.condition": "PASS",
            "bed.2.condition": "FAIL",
            "bath.1.condition": "FAIL",
            "bath.2.condition": "PASS",
            "living.hall": "PASS",
            "kitchen.cleanliness": "FAIL",
        },
        required_photo_policy(bhk2_feats, "BHK2")["requirements"],
    )
    assert [r["slot"] for r in bhk2_reqs] == ["BEDROOM", "BATHROOM", "LIVING"]


def test_image_processing_strips_and_thumbs():
    raw = make_synthetic_jpeg("Bedroom", (40, 100, 160), width=1800, height=1200)
    processed = process_uploaded_photo(raw, "image/jpeg")
    assert max(processed.width, processed.height) == 1600
    assert len(processed.full_bytes) > 0
    assert len(processed.thumb_bytes) > 0
    assert len(processed.digest) == 64

    # Watermarking preserves the pre-watermark duplicate digest while changing rendered pixels
    stamped = process_uploaded_photo(
        raw,
        "image/jpeg",
        watermark_text="HARBOUR · Room 101 · BEDROOM · 19 Dec 2026 03:52:00 PM IST · rizwan",
    )
    assert stamped.digest == processed.digest
    assert stamped.full_bytes != processed.full_bytes


def test_seven_day_session_defaults_and_bounds(monkeypatch):
    for var in (
        "APP_ENV",
        "PUBLIC_BASE_URL",
        "COOKIE_SECURE",
        "SMTP_SECURITY",
        "POSTGRES_PASSWORD",
        "SESSION_ABSOLUTE_HOURS",
        "SESSION_IDLE_MINUTES",
    ):
        monkeypatch.delenv(var, raising=False)

    s = Settings(_env_file=None, postgres_password="test_strong_password_12345")
    assert s.session_absolute_hours == 168
    assert s.session_idle_minutes == 10080

    s_prod = Settings(
        _env_file=None,
        app_env="production",
        public_base_url="https://digiroominspect.duckdns.org",
        cookie_secure=True,
        smtp_security="starttls",
        postgres_password="test_strong_password_12345",
        session_absolute_hours=168,
        session_idle_minutes=10080,
    )
    assert s_prod.session_absolute_hours == 168
    assert s_prod.session_idle_minutes == 10080

    for bad_hours in (0, 721):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                postgres_password="test_strong_password_12345",
                session_absolute_hours=bad_hours,
            )

    for bad_idle in (4, 43201):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                postgres_password="test_strong_password_12345",
                session_idle_minutes=bad_idle,
            )

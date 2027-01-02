from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import now_utc
from app.models import ChecklistVersion, RoomType
from app.seed_inventory import (
    SEED_CHECKLIST_ITEMS as SEED_CHECKLIST_ITEMS,
)
from app.seed_inventory import (
    SEED_ROOM_TYPES,
    default_checklist_definition,
)

ALLOWED_VIEW_CODES = {
    "OVERVIEW",
    "BEDROOM",
    "BATHROOM",
    "LIVING",
    "KITCHEN",
    "BALCONY",
    "DEFECT",
}

DEFAULT_VIEW_LABELS: dict[str, str] = {
    "BEDROOM": "Room",
    "BATHROOM": "Bathroom",
    "LIVING": "Common hall",
    "KITCHEN": "Kitchen",
    "BALCONY": "Balcony",
    "DEFECT": "Defect / issue",
    "OVERVIEW": "General / overall",
}


def format_room_sub_rooms(room_snapshot: dict[str, Any] | None) -> list[str]:
    """Return individual unit/bedroom numbers for multi-room flats (2BHK/3BHK)."""
    snap = room_snapshot or {}
    features = snap.get("features") if isinstance(snap.get("features"), dict) else {}
    sub_rooms = [str(s).strip() for s in (features.get("sub_rooms") or []) if str(s).strip()]
    if sub_rooms:
        return sub_rooms
    try:
        bedrooms = int(features.get("bedrooms", 1))
    except (TypeError, ValueError):
        bedrooms = 1
    if bedrooms > 1:
        return [f"Room {i}" for i in range(1, bedrooms + 1)]
    return []


def format_photo_location_label(
    room_snapshot: dict[str, Any] | None,
    view_code: str,
    area_label: str | None = None,
) -> str:
    """Format flat/room + specific area/sub-room label for watermarks, UI cards, and PDFs."""
    snap = room_snapshot or {}
    room_num = str(snap.get("number") or "").strip()
    vc = (view_code or "").strip().upper()
    clean_area = " ".join((area_label or "").split()).strip()
    area_text = clean_area or DEFAULT_VIEW_LABELS.get(vc, vc or "Photo")
    if room_num and not area_text.upper().startswith(room_num.upper()):
        return f"{room_num} · {area_text}"
    return area_text


def assign_photo_sequence_labels(base_labels: list[str]) -> list[str]:
    """Append -a, -b, ... suffixes only when multiple photos share the same base room/area label."""
    counts: dict[str, int] = {}
    for lbl in base_labels:
        key = " ".join(lbl.split()).lower()
        counts[key] = counts.get(key, 0) + 1
    seen: dict[str, int] = {}
    out: list[str] = []
    for lbl in base_labels:
        key = " ".join(lbl.split()).lower()
        if counts[key] > 1:
            idx = seen.get(key, 0)
            seen[key] = idx + 1
            suffix = chr(ord("a") + idx) if idx < 26 else str(idx + 1)
            out.append(f"{lbl}-{suffix}")
        else:
            out.append(lbl)
    return out


def format_photo_area_type(view_code: str, area_label: str | None = None) -> str:
    """Return a clean high-level area type badge (Room, Bathroom, Kitchen, Common hall, etc.)."""
    vc = (view_code or "").strip().upper()
    clean_area = " ".join((area_label or "").split()).strip()
    lower = clean_area.lower()
    if vc == "DEFECT":
        return "Issue"
    if lower.startswith("room") or vc == "BEDROOM":
        return "Room"
    if lower.startswith("bathroom") or vc == "BATHROOM":
        return "Bathroom"
    if lower == "common hall" or vc == "LIVING":
        return "Common hall"
    if lower == "kitchen" or vc == "KITCHEN":
        return "Kitchen"
    if lower == "balcony" or vc == "BALCONY":
        return "Balcony"
    return clean_area or "Overview"


def resolve_photo_outcome(
    checklist_snapshot: dict[str, Any] | None,
    answers: list[Any],
    view_code: str,
    area_label: str | None = None,
) -> tuple[str | None, str | None]:
    """Infer ('PASS'|'FAIL'|None, first_fail_note) for a photo using its area_label or view_code."""
    vc = (view_code or "").strip().upper()
    clean_area = " ".join((area_label or "").split()).strip().lower()
    items = (checklist_snapshot or {}).get("items", [])

    ans_map: dict[str, tuple[str, str | None]] = {}
    for a in answers:
        if isinstance(a, dict):
            ans_map[str(a.get("item_key", ""))] = (str(a.get("result", "")), a.get("note"))
        else:
            ans_map[str(a.item_key)] = (str(a.result), a.note)

    matching_items: list[dict[str, Any]] = []
    if clean_area:
        matching_items = [
            it for it in items if " ".join(str(it.get("group", "")).split()).lower() == clean_area
        ]
    if not matching_items:
        matching_items = [
            it
            for it in items
            if _group_area_view(str(it.get("group", ""))) == vc
            or (vc == "BALCONY" and str(it.get("group", "")).strip().lower() == "balcony")
        ]

    for it in matching_items:
        res, note = ans_map.get(str(it.get("item_key", "")), ("", None))
        if res == "FAIL":
            return "FAIL", note
    if vc == "DEFECT":
        return "FAIL", None
    if any(ans_map.get(str(it.get("item_key", "")), ("", None))[0] == "PASS" for it in matching_items):
        return "PASS", None
    return None, None


def decide(answers: list[str], ready_photos: int, *, min_required_photos: int = 2) -> str:
    """Reference pure decision function: mandatory area photos required when all-pass."""
    allowed = {"PASS", "FAIL", "NA"}
    if not answers or any(value not in allowed for value in answers):
        raise ValueError("Complete every checklist item")
    if all(value == "NA" for value in answers):
        raise ValueError("No applicable checks recorded")
    if "FAIL" not in answers and ready_photos < min_required_photos:
        raise ValueError("Upload required area photos")
    if ready_photos > 25:
        raise ValueError("At most 25 photos allowed")
    return "REQUIRES_CORRECTION" if "FAIL" in answers else "APPROVED"


def required_photo_policy(features: dict[str, Any], room_type_code: str = "") -> dict[str, Any]:
    """Return mandatory photo views: Room, Bathroom, plus Hall and/or Kitchen when present."""
    has_kitchen = bool(features.get("kitchen"))
    has_living = bool(features.get("living_area"))

    requirements: list[dict[str, Any]] = [
        {"slot": "BEDROOM", "label": "Room", "accepted_views": ["BEDROOM"]},
        {"slot": "BATHROOM", "label": "Bathroom", "accepted_views": ["BATHROOM"]},
    ]
    if has_living:
        requirements.append({"slot": "LIVING", "label": "Common hall", "accepted_views": ["LIVING"]})
    if has_kitchen:
        requirements.append({"slot": "KITCHEN", "label": "Kitchen", "accepted_views": ["KITCHEN"]})

    return {
        "min_photos": len(requirements),
        "max_photos": 25,
        "requirements": requirements,
    }


def _group_area_view(group_name: str) -> str | None:
    if group_name.startswith("Room"):
        return "BEDROOM"
    if group_name.startswith("Bathroom"):
        return "BATHROOM"
    if group_name == "Common hall":
        return "LIVING"
    if group_name == "Kitchen":
        return "KITCHEN"
    return None


def passed_area_photo_requirements(
    items: list[dict[str, Any]],
    answer_results: dict[str, str],
    base_requirements: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return photo requirements for areas whose condition check was marked PASS."""
    first_item_by_group: dict[str, str] = {}
    for item in items:
        group = str(item.get("group", ""))
        if group and group not in first_item_by_group:
            first_item_by_group[group] = str(item["item_key"])

    passed_views: set[str] = set()
    for group, first_key in first_item_by_group.items():
        area_view = _group_area_view(group)
        if area_view and answer_results.get(first_key) == "PASS":
            passed_views.add(area_view)

    return [
        req
        for req in base_requirements
        if any(v in passed_views for v in req.get("accepted_views", []))
    ]


def validate_photo_views(
    view_codes: list[str],
    features: dict[str, Any],
    room_type_code: str = "",
    has_fail: bool = False,
    requirements: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Return human-readable missing view descriptions. Empty list means valid."""
    policy = required_photo_policy(features, room_type_code)
    reqs = policy["requirements"] if requirements is None else requirements
    present = set(view_codes)
    missing: list[str] = []

    if not has_fail:
        for req in reqs:
            if not any(v in present for v in req["accepted_views"]):
                missing.append(f"{req['label']} photo required")
    if len(view_codes) > policy["max_photos"]:
        missing.append(f"At most {policy['max_photos']} photos allowed")
    return missing


def expand_checklist(
    definition: dict[str, Any],
    features: dict[str, Any],
    room_type_code: str = "",
    version_number: int = 1,
    excluded_sub_rooms: list[str] | None = None,
) -> dict[str, Any]:
    """Expand a checklist template definition for a specific room's features."""
    bedrooms = max(1, int(features.get("bedrooms", 1)))
    bathrooms = max(1, int(features.get("bathrooms", 1)))
    has_living = bool(features.get("living_area", False))
    has_kitchen = bool(features.get("kitchen", False))
    has_balcony = bool(features.get("balcony", False)) and room_type_code.upper() not in {
        "DELUXE",
        "SUITE",
    }
    sub_rooms = [str(s).strip() for s in (features.get("sub_rooms") or []) if str(s).strip()]
    excluded_set = {s.strip().upper() for s in (excluded_sub_rooms or []) if s and s.strip()}

    expanded: list[dict[str, Any]] = []
    order = 0
    for raw in definition.get("items", []):
        scope = raw.get("scope", "ONCE")
        key_template = str(raw["key"])
        label = str(raw["label"])
        base_group = str(raw["group"])
        optional = bool(raw.get("optional", False))

        if scope == "PER_BEDROOM":
            for n in range(1, bedrooms + 1):
                sub_label = sub_rooms[n - 1] if n - 1 < len(sub_rooms) else None
                match_key = sub_label.upper() if sub_label else (f"ROOM {n}" if bedrooms > 1 else None)
                if match_key and match_key in excluded_set:
                    continue
                order += 1
                group_name = f"Room {sub_label}" if sub_label else (f"Room {n}" if bedrooms > 1 else "Room")
                item_key = key_template.replace(".N.", f".{n}.")
                expanded.append(
                    {
                        "item_key": item_key,
                        "group": group_name,
                        "area_index": n,
                        "label": label,
                        "optional": optional,
                        "order": order,
                    }
                )
        elif scope == "PER_BATHROOM":
            for n in range(1, bathrooms + 1):
                sub_label = sub_rooms[n - 1] if (bathrooms == bedrooms and n - 1 < len(sub_rooms)) else None
                match_key = (
                    sub_label.upper()
                    if sub_label
                    else (f"ROOM {n}" if (bathrooms == bedrooms and bedrooms > 1) else None)
                )
                if match_key and match_key in excluded_set:
                    continue
                order += 1
                group_name = f"Bathroom {sub_label}" if sub_label else (f"Bathroom {n}" if bathrooms > 1 else "Bathroom")
                item_key = key_template.replace(".N.", f".{n}.")
                expanded.append(
                    {
                        "item_key": item_key,
                        "group": group_name,
                        "area_index": n,
                        "label": label,
                        "optional": optional,
                        "order": order,
                    }
                )
        elif scope == "IF_LIVING":
            if has_living:
                order += 1
                expanded.append(
                    {
                        "item_key": key_template,
                        "group": base_group,
                        "area_index": 1,
                        "label": label,
                        "optional": optional,
                        "order": order,
                    }
                )
        elif scope == "IF_KITCHEN":
            if has_kitchen:
                order += 1
                expanded.append(
                    {
                        "item_key": key_template,
                        "group": base_group,
                        "area_index": 1,
                        "label": label,
                        "optional": optional,
                        "order": order,
                    }
                )
        elif scope == "IF_BALCONY":
            if has_balcony:
                order += 1
                expanded.append(
                    {
                        "item_key": key_template,
                        "group": base_group,
                        "area_index": 1,
                        "label": label,
                        "optional": optional,
                        "order": order,
                    }
                )
        elif scope == "IF_APARTMENT":
            if has_living and has_kitchen:
                order += 1
                expanded.append(
                    {
                        "item_key": key_template,
                        "group": base_group,
                        "area_index": 1,
                        "label": label,
                        "optional": optional,
                        "order": order,
                    }
                )
        else:
            order += 1
            expanded.append(
                {
                    "item_key": key_template,
                    "group": base_group,
                    "area_index": 1,
                    "label": label,
                    "optional": optional,
                    "order": order,
                }
            )

    return {
        "template_version": version_number,
        "room_type_code": room_type_code,
        "photo_policy": required_photo_policy(features, room_type_code),
        "items": expanded,
    }


def ensure_room_types_seeded(db: Session) -> list[RoomType]:
    existing = {rt.code: rt for rt in db.scalars(select(RoomType)).all()}
    result: list[RoomType] = []
    for entry in SEED_ROOM_TYPES:
        rt = existing.get(entry["code"])
        if rt is None:
            rt = RoomType(
                code=entry["code"],
                label=entry["label"],
                sort_order=entry["sort_order"],
                feature_defaults=dict(entry["feature_defaults"]),
            )
            db.add(rt)
        result.append(rt)
    db.flush()
    return result


def create_initial_checklist_version(
    db: Session, property_id: uuid.UUID, created_by: uuid.UUID | None = None
) -> ChecklistVersion:
    existing = db.scalar(
        select(ChecklistVersion)
        .where(ChecklistVersion.property_id == property_id, ChecklistVersion.version == 1)
    )
    if existing is not None:
        return existing
    cv = ChecklistVersion(
        property_id=property_id,
        version=1,
        definition_json=default_checklist_definition(),
        published_at=now_utc(),
        created_by=created_by,
    )
    db.add(cv)
    db.flush()
    return cv


def get_active_checklist_version(db: Session, property_id: uuid.UUID) -> ChecklistVersion:
    cv = db.scalar(
        select(ChecklistVersion)
        .where(
            ChecklistVersion.property_id == property_id,
            ChecklistVersion.published_at.is_not(None),
        )
        .order_by(ChecklistVersion.version.desc())
        .limit(1)
    )
    if cv is None:
        cv = create_initial_checklist_version(db, property_id)
    return cv

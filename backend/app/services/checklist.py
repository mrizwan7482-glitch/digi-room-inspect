from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import now_utc
from app.models import ChecklistVersion, RoomType

SEED_ROOM_TYPES: list[dict[str, Any]] = [
    {
        "code": "DELUXE",
        "label": "Deluxe Room",
        "sort_order": 1,
        "feature_defaults": {
            "bedrooms": 1,
            "bathrooms": 1,
            "living_area": False,
            "kitchen": False,
            "balcony": False,
        },
    },
    {
        "code": "SUITE",
        "label": "Suite Room",
        "sort_order": 2,
        "feature_defaults": {
            "bedrooms": 1,
            "bathrooms": 1,
            "living_area": True,
            "kitchen": False,
            "balcony": False,
        },
    },
    {
        "code": "STUDIO",
        "label": "Deluxe Studio Apartment",
        "sort_order": 3,
        "feature_defaults": {
            "bedrooms": 1,
            "bathrooms": 1,
            "living_area": False,
            "kitchen": True,
            "balcony": False,
        },
    },
    {
        "code": "BHK1",
        "label": "1 BHK Flat",
        "sort_order": 4,
        "feature_defaults": {
            "bedrooms": 1,
            "bathrooms": 1,
            "living_area": True,
            "kitchen": True,
            "balcony": False,
        },
    },
    {
        "code": "BHK2",
        "label": "2 BHK Flat",
        "sort_order": 5,
        "feature_defaults": {
            "bedrooms": 2,
            "bathrooms": 2,
            "living_area": True,
            "kitchen": True,
            "balcony": True,
        },
    },
    {
        "code": "BHK2_STD",
        "label": "Standard 2 BHK Apartment",
        "sort_order": 6,
        "feature_defaults": {
            "bedrooms": 2,
            "bathrooms": 2,
            "living_area": True,
            "kitchen": True,
            "balcony": True,
        },
    },
    {
        "code": "BHK2_PREM",
        "label": "Premium 2 BHK Apartment",
        "sort_order": 7,
        "feature_defaults": {
            "bedrooms": 2,
            "bathrooms": 2,
            "living_area": True,
            "kitchen": True,
            "balcony": True,
        },
    },
    {
        "code": "BHK3",
        "label": "3 BHK Flat",
        "sort_order": 8,
        "feature_defaults": {
            "bedrooms": 3,
            "bathrooms": 3,
            "living_area": True,
            "kitchen": True,
            "balcony": True,
        },
    },
]

# Concise real-world hotel/apartment checklist template (with Balcony support)
SEED_CHECKLIST_ITEMS: list[dict[str, Any]] = [
    {
        "group": "General cleanliness",
        "key": "general.cleanliness",
        "label": "Entire unit clean, tidy and free from dust, stains, pests and unpleasant odour",
        "scope": "ONCE",
        "optional": False,
    },
    {
        "group": "Room",
        "key": "bed.N.condition",
        "label": "Bed, mattress, linen, pillows, cupboards, wardrobe and room furniture clean and in good condition",
        "scope": "PER_BEDROOM",
        "optional": False,
    },
    {
        "group": "Common hall",
        "key": "living.hall",
        "label": "Sofa, cushions, dining table, chairs and other furniture clean and presentable",
        "scope": "IF_LIVING",
        "optional": False,
    },
    {
        "group": "Kitchen",
        "key": "kitchen.cleanliness",
        "label": "Kitchen floor, countertop, cabinets, sink and cooking area clean; no food waste or grease",
        "scope": "IF_KITCHEN",
        "optional": False,
    },
    {
        "group": "Kitchen",
        "key": "kitchen.appliances",
        "label": "Refrigerator, microwave, kettle and cooktop/induction working and clean, as provided",
        "scope": "IF_KITCHEN",
        "optional": True,
    },
    {
        "group": "Kitchen",
        "key": "kitchen.utensils",
        "label": "Required cookware, crockery, cutlery and basic kitchen utensils clean and available",
        "scope": "IF_KITCHEN",
        "optional": False,
    },
    {
        "group": "Washing machine & iron",
        "key": "apartment.laundry_iron",
        "label": "Washing machine, iron box and ironing stand clean, working and stored properly",
        "scope": "IF_APARTMENT",
        "optional": True,
    },
    {
        "group": "Bathroom",
        "key": "bath.N.condition",
        "label": "Toilet, washbasin, mirror, shower and bathroom floor clean; flush and drainage working",
        "scope": "PER_BATHROOM",
        "optional": False,
    },
    {
        "group": "Bathroom",
        "key": "bath.N.hot_water",
        "label": "Geyser and hot water supply working; no visible plumbing leakage",
        "scope": "PER_BATHROOM",
        "optional": False,
    },
    {
        "group": "Towels & linen",
        "key": "towels.linen",
        "label": "Towels and bed linen clean, fresh, dry and available in the required quantity",
        "scope": "ONCE",
        "optional": False,
    },
    {
        "group": "Water bottles",
        "key": "stock.water",
        "label": "Drinking water bottles available, sealed and replenished as per occupancy standard",
        "scope": "ONCE",
        "optional": True,
    },
    {
        "group": "Electricals",
        "key": "room.electricals",
        "label": "Lights, switches, sockets and fans working; no exposed or damaged wiring",
        "scope": "ONCE",
        "optional": False,
    },
    {
        "group": "AC & TV",
        "key": "room.ac_tv",
        "label": "Air conditioner and TV working; respective remotes available (where provided)",
        "scope": "ONCE",
        "optional": True,
    },
    {
        "group": "Doors & windows",
        "key": "entry.doors_windows",
        "label": "Main door, locks, keys/access, windows and curtains functioning properly",
        "scope": "ONCE",
        "optional": False,
    },
    {
        "group": "Balcony",
        "key": "balcony.condition",
        "label": "Balcony floor, railing, seating, drainage and glass door clean, safe and tidy",
        "scope": "IF_BALCONY",
        "optional": False,
    },
    {
        "group": "Painting & walls",
        "key": "room.painting",
        "label": "Walls and ceilings free from peeling paint, damp patches, scuff marks or touch-up work needed",
        "scope": "ONCE",
        "optional": False,
    },
    {
        "group": "Final readiness",
        "key": "final.readiness",
        "label": "Dustbins emptied; no waste, guest belongings or cleaning materials left; ready for check-in",
        "scope": "ONCE",
        "optional": False,
    },
]

ALLOWED_VIEW_CODES = {
    "OVERVIEW",
    "BEDROOM",
    "BATHROOM",
    "LIVING",
    "KITCHEN",
    "BALCONY",
    "DEFECT",
}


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


def default_checklist_definition() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "min_photos": 2,
        "max_photos": 25,
        "items": [dict(item) for item in SEED_CHECKLIST_ITEMS],
    }


def required_photo_policy(features: dict[str, Any], room_type_code: str = "") -> dict[str, Any]:
    """Return mandatory photo views: Room, Washroom, plus Hall and/or Kitchen when present."""
    has_kitchen = bool(features.get("kitchen"))
    has_living = bool(features.get("living_area"))

    requirements: list[dict[str, Any]] = [
        {"slot": "BEDROOM", "label": "Room", "accepted_views": ["BEDROOM"]},
        {"slot": "BATHROOM", "label": "Washroom", "accepted_views": ["BATHROOM"]},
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

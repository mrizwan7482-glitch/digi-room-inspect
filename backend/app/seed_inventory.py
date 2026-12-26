from __future__ import annotations

import re
from typing import Any

DEFAULT_TIMEZONE = "Asia/Kolkata"
DEFAULT_REPORT_SEND_TIME = "00:05"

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


def default_checklist_definition() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "min_photos": 2,
        "max_photos": 25,
        "items": [dict(item) for item in SEED_CHECKLIST_ITEMS],
    }


def floor_from_room_number(number: str) -> str:
    match = re.search(r"(\d+)", number)
    if not match:
        return "1"
    digits = match.group(1)
    if len(digits) >= 3:
        return digits[:-2]
    return "1"


PRODUCTION_PROPERTIES: list[dict[str, Any]] = [
    {
        "code": "H2SUITES",
        "name": "Home2 Apartments",
        "kind": "SERVICED_APARTMENT",
        "address": "",
        "timezone": DEFAULT_TIMEZONE,
        "send_at_local": DEFAULT_REPORT_SEND_TIME,
        "reports_enabled": False,
    },
    {
        "code": "H2RESIDENCY",
        "name": "Home2 Residency",
        "kind": "SERVICED_APARTMENT",
        "address": "",
        "timezone": DEFAULT_TIMEZONE,
        "send_at_local": DEFAULT_REPORT_SEND_TIME,
        "reports_enabled": False,
    },
]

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

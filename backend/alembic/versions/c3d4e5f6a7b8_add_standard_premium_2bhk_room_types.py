"""add standard and premium 2 bhk room types

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-25 01:35:00.000000
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_TYPES = [
    ("BHK2_STD", "Standard 2 BHK Apartment", 6),
    ("BHK2_PREM", "Premium 2 BHK Apartment", 7),
]


def upgrade() -> None:
    conn = op.get_bind()
    defaults = json.dumps(
        {
            "bedrooms": 2,
            "bathrooms": 2,
            "living_area": True,
            "kitchen": True,
            "balcony": True,
        }
    )
    for code, label, sort_order in _NEW_TYPES:
        conn.execute(
            sa.text(
                "INSERT INTO room_types (id, code, label, feature_defaults, sort_order) "
                "VALUES (:id, :code, :label, CAST(:defaults AS jsonb), :sort_order) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {
                "id": str(uuid.uuid4()),
                "code": code,
                "label": label,
                "defaults": defaults,
                "sort_order": sort_order,
            },
        )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM room_types WHERE code IN ('BHK2_STD', 'BHK2_PREM')")
    )

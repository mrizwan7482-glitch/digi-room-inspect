"""rename STUDIO room type label to Deluxe Studio Apartment

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-25 14:46:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: str | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE room_types SET label = 'Deluxe Studio Apartment' WHERE code = 'STUDIO'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE roster "
            "SET room_snapshot = jsonb_set(room_snapshot, '{room_type_label}', '\"Deluxe Studio Apartment\"'::jsonb) "
            "WHERE room_snapshot->>'room_type_code' = 'STUDIO'"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE room_types SET label = 'Deluxe Studio Room' WHERE code = 'STUDIO'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE roster "
            "SET room_snapshot = jsonb_set(room_snapshot, '{room_type_label}', '\"Deluxe Studio Room\"'::jsonb) "
            "WHERE room_snapshot->>'room_type_code' = 'STUDIO'"
        )
    )

"""set 3 bathrooms default on BHK3 room type

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-25 02:10:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE room_types "
            "SET feature_defaults = jsonb_set(feature_defaults, '{bathrooms}', '3'::jsonb) "
            "WHERE code = 'BHK3'"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE room_types "
            "SET feature_defaults = jsonb_set(feature_defaults, '{bathrooms}', '2'::jsonb) "
            "WHERE code = 'BHK3'"
        )
    )

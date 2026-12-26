"""add single super admin flag to users

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-25 01:50:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("is_super_admin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_index(
        "uq_users_single_super_admin",
        "users",
        ["is_super_admin"],
        unique=True,
        postgresql_where=sa.text("is_super_admin IS TRUE"),
    )
    # Promote at most one existing active Admin as the single Super Admin
    op.execute(
        sa.text(
            "UPDATE users SET is_super_admin = TRUE "
            "WHERE id = ("
            "  SELECT id FROM users "
            "  WHERE role = 'ADMIN' AND active = TRUE "
            "  ORDER BY (lower(email) = 'mrizwan7482@gmail.com') DESC, "
            "           (verified_at IS NOT NULL) DESC, "
            "           created_at ASC "
            "  LIMIT 1"
            ")"
        )
    )


def downgrade() -> None:
    op.drop_index("uq_users_single_super_admin", table_name="users")
    op.drop_column("users", "is_super_admin")

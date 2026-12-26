"""allow EXPIRED photo state for retention cleanup

Revision ID: a1b2c3d4e5f6
Revises: cfc66bc2c49e
Create Date: 2026-12-20 22:55:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "cfc66bc2c49e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("valid_state", "photos", type_="check")
    op.create_check_constraint(
        "valid_state",
        "photos",
        "state IN ('PENDING', 'READY', 'DELETED', 'EXPIRED')",
    )

    op.execute("""
    CREATE OR REPLACE FUNCTION prevent_submitted_child_change()
    RETURNS trigger AS $$
    DECLARE
        parent_state text;
        target_id uuid;
    BEGIN
        target_id := COALESCE(OLD.inspection_id, NEW.inspection_id);
        SELECT state INTO parent_state FROM inspections WHERE id = target_id;
        IF parent_state = 'SUBMITTED' THEN
            -- Allow ONLY the retention-expiry state flip on photos (all evidence fields immutable)
            IF TG_TABLE_NAME = 'photos'
               AND TG_OP = 'UPDATE'
               AND OLD.state = 'READY'
               AND NEW.state = 'EXPIRED'
               AND OLD.id = NEW.id
               AND OLD.inspection_id = NEW.inspection_id
               AND OLD.capture_id = NEW.capture_id
               AND OLD.view_code = NEW.view_code
               AND OLD.storage_key = NEW.storage_key
               AND OLD.thumb_key = NEW.thumb_key
               AND OLD.digest = NEW.digest
               AND OLD.width = NEW.width
               AND OLD.height = NEW.height
               AND OLD.byte_count = NEW.byte_count
               AND OLD.thumb_byte_count = NEW.thumb_byte_count
               AND OLD.received_at = NEW.received_at THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'Evidence and answers on submitted inspections are immutable';
        END IF;
        RETURN COALESCE(NEW, OLD);
    END;
    $$ LANGUAGE plpgsql;
    """)


def downgrade() -> None:
    op.execute("""
    CREATE OR REPLACE FUNCTION prevent_submitted_child_change()
    RETURNS trigger AS $$
    DECLARE
        parent_state text;
        target_id uuid;
    BEGIN
        target_id := COALESCE(OLD.inspection_id, NEW.inspection_id);
        SELECT state INTO parent_state FROM inspections WHERE id = target_id;
        IF parent_state = 'SUBMITTED' THEN
            RAISE EXCEPTION 'Evidence and answers on submitted inspections are immutable';
        END IF;
        RETURN COALESCE(NEW, OLD);
    END;
    $$ LANGUAGE plpgsql;
    """)
    op.drop_constraint("valid_state", "photos", type_="check")
    op.create_check_constraint(
        "valid_state",
        "photos",
        "state IN ('PENDING', 'READY', 'DELETED')",
    )

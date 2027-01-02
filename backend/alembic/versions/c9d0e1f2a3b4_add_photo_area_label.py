"""add photo area_label for room-numbered watermarks and captions

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2027-01-02 19:25:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: str | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("photos")}
    if "area_label" not in cols:
        op.add_column("photos", sa.Column("area_label", sa.String(length=80), nullable=True))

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
            IF TG_TABLE_NAME = 'photos'
               AND TG_OP = 'UPDATE'
               AND OLD.state = 'READY'
               AND NEW.state = 'EXPIRED'
               AND OLD.id = NEW.id
               AND OLD.inspection_id = NEW.inspection_id
               AND OLD.capture_id = NEW.capture_id
               AND OLD.view_code = NEW.view_code
               AND OLD.area_label IS NOT DISTINCT FROM NEW.area_label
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
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("photos")}
    if "area_label" in cols:
        op.drop_column("photos", "area_label")

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Roster(Base):
    __tablename__ = "roster"
    __table_args__ = (
        UniqueConstraint("property_id", "work_date", "room_id", name="uq_roster_prop_date_room"),
        UniqueConstraint("property_id", "id", name="uq_roster_prop_id"),
        UniqueConstraint("property_id", "room_id", "id", name="uq_roster_prop_room_id"),
        ForeignKeyConstraint(
            ["property_id", "room_id"],
            ["rooms.property_id", "rooms.id"],
            ondelete="RESTRICT",
            name="fk_roster_prop_room",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    room_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    room_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    excluded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    excluded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    exclusion_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    access_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    access_flagged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    access_flagged_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Shift(Base):
    __tablename__ = "shifts"
    __table_args__ = (
        UniqueConstraint("property_id", "supervisor_id", "id", name="uq_shifts_prop_sup_id"),
        UniqueConstraint("property_id", "id", name="uq_shifts_prop_id"),
        Index(
            "uq_open_shift",
            "supervisor_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("properties.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    supervisor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    supervisor_name_snapshot: Mapped[str] = mapped_column(String(120), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    close_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Inspection(Base):
    __tablename__ = "inspections"
    __table_args__ = (
        UniqueConstraint("property_id", "room_id", "id", name="uq_inspections_prop_room_id"),
        UniqueConstraint("property_id", "id", name="uq_inspections_prop_id"),
        ForeignKeyConstraint(
            ["property_id", "room_id", "roster_id"],
            ["roster.property_id", "roster.room_id", "roster.id"],
            ondelete="RESTRICT",
            name="fk_inspections_roster_match",
        ),
        ForeignKeyConstraint(
            ["property_id", "supervisor_id", "shift_id"],
            ["shifts.property_id", "shifts.supervisor_id", "shifts.id"],
            ondelete="RESTRICT",
            name="fk_inspections_shift_match",
        ),
        ForeignKeyConstraint(
            ["property_id", "room_id", "parent_id"],
            ["inspections.property_id", "inspections.room_id", "inspections.id"],
            ondelete="RESTRICT",
            name="fk_inspections_parent_match",
        ),
        ForeignKeyConstraint(
            ["property_id", "template_id"],
            ["checklist_versions.property_id", "checklist_versions.id"],
            ondelete="RESTRICT",
            name="fk_inspections_template_match",
        ),
        CheckConstraint(
            "state IN ('DRAFT', 'SUBMITTED', 'DISCARDED')",
            name="valid_state",
        ),
        CheckConstraint(
            "(state = 'SUBMITTED' AND submitted_at IS NOT NULL "
            "AND outcome IN ('APPROVED', 'REQUIRES_CORRECTION')) "
            "OR (state IN ('DRAFT', 'DISCARDED') AND submitted_at IS NULL AND outcome IS NULL)",
            name="state_outcome_consistency",
        ),
        Index(
            "uq_room_draft",
            "property_id",
            "room_id",
            unique=True,
            postgresql_where=text("state = 'DRAFT'"),
        ),
        Index(
            "ix_latest_visit",
            "roster_id",
            text("submitted_at DESC"),
            text("id DESC"),
            postgresql_where=text("state = 'SUBMITTED'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    room_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    roster_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    shift_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    supervisor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    work_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    room_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    checklist_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    supervisor_name: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")
    outcome: Mapped[str | None] = mapped_column(String(24), nullable=True)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    discarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    discard_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    repeat_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Answer(Base):
    __tablename__ = "answers"
    __table_args__ = (
        UniqueConstraint("inspection_id", "item_key", name="uq_answers_inspection_item"),
        CheckConstraint("result IN ('PASS', 'FAIL', 'NA')", name="valid_result"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    inspection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inspections.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    item_key: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[str] = mapped_column(String(8), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Photo(Base):
    __tablename__ = "photos"
    __table_args__ = (
        UniqueConstraint("inspection_id", "capture_id", name="uq_photos_inspection_capture"),
        Index(
            "uq_photos_ready_digest",
            "inspection_id",
            "digest",
            unique=True,
            postgresql_where=text("state = 'READY'"),
        ),
        CheckConstraint("state IN ('PENDING', 'READY', 'DELETED', 'EXPIRED')", name="valid_state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    inspection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inspections.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    capture_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    view_code: Mapped[str] = mapped_column(String(32), nullable=False)
    area_label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    thumb_key: Mapped[str] = mapped_column(String(255), nullable=False)
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    byte_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    thumb_byte_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="READY")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Issue(Base):
    __tablename__ = "issues"
    __table_args__ = (
        ForeignKeyConstraint(
            ["property_id", "room_id"],
            ["rooms.property_id", "rooms.id"],
            ondelete="RESTRICT",
            name="fk_issues_prop_room",
        ),
        ForeignKeyConstraint(
            ["property_id", "room_id", "opened_by_visit"],
            ["inspections.property_id", "inspections.room_id", "inspections.id"],
            ondelete="RESTRICT",
            name="fk_issues_opened_visit",
        ),
        ForeignKeyConstraint(
            ["property_id", "room_id", "latest_failed_visit"],
            ["inspections.property_id", "inspections.room_id", "inspections.id"],
            ondelete="RESTRICT",
            name="fk_issues_latest_failed_visit",
        ),
        ForeignKeyConstraint(
            ["property_id", "room_id", "resolved_by_visit"],
            ["inspections.property_id", "inspections.room_id", "inspections.id"],
            ondelete="RESTRICT",
            name="fk_issues_resolved_visit",
        ),
        Index(
            "uq_open_issue",
            "property_id",
            "room_id",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    property_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    room_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    opened_by_visit: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    latest_failed_visit: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    resolved_by_visit: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Annotation(Base):
    __tablename__ = "annotations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    inspection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inspections.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    author_name: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

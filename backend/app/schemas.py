from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from email_validator import EmailNotValidError, validate_email
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.core.config import get_settings


def _validate_app_email(value: str) -> str:
    settings = get_settings()
    try:
        info = validate_email(
            value.strip(),
            check_deliverability=False,
            test_environment=(settings.app_env in {"development", "test"}),
        )
        return info.normalized
    except EmailNotValidError as exc:
        raise ValueError(str(exc)) from exc


AppEmail = Annotated[str, AfterValidator(_validate_app_email)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Auth ---
class LoginRequest(StrictModel):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class VerifyEmailRequest(StrictModel):
    token: str = Field(min_length=10, max_length=256)


class ForgotPasswordRequest(StrictModel):
    email: AppEmail


class ResendVerificationRequest(StrictModel):
    email: AppEmail


class SetPasswordRequest(StrictModel):
    token: str = Field(min_length=10, max_length=256)
    password: str = Field(min_length=8, max_length=256)


# --- Users ---
class UserCreateRequest(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=1, max_length=254)
    role: Literal["ADMIN", "SUPERVISOR"]
    password: str | None = Field(default=None, min_length=8, max_length=256)


class UserUpdateRequest(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, min_length=1, max_length=254)
    active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)


class UserAssignmentsReplaceRequest(StrictModel):
    property_ids: list[uuid.UUID]


# --- Properties ---
class PropertyCreateRequest(StrictModel):
    code: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=160)
    kind: Literal["HOTEL", "SERVICED_APARTMENT", "MIXED"] = "HOTEL"
    address: str = Field(default="", max_length=1000)
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    send_at_local: str = Field(default="00:05", pattern=r"^\d{2}:\d{2}$")
    reports_enabled: bool = False

    @field_validator("timezone")
    @classmethod
    def check_tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v


class PropertyUpdateRequest(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    kind: Literal["HOTEL", "SERVICED_APARTMENT", "MIXED"] | None = None
    address: str | None = Field(default=None, max_length=1000)
    timezone: str | None = Field(default=None, max_length=64)
    send_at_local: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    reports_enabled: bool | None = None
    active: bool | None = None

    @field_validator("timezone")
    @classmethod
    def check_tz(cls, v: str | None) -> str | None:
        if v is not None:
            ZoneInfo(v)
        return v


class AssignmentsReplaceRequest(StrictModel):
    version: int = Field(ge=1)
    supervisor_ids: list[uuid.UUID]


class RecipientsReplaceRequest(StrictModel):
    admin_user_ids: list[uuid.UUID]


class TestEmailRequest(StrictModel):
    recipient_user_id: uuid.UUID


# --- Rooms ---
class RoomFeatures(StrictModel):
    model_config = ConfigDict(extra="forbid")
    bedrooms: int = Field(default=1, ge=1, le=10)
    bathrooms: int = Field(default=1, ge=1, le=10)
    living_area: bool = False
    kitchen: bool = False
    balcony: bool = False
    sub_rooms: list[str] = Field(default_factory=list, max_length=10)


class RoomCreateRequest(StrictModel):
    number: str = Field(min_length=1, max_length=32)
    wing: str | None = Field(default=None, max_length=40)
    floor: str = Field(default="1", min_length=1, max_length=16)
    room_type_id: uuid.UUID
    features: RoomFeatures | None = None
    include_today: bool = True


class RoomUpdateRequest(StrictModel):
    number: str | None = Field(default=None, min_length=1, max_length=32)
    wing: str | None = Field(default=None, max_length=40)
    floor: str | None = Field(default=None, min_length=1, max_length=16)
    room_type_id: uuid.UUID | None = None
    features: RoomFeatures | None = None
    active: bool | None = None


class RoomImportConfirmRequest(StrictModel):
    preview_id: uuid.UUID
    include_today: bool = True


# --- Checklist ---
class ChecklistItemDef(StrictModel):
    model_config = ConfigDict(extra="forbid")
    group: str = Field(min_length=1, max_length=80)
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=300)
    scope: Literal["ONCE", "PER_BEDROOM", "PER_BATHROOM", "IF_LIVING", "IF_KITCHEN", "IF_BALCONY"]
    optional: bool = False


class ChecklistCreateRequest(StrictModel):
    items: list[ChecklistItemDef] = Field(min_length=1)


# --- Roster ---
class RosterUpdateRequest(StrictModel):
    excluded: bool | None = None
    exclusion_reason: str | None = Field(default=None, max_length=500)
    exclude_sub_rooms: list[str] | None = Field(default=None, max_length=10)
    restore_sub_rooms: list[str] | None = Field(default=None, max_length=10)
    access_note: str | None = Field(default=None, max_length=500)
    clear_access_flag: bool = False


class BulkExcludeTarget(StrictModel):
    roster_id: uuid.UUID
    sub_rooms: list[str] = Field(default_factory=list, max_length=10)


class RosterBulkExcludeRequest(StrictModel):
    roster_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    targets: list[BulkExcludeTarget] = Field(default_factory=list, max_length=500)
    exclusion_reason: str = Field(min_length=1, max_length=500)


# --- Inspections ---
class InspectionStartRequest(StrictModel):
    roster_id: uuid.UUID
    shift_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None
    repeat_reason: str | None = Field(default=None, max_length=500)


class AnswerPatchItem(StrictModel):
    model_config = ConfigDict(extra="forbid")
    item_key: str = Field(min_length=1, max_length=64)
    result: Literal["PASS", "FAIL", "NA"] | None = None
    note: str | None = Field(default=None, max_length=500)


class InspectionPatchRequest(StrictModel):
    version: int = Field(ge=1)
    answers: list[AnswerPatchItem] = Field(default_factory=list)
    remarks: str | None = Field(default=None, max_length=2000)


class InspectionDiscardRequest(StrictModel):
    reason: str = Field(default="Discarded by user", min_length=1, max_length=500)


class AnnotationCreateRequest(StrictModel):
    body: str = Field(min_length=1, max_length=2000)


class InspectionSubmitRequest(StrictModel):
    version: int = Field(ge=1)
    outcome: Literal["APPROVED", "REQUIRES_CORRECTION"]


class MoveToTodayRequest(StrictModel):
    version: int = Field(ge=1)


# --- Shifts ---
class ShiftCloseRequest(StrictModel):
    reason: str | None = Field(default=None, max_length=200)


# --- Reports ---
class ReportCreateRequest(StrictModel):
    kind: Literal["DAILY", "SHIFT"]
    work_date: date | None = None
    shift_id: uuid.UUID | None = None
    revision_reason: str | None = Field(default=None, max_length=500)
    force_new_revision: bool = False


class ReportResendRequest(StrictModel):
    reason: str = Field(min_length=3, max_length=500)
    recipient_user_ids: list[uuid.UUID] | None = None


class ReportSendToAdminsRequest(StrictModel):
    recipient_user_ids: list[uuid.UUID] = Field(min_length=1)
    note: str | None = Field(default=None, max_length=500)


def iso_or_none(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def to_user_dict(u: Any) -> dict[str, Any]:
    return {
        "id": str(u.id),
        "name": u.name,
        "email": u.email,
        "role": u.role,
        "is_super_admin": bool(getattr(u, "is_super_admin", False)),
        "active": u.active,
        "verified": u.verified_at is not None,
        "verified_at": iso_or_none(u.verified_at),
        "has_password": bool(u.password_hash),
    }

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"

PLACEHOLDER_PASSWORDS = {
    "",
    "replace_with_generated_value",
    "changeme",
    "password",
    "postgres",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "staging", "production"] = "development"
    public_base_url: str = "http://localhost:5173"
    cookie_secure: bool = False
    session_cookie_name: str = "dri_session"

    postgres_db: str = "digi_room_inspect"
    postgres_user: str = "dri_dev"
    postgres_password: str = ""
    db_host: str = "127.0.0.1"
    db_port: int = Field(default=55432, ge=1, le=65535)

    default_timezone: str = "Asia/Kolkata"
    default_report_send_time: str = "00:05"

    storage_backend: Literal["local", "s3"] = "local"
    local_storage_root: str = ".data/private"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""

    smtp_host: str = "127.0.0.1"
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_security: Literal["none", "starttls", "tls"] = "none"
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = "reports@example.test"
    max_pdf_attachment_bytes: int = Field(default=8_388_608, ge=1024)

    session_absolute_hours: int = Field(default=168, ge=1, le=720)
    session_idle_minutes: int = Field(default=10080, ge=5, le=43200)
    invite_token_hours: int = Field(default=72, ge=1, le=336)
    reset_token_hours: int = Field(default=2, ge=1, le=24)
    verify_token_hours: int = Field(default=48, ge=1, le=168)
    draft_orphan_grace_hours: int = Field(default=24, ge=1)
    photo_retention_days: int = Field(default=7, ge=0)

    max_photo_bytes: int = 5 * 1024 * 1024
    max_photo_pixels: int = 16_000_000
    max_photo_edge: int = 1600
    thumbnail_max_edge: int = 640

    trusted_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    rate_limit_enabled: bool = True

    @field_validator("default_timezone")
    @classmethod
    def validate_timezone(cls, v: str) -> str:
        ZoneInfo(v)
        return v

    @field_validator("default_report_send_time")
    @classmethod
    def validate_send_time(cls, v: str) -> str:
        parts = v.split(":")
        if len(parts) != 2:
            raise ValueError("Expected HH:MM")
        h, m = int(parts[0]), int(parts[1])
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError("Invalid HH:MM time")
        return f"{h:02d}:{m:02d}"

    @model_validator(mode="after")
    def validate_security(self) -> Settings:
        if self.postgres_password.strip().lower() in PLACEHOLDER_PASSWORDS:
            raise ValueError(
                "POSTGRES_PASSWORD is missing or uses a placeholder value. "
                "Set a generated password in .env or environment."
            )
        if self.app_env in {"staging", "production"}:
            if not self.public_base_url.startswith("https://"):
                raise ValueError("PUBLIC_BASE_URL must use https:// in staging/production")
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true in staging/production")
            if self.smtp_security == "none":
                raise ValueError("SMTP_SECURITY must be starttls or tls in staging/production")
            if self.storage_backend == "s3" and not self.s3_bucket:
                raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3")
        return self

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.db_host,
            port=self.db_port,
            database=self.postgres_db,
        )

    @property
    def resolved_storage_root(self) -> Path:
        p = Path(self.local_storage_root)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        return p.resolve()

    @property
    def allowed_origins(self) -> set[str]:
        origins = {o.strip().rstrip("/") for o in self.trusted_origins.split(",") if o.strip()}
        if self.public_base_url:
            origins.add(self.public_base_url.strip().rstrip("/"))
        return origins


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

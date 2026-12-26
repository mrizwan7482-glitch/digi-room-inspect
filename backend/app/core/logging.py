from __future__ import annotations

import json
import logging
from typing import Any

REDACTED_KEYS = {
    "password",
    "password_hash",
    "token",
    "csrf_token",
    "csrf_secret",
    "cookie",
    "authorization",
    "remarks",
    "note",
    "body",
    "signed_url",
    "smtp_password",
    "s3_secret_access_key",
}


class StructuredFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra = getattr(record, "structured", None)
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k.lower() in REDACTED_KEYS:
                    continue
                payload[k] = v
        return json.dumps(payload, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredFormatter())
    root = logging.getLogger("app")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"app.{name}")

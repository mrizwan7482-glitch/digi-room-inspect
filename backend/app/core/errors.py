from __future__ import annotations

from fastapi import status


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        fields: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.fields = fields or {}

    def to_payload(self) -> dict:
        payload: dict = {"code": self.code, "message": self.message}
        if self.fields:
            payload["fields"] = self.fields
        return payload

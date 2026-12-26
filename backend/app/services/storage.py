from __future__ import annotations

import abc
from pathlib import Path, PurePosixPath

from app.core.config import get_settings


class StorageError(RuntimeError):
    pass


class ObjectStorage(abc.ABC):
    @abc.abstractmethod
    def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    @abc.abstractmethod
    def get_bytes(self, key: str) -> bytes: ...

    @abc.abstractmethod
    def delete(self, key: str) -> None: ...

    @abc.abstractmethod
    def exists(self, key: str) -> bool: ...


def validate_storage_key(key: str) -> str:
    if not key or key.startswith("/") or "\\" in key or "\x00" in key:
        raise StorageError("Invalid storage key")
    parsed = PurePosixPath(key)
    if any(part in {"", ".", ".."} for part in parsed.parts):
        raise StorageError("Invalid storage key path segment")
    return parsed.as_posix()


class LocalPrivateStorage(ObjectStorage):
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> Path:
        safe = validate_storage_key(key)
        target = (self.root / safe).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise StorageError("Path traversal blocked") from exc
        return target

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)

    def get_bytes(self, key: str) -> bytes:
        target = self._resolve(key)
        if not target.is_file():
            raise FileNotFoundError(f"Stored object not found: {key}")
        return target.read_bytes()

    def delete(self, key: str) -> None:
        target = self._resolve(key)
        if target.is_file():
            target.unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._resolve(key).is_file()


class S3PrivateStorage(ObjectStorage):
    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str = "",
        region: str = "",
        access_key_id: str = "",
        secret_access_key: str = "",
    ) -> None:
        import boto3

        kwargs: dict = {}
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        if region:
            kwargs["region_name"] = region
        if access_key_id and secret_access_key:
            kwargs["aws_access_key_id"] = access_key_id
            kwargs["aws_secret_access_key"] = secret_access_key
        self.bucket = bucket
        self.client = boto3.client("s3", **kwargs)

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        safe = validate_storage_key(key)
        self.client.put_object(
            Bucket=self.bucket,
            Key=safe,
            Body=data,
            ContentType=content_type,
        )

    def get_bytes(self, key: str) -> bytes:
        safe = validate_storage_key(key)
        resp = self.client.get_object(Bucket=self.bucket, Key=safe)
        return resp["Body"].read()

    def delete(self, key: str) -> None:
        safe = validate_storage_key(key)
        self.client.delete_object(Bucket=self.bucket, Key=safe)

    def exists(self, key: str) -> bool:
        safe = validate_storage_key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=safe)
            return True
        except Exception:
            return False


_storage_override: ObjectStorage | None = None


def set_storage_override(storage: ObjectStorage | None) -> None:
    global _storage_override
    _storage_override = storage


def get_storage() -> ObjectStorage:
    if _storage_override is not None:
        return _storage_override
    settings = get_settings()
    if settings.storage_backend == "s3":
        return S3PrivateStorage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
        )
    return LocalPrivateStorage(settings.resolved_storage_root)

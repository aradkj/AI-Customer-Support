"""File storage abstraction and safe local filesystem implementation."""

import hashlib
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Protocol

from app.core.errors import NotFoundError, ValidationAppError

_SAFE_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


class StorageBackend(Protocol):
    """Object-storage-compatible interface (local FS now, S3-compatible later)."""

    def put_bytes(
        self, *, organization_id: str, extension: str, data: bytes
    ) -> tuple[str, str]: ...

    def get_bytes(self, storage_key: str) -> bytes: ...

    def exists(self, storage_key: str) -> bool: ...

    def delete(self, storage_key: str) -> bool: ...


def validate_storage_key(storage_key: str) -> str:
    """Reject traversal, absolute paths, and malformed storage keys."""
    if not storage_key or storage_key.startswith(("/", "\\")) or ".." in storage_key:
        raise ValidationAppError("Invalid storage key.", code="invalid_storage_key")
    parts = storage_key.replace("\\", "/").split("/")
    if any(not part or part in {".", ".."} or not _SAFE_SEGMENT_RE.match(part) for part in parts):
        raise ValidationAppError("Invalid storage key.", code="invalid_storage_key")
    return "/".join(parts)


class LocalFilesystemStorage:
    """Stores uploaded blobs outside public dirs under generated UUID keys."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, storage_key: str) -> Path:
        safe_key = validate_storage_key(storage_key)
        candidate = (self._root / safe_key).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise ValidationAppError(
                "Storage path escapes storage root.", code="invalid_storage_key"
            ) from exc
        return candidate

    def put_bytes(self, *, organization_id: str, extension: str, data: bytes) -> tuple[str, str]:
        """Atomically persist bytes under an org-scoped generated key.

        Returns ``(storage_key, sha256_hex)``. Never uses client filenames in paths.
        """
        if not _SAFE_SEGMENT_RE.match(organization_id):
            raise ValidationAppError("Invalid organization identifier.")
        clean_ext = extension.lower().lstrip(".")
        if not clean_ext or not clean_ext.isalnum() or len(clean_ext) > 10:
            clean_ext = "bin"

        storage_key = f"{organization_id}/{uuid.uuid4().hex}.{clean_ext}"
        target = self._resolve_path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)

        checksum = hashlib.sha256(data).hexdigest()

        # Atomic write in target directory to avoid partial/corrupted files.
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=".upload")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        return storage_key, checksum

    def get_bytes(self, storage_key: str) -> bytes:
        target = self._resolve_path(storage_key)
        if not target.is_file():
            raise NotFoundError("Stored document content not found.", code="storage_object_missing")
        return target.read_bytes()

    def exists(self, storage_key: str) -> bool:
        target = self._resolve_path(storage_key)
        return target.is_file()

    def delete(self, storage_key: str) -> bool:
        target = self._resolve_path(storage_key)
        if not target.is_file():
            return False
        target.unlink()
        return True

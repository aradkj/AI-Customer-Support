"""Unit tests for file upload validation and safe local filesystem storage."""

from pathlib import Path

import pytest

from app.core.errors import NotFoundError, ValidationAppError
from app.infrastructure.parsers import normalize_filename, validate_upload
from app.infrastructure.storage import LocalFilesystemStorage, validate_storage_key


@pytest.mark.unit
def test_local_storage_put_get_exists_delete_and_traversal_defense(tmp_path: Path) -> None:
    storage = LocalFilesystemStorage(tmp_path / "vault")
    key, checksum = storage.put_bytes(
        organization_id="org-1",
        extension=".md",
        data=b"# Refund Policy\n30 days.",
    )
    assert key.startswith("org-1/")
    assert len(checksum) == 64
    assert storage.exists(key) is True
    assert storage.get_bytes(key) == b"# Refund Policy\n30 days."
    assert storage.delete(key) is True
    assert storage.exists(key) is False
    assert storage.delete(key) is False

    with pytest.raises(NotFoundError):
        storage.get_bytes(key)

    for bad_key in ("../etc/passwd", "/abs/path", "org-1/../../secret", "a\\..\\b", ""):
        with pytest.raises(ValidationAppError):
            validate_storage_key(bad_key)


@pytest.mark.unit
def test_upload_validation_checks_size_format_empty_and_magic_bytes() -> None:
    assert normalize_filename("../../weird\\guide\x00.md") == "guide.md"
    assert normalize_filename("راهنمای-پشتیبانی.txt") == "راهنمای-پشتیبانی.txt"

    with pytest.raises(ValidationAppError) as empty_exc:
        validate_upload(filename="a.txt", content_type="text/plain", data=b"", max_size_bytes=100)
    assert empty_exc.value.code == "empty_file"

    with pytest.raises(ValidationAppError) as big_exc:
        validate_upload(
            filename="a.txt", content_type="text/plain", data=b"x" * 200, max_size_bytes=100
        )
    assert big_exc.value.code == "file_too_large"

    with pytest.raises(ValidationAppError) as ext_exc:
        validate_upload(
            filename="evil.exe",
            content_type="application/octet-stream",
            data=b"MZ",
            max_size_bytes=100,
        )
    assert ext_exc.value.code == "unsupported_format"

    with pytest.raises(ValidationAppError) as spoof_exc:
        validate_upload(
            filename="fake.pdf",
            content_type="application/pdf",
            data=b"not really a pdf",
            max_size_bytes=100,
        )
    assert spoof_exc.value.code == "mime_mismatch"

    with pytest.raises(ValidationAppError) as bin_txt_exc:
        validate_upload(
            filename="bad.txt",
            content_type="text/plain",
            data=b"hello\x00world",
            max_size_bytes=100,
        )
    assert bin_txt_exc.value.code == "mime_mismatch"

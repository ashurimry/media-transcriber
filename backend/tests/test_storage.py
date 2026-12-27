from pathlib import Path

import pytest

from app.services.storage import UploadStorage


@pytest.fixture
def storage(tmp_path: Path) -> UploadStorage:
    return UploadStorage(tmp_path / "uploads", max_bytes=1000)


def test_deleting_a_file_that_is_already_gone_is_fine(storage):
    storage.delete("never-existed.mp3")  # must not raise


def test_a_failing_delete_is_logged_not_raised(storage, monkeypatch):
    """A leftover file must never be able to fail an otherwise finished job."""
    storage.path_for("a.mp3").write_bytes(b"x")

    def refuse(self, missing_ok=False):
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(Path, "unlink", refuse)

    storage.delete("a.mp3")  # must not raise

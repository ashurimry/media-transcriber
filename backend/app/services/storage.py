"""Upload storage on the local filesystem (shortcut: production would use object storage)."""

import logging
import re
from pathlib import Path, PurePath
from typing import BinaryIO

from app.errors import EmptyFileError, FileTooLargeError, UnsupportedMediaTypeError

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = frozenset(
    {
        # audio
        ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aiff", ".aif",
        # video (only the audio track is used)
        ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
    }
)  # fmt: skip

_CHUNK_SIZE = 1024 * 1024
_MAX_FILENAME_LENGTH = 255
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class UploadStorage:
    def __init__(self, upload_dir: Path, max_bytes: int) -> None:
        self._upload_dir = upload_dir
        self._max_bytes = max_bytes
        self._upload_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def sanitize_filename(filename: str | None) -> str:
        """The name shown to users. Never used to build a filesystem path."""
        name = PurePath((filename or "").replace("\\", "/")).name
        name = _CONTROL_CHARS.sub("", name).strip()
        return (name or "upload")[:_MAX_FILENAME_LENGTH]

    @staticmethod
    def validate_extension(filename: str) -> str:
        extension = PurePath(filename).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
            raise UnsupportedMediaTypeError(
                f"Unsupported file type '{extension or 'none'}'. Allowed types: {allowed}."
            )
        return extension

    def path_for(self, stored_name: str) -> Path:
        return self._upload_dir / stored_name

    def save(self, stream: BinaryIO, stored_name: str) -> int:
        """Stream ``stream`` to disk, enforcing the size limit. Returns the bytes written."""
        target = self.path_for(stored_name)
        size = 0
        try:
            with target.open("wb") as out:
                while chunk := stream.read(_CHUNK_SIZE):
                    size += len(chunk)
                    if size > self._max_bytes:
                        raise FileTooLargeError(
                            f"File exceeds the {self._max_bytes // (1024 * 1024)} MB limit."
                        )
                    out.write(chunk)
            if size == 0:
                raise EmptyFileError()
        except BaseException:
            self.delete(stored_name)  # never leave a partial file behind
            raise
        return size

    def delete(self, stored_name: str) -> None:
        try:
            self.path_for(stored_name).unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "Could not delete stored file", extra={"stored_name": stored_name}, exc_info=True
            )

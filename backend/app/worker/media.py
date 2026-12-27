"""ffprobe / ffmpeg wrappers.

Failure semantics matter for the retry policy:
* the *file* is bad (not media, no audio, undecodable)  -> ``InvalidMediaError`` (permanent)
* the *tooling* misbehaves (missing binary, timeout)     -> other exceptions (transient, retried)
"""

import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.errors import InvalidMediaError

logger = logging.getLogger(__name__)

_STDERR_TAIL_CHARS = 2000

# ffmpeg messages that mean the machine is the problem, not the media (disk full, memory).
_ENVIRONMENTAL_MARKERS = ("no space left on device", "cannot allocate memory", "out of memory")


class MediaToolError(RuntimeError):
    """ffmpeg failed for a reason unrelated to the file (disk full, killed, out of memory).

    Deliberately *not* an InvalidMediaError: the processor treats it as transient and retries.
    """


@dataclass(frozen=True)
class MediaInfo:
    duration_seconds: float | None


class MediaTools(Protocol):
    def probe(self, path: Path) -> MediaInfo: ...

    def extract_audio(self, source: Path, destination: Path) -> None: ...


class FfmpegMediaTools:
    def __init__(self, timeout_seconds: int) -> None:
        self._timeout = timeout_seconds

    def probe(self, path: Path) -> MediaInfo:
        result = self._run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ]
        )
        if result.returncode != 0:
            logger.warning("ffprobe rejected file", extra={"stderr": _tail(result.stderr)})
            raise InvalidMediaError("The file is not a valid audio/video file.")

        try:
            probe = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise InvalidMediaError("The file is not a valid audio/video file.") from exc

        if not any(stream.get("codec_type") == "audio" for stream in probe.get("streams", [])):
            raise InvalidMediaError("The file does not contain an audio track.")

        raw_duration = probe.get("format", {}).get("duration")
        try:
            return MediaInfo(
                duration_seconds=float(raw_duration) if raw_duration is not None else None
            )
        except (TypeError, ValueError):
            return MediaInfo(duration_seconds=None)

    def extract_audio(self, source: Path, destination: Path) -> None:
        """Decode to 16 kHz mono PCM WAV, the input format Whisper expects."""
        result = self._run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source),
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(destination),
            ]
        )  # fmt: skip
        if result.returncode != 0:
            if _is_environmental(result):
                # Not the file's fault, so do not blame it: raising a plain error makes the
                # job transient (retried with backoff) instead of permanently failed.
                logger.error(
                    "ffmpeg failed for a non-file reason", extra={"stderr": _tail(result.stderr)}
                )
                raise MediaToolError(f"ffmpeg failed: {_tail(result.stderr).strip()[-300:]}")
            logger.warning("ffmpeg could not decode file", extra={"stderr": _tail(result.stderr)})
            raise InvalidMediaError("The audio could not be decoded.")

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        logger.debug("Running %s", command[0])
        try:
            return subprocess.run(
                command, capture_output=True, text=True, timeout=self._timeout, check=False
            )
        except subprocess.TimeoutExpired:
            logger.error("%s timed out", command[0], extra={"timeout_seconds": self._timeout})
            raise  # transient: lets the job retry
        # FileNotFoundError (binary missing) also propagates: a deployment problem, not a bad file.


def _is_environmental(result: subprocess.CompletedProcess[str]) -> bool:
    """A negative return code means the process was killed by a signal (e.g. the OOM killer)."""
    if result.returncode < 0:
        return True
    stderr = result.stderr.lower()
    return any(marker in stderr for marker in _ENVIRONMENTAL_MARKERS)


def _tail(text: str) -> str:
    return text[-_STDERR_TAIL_CHARS:]

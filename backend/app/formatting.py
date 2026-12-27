"""Render a finished transcript into downloadable formats."""

from collections.abc import Sequence
from enum import StrEnum

from app.schemas import Segment


class TranscriptFormat(StrEnum):
    TXT = "txt"
    SRT = "srt"

    @property
    def media_type(self) -> str:
        return (
            "text/plain; charset=utf-8" if self is TranscriptFormat.TXT else "application/x-subrip"
        )


def render(fmt: TranscriptFormat, text: str, segments: Sequence[Segment]) -> str:
    if fmt is TranscriptFormat.SRT:
        return to_srt(segments)
    return to_txt(text)


def to_txt(text: str) -> str:
    return text.strip() + "\n"


def to_srt(segments: Sequence[Segment]) -> str:
    blocks = [
        f"{index}\n{_srt_timestamp(seg.start)} --> {_srt_timestamp(seg.end)}\n{seg.text.strip()}\n"
        for index, seg in enumerate(segments, start=1)
    ]
    return "\n".join(blocks)


def _srt_timestamp(seconds: float) -> str:
    total_ms = round(max(seconds, 0.0) * 1000)
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

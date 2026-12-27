"""API / worker data contracts."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models import TranscriptionStatus


class Segment(BaseModel):
    """A timestamped chunk of the transcript."""

    start: float = Field(description="Start time in seconds.")
    end: float = Field(description="End time in seconds.")
    text: str


class TranscriptionSummary(BaseModel):
    """What the table needs -- no transcript body."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    original_filename: str
    size_bytes: int
    status: TranscriptionStatus
    error_message: str | None = None
    progress: int | None = Field(default=None, description="0-100 while processing.")
    requested_language: str = Field(description="Language asked for at upload ('auto' = detect).")
    language: str | None = Field(default=None, description="Language Whisper used/detected.")
    duration_seconds: float | None = None
    created_at: datetime
    # Bumped on every change. Clients use it to ignore live updates older than what they have.
    updated_at: datetime
    completed_at: datetime | None = None


class TranscriptionDetail(TranscriptionSummary):
    text: str | None = None
    segments: list[Segment] | None = None


class TranscriptionList(BaseModel):
    items: list[TranscriptionSummary]
    total: int


class LanguageOption(BaseModel):
    code: str
    name: str


class LanguagesResponse(BaseModel):
    default: str = Field(description="Used when an upload does not specify a language.")
    items: list[LanguageOption]


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str | None = None
    details: list[dict] | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class ReadinessResponse(BaseModel):
    status: str
    checks: dict[str, str]

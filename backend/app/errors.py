"""Domain exceptions.

``AppError`` subclasses are turned into JSON error responses by the API layer.
``InvalidMediaError`` is the worker's signal for a *permanent* failure: retrying cannot help.
"""


class AppError(Exception):
    """Base class for errors that map to an HTTP response."""

    status_code: int = 500
    code: str = "internal_error"
    default_message: str = "Internal server error."

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)


class UnsupportedMediaTypeError(AppError):
    status_code = 415
    code = "unsupported_media_type"
    default_message = "Unsupported file type."


class FileTooLargeError(AppError):
    status_code = 413
    code = "file_too_large"
    default_message = "File is too large."


class UnsupportedLanguageError(AppError):
    status_code = 422
    code = "unsupported_language"
    default_message = "Unsupported language."


class EmptyFileError(AppError):
    status_code = 400
    code = "empty_file"
    default_message = "The uploaded file is empty."


class TranscriptionNotFoundError(AppError):
    status_code = 404
    code = "transcription_not_found"
    default_message = "Transcription not found."


class TranscriptNotReadyError(AppError):
    status_code = 409
    code = "transcript_not_ready"
    default_message = "The transcript is not available yet."


class TranscriptionInProgressError(AppError):
    status_code = 409
    code = "transcription_in_progress"
    default_message = "A transcription that is being processed cannot be deleted."


class QueueUnavailableError(AppError):
    status_code = 503
    code = "queue_unavailable"
    default_message = "The job queue is unavailable. Please try again shortly."


class InvalidMediaError(Exception):
    """The input can never be transcribed (corrupt, no audio, too long ...). Do not retry."""

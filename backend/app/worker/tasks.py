"""RQ entry point. Kept tiny: all logic lives in ``TranscriptionProcessor`` (unit-testable)."""

from rq import get_current_job

from app.worker.processor import TranscriptionProcessor

_processor: TranscriptionProcessor | None = None


def set_processor(processor: TranscriptionProcessor) -> None:
    """Called once by the worker bootstrap (``app.worker.main``) before any job runs."""
    global _processor
    _processor = processor


def transcribe_job(transcription_id: str) -> None:
    if _processor is None:
        raise RuntimeError("Worker is not initialised: set_processor() was never called.")
    job = get_current_job()
    # RQ decrements retries_left on each retry, so 0/None means this attempt is the last one.
    retries_left = job.retries_left if job is not None else None
    _processor.process(transcription_id, retries_left)

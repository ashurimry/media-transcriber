"""The job body: claim -> probe -> decode -> transcribe -> persist, with explicit failure handling.

Outcomes of ``process``:

====================================  =========================  ==========================
situation                             DB row ends as             what the caller (RQ) sees
====================================  =========================  ==========================
success                               ``completed``              returns
permanent failure (bad media)         ``failed`` + reason        returns (nothing to retry)
transient failure, retries left       ``queued`` (will retry)    exception re-raised
transient failure, out of retries     ``failed`` + generic msg   exception re-raised
row gone / already claimed elsewhere  unchanged                  returns (duplicate delivery)
====================================  =========================  ==========================
"""

import logging
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import update

from app.database import Database
from app.errors import InvalidMediaError
from app.events import EventPublisher
from app.languages import to_whisper_language
from app.logging_config import log_context
from app.models import Transcription, TranscriptionStatus, utcnow
from app.schemas import TranscriptionSummary
from app.services.storage import UploadStorage
from app.worker.media import MediaTools
from app.worker.transcriber import Transcriber, TranscriptionResult

logger = logging.getLogger(__name__)

_GENERIC_FAILURE = "Transcription failed due to an internal error. Please try again later."
_RETRYING = "A temporary error occurred; the transcription will be retried automatically."


@dataclass(frozen=True)
class _Claim:
    id: str
    stored_name: str
    attempt: int
    requested_language: str


class ProgressWriter:
    """Persists progress at most once per ``min_interval_seconds`` and only when it advances.

    Whisper reports after every segment (often several per second); writing each one would turn
    a long transcription into a write storm. Progress is cosmetic, so a failed write is logged
    and never fails the job. Capped at 99: 100 is reserved for the completed state.
    """

    def __init__(
        self,
        write: Callable[[int], None],
        min_interval_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._write = write
        self._min_interval = min_interval_seconds
        self._clock = clock
        self._last_percent = 0
        self._last_write_at = float("-inf")

    def __call__(self, percent: int) -> None:
        percent = max(0, min(percent, 99))
        now = self._clock()
        if percent <= self._last_percent or now - self._last_write_at < self._min_interval:
            return
        self._last_percent, self._last_write_at = percent, now
        try:
            self._write(percent)
        except Exception:
            logger.warning("Could not save progress", extra={"percent": percent}, exc_info=True)


class TranscriptionProcessor:
    def __init__(
        self,
        db: Database,
        storage: UploadStorage,
        media: MediaTools,
        transcriber: Transcriber,
        events: EventPublisher,
        tmp_dir: Path,
        max_duration_seconds: int,
    ) -> None:
        self._db = db
        self._storage = storage
        self._media = media
        self._transcriber = transcriber
        self._events = events
        self._tmp_dir = tmp_dir
        self._max_duration = max_duration_seconds
        self._tmp_dir.mkdir(parents=True, exist_ok=True)

    def process(self, transcription_id: str, retries_left: int | None) -> None:
        """``retries_left``: how many more times the queue will re-run this job if we raise."""
        with log_context(transcription_id=transcription_id):
            claim = self._claim(transcription_id)
            if claim is None:
                logger.warning("Skipping job: transcription missing or not in 'queued' state")
                return

            self._publish(claim.id)  # queued -> processing
            with log_context(attempt=claim.attempt):
                logger.info("Processing started")
                started = time.perf_counter()
                try:
                    result = self._transcribe(claim)
                except InvalidMediaError as exc:
                    logger.warning("Permanent failure: %s", exc)
                    self._finish_failed(claim.id, str(exc))
                    return
                except Exception:
                    will_retry = bool(retries_left)
                    logger.exception(
                        "Transient failure",
                        extra={"will_retry": will_retry, "retries_left": retries_left},
                    )
                    if will_retry:
                        self._release_for_retry(claim.id)
                    else:
                        self._finish_failed(claim.id, _GENERIC_FAILURE)
                    raise  # RQ records the failure and schedules the retry

                self._finish_completed(claim.id, result)
                self._remove_original(claim)
                logger.info(
                    "Processing finished",
                    extra={"seconds": round(time.perf_counter() - started, 1)},
                )

    # ------------------------------------------------------------------ steps

    def _transcribe(self, claim: _Claim) -> TranscriptionResult:
        source = self._storage.path_for(claim.stored_name)
        if not source.is_file():
            raise InvalidMediaError("The uploaded file is no longer available.")

        info = self._media.probe(source)
        if info.duration_seconds is None:
            raise InvalidMediaError("Could not determine the duration of the media file.")
        if info.duration_seconds > self._max_duration:
            raise InvalidMediaError(
                f"Media is too long ({info.duration_seconds / 60:.0f} min); "
                f"the limit is {self._max_duration / 60:.0f} min."
            )
        logger.info("Media probed", extra={"duration_seconds": round(info.duration_seconds, 1)})

        with tempfile.TemporaryDirectory(dir=self._tmp_dir) as work_dir:
            wav_path = Path(work_dir) / "audio.wav"
            self._media.extract_audio(source, wav_path)
            return self._transcriber.transcribe(
                wav_path,
                to_whisper_language(claim.requested_language),
                ProgressWriter(lambda percent: self._set_progress(claim.id, percent)),
            )

    def _remove_original(self, claim: _Claim) -> None:
        """Free the disk once the transcript is safely saved.

        Everything the product offers afterwards (view, .txt, .srt) comes from the database, so
        the upload is dead weight and the biggest thing on disk. Only done on success: a retry
        needs the file, and failed uploads are kept for inspection. ``storage.delete`` is best
        effort (logs and carries on), because a leftover file must never fail a finished job.
        """
        self._storage.delete(claim.stored_name)
        logger.info("Original upload removed")

    # ---------------------------------------------------------- state changes

    def _claim(self, transcription_id: str) -> _Claim | None:
        """Atomically move queued -> processing. Guards against duplicate deliveries."""
        with self._db.session() as session:
            result = session.execute(
                update(Transcription)
                .where(
                    Transcription.id == transcription_id,
                    Transcription.status == TranscriptionStatus.QUEUED,
                )
                .values(
                    status=TranscriptionStatus.PROCESSING,
                    attempts=Transcription.attempts + 1,
                    error_message=None,
                    progress=0,
                )
            )
            if result.rowcount != 1:
                return None
            # Not in the identity map yet (the UPDATE bypassed the ORM): this reads fresh values.
            row = session.get(Transcription, transcription_id)
            if row is None:  # pragma: no cover - the UPDATE just matched it in this transaction
                return None
            return _Claim(
                id=row.id,
                stored_name=row.stored_name,
                attempt=row.attempts,
                requested_language=row.requested_language,
            )

    def _finish_completed(self, transcription_id: str, result: TranscriptionResult) -> None:
        self._update(
            transcription_id,
            status=TranscriptionStatus.COMPLETED,
            text=result.text,
            segments=[segment.model_dump() for segment in result.segments],
            language=result.language,
            duration_seconds=result.duration_seconds,
            error_message=None,
            progress=100,
            completed_at=utcnow(),
        )

    def _finish_failed(self, transcription_id: str, message: str) -> None:
        self._update(
            transcription_id,
            status=TranscriptionStatus.FAILED,
            error_message=message,
            progress=None,
            completed_at=utcnow(),
        )

    def _release_for_retry(self, transcription_id: str) -> None:
        self._update(
            transcription_id,
            status=TranscriptionStatus.QUEUED,
            error_message=_RETRYING,
            progress=None,
        )

    def _set_progress(self, transcription_id: str, percent: int) -> None:
        # Guarded on status so a late write can never resurrect progress on a finished row.
        with self._db.session() as session:
            session.execute(
                update(Transcription)
                .where(
                    Transcription.id == transcription_id,
                    Transcription.status == TranscriptionStatus.PROCESSING,
                )
                .values(progress=percent)
            )
        self._publish(transcription_id)

    def _update(self, transcription_id: str, **values: object) -> None:
        with self._db.session() as session:
            session.execute(
                update(Transcription).where(Transcription.id == transcription_id).values(**values)
            )
        self._publish(transcription_id)

    def _publish(self, transcription_id: str) -> None:
        """Tell connected browsers the row changed. Best effort: never fails the job."""
        try:
            with self._db.session() as session:
                row = session.get(Transcription, transcription_id)
                if row is None:
                    return
                summary = TranscriptionSummary.model_validate(row)
            self._events.publish_updated(summary)
        except Exception:
            logger.warning("Could not publish live update", exc_info=True)

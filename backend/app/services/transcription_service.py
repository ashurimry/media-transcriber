"""Use-cases behind the HTTP API: create, list, fetch, download, delete."""

import logging
import uuid
from typing import BinaryIO

from sqlalchemy import func, select
from sqlalchemy.orm import Session, undefer

from app.database import Database
from app.errors import (
    TranscriptionInProgressError,
    TranscriptionNotFoundError,
    TranscriptNotReadyError,
)
from app.events import EventPublisher
from app.formatting import TranscriptFormat, render
from app.languages import resolve_language
from app.models import Transcription, TranscriptionStatus
from app.schemas import (
    Segment,
    TranscriptionDetail,
    TranscriptionList,
    TranscriptionSummary,
)
from app.services.job_queue import JobQueue
from app.services.storage import UploadStorage

logger = logging.getLogger(__name__)


class TranscriptionService:
    def __init__(
        self,
        db: Database,
        storage: UploadStorage,
        queue: JobQueue,
        events: EventPublisher,
        default_language: str,
    ) -> None:
        self._db = db
        self._storage = storage
        self._queue = queue
        self._events = events
        self._default_language = default_language

    # ------------------------------------------------------------------ create

    def create(
        self, stream: BinaryIO, filename: str | None, language: str | None = None
    ) -> TranscriptionSummary:
        # Validate everything cheap *before* writing the (possibly huge) file to disk.
        original_filename = self._storage.sanitize_filename(filename)
        extension = self._storage.validate_extension(original_filename)
        requested_language = resolve_language(language, self._default_language)

        transcription_id = str(uuid.uuid4())
        stored_name = f"{transcription_id}{extension}"
        size_bytes = self._storage.save(stream, stored_name)

        try:
            with self._db.session() as session:
                row = Transcription(
                    id=transcription_id,
                    original_filename=original_filename,
                    stored_name=stored_name,
                    size_bytes=size_bytes,
                    requested_language=requested_language,
                    status=TranscriptionStatus.QUEUED,
                )
                session.add(row)
                session.flush()
                summary = TranscriptionSummary.model_validate(row)

            # The row is committed before enqueueing, so a worker can never see a job without it.
            self._queue.enqueue(transcription_id)
        except Exception:
            # The request fails as a whole: do not leave an orphaned file or a row nobody will run.
            self._discard(transcription_id, stored_name)
            raise

        # The worker may already have started: its newer event wins on the client (updated_at).
        self._events.publish_updated(summary)
        logger.info(
            "Transcription created",
            extra={
                "transcription_id": transcription_id,
                "size_bytes": size_bytes,
                "upload_name": original_filename,
                "requested_language": requested_language,
            },
        )
        return summary

    def _discard(self, transcription_id: str, stored_name: str) -> None:
        self._storage.delete(stored_name)
        try:
            with self._db.session() as session:
                row = session.get(Transcription, transcription_id)
                if row is not None:
                    session.delete(row)
        except Exception:
            logger.exception(
                "Cleanup after failed create did not complete",
                extra={"transcription_id": transcription_id},
            )

    # -------------------------------------------------------------------- read

    def list(self, limit: int, offset: int) -> TranscriptionList:
        with self._db.session() as session:
            total = session.scalar(select(func.count()).select_from(Transcription)) or 0
            rows = session.scalars(
                select(Transcription)
                .order_by(Transcription.created_at.desc(), Transcription.id)
                .limit(limit)
                .offset(offset)
            ).all()
            return TranscriptionList(
                items=[TranscriptionSummary.model_validate(row) for row in rows], total=total
            )

    def get(self, transcription_id: str) -> TranscriptionDetail:
        with self._db.session() as session:
            row = self._get_row(session, transcription_id, with_transcript=True)
            return TranscriptionDetail.model_validate(row)

    def download(self, transcription_id: str, fmt: TranscriptFormat) -> tuple[str, str]:
        """Returns ``(download_filename, content)``."""
        with self._db.session() as session:
            row = self._get_row(session, transcription_id, with_transcript=True)
            if row.status is not TranscriptionStatus.COMPLETED:
                raise TranscriptNotReadyError(
                    f"Transcription is {row.status.value}; no transcript yet."
                )
            segments = [Segment.model_validate(seg) for seg in row.segments or []]
            content = render(fmt, row.text or "", segments)
            stem = row.original_filename.rsplit(".", 1)[0] or "transcript"
            return f"{stem}.{fmt.value}", content

    # ------------------------------------------------------------------ delete

    def delete(self, transcription_id: str) -> None:
        with self._db.session() as session:
            row = self._get_row(session, transcription_id)
            if row.status is TranscriptionStatus.PROCESSING:
                raise TranscriptionInProgressError()
            stored_name = row.stored_name
            session.delete(row)
        # After the commit: a leftover file is harmless, a row pointing at a missing file is not.
        self._storage.delete(stored_name)
        self._events.publish_deleted(transcription_id)
        logger.info("Transcription deleted", extra={"transcription_id": transcription_id})

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _get_row(
        session: Session, transcription_id: str, with_transcript: bool = False
    ) -> Transcription:
        options = (
            [undefer(Transcription.text), undefer(Transcription.segments)]
            if with_transcript
            else []
        )
        row = session.get(Transcription, transcription_id, options=options)
        if row is None:
            raise TranscriptionNotFoundError()
        return row

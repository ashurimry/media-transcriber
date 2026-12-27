"""Startup reconciliation: make the queue agree with the database again.

The database is the source of truth; Redis only carries "please process X". Two things can
make them disagree, and both are repaired here when the worker boots:

1. The worker died mid-job -> the row is stuck in ``processing`` although nothing runs it.
2. Redis lost data (restart without persistence, flush) -> ``queued`` rows have no job.

Assumes a single worker (see README): with several, one worker's startup would reset rows that
another is legitimately processing. Duplicate jobs are harmless -- the atomic claim in
``TranscriptionProcessor`` lets only one of them run.
"""

import logging
from dataclasses import dataclass

from rq.job import JobStatus
from sqlalchemy import select, update

from app.database import Database
from app.models import Transcription, TranscriptionStatus
from app.services.job_queue import RqJobQueue

logger = logging.getLogger(__name__)

# A job in one of these states will be picked up by a worker without our help.
_LIVE_STATES = frozenset({JobStatus.QUEUED, JobStatus.SCHEDULED, JobStatus.DEFERRED})


@dataclass(frozen=True)
class ReconcileReport:
    reset_to_queued: int
    enqueued: int


def reconcile(db: Database, job_queue: RqJobQueue) -> ReconcileReport:
    with db.session() as session:
        reset = session.execute(
            update(Transcription)
            .where(Transcription.status == TranscriptionStatus.PROCESSING)
            .values(status=TranscriptionStatus.QUEUED)
        ).rowcount
        queued_ids = list(
            session.scalars(
                select(Transcription.id)
                .where(Transcription.status == TranscriptionStatus.QUEUED)
                .order_by(Transcription.created_at)
            )
        )

    enqueued = 0
    for transcription_id in queued_ids:
        job = job_queue.queue.fetch_job(transcription_id)
        if job is not None and job.get_status() in _LIVE_STATES:
            continue
        if job is not None:
            # Stale entry (e.g. 'started' by the worker that just died); replace it.
            job.delete()
        job_queue.enqueue(transcription_id)
        enqueued += 1

    report = ReconcileReport(reset_to_queued=reset, enqueued=enqueued)
    logger.info(
        "Reconciliation done",
        extra={
            "reset_to_queued": report.reset_to_queued,
            "re_enqueued": report.enqueued,
            "queued_rows": len(queued_ids),
        },
    )
    return report

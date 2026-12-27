"""Startup reconciliation, against a fake RQ queue (no Redis needed)."""

from types import SimpleNamespace

from rq.job import JobStatus

from app.database import Database
from app.models import Transcription, TranscriptionStatus
from app.worker.reconcile import reconcile


class FakeJob:
    def __init__(self, status: JobStatus) -> None:
        self._status = status
        self.deleted = False

    def get_status(self) -> JobStatus:
        return self._status

    def delete(self) -> None:
        self.deleted = True


class FakeRqJobQueue:
    def __init__(self, jobs: dict[str, FakeJob]) -> None:
        self.jobs = jobs
        self.enqueued: list[str] = []
        self.queue = SimpleNamespace(fetch_job=self.jobs.get)

    def enqueue(self, transcription_id: str) -> None:
        self.enqueued.append(transcription_id)


def add_row(db: Database, transcription_id: str, status: TranscriptionStatus) -> None:
    with db.session() as session:
        session.add(
            Transcription(
                id=transcription_id,
                original_filename=f"{transcription_id}.mp3",
                stored_name=f"{transcription_id}.mp3",
                size_bytes=1,
                status=status,
            )
        )


def status_of(db: Database, transcription_id: str) -> TranscriptionStatus:
    with db.session() as session:
        row = session.get(Transcription, transcription_id)
        assert row is not None
        return row.status


def test_rows_stuck_in_processing_are_reset_and_requeued(db):
    add_row(db, "stuck", TranscriptionStatus.PROCESSING)
    stale_job = FakeJob(JobStatus.STARTED)  # left behind by the worker that died
    queue = FakeRqJobQueue({"stuck": stale_job})

    report = reconcile(db, queue)

    assert status_of(db, "stuck") is TranscriptionStatus.QUEUED
    assert stale_job.deleted
    assert queue.enqueued == ["stuck"]
    assert (report.reset_to_queued, report.enqueued) == (1, 1)


def test_queued_row_with_no_job_is_enqueued(db):
    add_row(db, "lost", TranscriptionStatus.QUEUED)
    queue = FakeRqJobQueue({})

    reconcile(db, queue)

    assert queue.enqueued == ["lost"]


def test_queued_rows_with_live_jobs_are_left_alone(db):
    add_row(db, "waiting", TranscriptionStatus.QUEUED)
    add_row(db, "retry-pending", TranscriptionStatus.QUEUED)
    jobs = {"waiting": FakeJob(JobStatus.QUEUED), "retry-pending": FakeJob(JobStatus.SCHEDULED)}
    queue = FakeRqJobQueue(jobs)

    reconcile(db, queue)

    assert queue.enqueued == []
    assert not any(job.deleted for job in jobs.values())


def test_finished_rows_are_not_touched(db):
    add_row(db, "done", TranscriptionStatus.COMPLETED)
    add_row(db, "failed", TranscriptionStatus.FAILED)
    queue = FakeRqJobQueue({})

    report = reconcile(db, queue)

    assert queue.enqueued == []
    assert (report.reset_to_queued, report.enqueued) == (0, 0)
    assert status_of(db, "done") is TranscriptionStatus.COMPLETED
    assert status_of(db, "failed") is TranscriptionStatus.FAILED

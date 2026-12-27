"""Real RQ + real Redis, with fake ffmpeg/Whisper.

Verifies the glue the unit tests have to mock: enqueue -> worker -> retry scheduling ->
``retries_left`` semantics -> startup reconciliation.

Opt-in: set TEST_REDIS_URL (e.g. ``redis://localhost:6379/15``). Each test uses its own
uniquely named queue and deletes it afterwards, so a shared Redis is not polluted.
"""

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from redis import Redis
from rq import SimpleWorker

from app.config import Settings
from app.database import Database
from app.models import Transcription, TranscriptionStatus
from app.services import job_queue as job_queue_module
from app.services.job_queue import RqJobQueue
from app.services.storage import UploadStorage
from app.worker import tasks
from app.worker.processor import TranscriptionProcessor
from app.worker.reconcile import reconcile
from tests.conftest import FakeEvents
from tests.test_processor import FakeMedia, FakeTranscriber

REDIS_URL = os.environ.get("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL not set")

TID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def rq_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        redis_url=REDIS_URL or "",
        queue_name=f"test-{uuid.uuid4().hex[:8]}",
        job_max_retries=2,
        _env_file=None,  # type: ignore[call-arg]
    )


@pytest.fixture
def rq_queue(rq_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[RqJobQueue]:
    monkeypatch.setattr(job_queue_module, "RETRY_INTERVALS_SECONDS", [1])  # fast retries
    queue = RqJobQueue(rq_settings)
    yield queue
    queue.queue.delete(delete_jobs=True)


@pytest.fixture
def transcriber() -> FakeTranscriber:
    return FakeTranscriber()


@pytest.fixture
def wired(rq_settings: Settings, db: Database, transcriber: FakeTranscriber) -> None:
    storage = UploadStorage(rq_settings.upload_dir, max_bytes=10_000_000)
    storage.path_for(f"{TID}.mp3").write_bytes(b"audio")
    tasks.set_processor(
        TranscriptionProcessor(
            db=db,
            storage=storage,
            media=FakeMedia(),
            transcriber=transcriber,
            events=FakeEvents(),
            tmp_dir=rq_settings.tmp_dir,
            max_duration_seconds=60,
        )
    )
    with db.session() as session:
        session.add(
            Transcription(
                id=TID,
                original_filename="talk.mp3",
                stored_name=f"{TID}.mp3",
                size_bytes=5,
                status=TranscriptionStatus.QUEUED,
            )
        )


def run_worker(rq_queue: RqJobQueue) -> None:
    """Drain the queue once (burst) and enqueue any retries that have become due."""
    worker = SimpleWorker([rq_queue.queue], connection=Redis.from_url(REDIS_URL))
    worker.work(burst=True, with_scheduler=True)


def status(db: Database) -> Transcription:
    with db.session() as session:
        row = session.get(Transcription, TID)
        assert row is not None
        return row


def test_job_runs_to_completion(rq_queue, db, wired):
    rq_queue.enqueue(TID)

    run_worker(rq_queue)

    row = status(db)
    assert row.status is TranscriptionStatus.COMPLETED
    assert row.attempts == 1


def test_transient_failure_is_retried_through_the_scheduler(rq_queue, db, wired, transcriber):
    transcriber.error = RuntimeError("flaky")
    rq_queue.enqueue(TID)

    run_worker(rq_queue)  # attempt 1 fails -> row 'queued', retry scheduled in 1s
    assert status(db).status is TranscriptionStatus.QUEUED

    transcriber.error = None
    time.sleep(1.5)
    run_worker(rq_queue)  # scheduler moves the due retry onto the queue; attempt 2 succeeds

    row = status(db)
    assert row.status is TranscriptionStatus.COMPLETED
    assert row.attempts == 2


def test_retries_are_exhausted_after_max_retries_plus_one_attempts(
    rq_queue, db, wired, transcriber
):
    transcriber.error = RuntimeError("always broken")  # JOB_MAX_RETRIES=2 -> 3 attempts total
    rq_queue.enqueue(TID)

    for _ in range(3):
        run_worker(rq_queue)
        time.sleep(1.5)

    row = status(db)
    assert row.status is TranscriptionStatus.FAILED
    assert row.attempts == 3
    assert transcriber.calls == 3


def test_reconcile_recovers_rows_orphaned_by_a_redis_wipe(rq_queue, db, wired):
    # Row is 'processing' (worker died) and Redis knows nothing about the job.
    with db.session() as session:
        session.get(Transcription, TID).status = TranscriptionStatus.PROCESSING

    report = reconcile(db, rq_queue)
    run_worker(rq_queue)

    assert (report.reset_to_queued, report.enqueued) == (1, 1)
    assert status(db).status is TranscriptionStatus.COMPLETED


def test_reconcile_does_not_duplicate_a_job_that_is_already_queued(rq_queue, db, wired):
    rq_queue.enqueue(TID)

    report = reconcile(db, rq_queue)

    assert report.enqueued == 0
    assert rq_queue.queue.count == 1

"""Worker logic, with fake ffmpeg/Whisper so no binaries or models are needed."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from app.config import Settings
from app.database import Database
from app.errors import InvalidMediaError
from app.models import Transcription, TranscriptionStatus
from app.schemas import Segment
from app.services.storage import UploadStorage
from app.worker.media import MediaInfo
from app.worker.processor import ProgressWriter, TranscriptionProcessor
from app.worker.transcriber import TranscriptionResult

TRANSCRIPT_ID = "11111111-1111-1111-1111-111111111111"


class FakeMedia:
    def __init__(self) -> None:
        self.duration: float | None = 10.0
        self.probe_error: Exception | None = None
        self.extract_error: Exception | None = None
        self.extract_dirs: list[Path] = []

    def probe(self, path: Path) -> MediaInfo:
        if self.probe_error:
            raise self.probe_error
        return MediaInfo(duration_seconds=self.duration)

    def extract_audio(self, source: Path, destination: Path) -> None:
        if self.extract_error:
            raise self.extract_error
        destination.write_bytes(b"wav")
        self.extract_dirs.append(destination.parent)


class FakeTranscriber:
    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None
        self.languages: list[str | None] = []
        # Optional hook run right after progress is reported (lets a test peek at the DB mid-job).
        self.after_progress: Callable[[], None] | None = None

    def transcribe(
        self, audio_path: Path, language: str | None, on_progress: Callable[[int], None]
    ) -> TranscriptionResult:
        self.calls += 1
        self.languages.append(language)
        if self.error:
            raise self.error
        on_progress(50)
        if self.after_progress:
            self.after_progress()
        return TranscriptionResult(
            text="hello world",
            segments=[Segment(start=0, end=1, text="hello world")],
            language="en",
            duration_seconds=1.0,
        )


@pytest.fixture
def media() -> FakeMedia:
    return FakeMedia()


@pytest.fixture
def transcriber() -> FakeTranscriber:
    return FakeTranscriber()


@pytest.fixture
def storage(settings: Settings) -> UploadStorage:
    return UploadStorage(settings.upload_dir, max_bytes=10_000_000)


@pytest.fixture
def processor(
    db: Database, storage, media, transcriber, fake_events, settings: Settings
) -> TranscriptionProcessor:
    return TranscriptionProcessor(
        db=db,
        storage=storage,
        media=media,
        transcriber=transcriber,
        events=fake_events,
        tmp_dir=settings.tmp_dir,
        max_duration_seconds=60,
    )


@pytest.fixture
def queued_row(db: Database, storage: UploadStorage) -> str:
    stored_name = f"{TRANSCRIPT_ID}.mp3"
    storage.path_for(stored_name).write_bytes(b"audio")
    with db.session() as session:
        session.add(
            Transcription(
                id=TRANSCRIPT_ID,
                original_filename="talk.mp3",
                stored_name=stored_name,
                size_bytes=5,
                status=TranscriptionStatus.QUEUED,
            )
        )
    return TRANSCRIPT_ID


def load(db: Database) -> Transcription:
    with db.session() as session:
        row = session.get(Transcription, TRANSCRIPT_ID)
        assert row is not None
        session.refresh(row)
        _ = row.text, row.segments  # load the deferred columns before the session closes
        return row


def test_success_stores_transcript(processor, db, queued_row, transcriber, media):
    processor.process(queued_row, retries_left=3)

    row = load(db)
    assert row.status is TranscriptionStatus.COMPLETED
    assert row.text == "hello world"
    assert row.segments == [{"start": 0.0, "end": 1.0, "text": "hello world"}]
    assert row.language == "en"
    assert row.attempts == 1
    assert row.error_message is None
    assert row.completed_at is not None
    assert not media.extract_dirs[0].exists(), "temporary audio must be cleaned up"


def test_invalid_media_fails_permanently_without_raising(
    processor, db, queued_row, media, transcriber
):
    media.probe_error = InvalidMediaError("The file is not a valid audio/video file.")

    processor.process(queued_row, retries_left=3)  # must not raise: nothing to retry

    row = load(db)
    assert row.status is TranscriptionStatus.FAILED
    assert row.error_message == "The file is not a valid audio/video file."
    assert transcriber.calls == 0


def test_media_over_duration_limit_fails_permanently(processor, db, queued_row, media):
    media.duration = 61

    processor.process(queued_row, retries_left=3)

    row = load(db)
    assert row.status is TranscriptionStatus.FAILED
    assert "too long" in row.error_message


def test_unknown_duration_fails_permanently(processor, db, queued_row, media):
    media.duration = None

    processor.process(queued_row, retries_left=3)

    assert load(db).status is TranscriptionStatus.FAILED


def test_missing_upload_fails_permanently(processor, db, queued_row, storage):
    storage.delete(f"{TRANSCRIPT_ID}.mp3")

    processor.process(queued_row, retries_left=3)

    row = load(db)
    assert row.status is TranscriptionStatus.FAILED
    assert "no longer available" in row.error_message


def test_transient_error_with_retries_left_requeues_and_raises(
    processor, db, queued_row, transcriber
):
    transcriber.error = RuntimeError("out of memory")

    with pytest.raises(RuntimeError):
        processor.process(queued_row, retries_left=2)

    row = load(db)
    assert row.status is TranscriptionStatus.QUEUED
    assert "retried" in row.error_message
    assert row.attempts == 1


def test_transient_error_without_retries_left_fails_with_generic_message(
    processor, db, queued_row, transcriber
):
    transcriber.error = RuntimeError("secret internal detail")

    with pytest.raises(RuntimeError):
        processor.process(queued_row, retries_left=0)

    row = load(db)
    assert row.status is TranscriptionStatus.FAILED
    assert "secret internal detail" not in row.error_message


def test_tool_timeout_is_transient(processor, db, queued_row, media):
    media.extract_error = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1)

    with pytest.raises(subprocess.TimeoutExpired):
        processor.process(queued_row, retries_left=1)

    assert load(db).status is TranscriptionStatus.QUEUED


def test_retry_after_transient_failure_succeeds_and_counts_attempts(
    processor, db, queued_row, transcriber
):
    transcriber.error = RuntimeError("flaky")
    with pytest.raises(RuntimeError):
        processor.process(queued_row, retries_left=2)

    transcriber.error = None
    processor.process(queued_row, retries_left=1)

    row = load(db)
    assert row.status is TranscriptionStatus.COMPLETED
    assert row.attempts == 2
    assert row.error_message is None


def test_duplicate_delivery_is_ignored(processor, db, queued_row, transcriber):
    processor.process(queued_row, retries_left=3)
    processor.process(queued_row, retries_left=3)

    assert transcriber.calls == 1
    assert load(db).attempts == 1


def test_job_for_deleted_row_is_skipped(processor, transcriber):
    processor.process("00000000-0000-0000-0000-000000000000", retries_left=3)

    assert transcriber.calls == 0


# --------------------------------------------------------------- progress + language


def set_requested_language(db: Database, language: str) -> None:
    with db.session() as session:
        row = session.get(Transcription, TRANSCRIPT_ID)
        assert row is not None
        row.requested_language = language


def test_progress_is_visible_while_processing_and_100_when_done(
    processor, db, queued_row, transcriber
):
    seen: list[tuple[TranscriptionStatus, int | None]] = []
    transcriber.after_progress = lambda: seen.append((load(db).status, load(db).progress))

    processor.process(queued_row, retries_left=3)

    assert seen == [(TranscriptionStatus.PROCESSING, 50)]
    row = load(db)
    assert (row.status, row.progress) == (TranscriptionStatus.COMPLETED, 100)


def test_progress_is_cleared_when_the_job_fails(processor, db, queued_row, media):
    media.probe_error = InvalidMediaError("bad")

    processor.process(queued_row, retries_left=3)

    assert load(db).progress is None


def test_progress_is_cleared_when_released_for_retry(processor, db, queued_row, transcriber):
    transcriber.after_progress = None
    transcriber.error = RuntimeError("flaky")

    with pytest.raises(RuntimeError):
        processor.process(queued_row, retries_left=2)

    assert load(db).progress is None


@pytest.mark.parametrize(("requested", "expected"), [("es", "es"), ("auto", None)])
def test_requested_language_is_passed_to_the_transcriber(
    processor, db, queued_row, transcriber, requested, expected
):
    set_requested_language(db, requested)

    processor.process(queued_row, retries_left=3)

    assert transcriber.languages == [expected]


class TestProgressWriter:
    def make(self, interval: float = 1.0):
        self.now = 0.0
        self.written: list[int] = []
        return ProgressWriter(self.written.append, interval, clock=lambda: self.now)

    def test_only_writes_when_progress_advances(self):
        writer = self.make(interval=0)
        for percent in (10, 10, 5, 20):
            writer(percent)
        assert self.written == [10, 20]

    def test_throttles_by_time(self):
        writer = self.make(interval=1.0)
        writer(10)
        self.now = 0.5
        writer(20)  # too soon: skipped
        self.now = 1.2
        writer(30)
        assert self.written == [10, 30]

    def test_never_reports_100_that_is_reserved_for_completion(self):
        writer = self.make(interval=0)
        writer(100)
        assert self.written == [99]

    def test_a_failing_write_does_not_raise(self):
        def broken(_: int) -> None:
            raise RuntimeError("db down")

        writer = ProgressWriter(broken, 0, clock=lambda: 0.0)
        writer(10)  # must not raise: progress is cosmetic


# ------------------------------------------------------------------- live updates


def published(events) -> list[tuple[str, int | None]]:
    return [(e.status.value, e.progress) for e in events.updated]


def test_every_state_change_is_published_in_order(processor, queued_row, fake_events):
    processor.process(queued_row, retries_left=3)

    # claim -> progress reported by the (fake) transcriber -> completed
    assert published(fake_events) == [("processing", 0), ("processing", 50), ("completed", 100)]


def test_published_events_are_never_older_than_the_previous_one(processor, queued_row, fake_events):
    processor.process(queued_row, retries_left=3)

    stamps = [e.updated_at for e in fake_events.updated]
    assert stamps == sorted(stamps), "clients drop events older than what they already have"


def test_permanent_failure_is_published(processor, queued_row, media, fake_events):
    media.probe_error = InvalidMediaError("bad")

    processor.process(queued_row, retries_left=3)

    assert published(fake_events)[-1] == ("failed", None)
    assert fake_events.updated[-1].error_message == "bad"


def test_release_for_retry_is_published_as_queued(processor, queued_row, transcriber, fake_events):
    transcriber.error = RuntimeError("flaky")

    with pytest.raises(RuntimeError):
        processor.process(queued_row, retries_left=2)

    assert published(fake_events)[-1] == ("queued", None)


def test_a_broken_event_publisher_never_fails_the_job(processor, db, queued_row, fake_events):
    def explode(_):
        raise RuntimeError("redis down")

    fake_events.publish_updated = explode

    processor.process(queued_row, retries_left=3)

    assert load(db).status is TranscriptionStatus.COMPLETED


def test_concurrent_deliveries_of_one_job_run_it_exactly_once(
    processor, db, queued_row, transcriber
):
    """The queued -> processing claim is one atomic UPDATE: of N simultaneous workers, one wins."""
    import threading

    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def deliver() -> None:
        try:
            barrier.wait()
            processor.process(queued_row, retries_left=3)
        except BaseException as exc:  # noqa: BLE001 - surface anything from the thread
            errors.append(exc)

    threads = [threading.Thread(target=deliver) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert transcriber.calls == 1
    row = load(db)
    assert (row.status, row.attempts) == (TranscriptionStatus.COMPLETED, 1)


def test_a_machine_problem_in_ffmpeg_is_retried_not_failed_permanently(
    processor, db, queued_row, media
):
    from app.worker.media import MediaToolError

    media.extract_error = MediaToolError("ffmpeg failed: No space left on device")

    with pytest.raises(MediaToolError):
        processor.process(queued_row, retries_left=2)

    row = load(db)
    assert row.status is TranscriptionStatus.QUEUED, "must not be marked failed: the file is fine"
    assert "retried" in row.error_message


# ------------------------------------------------------- the original upload's lifetime


def stored_file(storage) -> Path:
    return storage.path_for(f"{TRANSCRIPT_ID}.mp3")


def test_the_original_upload_is_removed_once_the_transcript_is_saved(
    processor, db, queued_row, storage
):
    assert stored_file(storage).exists()

    processor.process(queued_row, retries_left=3)

    assert load(db).status is TranscriptionStatus.COMPLETED
    assert not stored_file(storage).exists()


def test_the_original_is_kept_when_the_job_fails_permanently(processor, queued_row, media, storage):
    media.probe_error = InvalidMediaError("bad")

    processor.process(queued_row, retries_left=3)

    assert stored_file(storage).exists(), "kept for inspection"


def test_the_original_is_kept_for_the_retry_after_a_transient_error(
    processor, queued_row, transcriber, storage
):
    transcriber.error = RuntimeError("flaky")
    with pytest.raises(RuntimeError):
        processor.process(queued_row, retries_left=2)
    assert stored_file(storage).exists(), "the retry needs it"

    transcriber.error = None
    processor.process(queued_row, retries_left=1)  # the retry succeeds ...

    assert not stored_file(storage).exists()  # ... and only now is it removed


def test_a_redelivered_job_after_completion_never_needs_the_removed_file(
    processor, db, queued_row, transcriber, storage
):
    processor.process(queued_row, retries_left=3)
    assert not stored_file(storage).exists()

    processor.process(queued_row, retries_left=3)  # duplicate delivery: must be a harmless no-op

    assert transcriber.calls == 1
    assert load(db).status is TranscriptionStatus.COMPLETED

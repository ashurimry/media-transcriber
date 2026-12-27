from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.errors import QueueUnavailableError
from app.main import create_app
from app.models import Transcription, TranscriptionStatus
from app.schemas import Segment, TranscriptionSummary


class FakeQueue:
    """Stands in for Redis/RQ: records enqueued ids; ``available = False`` simulates an outage."""

    def __init__(self) -> None:
        self.enqueued: list[str] = []
        self.available = True

    def enqueue(self, transcription_id: str) -> None:
        if not self.available:
            raise QueueUnavailableError()
        self.enqueued.append(transcription_id)

    def ping(self) -> None:
        if not self.available:
            raise ConnectionError("redis down")


class FakeEvents:
    """Records live-update events instead of publishing them to Redis."""

    def __init__(self) -> None:
        self.updated: list[TranscriptionSummary] = []
        self.deleted: list[str] = []

    def publish_updated(self, transcription: TranscriptionSummary) -> None:
        self.updated.append(transcription)

    def publish_deleted(self, transcription_id: str) -> None:
        self.deleted.append(transcription_id)


class UnavailableEventSource:
    async def subscribe(self):
        raise QueueUnavailableError("Live updates are temporarily unavailable.")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, max_upload_mb=1, _env_file=None)  # type: ignore[call-arg]


@pytest.fixture
def fake_queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def fake_events() -> FakeEvents:
    return FakeEvents()


@pytest.fixture
def client(
    settings: Settings, fake_queue: FakeQueue, fake_events: FakeEvents
) -> Iterator[TestClient]:
    app = create_app(
        settings, queue=fake_queue, events=fake_events, event_source=UnavailableEventSource()
    )
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db(settings: Settings) -> Iterator[Database]:
    database = Database(settings.resolved_database_url)
    database.create_all()
    yield database
    database.dispose()


def mark_completed(db: Database, transcription_id: str, text: str, segments: list[Segment]) -> None:
    """Simulate the worker finishing a job."""
    with db.session() as session:
        row = session.get(Transcription, transcription_id)
        assert row is not None
        row.status = TranscriptionStatus.COMPLETED
        row.text = text
        row.segments = [segment.model_dump() for segment in segments]
        row.language = "en"
        row.duration_seconds = 5.0

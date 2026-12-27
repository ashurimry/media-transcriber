"""Database behaviour that must hold on every supported backend (SQLite and Postgres).

Run the whole suite against Postgres with ``TEST_DATABASE_URL=postgresql+psycopg://...``.
"""

import threading
from datetime import UTC, datetime

import pytest

from app.database import Base, Database
from app.models import Transcription, TranscriptionStatus
from tests.conftest import TEST_DATABASE_URL

IS_POSTGRES = bool(TEST_DATABASE_URL and TEST_DATABASE_URL.startswith("postgresql"))


def add_row(db: Database, transcription_id: str = "t1") -> None:
    with db.session() as session:
        session.add(
            Transcription(
                id=transcription_id,
                original_filename="a.mp3",
                stored_name="a.mp3",
                size_bytes=1,
                segments=[{"start": 0.0, "end": 1.5, "text": "héllo"}],
            )
        )


def test_timestamps_round_trip_as_timezone_aware_utc(db):
    add_row(db)

    with db.session() as session:
        row = session.get(Transcription, "t1")
        assert row.created_at.tzinfo is not None
        assert row.created_at.utcoffset().total_seconds() == 0
        assert abs((datetime.now(UTC) - row.created_at).total_seconds()) < 60


def test_json_segments_round_trip_with_unicode(db):
    add_row(db)

    with db.session() as session:
        row = session.get(Transcription, "t1")
        assert row.segments == [{"start": 0.0, "end": 1.5, "text": "héllo"}]


def test_status_is_stored_as_its_value_not_its_name(db):
    add_row(db)

    with db.session() as session:
        raw = session.connection().exec_driver_sql("SELECT status FROM transcriptions").scalar()
        assert raw == "queued"
        assert session.get(Transcription, "t1").status is TranscriptionStatus.QUEUED


def test_updated_at_moves_forward_on_every_update(db):
    add_row(db)
    with db.session() as session:
        first = session.get(Transcription, "t1").updated_at

    with db.session() as session:
        from sqlalchemy import update

        session.execute(update(Transcription).where(Transcription.id == "t1").values(progress=5))

    with db.session() as session:
        assert session.get(Transcription, "t1").updated_at > first


@pytest.mark.skipif(not IS_POSTGRES, reason="advisory-lock path only exists on Postgres")
def test_concurrent_create_all_does_not_race_on_postgres():
    """The API and worker both call create_all at boot; it must tolerate that."""
    setup = Database(TEST_DATABASE_URL)
    Base.metadata.drop_all(setup.engine)
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def boot() -> None:
        database = Database(TEST_DATABASE_URL)
        try:
            barrier.wait()  # start them all at the same instant
            database.create_all()
        except BaseException as exc:  # noqa: BLE001 - report any failure from the thread
            errors.append(exc)
        finally:
            database.dispose()

    threads = [threading.Thread(target=boot) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    setup.ping()
    setup.dispose()

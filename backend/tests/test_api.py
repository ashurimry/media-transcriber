import pytest
from fastapi.testclient import TestClient

from app.models import Transcription, TranscriptionStatus
from app.schemas import Segment
from tests.conftest import FakeQueue, mark_completed

MP3 = ("talk.mp3", b"fake-audio-bytes", "audio/mpeg")


def upload(client: TestClient, file=MP3):
    return client.post("/api/transcriptions", files={"file": file})


def uploaded_files(client: TestClient, settings) -> list:
    return list(settings.upload_dir.iterdir())


class TestCreate:
    def test_accepts_file_and_enqueues_job(self, client, fake_queue, settings):
        response = upload(client)

        assert response.status_code == 202
        body = response.json()
        assert body["status"] == "queued"
        assert body["original_filename"] == "talk.mp3"
        assert body["size_bytes"] == len(MP3[1])
        assert fake_queue.enqueued == [body["id"]]
        assert len(uploaded_files(client, settings)) == 1
        assert response.headers["X-Request-ID"]

    def test_echoes_incoming_request_id(self, client):
        response = client.post(
            "/api/transcriptions", files={"file": MP3}, headers={"X-Request-ID": "trace-123"}
        )
        assert response.headers["X-Request-ID"] == "trace-123"

    def test_rejects_unsupported_extension(self, client, fake_queue):
        response = upload(client, ("notes.txt", b"hello", "text/plain"))

        assert response.status_code == 415
        assert response.json()["error"]["code"] == "unsupported_media_type"
        assert fake_queue.enqueued == []

    def test_rejects_empty_file(self, client, settings):
        response = upload(client, ("empty.mp3", b"", "audio/mpeg"))

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "empty_file"
        assert uploaded_files(client, settings) == []

    def test_rejects_file_over_limit_and_removes_partial_file(self, client, settings):
        # 1 MB limit; 1.5 MB is within the middleware's multipart allowance, so the
        # storage layer is what rejects it.
        response = upload(client, ("big.mp3", b"x" * int(1.5 * 1024 * 1024), "audio/mpeg"))

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"
        assert response.json()["error"]["message"].startswith("File exceeds")  # storage layer
        assert uploaded_files(client, settings) == []

    def test_rejects_huge_request_before_reading_body(self, client, settings):
        response = upload(client, ("huge.mp3", b"x" * (3 * 1024 * 1024), "audio/mpeg"))

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"
        assert response.json()["error"]["message"].startswith("Request exceeds")  # middleware
        assert uploaded_files(client, settings) == []

    def test_missing_file_field_is_a_validation_error(self, client):
        response = client.post("/api/transcriptions")

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"

    def test_filename_is_sanitised(self, client):
        response = upload(client, ("../../etc/passwd.mp3", b"abc", "audio/mpeg"))

        assert response.status_code == 202
        assert response.json()["original_filename"] == "passwd.mp3"

    def test_queue_outage_returns_503_and_leaves_nothing_behind(self, client, fake_queue, settings):
        fake_queue.available = False

        response = upload(client)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "queue_unavailable"
        assert uploaded_files(client, settings) == []
        assert client.get("/api/transcriptions").json() == {"items": [], "total": 0}


class TestReadAndList:
    def test_list_is_newest_first_and_paginated(self, client):
        ids = [upload(client, (f"f{i}.mp3", b"abc", "audio/mpeg")).json()["id"] for i in range(3)]

        body = client.get("/api/transcriptions").json()
        assert body["total"] == 3
        assert [item["id"] for item in body["items"]] == ids[::-1]

        page = client.get("/api/transcriptions", params={"limit": 1, "offset": 1}).json()
        assert page["total"] == 3
        assert [item["id"] for item in page["items"]] == [ids[1]]

    def test_list_does_not_include_transcript_bodies(self, client):
        upload(client)
        item = client.get("/api/transcriptions").json()["items"][0]
        assert "text" not in item and "segments" not in item

    def test_list_rejects_bad_pagination(self, client):
        response = client.get("/api/transcriptions", params={"limit": 0})
        assert response.status_code == 422
        assert response.json()["error"]["details"][0]["field"] == "query.limit"

    def test_get_returns_detail(self, client, db):
        created = upload(client).json()
        mark_completed(
            db, created["id"], "hello world", [Segment(start=0, end=1.5, text="hello world")]
        )

        body = client.get(f"/api/transcriptions/{created['id']}").json()

        assert body["status"] == "completed"
        assert body["text"] == "hello world"
        assert body["segments"] == [{"start": 0.0, "end": 1.5, "text": "hello world"}]

    def test_get_unknown_id_is_404(self, client):
        response = client.get("/api/transcriptions/does-not-exist")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "transcription_not_found"


class TestDownload:
    def test_not_ready_until_completed(self, client):
        created = upload(client).json()

        response = client.get(f"/api/transcriptions/{created['id']}/download")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "transcript_not_ready"

    def test_txt_and_srt(self, client, db):
        created = upload(client).json()
        mark_completed(
            db,
            created["id"],
            "hello world again",
            [
                Segment(start=0, end=1.5, text="hello world"),
                Segment(start=61.25, end=62, text="again"),
            ],
        )

        txt = client.get(f"/api/transcriptions/{created['id']}/download")
        assert txt.status_code == 200
        assert txt.text == "hello world again\n"
        assert "attachment" in txt.headers["content-disposition"]
        assert "talk.txt" in txt.headers["content-disposition"]

        srt = client.get(f"/api/transcriptions/{created['id']}/download", params={"format": "srt"})
        assert srt.text == (
            "1\n00:00:00,000 --> 00:00:01,500\nhello world\n\n"
            "2\n00:01:01,250 --> 00:01:02,000\nagain\n"
        )

    def test_unknown_format_is_a_validation_error(self, client, db):
        created = upload(client).json()
        response = client.get(
            f"/api/transcriptions/{created['id']}/download", params={"format": "pdf"}
        )
        assert response.status_code == 422


class TestDelete:
    def test_deletes_row_and_file(self, client, settings):
        created = upload(client).json()

        assert client.delete(f"/api/transcriptions/{created['id']}").status_code == 204
        assert client.get(f"/api/transcriptions/{created['id']}").status_code == 404
        assert uploaded_files(client, settings) == []

    def test_unknown_id_is_404(self, client):
        assert client.delete("/api/transcriptions/nope").status_code == 404

    def test_cannot_delete_while_processing(self, client, db):
        created = upload(client).json()
        with db.session() as session:
            row = session.get(Transcription, created["id"])
            row.status = TranscriptionStatus.PROCESSING

        response = client.delete(f"/api/transcriptions/{created['id']}")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "transcription_in_progress"


class TestHealth:
    def test_liveness(self, client):
        assert client.get("/api/health").json() == {"status": "ok"}

    def test_readiness_ok(self, client):
        response = client.get("/api/health/ready")
        assert response.status_code == 200
        assert response.json()["checks"] == {"database": "ok", "queue": "ok"}

    def test_readiness_reports_queue_outage(self, client, fake_queue: FakeQueue):
        fake_queue.available = False

        response = client.get("/api/health/ready")

        assert response.status_code == 503
        assert response.json()["checks"] == {"database": "ok", "queue": "unavailable"}


class TestLanguage:
    def test_defaults_to_the_server_language(self, client):
        # The test settings default to WHISPER_LANGUAGE=en.
        assert upload(client).json()["requested_language"] == "en"

    @pytest.mark.parametrize("chosen", ["es", "ES", " fr ", "auto"])
    def test_accepts_a_supported_language(self, client, chosen):
        response = client.post(
            "/api/transcriptions", files={"file": MP3}, data={"language": chosen}
        )

        assert response.status_code == 202
        assert response.json()["requested_language"] == chosen.strip().lower()

    def test_rejects_an_unknown_language_before_storing_the_file(
        self, client, settings, fake_queue
    ):
        response = client.post(
            "/api/transcriptions", files={"file": MP3}, data={"language": "klingon"}
        )

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "unsupported_language"
        assert uploaded_files(client, settings) == []
        assert fake_queue.enqueued == []

    def test_blank_language_means_default(self, client):
        response = client.post("/api/transcriptions", files={"file": MP3}, data={"language": ""})
        assert response.json()["requested_language"] == "en"

    def test_languages_endpoint_lists_auto_first_and_the_default(self, client):
        body = client.get("/api/languages").json()

        assert body["default"] == "en"
        assert body["items"][0] == {"code": "auto", "name": "Auto-detect"}
        assert {"code": "es", "name": "Spanish"} in body["items"]


def test_new_upload_has_no_progress_yet(client):
    assert upload(client).json()["progress"] is None


class TestLiveUpdates:
    def test_create_publishes_a_queued_event(self, client, fake_events):
        created = upload(client).json()

        assert [(e.id, e.status.value) for e in fake_events.updated] == [(created["id"], "queued")]

    def test_failed_create_publishes_nothing(self, client, fake_queue, fake_events):
        fake_queue.available = False

        upload(client)

        assert fake_events.updated == []

    def test_delete_publishes_a_deleted_event(self, client, fake_events):
        created = upload(client).json()

        client.delete(f"/api/transcriptions/{created['id']}")

        assert fake_events.deleted == [created["id"]]

    def test_event_stream_is_a_clean_503_when_redis_is_unavailable(self, client):
        response = client.get("/api/events")

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "queue_unavailable"

    def test_summaries_carry_updated_at_for_stale_event_detection(self, client):
        created = upload(client).json()

        assert created["updated_at"] >= created["created_at"]


class TestErrorContract:
    """Every error, including ones raised by the framework itself, uses the same JSON shape."""

    def test_unknown_route(self, client):
        response = client.get("/api/does-not-exist")

        assert response.status_code == 404
        error = response.json()["error"]
        assert error["code"] == "not_found"
        assert error["request_id"] == response.headers["X-Request-ID"]

    def test_wrong_method_keeps_the_allow_header(self, client):
        response = client.put("/api/transcriptions")

        assert response.status_code == 405
        assert response.json()["error"]["code"] == "method_not_allowed"
        assert "POST" in response.headers["allow"]

    def test_unreadable_upload_body_explains_the_likely_causes(self, client):
        # FastAPI raises exactly this when the multipart body cannot be parsed, which is what
        # happens if the disk fills up while the upload is being spooled.
        from fastapi import HTTPException

        @client.app.get("/api/_test/unreadable-body")
        def unreadable() -> None:
            raise HTTPException(status_code=400, detail="There was an error parsing the body")

        response = client.get("/api/_test/unreadable-body")

        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "bad_request"
        assert "out of disk space" in error["message"]
        assert "detail" not in response.json()


def test_deleting_a_completed_transcription_works_after_the_worker_removed_the_original(
    client, db, settings
):
    created = upload(client).json()
    for leftover in uploaded_files(client, settings):
        leftover.unlink()  # the worker deletes the upload once the transcript is saved
    mark_completed(db, created["id"], "hi", [Segment(start=0, end=1, text="hi")])

    response = client.delete(f"/api/transcriptions/{created['id']}")

    assert response.status_code == 204
    assert client.get(f"/api/transcriptions/{created['id']}").status_code == 404

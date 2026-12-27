"""End-to-end tests against a *running* stack (``docker compose up``), through nginx.

Opt-in: set E2E_BASE_URL (the UI/proxy URL, e.g. ``http://localhost:8080``). Nothing is mocked:
real nginx, API, Redis, worker, ffmpeg and Whisper. Each test cleans up the rows it creates.

``fixtures/hello.wav`` is 3 s of synthetic speech: "Hello, this is a test of the transcription
service." (generated with macOS ``say``, so there are no licensing concerns).
"""

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

BASE_URL = os.environ.get("E2E_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="E2E_BASE_URL not set")

HELLO_WAV = Path(__file__).parent / "fixtures" / "hello.wav"
# Generous: the first job also pays the model load, and CI runners are slow.
JOB_TIMEOUT_SECONDS = float(os.environ.get("E2E_JOB_TIMEOUT_SECONDS", "240"))
TERMINAL = {"completed", "failed"}


@pytest.fixture(scope="module")
def http() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        yield client


@pytest.fixture
def created(http: httpx.Client) -> Iterator[Callable[..., dict]]:
    """Upload helper that deletes everything it created when the test ends."""
    ids: list[str] = []

    def upload(
        name: str = "hello.wav", content: bytes | None = None, language: str | None = "en"
    ) -> dict:
        data = {"language": language} if language else {}
        body = content if content is not None else HELLO_WAV.read_bytes()
        response = http.post("/api/transcriptions", files={"file": (name, body)}, data=data)
        assert response.status_code == 202, response.text
        job = response.json()
        ids.append(job["id"])
        return job

    yield upload

    for transcription_id in ids:
        http.delete(f"/api/transcriptions/{transcription_id}")


def wait_until_finished(http: httpx.Client, transcription_id: str) -> dict:
    """Poll like the UI does; returns the final detail. Records every status seen."""
    deadline = time.monotonic() + JOB_TIMEOUT_SECONDS
    seen: list[str] = []
    while time.monotonic() < deadline:
        detail = http.get(f"/api/transcriptions/{transcription_id}").json()
        if not seen or seen[-1] != detail["status"]:
            seen.append(detail["status"])
        if detail["status"] in TERMINAL:
            detail["_statuses_seen"] = seen
            return detail
        time.sleep(1)
    pytest.fail(f"Job {transcription_id} not finished after {JOB_TIMEOUT_SECONDS}s; saw {seen}")


def test_stack_is_ready(http):
    response = http.get("/api/health/ready")

    assert response.status_code == 200, response.text
    assert response.json()["checks"] == {"database": "ok", "queue": "ok"}


def test_ui_is_served(http):
    response = http.get("/")

    assert response.status_code == 200
    assert '<div id="root">' in response.text


def test_speech_is_transcribed_end_to_end(http, created):
    job = created()
    assert job["status"] == "queued"

    done = wait_until_finished(http, job["id"])

    assert done["status"] == "completed", done.get("error_message")
    text = done["text"].lower()
    assert "test" in text and "transcription" in text, f"unexpected transcript: {done['text']!r}"
    assert done["language"] == "en"
    assert done["progress"] == 100
    assert 2 <= done["duration_seconds"] <= 5
    assert done["segments"] and done["segments"][0]["start"] >= 0

    txt = http.get(f"/api/transcriptions/{job['id']}/download", params={"format": "txt"})
    assert txt.status_code == 200
    assert "transcription" in txt.text.lower()
    assert "hello.txt" in txt.headers["content-disposition"]

    srt = http.get(f"/api/transcriptions/{job['id']}/download", params={"format": "srt"})
    assert srt.status_code == 200
    assert srt.text.startswith("1\n00:00:")
    assert " --> " in srt.text


def test_auto_language_detection(http, created):
    done = wait_until_finished(http, created(language="auto")["id"])

    assert done["status"] == "completed", done.get("error_message")
    assert done["requested_language"] == "auto"
    assert done["language"] == "en"


def test_file_that_is_not_media_fails_once_without_retries(http, created):
    job = created(name="fake.mp3", content=b"this is definitely not audio")

    done = wait_until_finished(http, job["id"])

    assert done["status"] == "failed"
    assert "not a valid audio/video file" in done["error_message"]
    # Permanent failures must not be retried: the row never goes back to 'queued'.
    assert done["_statuses_seen"].count("queued") <= 1
    assert "completed" not in done["_statuses_seen"]


def test_unsupported_extension_is_rejected_immediately(http):
    response = http.post("/api/transcriptions", files={"file": ("notes.txt", b"hello")})

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_media_type"


def test_unknown_language_is_rejected_immediately(http):
    response = http.post(
        "/api/transcriptions",
        files={"file": ("hello.wav", HELLO_WAV.read_bytes())},
        data={"language": "klingon"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unsupported_language"


def test_delete_removes_the_transcription(http, created):
    job = created()
    wait_until_finished(http, job["id"])

    assert http.delete(f"/api/transcriptions/{job['id']}").status_code == 204
    assert http.get(f"/api/transcriptions/{job['id']}").status_code == 404
    assert job["id"] not in [t["id"] for t in http.get("/api/transcriptions").json()["items"]]

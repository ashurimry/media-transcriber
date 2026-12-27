"""End-to-end tests against a *running* stack (``docker compose up``), through nginx.

Opt-in: set E2E_BASE_URL (the UI/proxy URL, e.g. ``http://localhost:8080``). Nothing is mocked:
real nginx, API, Redis, worker, ffmpeg and Whisper. Each test cleans up the rows it creates.

``fixtures/hello.wav`` is 3 s of synthetic speech: "Hello, this is a test of the transcription
service." (generated with macOS ``say``, so there are no licensing concerns).
"""

import json
import os
import threading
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


# ------------------------------------------------------------------- live updates (SSE)


class EventStream:
    """Reads ``GET /api/events`` on a background thread and records every event."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []
        self.opened = threading.Event()
        self._response: httpx.Response | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self.opened.wait(15), "event stream did not open"

    def _run(self) -> None:
        try:
            with (
                httpx.Client(base_url=BASE_URL, timeout=httpx.Timeout(None)) as client,
                client.stream("GET", "/api/events") as response,
            ):
                assert response.headers["content-type"].startswith("text/event-stream")
                self._response = response
                self.opened.set()
                event = None
                for line in response.iter_lines():
                    if line.startswith("event:"):
                        event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:") and event:
                        self.events.append((event, json.loads(line.split(":", 1)[1])))
                        event = None
        except Exception:  # the test closes the connection to stop us; that raises here
            pass

    def close(self) -> None:
        if self._response is not None:
            self._response.close()

    def wait_for(self, predicate, timeout: float = JOB_TIMEOUT_SECONDS) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(predicate(kind, data) for kind, data in list(self.events)):
                return
            time.sleep(0.2)
        pytest.fail(f"expected event never arrived; saw {self.events[-5:]}")


@pytest.fixture
def event_stream() -> Iterator[EventStream]:
    stream = EventStream()
    stream.start()
    yield stream
    stream.close()


def test_job_progress_is_pushed_live(created, event_stream):
    job = created()

    event_stream.wait_for(
        lambda kind, d: kind == "updated" and d["id"] == job["id"] and d["status"] == "completed"
    )

    mine = [d for kind, d in event_stream.events if kind == "updated" and d["id"] == job["id"]]
    assert {"processing", "completed"} <= {d["status"] for d in mine}
    # Whatever order they arrived in, the newest event describes the final state.
    newest = max(mine, key=lambda d: d["updated_at"])
    assert (newest["status"], newest["progress"]) == ("completed", 100)


def test_delete_is_pushed_live(http, created, event_stream):
    job = created()
    wait_until_finished(http, job["id"])

    http.delete(f"/api/transcriptions/{job['id']}")

    event_stream.wait_for(lambda kind, d: kind == "deleted" and d["id"] == job["id"], timeout=15)

"""ffmpeg failure classification: is it the file's fault, or the machine's?"""

import subprocess
from pathlib import Path

import pytest

from app.errors import InvalidMediaError
from app.worker.media import FfmpegMediaTools, MediaToolError


def completed(returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["ffmpeg"], returncode=returncode, stdout="", stderr=stderr
    )


@pytest.fixture
def tools() -> FfmpegMediaTools:
    return FfmpegMediaTools(timeout_seconds=5)


def run_extract(monkeypatch, tools, result) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: result)
    tools.extract_audio(Path("in.mp4"), Path("out.wav"))


def test_a_successful_decode_returns_quietly(monkeypatch, tools):
    run_extract(monkeypatch, tools, completed(0))


def test_undecodable_media_is_a_permanent_failure(monkeypatch, tools):
    with pytest.raises(InvalidMediaError):
        run_extract(monkeypatch, tools, completed(1, "Invalid data found when processing input"))


@pytest.mark.parametrize(
    "stderr",
    [
        "av_interleaved_write_frame(): No space left on device",
        "Error writing trailer: No space left on device",
        "Cannot allocate memory",
    ],
)
def test_machine_problems_are_retryable_not_blamed_on_the_file(monkeypatch, tools, stderr):
    with pytest.raises(MediaToolError) as excinfo:
        run_extract(monkeypatch, tools, completed(1, stderr))

    assert not isinstance(excinfo.value, InvalidMediaError)


def test_a_process_killed_by_a_signal_is_retryable(monkeypatch, tools):
    """subprocess reports 'killed by signal 9' (the OOM killer) as returncode -9."""
    with pytest.raises(MediaToolError):
        run_extract(monkeypatch, tools, completed(-9))

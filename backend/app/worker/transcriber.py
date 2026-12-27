"""Speech-to-text with faster-whisper.

faster-whisper is a CTranslate2 build of OpenAI Whisper; the weights come from Hugging Face.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.schemas import Segment

logger = logging.getLogger(__name__)

_PROGRESS_LOG_STEP = 0.2


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    segments: list[Segment]
    language: str | None
    duration_seconds: float | None


ProgressCallback = Callable[[int], None]
"""Receives the percentage (0-100) of the audio processed so far. Called often; cheap to ignore."""


class Transcriber(Protocol):
    def transcribe(
        self, audio_path: Path, language: str | None, on_progress: ProgressCallback
    ) -> TranscriptionResult:
        """``language``: ISO code, or None to let the model detect it."""
        ...


class WhisperTranscriber:
    """Loads the model lazily on first use and keeps it for the lifetime of the process.

    Loading is lazy (not at import/startup) so RQ can fork its scheduler helper before any
    inference threads exist, and so a model-download failure is a normal retryable job error.
    """

    def __init__(
        self,
        model_name: str,
        compute_type: str,
        cpu_threads: int,
        model_dir: Path | None,
    ) -> None:
        self._model_name = model_name
        self._compute_type = compute_type
        self._cpu_threads = cpu_threads
        self._model_dir = model_dir
        self._model: Any = None
        self._lock = threading.Lock()

    def _get_model(self) -> Any:
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel  # heavy import, worker-only dependency

                logger.info(
                    "Loading Whisper model",
                    extra={
                        "model": self._model_name,
                        "compute_type": self._compute_type,
                        "device": "cpu",
                    },
                )
                started = time.perf_counter()
                self._model = WhisperModel(
                    self._model_name,
                    device="cpu",
                    compute_type=self._compute_type,
                    cpu_threads=self._cpu_threads,
                    download_root=str(self._model_dir) if self._model_dir else None,
                )
                logger.info(
                    "Whisper model loaded",
                    extra={"seconds": round(time.perf_counter() - started, 1)},
                )
            return self._model

    def transcribe(
        self, audio_path: Path, language: str | None, on_progress: ProgressCallback
    ) -> TranscriptionResult:
        model = self._get_model()
        started = time.perf_counter()
        # vad_filter skips silence, which avoids Whisper hallucinating text over quiet sections.
        segment_iter, info = model.transcribe(
            str(audio_path), language=language, beam_size=5, vad_filter=True
        )
        logger.info(
            "Transcribing",
            extra={
                "language": info.language,
                "language_probability": round(info.language_probability, 2),
                "audio_seconds": round(info.duration, 1),
            },
        )

        segments: list[Segment] = []
        next_progress = _PROGRESS_LOG_STEP
        # The iterator is lazy: the actual decoding happens while we consume it.
        for raw in segment_iter:
            text = raw.text.strip()
            if text:
                segments.append(
                    Segment(start=round(raw.start, 2), end=round(raw.end, 2), text=text)
                )
            fraction = min(raw.end / info.duration, 1.0) if info.duration else 0.0
            on_progress(round(fraction * 100))
            if fraction >= next_progress:
                logger.info("Transcription progress", extra={"percent": round(fraction * 100)})
                # Skip past every step already covered (one segment can span several).
                while next_progress <= fraction:
                    next_progress += _PROGRESS_LOG_STEP

        elapsed = time.perf_counter() - started
        logger.info(
            "Transcription finished",
            extra={"segments": len(segments), "seconds": round(elapsed, 1),
                   "realtime_factor": round(elapsed / info.duration, 2) if info.duration else None},
        )  # fmt: skip
        return TranscriptionResult(
            text=" ".join(segment.text for segment in segments),
            segments=segments,
            language=info.language,
            duration_seconds=info.duration,
        )

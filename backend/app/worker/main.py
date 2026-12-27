"""Worker process entry point: ``python -m app.worker.main``."""

import logging

from redis import Redis
from rq import SimpleWorker

from app.config import get_settings
from app.database import Database
from app.events import RedisEventPublisher
from app.logging_config import configure_logging
from app.services.job_queue import RqJobQueue
from app.services.storage import UploadStorage
from app.worker.media import FfmpegMediaTools
from app.worker.processor import TranscriptionProcessor
from app.worker.reconcile import reconcile
from app.worker.tasks import set_processor
from app.worker.transcriber import WhisperTranscriber

logger = logging.getLogger(__name__)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.resolved_database_url)
    db.create_all()

    processor = TranscriptionProcessor(
        db=db,
        storage=UploadStorage(settings.upload_dir, settings.max_upload_bytes),
        media=FfmpegMediaTools(settings.ffmpeg_timeout_seconds),
        transcriber=WhisperTranscriber(
            model_name=settings.whisper_model,
            compute_type=settings.whisper_compute_type,
            cpu_threads=settings.whisper_cpu_threads,
            model_dir=settings.whisper_model_dir,
        ),
        events=RedisEventPublisher(settings.redis_url),
        tmp_dir=settings.tmp_dir,
        max_duration_seconds=settings.max_media_duration_seconds,
    )
    set_processor(processor)

    job_queue = RqJobQueue(settings)
    job_queue.ping()  # fail fast with a clear error if Redis is unreachable
    reconcile(db, job_queue)

    logger.info(
        "Worker started",
        extra={
            "queue": settings.queue_name,
            "model": settings.whisper_model,
            "language": settings.whisper_language,
            "max_retries": settings.job_max_retries,
        },
    )
    # SimpleWorker runs jobs in-process (no fork per job) so the loaded model is reused.
    # Trade-off: a job hung inside native code cannot be killed by RQ's timeout; the container
    # restart policy + startup reconciliation are the backstop.
    # with_scheduler=True is required: RQ re-queues retries with a delay through its scheduler.
    worker = SimpleWorker([job_queue.queue], connection=Redis.from_url(settings.redis_url))
    worker.work(with_scheduler=True)


if __name__ == "__main__":
    main()

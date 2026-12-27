"""Thin wrapper around RQ so the rest of the code does not depend on it directly."""

import logging
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError
from rq import Queue, Retry

from app.config import Settings
from app.errors import QueueUnavailableError

logger = logging.getLogger(__name__)

# Dotted path (not an import) so the API never loads the worker's heavy dependencies.
TRANSCRIBE_TASK = "app.worker.tasks.transcribe_job"
# Delay before retry 1, 2, 3 ... (seconds). RQ picks entry max(len - retries_left, 0), so with
# more retries than entries the *first* delay is reused for the early retries, not the last.
RETRY_INTERVALS_SECONDS = [10, 30, 60]
# Keep finished/failed RQ bookkeeping briefly; the database is the source of truth.
_RESULT_TTL_SECONDS = 60 * 60
_FAILURE_TTL_SECONDS = 24 * 60 * 60


class JobQueue(Protocol):
    def enqueue(self, transcription_id: str) -> None: ...

    def ping(self) -> None: ...


class RqJobQueue:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._redis = Redis.from_url(settings.redis_url)
        self.queue = Queue(settings.queue_name, connection=self._redis)

    def enqueue(self, transcription_id: str) -> None:
        max_retries = self._settings.job_max_retries
        # RQ indexes the interval list from the end as retries run out, so trim it to the number
        # of retries: otherwise max_retries=1 would wait the *last* (longest) interval.
        retry = (
            Retry(max=max_retries, interval=RETRY_INTERVALS_SECONDS[:max_retries])
            if max_retries > 0
            else None
        )
        try:
            self.queue.enqueue(
                TRANSCRIBE_TASK,
                transcription_id,
                # Same id as the DB row: lets the worker's startup reconciliation spot duplicates.
                job_id=transcription_id,
                job_timeout=self._settings.job_timeout_seconds,
                retry=retry,
                result_ttl=_RESULT_TTL_SECONDS,
                failure_ttl=_FAILURE_TTL_SECONDS,
            )
        except RedisError as exc:
            logger.error(
                "Failed to enqueue job", extra={"transcription_id": transcription_id}, exc_info=True
            )
            raise QueueUnavailableError() from exc
        logger.info("Job enqueued", extra={"transcription_id": transcription_id})

    def ping(self) -> None:
        self._redis.ping()

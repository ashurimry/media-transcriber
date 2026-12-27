"""Live updates: the worker/API publish row changes, the API streams them to browsers (SSE).

    worker / API --publish--> Redis pub/sub --subscribe--> GET /api/events --SSE--> browsers

Redis pub/sub is fire-and-forget: an event published while nobody is subscribed is gone. That is
fine because events are only a *hint that something changed*; the database remains the source of
truth and clients re-fetch the full list whenever they (re)connect.
"""

import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol

from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import RedisError

from app.errors import QueueUnavailableError
from app.schemas import TranscriptionSummary

logger = logging.getLogger(__name__)

CHANNEL = "transcription-events"
# Proxies drop idle connections (nginx defaults to 60 s); a comment line every 15 s keeps it open.
HEARTBEAT_SECONDS = 15.0
# How often the stream loop wakes up to check whether the client went away.
_POLL_SECONDS = 1.0
# Browsers wait this long before reconnecting a dropped stream.
_RECONNECT_HINT_MS = 3000


# ------------------------------------------------------------------ publishing


class EventPublisher(Protocol):
    def publish_updated(self, transcription: TranscriptionSummary) -> None: ...

    def publish_deleted(self, transcription_id: str) -> None: ...


class NullEventPublisher:
    """Used where live updates are not wanted (and as a harmless default in tests)."""

    def publish_updated(self, transcription: TranscriptionSummary) -> None:
        pass

    def publish_deleted(self, transcription_id: str) -> None:
        pass


class RedisEventPublisher:
    """Best effort: a failed publish is logged and swallowed, never fails a job or a request."""

    def __init__(self, redis_url: str) -> None:
        # Short timeouts: a Redis outage must not stall a transcription for long.
        self._redis = Redis.from_url(redis_url, socket_timeout=2, socket_connect_timeout=2)

    def publish_updated(self, transcription: TranscriptionSummary) -> None:
        self._publish("updated", transcription.model_dump(mode="json"))

    def publish_deleted(self, transcription_id: str) -> None:
        self._publish("deleted", {"id": transcription_id})

    def _publish(self, event_type: str, data: dict[str, Any]) -> None:
        try:
            self._redis.publish(CHANNEL, json.dumps({"type": event_type, "data": data}))
        except RedisError:
            logger.warning(
                "Could not publish live update", extra={"event": event_type}, exc_info=True
            )


# ------------------------------------------------------------------- streaming


def format_sse(event: str, data: str) -> str:
    """One SSE frame. ``data`` must be a single line (JSON without newlines)."""
    return f"event: {event}\ndata: {data}\n\n"


class PubSubLike(Protocol):
    async def get_message(
        self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0
    ) -> dict[str, Any] | None: ...


def _to_frame(message: dict[str, Any]) -> str | None:
    try:
        raw = message["data"]
        envelope = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        return format_sse(envelope["type"], json.dumps(envelope["data"]))
    except (KeyError, TypeError, ValueError):
        logger.warning("Dropping malformed live update", extra={"raw": str(message)[:200]})
        return None


async def stream_events(
    pubsub: PubSubLike,
    is_disconnected: Callable[[], Awaitable[bool]],
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
    poll_seconds: float = _POLL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncIterator[str]:
    """Yield SSE frames for every message on ``pubsub`` until the client disconnects."""
    yield f"retry: {_RECONNECT_HINT_MS}\n\n"
    last_sent = clock()
    while not await is_disconnected():
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=poll_seconds)
        if message is not None:
            frame = _to_frame(message)
            if frame is not None:
                yield frame
                last_sent = clock()
        elif clock() - last_sent >= heartbeat_seconds:
            yield ": heartbeat\n\n"  # a comment: ignored by EventSource, keeps proxies happy
            last_sent = clock()


class EventSource(Protocol):
    async def subscribe(self) -> Any:
        """Returns an object with ``get_message``, ``unsubscribe`` and ``aclose``."""
        ...


class RedisEventSource:
    """Opens one Redis subscription per connected browser."""

    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url

    async def subscribe(self) -> "RedisSubscription":
        client = AsyncRedis.from_url(self._redis_url, socket_connect_timeout=2)
        pubsub = client.pubsub()
        try:
            await pubsub.subscribe(CHANNEL)
        except (RedisError, OSError) as exc:
            await client.aclose()
            logger.error("Could not subscribe to live updates", exc_info=True)
            raise QueueUnavailableError("Live updates are temporarily unavailable.") from exc
        return RedisSubscription(client, pubsub)


class RedisSubscription:
    def __init__(self, client: AsyncRedis, pubsub: Any) -> None:
        self._client = client
        self._pubsub = pubsub

    async def get_message(
        self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0
    ) -> dict[str, Any] | None:
        return await self._pubsub.get_message(
            ignore_subscribe_messages=ignore_subscribe_messages, timeout=timeout
        )

    async def aclose(self) -> None:
        try:
            await self._pubsub.unsubscribe(CHANNEL)
            await self._pubsub.aclose()
            await self._client.aclose()
        except Exception:
            logger.warning("Error while closing live-update subscription", exc_info=True)

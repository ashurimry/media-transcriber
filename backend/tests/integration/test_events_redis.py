"""Live updates through a real Redis pub/sub (opt-in: set TEST_REDIS_URL)."""

import asyncio
import json
import os
from datetime import UTC, datetime

import pytest
from redis import Redis

from app.errors import QueueUnavailableError
from app.events import CHANNEL, RedisEventPublisher, RedisEventSource, stream_events
from app.models import TranscriptionStatus
from app.schemas import TranscriptionSummary

REDIS_URL = os.environ.get("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL not set")


def summary() -> TranscriptionSummary:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return TranscriptionSummary(
        id="abc",
        original_filename="talk.mp3",
        size_bytes=1,
        status=TranscriptionStatus.PROCESSING,
        progress=40,
        requested_language="en",
        created_at=now,
        updated_at=now,
    )


def subscribers() -> int:
    return Redis.from_url(REDIS_URL).pubsub_numsub(CHANNEL)[0][1]


def test_published_events_reach_a_subscriber_as_sse_frames_and_the_subscription_is_released():
    async def scenario() -> list[str]:
        subscription = await RedisEventSource(REDIS_URL).subscribe()
        assert subscribers() >= 1
        try:
            publisher = RedisEventPublisher(REDIS_URL)
            publisher.publish_updated(summary())
            publisher.publish_deleted("abc")

            frames: list[str] = []
            stop_after = iter(range(4))

            async def is_disconnected() -> bool:
                return len(frames) >= 3 or next(stop_after, 99) > 3

            async for frame in stream_events(subscription, is_disconnected, poll_seconds=0.5):
                frames.append(frame)
            return frames
        finally:
            before = subscribers()
            await subscription.aclose()
            assert subscribers() == before - 1, "closing must release the Redis subscription"

    frames = asyncio.run(scenario())

    assert frames[0] == "retry: 3000\n\n"
    event, data = frames[1].split("\n")[:2]
    assert event == "event: updated"
    assert json.loads(data.removeprefix("data: "))["progress"] == 40
    assert frames[2] == 'event: deleted\ndata: {"id": "abc"}\n\n'


def test_subscribing_when_redis_is_unreachable_is_a_clean_503():
    async def scenario() -> None:
        await RedisEventSource("redis://localhost:1/0").subscribe()

    with pytest.raises(QueueUnavailableError):
        asyncio.run(scenario())


def test_publishing_when_redis_is_unreachable_does_not_raise():
    RedisEventPublisher("redis://localhost:1/0").publish_updated(summary())

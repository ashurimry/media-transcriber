"""Live updates: SSE framing, the stream loop, and the Redis publisher (all with fakes)."""

import asyncio
import json
from datetime import UTC, datetime

from redis.exceptions import RedisError

from app.events import CHANNEL, RedisEventPublisher, format_sse, stream_events
from app.models import TranscriptionStatus
from app.schemas import TranscriptionSummary


def summary(**overrides) -> TranscriptionSummary:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    fields = {
        "id": "abc",
        "original_filename": "talk.mp3",
        "size_bytes": 5,
        "status": TranscriptionStatus.PROCESSING,
        "progress": 40,
        "requested_language": "en",
        "created_at": now,
        "updated_at": now,
    }
    return TranscriptionSummary(**{**fields, **overrides})


# ----------------------------------------------------------------------- framing


def test_format_sse_is_event_data_blank_line():
    assert format_sse("updated", '{"id": "1"}') == 'event: updated\ndata: {"id": "1"}\n\n'


# ----------------------------------------------------------------- stream loop


class FakePubSub:
    def __init__(self, messages: list[dict | None]) -> None:
        self.messages = list(messages)

    async def get_message(
        self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0
    ):
        assert ignore_subscribe_messages, "subscribe confirmations must not reach the browser"
        return self.messages.pop(0) if self.messages else None


def run_stream(pubsub: FakePubSub, polls: int, clock=None, heartbeat: float = 15.0) -> list[str]:
    """Collect frames; the 'client' disconnects after ``polls`` loop iterations."""
    checks = iter(range(polls + 1))

    async def is_disconnected() -> bool:
        return next(checks) >= polls

    async def collect() -> list[str]:
        kwargs = {"clock": clock} if clock else {}
        return [
            frame
            async for frame in stream_events(
                pubsub, is_disconnected, heartbeat_seconds=heartbeat, poll_seconds=0, **kwargs
            )
        ]

    return asyncio.run(collect())


def envelope(event_type: str, data: dict) -> dict:
    return {"type": "message", "data": json.dumps({"type": event_type, "data": data}).encode()}


def test_stream_starts_with_a_reconnect_hint_and_forwards_events_in_order():
    pubsub = FakePubSub([envelope("updated", {"id": "1"}), envelope("deleted", {"id": "2"})])

    frames = run_stream(pubsub, polls=2)

    assert frames == [
        "retry: 3000\n\n",
        'event: updated\ndata: {"id": "1"}\n\n',
        'event: deleted\ndata: {"id": "2"}\n\n',
    ]


def test_stream_sends_a_heartbeat_when_idle_but_not_before():
    ticks = iter([0.0, 5.0, 16.0, 16.0, 40.0, 40.0])  # start, then two idle checks + resets

    frames = run_stream(FakePubSub([]), polls=3, clock=lambda: next(ticks))

    assert frames[0] == "retry: 3000\n\n"
    assert frames[1:] == [": heartbeat\n\n", ": heartbeat\n\n"]  # 5s: too early; 16s and 40s: due


def test_stream_skips_malformed_messages_without_dying():
    pubsub = FakePubSub(
        [{"type": "message", "data": b"not json"}, envelope("updated", {"id": "ok"})]
    )

    frames = run_stream(pubsub, polls=2)

    assert frames[1:] == ['event: updated\ndata: {"id": "ok"}\n\n']


def test_stream_stops_as_soon_as_the_client_disconnects():
    pubsub = FakePubSub([envelope("updated", {"id": "1"})])

    assert run_stream(pubsub, polls=0) == ["retry: 3000\n\n"]
    assert len(pubsub.messages) == 1, "nothing may be consumed after the client left"


# --------------------------------------------------------------------- publisher


class FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.published: list[tuple[str, str]] = []

    def publish(self, channel: str, message: str) -> None:
        if self.fail:
            raise RedisError("down")
        self.published.append((channel, message))


def make_publisher(redis: FakeRedis) -> RedisEventPublisher:
    publisher = RedisEventPublisher("redis://localhost:1")
    publisher._redis = redis  # type: ignore[assignment]
    return publisher


def test_publisher_sends_a_json_envelope_on_the_shared_channel():
    redis = FakeRedis()
    publisher = make_publisher(redis)

    publisher.publish_updated(summary())
    publisher.publish_deleted("abc")

    assert [channel for channel, _ in redis.published] == [CHANNEL, CHANNEL]
    updated, deleted = (json.loads(message) for _, message in redis.published)
    assert updated["type"] == "updated"
    assert updated["data"]["id"] == "abc"
    assert updated["data"]["status"] == "processing"
    assert updated["data"]["progress"] == 40
    assert updated["data"]["updated_at"].startswith("2026-01-01T00:00:00")
    assert deleted == {"type": "deleted", "data": {"id": "abc"}}


def test_publisher_never_raises_when_redis_is_down():
    make_publisher(FakeRedis(fail=True)).publish_updated(summary())  # must not raise

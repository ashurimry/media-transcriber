import json
import logging

from app.logging_config import JsonFormatter, TextFormatter, log_context


def make_record(message: str = "hello", exc: bool = False, **extra: object) -> logging.LogRecord:
    exc_info = None
    if exc:
        try:
            raise ValueError("boom")
        except ValueError:
            import sys

            exc_info = sys.exc_info()
    record = logging.LogRecord("app.test", logging.ERROR, __file__, 1, message, (), exc_info)
    record.__dict__.update(extra)
    return record


def test_text_format_includes_context_and_extra_fields():
    with log_context(request_id="req-1"):
        line = TextFormatter().format(make_record(duration_ms=12))

    assert "hello" in line
    assert line.endswith("| request_id=req-1 duration_ms=12")


def test_text_format_keeps_context_on_the_first_line_before_the_traceback():
    with log_context(transcription_id="t-1"):
        output = TextFormatter().format(make_record("failed", exc=True))

    first_line, _, rest = output.partition("\n")
    assert "transcription_id=t-1" in first_line
    assert "Traceback" in rest and "ValueError: boom" in rest


def test_json_format_is_one_parsable_object_with_context():
    with log_context(request_id="req-2"):
        output = JsonFormatter().format(make_record("failed", exc=True, attempt=2))

    payload = json.loads(output)
    assert payload["message"] == "failed"
    assert payload["level"] == "ERROR"
    assert payload["request_id"] == "req-2"
    assert payload["attempt"] == 2
    assert "ValueError: boom" in payload["exception"]


def test_context_does_not_leak_after_the_block():
    with log_context(request_id="req-3"):
        pass

    assert "request_id" not in TextFormatter().format(make_record())

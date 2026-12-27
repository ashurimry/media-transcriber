import pytest

from app.formatting import TranscriptFormat, render, to_srt, to_txt
from app.schemas import Segment


def test_txt_is_trimmed_with_single_trailing_newline():
    assert to_txt("  hello  \n\n") == "hello\n"


def test_srt_numbers_cues_and_formats_timestamps():
    segments = [
        Segment(start=0, end=2.5, text=" first "),
        Segment(start=3723.004, end=3725, text="second"),
    ]

    assert to_srt(segments) == (
        "1\n00:00:00,000 --> 00:00:02,500\nfirst\n\n2\n01:02:03,004 --> 01:02:05,000\nsecond\n"
    )


def test_srt_of_silent_audio_is_empty():
    assert to_srt([]) == ""


def test_srt_clamps_negative_times():
    assert to_srt([Segment(start=-0.5, end=1, text="x")]).startswith("1\n00:00:00,000 --> ")


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        (TranscriptFormat.TXT, "hi\n"),
        (TranscriptFormat.SRT, "1\n00:00:00,000 --> 00:00:01,000\nhi\n"),
    ],
)
def test_render_dispatches_on_format(fmt, expected):
    assert render(fmt, "hi", [Segment(start=0, end=1, text="hi")]) == expected

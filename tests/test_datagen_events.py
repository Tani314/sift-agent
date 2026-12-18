import json
from datetime import UTC, datetime

import pytest

from sift_agent.datagen.events import Event, fmt_dur, fmt_ts, render

TS = datetime(2026, 11, 3, 14, 5, 0, 123456, tzinfo=UTC)


def test_fmt_ts_is_rfc3339_millis_utc():
    assert fmt_ts(TS) == "2026-11-03T14:05:00.123Z"


@pytest.mark.parametrize(
    ("ms", "text"),
    [(0.4, "0ms"), (87.6, "88ms"), (999.4, "999ms"), (1000, "1.000s"), (1532.2, "1.532s")],
)
def test_fmt_dur_uses_ms_below_a_second_and_seconds_above(ms, text):
    assert fmt_dur(ms) == text


def test_json_service_renders_one_json_object_with_nesting():
    e = Event(
        TS,
        "gateway",
        "info",
        "request completed",
        {"http": {"status": 200, "route": "/api/checkout"}, "dur": "12ms"},
    )
    [line] = render(e)
    record = json.loads(line)
    assert record["svc"] == "gateway"
    assert record["http"]["status"] == 200
    assert list(record)[:4] == ["ts", "level", "svc", "msg"]


def test_logfmt_quotes_values_that_need_it():
    e = Event(
        TS,
        "checkout",
        "error",
        "unhandled exception",
        {"error": "KeyError: 'currency'", "path": "/a/b", "quote": 'say "hi"', "ok": True},
    )
    [line] = render(e)
    assert line.startswith("ts=2026-11-03T14:05:00.123Z level=error svc=checkout ")
    assert 'msg="unhandled exception"' in line
    assert "error=\"KeyError: 'currency'\"" in line
    assert " path=/a/b" in line
    assert 'quote="say \\"hi\\""' in line
    assert " ok=true" in line


def test_logfmt_refuses_nested_fields():
    e = Event(TS, "checkout", "info", "x", {"http": {"status": 200}})
    with pytest.raises(ValueError, match="cannot nest"):
        render(e)


def test_continuation_lines_follow_the_record():
    e = Event(TS, "checkout", "error", "boom", continuation=["Traceback:", "  at x"])
    lines = render(e)
    assert len(lines) == 3
    assert lines[1:] == ["Traceback:", "  at x"]

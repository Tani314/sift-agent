"""Log events and how each one is rendered as a line of JSON or logfmt.

An Event is one log record. It knows nothing about files or line numbers;
the writer decides those. `tag` marks events an incident planted on purpose,
so the ground truth can point at exactly those lines afterwards.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

# Which format each service writes. Mixed on purpose: Sift auto-detects the
# format per file, and a real fleet is rarely consistent.
SERVICE_FORMATS: dict[str, str] = {
    "gateway": "json",
    "checkout": "logfmt",
    "payments": "json",
    "inventory": "logfmt",
}


@dataclass
class Event:
    ts: datetime
    service: str
    level: str
    msg: str
    fields: dict[str, Any] = field(default_factory=dict)
    # Unparsed lines that follow the record, e.g. a stack trace.
    continuation: list[str] = field(default_factory=list)
    # Set on events an incident planted, e.g. "deploy" or "pool_timeout".
    tag: str | None = None


def fmt_ts(ts: datetime) -> str:
    """RFC 3339 in UTC with milliseconds: 2026-11-03T14:05:00.123Z."""
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def fmt_dur(ms: float) -> str:
    """Go-style duration text: 87ms below a second, 1.532s above.

    Mixing units is deliberate. Sift compares durations by value, so an
    agent's `dur>1s` query should match `1532ms` and `1.532s` alike.
    """
    if ms < 1000:
        return f"{round(ms)}ms"
    return f"{ms / 1000:.3f}s"


def add_ms(ts: datetime, ms: float) -> datetime:
    return ts + timedelta(milliseconds=ms)


def render(event: Event) -> list[str]:
    """Render an event as its record line plus any continuation lines."""
    fmt = SERVICE_FORMATS[event.service]
    if fmt == "json":
        head = render_json(event)
    elif fmt == "logfmt":
        head = render_logfmt(event)
    else:  # pragma: no cover - guarded by SERVICE_FORMATS
        raise ValueError(f"unknown format {fmt!r}")
    return [head, *event.continuation]


def render_json(event: Event) -> str:
    record: dict[str, Any] = {
        "ts": fmt_ts(event.ts),
        "level": event.level,
        "svc": event.service,
        "msg": event.msg,
    }
    record.update(event.fields)
    return json.dumps(record, separators=(",", ":"))


_BARE = re.compile(r"^[A-Za-z0-9_.:/@+\-]+$")


def _logfmt_value(value: Any) -> str:
    text = ("true" if value else "false") if isinstance(value, bool) else str(value)
    if text and _BARE.match(text):
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def render_logfmt(event: Event) -> str:
    pairs: list[tuple[str, Any]] = [
        ("ts", fmt_ts(event.ts)),
        ("level", event.level),
        ("svc", event.service),
        ("msg", event.msg),
    ]
    for key, value in event.fields.items():
        if isinstance(value, dict):
            raise ValueError(f"logfmt cannot nest: field {key!r} is a dict")
        pairs.append((key, value))
    return " ".join(f"{k}={_logfmt_value(v)}" for k, v in pairs)

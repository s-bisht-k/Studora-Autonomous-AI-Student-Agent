"""Server-sent-events parser (FE-03). Pure functions: no Streamlit, no network."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Any

Event = tuple[str, dict[str, Any]]


def parse_sse(lines: Iterable[str]) -> Iterator[Event]:
    """Yield (event_name, data) from an iterable of text lines.

    Handles comments (``:``), multi-line ``data:``, missing event names (``message``) and drops
    blocks whose data is not a JSON object instead of crashing the stream.
    """
    name = "message"
    data: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            event = _finish(name, data)
            name, data = "message", []
            if event:
                yield event
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            name = line[6:].strip() or "message"
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    event = _finish(name, data)  # a stream that ends without the final blank line
    if event:
        yield event


def _finish(name: str, data: list[str]) -> Event | None:
    if not data:
        return None
    try:
        value = json.loads("\n".join(data))
    except json.JSONDecodeError:
        return None
    return (name, value) if isinstance(value, dict) else None

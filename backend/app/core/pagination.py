"""Opaque keyset cursors (full list conventions arrive with Phase 4)."""

from __future__ import annotations

import base64
import json
from typing import Any

from app.core.errors import AppError

MAX_PAGE_SIZE = 100


def encode_cursor(values: dict[str, Any]) -> str:
    """Encode the last row's sort key as an opaque URL-safe string."""
    raw = json.dumps(values, separators=(",", ":"), default=str).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    """Decode a cursor; any tampering/garbage is a 400, never a 500."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except ValueError:
        raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None
    if not isinstance(value, dict):
        raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400)
    return value

"""Deterministic fast path (AGT-16): things that must not wait for, or trust, a language model."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.core.timeutil import month_range

_ADMISSION = re.compile(r"^(?=.*\d)[A-Z0-9]{2,8}-[A-Z0-9-]{2,14}$")
_INVOICE = re.compile(r"^INV-")


@dataclass
class Route:
    kind: str  # confirm | cancel | tool
    action_id: str | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    label: str = ""


def quick_actions(today: date) -> dict[str, tuple[str, dict[str, Any], str]]:
    start, end = month_range(today)
    return {
        "school_summary": ("get_school_summary", {}, "School summary"),
        "overdue_fees": ("get_pending_fees", {"overdue_only": True, "limit": 10}, "Overdue fees"),
        "low_attendance": (
            "find_students",
            {"attendance_below": 75, "limit": 10},
            "Attendance below 75%",
        ),
        "classwise_attendance": ("get_attendance_summary", {}, "Class-wise attendance"),
        "collection_this_month": (
            "get_collection_summary",
            {
                "date_from": start.isoformat(),
                "date_to": end.isoformat() if end < today else today.isoformat(),
            },
            "Fee collection this month",
        ),
    }


def route(text: str | None, event: dict[str, Any] | None, today: date) -> Route | None:
    """Return a deterministic route, or None to hand the message to the orchestrator."""
    if event:
        kind = event.get("type")
        if kind in ("confirm", "cancel") and isinstance(event.get("action_id"), str):
            return Route(kind, action_id=event["action_id"])
        if kind == "quick_action":
            spec = quick_actions(today).get(str(event.get("id")))
            if spec:
                return Route("tool", tool=spec[0], args=dict(spec[1]), label=spec[2])
        return None
    candidate = (text or "").strip().upper()
    if _ADMISSION.match(candidate) and not _INVOICE.match(candidate):
        return Route(
            "tool",
            tool="get_student_details",
            args={"admission_number": candidate},
            label=f"Student {candidate}",
        )
    return None

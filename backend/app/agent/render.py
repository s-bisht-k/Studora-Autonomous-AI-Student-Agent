"""Plain templated text built only from structured tool output (fast path and verified fallback)."""

from __future__ import annotations

from typing import Any


def describe(envelope: dict[str, Any]) -> str:
    """One compact paragraph: summary, warnings, and the definitions that were applied."""
    lines = [str(envelope.get("summary", "")).strip()]
    d = envelope.get("definitions_applied") or {}
    rng = d.get("range")
    if isinstance(rng, dict) and rng.get("from"):
        note = " (default: academic year to date)" if rng.get("defaulted") else ""
        lines.append(f"Date range: {rng['from']} to {rng['to']}{note}.")
    formula = d.get("attendance_formula") or d.get("formula")
    if formula:
        lines.append(f"Attendance formula: {formula}")
    if d.get("definition"):
        lines.append(f"Definition: {d['definition']}")
    for w in envelope.get("warnings") or []:
        lines.append(str(w))
    if envelope.get("action_preview"):
        lines.append(
            f"Prepared (not saved): {envelope['action_preview']} Press Confirm to apply or Cancel."
        )
    return "\n".join(x for x in lines if x)


def fallback(envelopes: list[tuple[str, dict[str, Any]]]) -> str:
    ok = [(t, e) for t, e in envelopes if e.get("ok")]
    bad = [(t, e) for t, e in envelopes if not e.get("ok")]
    parts = [describe(e) for _, e in ok]
    for _, e in bad:
        err = e.get("error", {})
        parts.append(f"A lookup failed: {err.get('message', 'unknown error')}")
    return "\n\n".join(parts) if parts else "I could not complete that request."

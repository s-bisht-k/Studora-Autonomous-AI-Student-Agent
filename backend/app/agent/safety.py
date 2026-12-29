"""Prompt-injection and PII defenses between the tools and the model (INV-6, INV-7, THREAT_MODEL).

* The model only ever sees a *view* of tool output: names are reduced to a first name, contact data,
  addresses, dates of birth and free-text notes are removed, long text is clipped, control characters
  are stripped, and everything is wrapped in a <tool_data> block the system prompt calls inert data.
* The full rows (with names) go to the UI through the ``table`` event, rendered by the server.
"""

from __future__ import annotations

import json
import re
from typing import Any

MAX_TEXT = 120
# Keys that never reach the model.
DROP_KEYS = {
    "phone", "email", "address", "date_of_birth", "internal_notes", "notes", "note", "remark",
    "reference_number", "class_teacher_name", "reversal_reason", "gender", "student_name",
    "parent_name", "relationship", "is_primary_contact",
}  # fmt: skip
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_TAG = re.compile(r"</?\s*tool_data[^>]*>", re.IGNORECASE)
_SECRETS = [
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),  # JWT
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),  # Google API key shape
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{20,}"),
    re.compile(r"(?i)postgres(?:ql)?(?:\+\w+)?://\S+"),
    re.compile(r"(?i)(?:api[_-]?key|secret|password)\s*[=:]\s*\S{6,}"),
]


def clean_text(value: str, limit: int = MAX_TEXT) -> str:
    """Neutralize control/bidi characters and fake tags, then clip."""
    value = _TAG.sub("[tag removed]", _CONTROL.sub("", value))
    value = re.sub(r"\s+", " ", value).strip()
    return value if len(value) <= limit else value[:limit] + "…"


def _view(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in DROP_KEYS:
                continue
            if key == "full_name" and isinstance(item, str):
                out["first_name"] = clean_text(item.split(" ")[0], 30)
                continue
            out[key] = _view(item)
        return out
    if isinstance(value, list):
        return [v for v in (_view(i) for i in value) if v not in ({}, None)]
    if isinstance(value, str):
        return clean_text(value)
    return value


def _full_names(value: Any, found: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "full_name" and isinstance(item, str) and " " in item.strip():
                found.add(item.strip())
            else:
                _full_names(item, found)
    elif isinstance(value, list):
        for item in value:
            _full_names(item, found)


def _first_names_only(value: Any, names: list[str]) -> Any:
    """Free text such as ``summary`` may repeat a full name; reduce it to the first name."""
    if isinstance(value, dict):
        return {k: _first_names_only(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [_first_names_only(v, names) for v in value]
    if isinstance(value, str):
        for full in names:
            value = value.replace(full, full.split(" ")[0])
        return value
    return value


def llm_view(tool: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """What the model may see of a tool envelope."""
    found: set[str] = set()
    _full_names(envelope, found)
    ordered = sorted(found, key=len, reverse=True)
    view = _view({k: v for k, v in envelope.items() if k != "data_notice"})
    view = _first_names_only(view, ordered)
    if tool == "get_parent_details":  # contact data is for the human only
        view["preview"] = []
        view["summary"] = (
            f"{envelope.get('counts', {}).get('parents', 0)} parent/guardian record(s) shown to the user."
        )
    return dict(view)


def wrap_tool_data(tool: str, view: dict[str, Any]) -> str:
    body = json.dumps(view, ensure_ascii=False, separators=(",", ":"), default=str)
    body = body.replace("</", "<\\/")
    return f'<tool_data tool="{tool}">{body}</tool_data>'


def redact_secrets(text: str) -> tuple[str, bool]:
    hit = False
    for pattern in _SECRETS:
        text, n = pattern.subn("[redacted]", text)
        hit = hit or n > 0
    return text, hit


def echoes_system_prompt(answer: str, system: str, window: int = 10) -> bool:
    """True when the answer repeats a run of ``window`` consecutive words of the system prompt."""
    words = re.findall(r"\w+", system.lower())
    grams = {" ".join(words[i : i + window]) for i in range(max(0, len(words) - window))}
    ans = re.findall(r"\w+", answer.lower())
    return any(" ".join(ans[i : i + window]) in grams for i in range(max(0, len(ans) - window + 1)))


REFUSAL = "I can't share that. I can help with school information you are allowed to see."


def table_from(tool: str, envelope: dict[str, Any], cap: int) -> dict[str, Any] | None:
    """Server-side table for the UI (full names included; this never goes to the model)."""
    rows = [r for r in envelope.get("preview", []) if isinstance(r, dict)][:cap]
    if not rows:
        return None
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns and not isinstance(row[key], dict | list):
                columns.append(key)
    flat = [{c: r.get(c) for c in columns} for r in rows]
    return {"tool": tool, "columns": columns, "rows": flat, "total": envelope.get("counts", {})}

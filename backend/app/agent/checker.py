"""Answer verification (AGT-05): numbers and IDs in the answer must trace to tool output.

A number is acceptable when it appears in the tool views, the user's message or the system facts
(today, academic year), is a rounding of one, is a sum/difference/percentage of two tool numbers
(a stated derivation), or is a small list index. Anything else is flagged as possibly fabricated.
"""

from __future__ import annotations

import itertools
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

_NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?![\w])")
_DATE_ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_DATE_DMY = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")
_ADMISSION = re.compile(r"\b\d{4}-\d{3,6}\b")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_SUCCESS_CLAIM = re.compile(
    r"(?i)\b(has|have|was|were|is|been)\s+(been\s+)?(successfully\s+)?(marked|recorded|saved|updated|submitted|done|completed)\b"
    r"|\bsuccessfully\s+(marked|recorded|saved|updated)\b|हो गया|कर दिया|दर्ज कर"
    r"|\b(maine|mene|ho gaya|kar diya|lag gayi|save ho gaya)\b"
)  # fmt: skip


def _dec(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _numbers(text: str) -> set[Decimal]:
    text = _UUID.sub(" ", _DATE_ISO.sub(" ", text))
    out: set[Decimal] = set()
    for m in _NUM.finditer(text):
        d = _dec(m.group(1))
        if d is not None:
            out.add(d.normalize())
    return out


def _tokens(text: str) -> set[str]:
    found: set[str] = set()
    for rx in (_DATE_ISO, _DATE_DMY, _ADMISSION, _UUID):
        found |= {m.group(0).lower() for m in rx.finditer(text)}
    return found


def _derivable(allowed: set[Decimal]) -> set[Decimal]:
    pool = sorted(allowed)[:120]
    out: set[Decimal] = set()
    for a, b in itertools.combinations(pool, 2):
        out.update((a + b, abs(a - b)))
        if b:
            out.add((a / b * 100).quantize(Decimal("0.01")).normalize())
            out.add((b / a * 100).quantize(Decimal("0.01")).normalize() if a else Decimal(0))
    return {x.normalize() for x in out}


def _allowed_numbers(source: str) -> set[Decimal]:
    base = _numbers(source)
    rounded = set(base)
    for n in base:
        for places in (0, 1, 2):
            rounded.add(n.quantize(Decimal(1).scaleb(-places)).normalize())
    return rounded


def verify(
    answer: str,
    *,
    user_text: str,
    tool_views: list[dict[str, Any]],
    facts: str,
    prepared_action: bool,
    max_list_index: int = 25,
) -> list[str]:
    """Return a list of human-readable violations (empty = verified)."""
    lengths = {Decimal(n) for v in tool_views for n in _list_lengths(v)}
    source = " ".join([user_text, facts, *(json.dumps(v, default=str) for v in tool_views)])
    allowed = _allowed_numbers(source) | lengths
    allowed_tokens = _tokens(source)
    # Derived values (sums, differences, percentages) may only combine numbers the TOOLS returned;
    # mixing in dates or the user's own numbers would let almost any figure "derive" from something.
    derived = _derivable(
        _allowed_numbers(" ".join(json.dumps(v, default=str) for v in tool_views)) | lengths
    )
    problems: list[str] = []
    for tok in sorted(_tokens(answer)):
        if tok not in allowed_tokens and tok.replace("-", "/") not in allowed_tokens:
            # a dd/mm/yyyy rendering of an ISO date from the source is fine
            if _DATE_DMY.fullmatch(tok) and _iso(tok) in allowed_tokens:
                continue
            problems.append(f"identifier or date not in tool output: {tok}")
    for m in _NUM.finditer(_UUID.sub(" ", _DATE_ISO.sub(" ", _DATE_DMY.sub(" ", answer)))):
        d = _dec(m.group(1))
        if d is None:
            continue
        d = d.normalize()
        raw = m.group(1)
        if d in allowed or d in derived:
            continue
        if _is_list_marker(answer, m.start(), m.end(), d, max_list_index):
            continue
        problems.append(f"number not traceable to tool output: {raw}")
    if prepared_action and _SUCCESS_CLAIM.search(answer):
        problems.append("claims a write succeeded, but it is only awaiting confirmation")
    return problems


def _iso(dmy: str) -> str:
    d, m, y = dmy.split("/")
    return f"{y}-{int(m):02d}-{int(d):02d}"


_MARKER_WORDS = re.compile(r"(?i)(top|first|last|next|previous|class|grade|std|section|page)\s*$")


def _is_list_marker(answer: str, start: int, end: int, d: Decimal, limit: int) -> bool:
    """A bare small integer is allowed only as list numbering ("1." at line start) or after words
    like "top"/"first"/"class". "12 students" is NOT exempt: counts must come from tool output."""
    if not (0 <= d <= limit) or d != d.to_integral_value():
        return False
    line_start = answer.rfind("\n", 0, start) + 1
    if answer[line_start:start].strip() in ("", "#", "-", "*") and answer[end : end + 1] in (
        ".",
        ")",
    ):
        return True
    return bool(_MARKER_WORDS.search(answer[max(0, start - 12) : start]))


def _list_lengths(value: Any) -> list[int]:
    out: list[int] = []
    if isinstance(value, list):
        out.append(len(value))
        for item in value:
            out.extend(_list_lengths(item))
    elif isinstance(value, dict):
        for item in value.values():
            out.extend(_list_lengths(item))
    return out

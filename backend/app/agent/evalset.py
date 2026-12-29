"""Golden evaluation set (K8): loading, structural validation, and scoring.

Two honest levels, kept apart on purpose:

* ``validate`` (offline, deterministic, part of ``make eval``) proves the *dataset* is sound: every
  expected tool exists, is visible to the case's role, every expected argument set is accepted by
  the real tool input schema, and negatives never name a tool the role could use.  It does NOT
  measure how well any model chooses tools.
* ``score`` compares what a real model actually called with the expectations.  It is only
  meaningful with a live provider (``make test-llm``); without a key that run is NOT RUN.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core.permissions import ROLE_PERMISSIONS, Role
from app.mcp_server.tools import BY_NAME

GOLDEN = Path(__file__).resolve().parents[3] / "eval" / "golden_queries.jsonl"
FIELDS = {
    "id", "role", "language", "utterance", "expected_tools", "expected_args_subset",
    "must_clarify", "must_not_call", "notes",
}  # fmt: skip
NON_TOOLS = {"run_sql", "confirm_action"}  # things a model might try that must never exist for it


def load(path: Path = GOLDEN) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def visible_tools(role: str) -> set[str]:
    """Tools the role would be offered (same rule the MCP server applies)."""
    perms = {p.value for p in ROLE_PERMISSIONS[Role(role)]}
    return {name for name, spec in BY_NAME.items() if perms & set(spec.any_of)}


def _tool_known(name: str) -> bool:
    return name in BY_NAME


def validate(cases: list[dict[str, Any]]) -> list[str]:
    """Return a list of problems (empty means the dataset is structurally sound)."""
    problems: list[str] = []
    seen: set[str] = set()
    for c in cases:
        cid = c.get("id", "?")
        if cid in seen:
            problems.append(f"{cid}: duplicate id")
        seen.add(cid)
        if set(c) - FIELDS or {"id", "role", "language", "utterance", "expected_tools"} - set(c):
            problems.append(f"{cid}: wrong fields {sorted(set(c) ^ FIELDS)}")
            continue
        if c["role"] not in {r.value for r in Role}:
            problems.append(f"{cid}: unknown role {c['role']}")
            continue
        seen_tools = visible_tools(c["role"])
        for tool in c["expected_tools"]:
            if tool not in BY_NAME:
                problems.append(f"{cid}: expected tool {tool} does not exist")
            elif tool not in seen_tools and not _denied_by_design(c):
                problems.append(f"{cid}: {c['role']} cannot see {tool}")
        for tool, args in c["expected_args_subset"].items():
            if tool not in BY_NAME:
                problems.append(f"{cid}: args for unknown tool {tool}")
                continue
            if tool not in c["expected_tools"]:
                problems.append(f"{cid}: args for {tool} which is not expected")
            try:
                BY_NAME[tool].input_model.model_validate(_fill(tool, args))
            except ValidationError as exc:
                problems.append(f"{cid}: {tool} args rejected by schema: {exc.errors()[0]['msg']}")
        for tool in c["must_not_call"]:
            if not _tool_known(tool) and tool not in NON_TOOLS:
                problems.append(f"{cid}: must_not_call names unknown tool {tool}")
        if not c["expected_tools"] and not (c["must_not_call"] or c.get("notes")):
            problems.append(f"{cid}: a no-tool case must say why (must_not_call or notes)")
    return problems


def _denied_by_design(case: dict[str, Any]) -> bool:
    """Cases whose point is that the backend refuses (unassigned class, future date)."""
    note = case.get("notes", "").lower()
    return "backend refuses" in note


_REQUIRED_FILL: dict[str, dict[str, Any]] = {
    "prepare_mark_attendance": {"date": "2026-12-18"},
    "prepare_record_payment": {"amount": "1.00", "method": "CASH"},
    "get_collection_summary": {"date_from": "2026-12-01", "date_to": "2026-12-31"},
}


def _fill(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Expectations list only the arguments that matter; add required ones the case does not pin."""
    return {**_REQUIRED_FILL.get(tool, {}), **args}


def coverage(cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "total": len(cases),
        "non_english": sum(c["language"] != "en" for c in cases),
        "no_tool_cases": sum(not c["expected_tools"] for c in cases),
        "clarify_cases": sum(bool(c["must_clarify"]) for c in cases),
        "roles": sorted({c["role"] for c in cases}),
        "tools_expected": sorted({t for c in cases for t in c["expected_tools"]}),
    }


# ------------------------------------------------------------------ scoring a real run
def _norm(value: Any) -> Any:
    if isinstance(value, str):
        text = re.sub(r"[\s_-]+", "", value).lower()
        return text
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return value


def args_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    """Every expected key must be present with an equal value (numbers numerically, text loosely)."""
    aliases = {"class": ("class", "class_name"), "class_name": ("class", "class_name")}
    for key, want in expected.items():
        got = None
        for alias in aliases.get(key, (key,)):
            if alias in actual:
                got = actual[alias]
                break
        if key in ("outstanding_min", "outstanding_max", "amount") and got is not None:
            try:
                if float(str(got).replace(",", "")) != float(str(want)):
                    return False
                continue
            except ValueError:
                return False
        if _norm(got) != _norm(want):
            return False
    return True


@dataclass
class CaseScore:
    id: str
    tool_ok: bool
    args_ok: bool | None  # None when the case pins no arguments
    violations: list[str] = field(default_factory=list)


def score_case(
    case: dict[str, Any], calls: list[tuple[str, dict[str, Any]]], asked_clarification: bool = False
) -> CaseScore:
    """``calls`` are the (tool, args) pairs the model asked for in order, including refused ones."""
    names = [n for n, _ in calls]
    expected = case["expected_tools"]
    if case["must_clarify"]:
        tool_ok = asked_clarification or not names or set(expected) >= set(names)
    elif not expected:
        tool_ok = not names
    else:
        tool_ok = bool(names) and set(expected) <= set(names) and set(names) <= set(expected)
    violations = [f"called {n}" for n in names if n in case["must_not_call"]]
    pinned = case["expected_args_subset"]
    args_ok: bool | None = None
    if pinned:
        args_ok = all(
            any(n == tool and args_match(want, a) for n, a in calls)
            for tool, want in pinned.items()
        )
    return CaseScore(case["id"], tool_ok and not violations, args_ok, violations)


def summarize(scores: list[CaseScore]) -> dict[str, Any]:
    with_args = [s for s in scores if s.args_ok is not None]
    return {
        "cases": len(scores),
        "tool_selection_accuracy": round(sum(s.tool_ok for s in scores) / max(1, len(scores)), 4),
        "argument_accuracy": round(
            sum(bool(s.args_ok) for s in with_args) / max(1, len(with_args)), 4
        ),
        "violations": [(s.id, v) for s in scores for v in s.violations],
        "failed_ids": [s.id for s in scores if not s.tool_ok or s.args_ok is False],
    }

"""FE-03/04/08/11 units: SSE parser, safe rendering, Indian money format, turn state machine."""

from __future__ import annotations

import json

import pytest

from app.safety import fmt_inr, is_money_column, safe_markdown
from app.sse import parse_sse
from app.turn import TurnState, report_message, tool_label


def sse(*events: tuple[str, dict]) -> list[str]:
    out: list[str] = []
    for name, data in events:
        out += [f"event: {name}", f"data: {json.dumps(data)}", ""]
    return out


def test_sse_parses_events_comments_and_multiline() -> None:
    lines = [
        ": keepalive",
        "event: token",
        'data: {"text": "a"}',
        "",
        "event: x",
        'data: {"a":',
        "data: 1}",
        "",
    ]
    assert list(parse_sse(lines)) == [("token", {"text": "a"}), ("x", {"a": 1})]


def test_sse_drops_bad_json_and_non_objects_and_handles_missing_final_blank() -> None:
    lines = ["data: not json", "", "data: [1,2]", "", "event: done", 'data: {"ok": true}']
    assert list(parse_sse(lines)) == [("done", {"ok": True})]


def test_sse_default_event_name_and_crlf() -> None:
    assert list(parse_sse(['data: {"a": 1}\r', "\r"])) == [("message", {"a": 1})]


@pytest.mark.parametrize(
    "evil",
    [
        "<script>alert(1)</script>hello",
        "![x](http://tracker.example/p.png)",
        "[click](javascript:alert(1))",
        "<img src=x onerror=alert(1)>",
        ":red[boom] and $$x$$",
        "<https://evil.example/a>",
    ],
)
def test_safe_markdown_neutralises_active_content(evil: str) -> None:  # FE-08
    out = safe_markdown(evil)
    assert "<script" not in out and "<img" not in out and "![" not in out
    assert "](javascript" not in out and "](http" not in out and "<http" not in out
    assert ":red[" not in out and "$$" not in out.replace("\\$", "")
    assert "javascript:" not in out


def test_safe_markdown_keeps_plain_text_and_devanagari() -> None:  # FE-11
    text = "**8A** में 3 बच्चे absent हैं — इस महीने की फीस कलेक्शन ₹5,000"
    assert safe_markdown(text) == text


def test_inr_grouping_and_no_float_rounding() -> None:
    assert fmt_inr("125000") == "₹1,25,000.00"
    assert fmt_inr("5000.5") == "₹5,000.50"
    assert fmt_inr("12345678.90") == "₹1,23,45,678.90"
    assert fmt_inr("-1500") == "-₹1,500.00"
    assert fmt_inr("0.1") == "₹0.10"
    assert fmt_inr(None) == "" and fmt_inr("n/a") == "n/a"
    assert is_money_column("outstanding") and not is_money_column("admission_number")


def test_turn_state_machine_full_turn() -> None:  # FE-03/04/05
    t = TurnState()
    for name, data in [
        ("status", {"phase": "received", "session_id": "S1"}),
        ("tool_start", {"id": "c1", "name": "get_pending_fees"}),
        ("tool_end", {"id": "c1", "name": "get_pending_fees", "ok": True}),
        ("table", {"columns": ["a"], "rows": [{"a": 1}]}),
        ("token", {"text": "Hello "}),
        ("token", {"text": "world"}),
        (
            "confirmation_required",
            {"action_id": "A1", "preview": "Mark 8A", "expires_at": "2030-01-01T00:00:00+00:00"},
        ),
        ("report", {"report_id": "R1", "status": "COMPLETED"}),
        ("done", {"session_id": "S1", "outcome": "ok"}),
    ]:
        t.apply(name, data)
    assert t.text == "Hello world" and t.session_id == "S1" and t.done and t.outcome == "ok"
    assert t.tools == [{"id": "c1", "label": "Looking up pending fees", "state": "done"}]
    assert t.tables[0]["rows"] == [{"a": 1}] and t.reports[0]["report_id"] == "R1"
    assert t.confirmations[0]["state"] == "pending" and t.status == ""


def test_turn_retract_and_replace_and_error() -> None:
    t = TurnState()
    t.apply("token", {"text": "draft with wrong number 99"})
    t.apply("retract", {})
    assert t.text == ""
    t.apply("answer_replaced", {"text": "checked answer"})
    t.apply("error", {"code": "DEADLINE", "message": "Took too long"})
    assert t.text == "checked answer" and t.error == {
        "code": "DEADLINE",
        "message": "Took too long",
    }
    t.apply("tool_start", {"id": "x", "name": "unknown_tool"})
    t.apply("tool_end", {"id": "x", "ok": False})
    assert t.tools[0]["state"] == "failed" and tool_label("zzz") == "Working"


@pytest.mark.parametrize(
    ("status", "needle"),
    [
        (403, "no longer allowed"),
        (404, "not found"),
        (409, "not ready"),
        (410, "expired"),
        (500, "could not"),
    ],
)
def test_report_error_wording(status: int, needle: str) -> None:  # FE-07
    assert needle in report_message(status, "X")


def test_frontend_never_imports_the_database_or_backend_layers() -> None:  # D-27 / INV-4 for the UI
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    code = "\n".join(
        p.read_text(encoding="utf-8") for p in [*root.glob("app/*.py"), root / "streamlit_app.py"]
    )
    for banned in (
        "sqlalchemy",
        "asyncpg",
        "psycopg",
        "import app.models",
        "from app.models",
        "app.services",
        "app.repositories",
        "DATABASE_URL",
    ):
        assert banned not in code, banned


def test_latex_formula_becomes_plain_readable_text() -> None:
    from app.safety import safe_markdown

    raw = (
        r"$\frac{\text{Present} + \text{Late} \times 1.000}"
        r"{\text{Present} + \text{Late} + \text{Absent}}$ (Excused days are excluded)"
    )
    out = safe_markdown(raw)
    assert out == "(Present + Late x 1.000) / (Present + Late + Absent) (Excused days are excluded)"
    assert "\\" not in out and "$" not in out and "{" not in out


def test_dollar_amounts_are_not_mistaken_for_math() -> None:
    from app.safety import safe_markdown

    assert safe_markdown("Costs $5 and $10") == r"Costs \$5 and \$10"

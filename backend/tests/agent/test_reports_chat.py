"""RPT-13: report data never reaches the LLM; the chat only announces the report (AGT + Phase 8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agent.providers.fake import call, say

from tests.agent.conftest import AgentEnv, of
from tests.api_helpers import sql


async def test_chat_creates_a_report_and_the_model_never_sees_rows(
    make_env: Any, tmp_path: Path
) -> None:
    env: AgentEnv = await make_env(
        [
            call(("create_report", {"report_type": "STUDENT_LIST", "class": "8A"})),
            lambda msgs, tools: say(
                "Your student list report is ready. You can download it below."
            ),
        ],
        REPORT_STORAGE_DIR=str(tmp_path / "store"),
        REPORT_DEDUPE_MINUTES=0,
    )
    events, _ = await env.chat("SCHOOL_ADMIN", "export class 8A students to excel")
    report = of(events, "report")
    assert len(report) == 1, "one report card event"
    card = report[0]
    assert (
        card["status"] == "COMPLETED"
        and card["report_type"] == "STUDENT_LIST"
        and card["row_count"] > 0
    )
    assert card["download_url"] == f"/api/v1/reports/{card['report_id']}/download", (
        "relative, no host or file path"
    )

    # Everything the provider was ever sent, serialised: no student names, admission numbers, phones.
    sent = json.dumps(
        [
            {
                "system": c["system"],
                "messages": [
                    m.__dict__ if hasattr(m, "__dict__") else str(m) for m in c["messages"]
                ],
            }
            for c in env.provider.calls
        ],
        default=str,
    )
    students = sql(env.db_url, "SELECT full_name, admission_number FROM students")
    leaked = [s["admission_number"] for s in students if s["admission_number"] in sent]
    assert not leaked, f"admission numbers reached the model: {leaked[:3]}"
    first_names = {s["full_name"].split()[0] for s in students}
    # first names are reduced-view data too; the tool envelope has an empty preview, so none may be present
    assert not any(f'"{n} ' in sent for n in first_names if len(n) > 3), (
        "student names reached the model"
    )
    assert "storage_key" not in sent and "/download" not in sent

    # the user can in fact download it with their own token
    r = await env.api("SCHOOL_ADMIN", "GET", f"/reports/{card['report_id']}/download")
    assert r.status_code == 200 and r.content[:2] == b"PK"


async def test_teacher_asking_for_a_fee_report_gets_an_honest_refusal_event(
    make_env: Any, tmp_path: Path
) -> None:
    env: AgentEnv = await make_env(
        [
            call(("create_report", {"report_type": "PENDING_FEES"})),
            lambda msgs, tools: say(
                "I could not create that report: it is not available for your role."
            ),
        ],
        REPORT_STORAGE_DIR=str(tmp_path / "store"),
    )
    events, _ = await env.chat("TEACHER", "export pending fees")
    assert of(events, "report") == [], "no report card for a denied request"
    assert of(events, "tool_end")[0]["ok"] is False

"""Pure state machine for one streamed chat turn (FE-03/04/05/07). No Streamlit imports: unit-testable."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TOOL_LABELS = {
    "list_classes": "Looking up classes",
    "search_students": "Searching students",
    "get_student_details": "Opening the student record",
    "find_students": "Finding matching students",
    "get_fee_details": "Checking fees",
    "get_pending_fees": "Looking up pending fees",
    "get_collection_summary": "Summing fee collection",
    "get_parent_details": "Opening parent details",
    "get_school_summary": "Preparing the school summary",
    "get_class_summary": "Preparing the class summary",
    "get_result_page": "Loading more rows",
    "prepare_record_payment": "Preparing the payment",
    "create_report": "Creating the Excel report",
    "get_report_status": "Checking the report",
}
PHASE_LABELS = {"received": "Request received", "thinking": "Thinking"}


def tool_label(name: str) -> str:
    return TOOL_LABELS.get(name, "Working")


@dataclass
class TurnState:
    """Accumulates SSE events into what the UI shows. Nothing here is trusted HTML."""

    text: str = ""
    status: str = ""
    session_id: str | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)  # {id,label,state}
    tables: list[dict[str, Any]] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    confirmations: list[dict[str, Any]] = field(default_factory=list)
    action_results: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    done: bool = False
    outcome: str | None = None

    def apply(self, name: str, data: dict[str, Any]) -> None:
        if name == "status":
            self.status = PHASE_LABELS.get(str(data.get("phase")), "Working")
            self.session_id = str(data.get("session_id") or self.session_id or "") or None
        elif name == "token":
            self.text += str(data.get("text", ""))
        elif name == "retract":
            self.text = ""  # the server withdrew a draft answer (checker); a replacement follows
        elif name == "answer_replaced":
            self.text = str(data.get("text", ""))
        elif name == "tool_start":
            self.tools.append(
                {
                    "id": data.get("id"),
                    "label": tool_label(str(data.get("name"))),
                    "state": "running",
                }
            )
            self.status = self.tools[-1]["label"] + "…"
        elif name == "tool_end":
            for t in self.tools:
                if t["id"] == data.get("id"):
                    t["state"] = "done" if data.get("ok") else "failed"
        elif name == "table":
            self.tables.append(data)
        elif name == "report":
            self.reports.append(data)
        elif name == "confirmation_required":
            self.confirmations.append({**data, "state": "pending"})
        elif name == "action_result":
            self.action_results.append(data)
        elif name == "error":
            self.error = {"code": data.get("code", "ERROR"), "message": data.get("message", "")}
        elif name == "done":
            self.done = True
            self.outcome = str(data.get("outcome") or "")
            self.session_id = str(data.get("session_id") or self.session_id or "") or None
            self.status = ""

    def as_message(self) -> dict[str, Any]:
        """The compact record kept in the on-screen history (no tokens, no secrets)."""
        return {
            "role": "assistant", "text": self.text, "tables": self.tables, "reports": self.reports,
            "confirmations": self.confirmations, "error": self.error, "tools": self.tools,
        }  # fmt: skip


def report_message(status: int, code: str) -> str:
    """Human wording for report download/status failures (FE-07)."""
    if status == 403:
        return "Your role is no longer allowed to download this report."
    if status == 404:
        return "That report was not found. It may belong to someone else."
    if status == 409:
        return "The report is not ready yet. Try again in a moment."
    if status == 410 or code == "REPORT_EXPIRED":
        return "This report has expired. Please create it again."
    return "The report could not be downloaded. Please try again."

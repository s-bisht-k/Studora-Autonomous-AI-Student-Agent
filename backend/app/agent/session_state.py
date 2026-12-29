"""Per-chat-session working memory: tiny, structured, PII-free (resolves "those", "same for December")."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

MAX_HISTORY_TURNS = 6
HISTORY_CHAR_BUDGET = 6000


@dataclass
class SessionState:
    class_name: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    result_set_id: str | None = None
    last_student: str | None = None  # admission number, never a name
    last_tool: str | None = None
    pending_action_id: str | None = None
    last_report_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SessionState:
        data = data or {}
        allowed = {
            k: v for k, v in data.items() if k in cls.__dataclass_fields__ and isinstance(v, str)
        }
        return cls(**allowed)

    def hint(self) -> str:
        parts = []
        if self.class_name:
            parts.append(f"last class={self.class_name}")
        if self.date_from or self.date_to:
            parts.append(f"last range={self.date_from}..{self.date_to}")
        if self.result_set_id:
            parts.append(f"last result_set_id={self.result_set_id}")
        if self.last_student:
            parts.append(f"last student admission_number={self.last_student}")
        if self.last_report_id:
            parts.append(f"last report_id={self.last_report_id}")
        if self.pending_action_id:
            parts.append("an action is awaiting the user's Confirm click")
        return "; ".join(parts)

    def update(self, tool: str, args: dict[str, Any], envelope: dict[str, Any]) -> None:
        self.last_tool = tool
        cls = args.get("class") or envelope.get("class")
        if isinstance(cls, str):
            self.class_name = cls
        if isinstance(args.get("admission_number"), str):
            self.last_student = args["admission_number"].upper()
        if args.get("date_from"):
            self.date_from = str(args["date_from"])
        if args.get("date_to"):
            self.date_to = str(args["date_to"])
        rng = (envelope.get("definitions_applied") or {}).get("range")
        if isinstance(rng, dict):
            self.date_from = str(rng.get("from") or self.date_from or "") or None
            self.date_to = str(rng.get("to") or self.date_to or "") or None
        if envelope.get("result_set_id"):
            self.result_set_id = str(envelope["result_set_id"])
        if envelope.get("report_id"):
            self.last_report_id = str(envelope["report_id"])
        if envelope.get("action_id"):
            self.pending_action_id = str(envelope["action_id"])


def trim_history(turns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Last N turns, then drop oldest until under the character budget (a stand-in for tokens)."""
    kept = turns[-MAX_HISTORY_TURNS * 2 :]
    while kept and sum(len(t) for _, t in kept) > HISTORY_CHAR_BUDGET:
        kept = kept[1:]
    return kept

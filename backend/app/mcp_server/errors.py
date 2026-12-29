"""Structured, LLM-safe tool errors (MCP-07). Messages never carry SQL, paths, stack traces or secrets."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ToolFailure(Exception):
    """A failure the model may see: stable code, safe message, and whether a retry could help."""

    code: str
    message: str
    retryable: bool = False
    correlation_id: str | None = None

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.correlation_id:
            out["correlation_id"] = self.correlation_id
        return out

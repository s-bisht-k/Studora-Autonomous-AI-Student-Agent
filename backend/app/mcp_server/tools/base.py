"""Tool plumbing: the spec, per-call context and the id/name resolvers shared by tools."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.core.classname import parse_class_name
from app.mcp_server.backend_client import BackendClient
from app.mcp_server.errors import ToolFailure

MONEY = r"^[0-9]{1,12}(\.[0-9]{1,2})?$"
ADMISSION = r"^[A-Za-z0-9][A-Za-z0-9/_-]{1,29}$"
CLASS_NAME = r"^[A-Za-z0-9 \-]{1,20}$"


class ToolInput(BaseModel):
    """Every tool input forbids unknown fields, so `user_id`/`role` can never be smuggled in (INV-3)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


@dataclass
class ToolContext:
    backend: BackendClient
    token: str
    cap: int
    correlation_id: str
    permissions: frozenset[str] = frozenset()
    role: str = ""
    _classes: list[dict[str, Any]] | None = field(default=None, repr=False)

    async def get(self, path: str, **params: Any) -> Any:
        return await self.backend.request(
            "GET", path, token=self.token, params=params, correlation_id=self.correlation_id
        )

    async def post(self, path: str, body: Any) -> Any:
        return await self.backend.request(
            "POST", path, token=self.token, json=body, correlation_id=self.correlation_id
        )

    # ---- name/ref resolution. Students are matched by id or admission number, never by name (E5).
    async def student_id(self, student_id: uuid.UUID | None, admission_number: str | None) -> str:
        if student_id is not None:
            return str(student_id)
        if admission_number is None:
            raise ToolFailure("INVALID_ARGUMENTS", "Give a student_id or admission_number.")
        data = await self.get(f"/students/by-admission/{admission_number.strip().upper()}")
        return str(data["id"])

    async def student_ref(self, ref: str) -> str:
        """A student reference is a UUID or an admission number."""
        try:
            return str(uuid.UUID(ref))
        except ValueError:
            return await self.student_id(None, ref)

    async def class_row(self, class_id: uuid.UUID | None, class_name: str | None) -> dict[str, Any]:
        if self._classes is None:
            self._classes = list(await self.get("/classes"))
        if class_id is not None:
            for row in self._classes:
                if row["id"] == str(class_id):
                    return row
            raise ToolFailure("NOT_FOUND", "Class not found.")
        if class_name is None:
            raise ToolFailure("INVALID_ARGUMENTS", "Give a class_id or class.")
        try:
            grade, section = parse_class_name(class_name)
        except ValueError:
            raise ToolFailure(
                "INVALID_CLASS", f"'{class_name[:20]}' is not a class like 8A or 10-B."
            ) from None
        hits = [
            r
            for r in self._classes
            if r["grade"] == grade and (section is None or r["section"] == section)
        ]
        if not hits:
            raise ToolFailure("NOT_FOUND", "Class not found.")
        if len(hits) > 1:
            names = ", ".join(sorted(r["display_name"] for r in hits)[:12])
            raise ToolFailure(
                "AMBIGUOUS_CLASS", f"Grade {grade} has several sections ({names}). Name one."
            )
        return hits[0]

    def has(self, *permissions: str) -> bool:
        return any(p in self.permissions for p in permissions)


Handler = Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[ToolInput]
    handler: Handler
    #: visible when the caller holds ANY of these backend permissions (same matrix as the API)
    any_of: tuple[str, ...]
    kind: str = "read"  # read | prepare_write

    def schema(self) -> dict[str, Any]:
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return schema


_ID_NOT_NAME = re.compile(r"\s")  # cheap guard used by tests: refs never contain spaces

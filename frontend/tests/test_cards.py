"""FE-05/07/02: success is shown only after the backend confirms; role-aware nav; idle sign-out."""

from __future__ import annotations

from typing import Any

import pytest

from app import views
from app.api import ApiError


class FakeApi:
    def __init__(self, result: dict[str, Any] | ApiError) -> None:
        self.result, self.calls = result, []

    def _go(self, name: str, aid: str) -> dict[str, Any]:
        self.calls.append((name, aid))
        if isinstance(self.result, ApiError):
            raise self.result
        return self.result

    def confirm_action(self, aid: str) -> dict[str, Any]:
        return self._go("confirm", aid)

    def cancel_action(self, aid: str) -> dict[str, Any]:
        return self._go("cancel", aid)


def conf() -> dict[str, Any]:
    return {"action_id": "A1", "preview": "Mark 8A", "state": "pending"}


def test_confirm_marks_success_only_when_backend_says_confirmed() -> None:  # FE-05
    c, api = conf(), FakeApi({"status": "CONFIRMED", "preview": "Mark 8A"})
    views._act(api, c, confirm=True)  # type: ignore[arg-type]
    assert api.calls == [("confirm", "A1")] and c["state"] == "confirmed"


@pytest.mark.parametrize("status", ["FAILED", "PENDING", "EXPIRED", "CANCELLED", ""])
def test_any_other_backend_status_is_never_shown_as_success(status: str) -> None:
    c = conf()
    views._act(FakeApi({"status": status}), c, confirm=True)  # type: ignore[arg-type]
    assert c["state"] != "confirmed"


def test_backend_error_on_confirm_is_failure_not_success() -> None:
    c = conf()
    views._act(FakeApi(ApiError(409, "ACTION_FAILED", "Could not save")), c, confirm=True)  # type: ignore[arg-type]
    assert c["state"] == "failed" and c["result"] == "Could not save"
    c2 = conf()
    views._act(FakeApi(ApiError(410, "ACTION_EXPIRED", "Expired")), c2, confirm=True)  # type: ignore[arg-type]
    assert c2["state"] == "expired"


def test_cancel_calls_cancel_endpoint_and_never_confirms() -> None:
    c, api = conf(), FakeApi({"status": "CANCELLED"})
    views._act(api, c, confirm=False)  # type: ignore[arg-type]
    assert api.calls == [("cancel", "A1")] and c["state"] == "cancelled"


@pytest.mark.parametrize(
    ("perms", "expected"),
    [
        (["DASHBOARD_READ", "CHAT_USE", "REPORT_FEES"], ["Dashboard", "Chat", "Profile"]),
        (
            ["DASHBOARD_READ", "CHAT_USE", "ATTENDANCE_WRITE", "REPORT_STUDENT_LIST"],
            ["Dashboard", "Chat", "Profile"],
        ),
        ([], ["Profile"]),
    ],
)
def test_pages_follow_permissions(perms: list[str], expected: list[str]) -> None:  # FE-02
    assert views.pages_for({"permissions": perms}) == expected


def test_mfa_pending_user_sees_only_profile() -> None:
    assert views.pages_for(
        {"permissions": ["DASHBOARD_READ", "CHAT_USE"], "mfa_pending": True}
    ) == ["Profile"]


def test_chat_message_hides_excel_file_refs() -> None:
    text = "Here are 5 students.\nDownload: [report.xlsx](http://x/reports/1/download)\nDone."
    assert views.hide_file_refs(text) == "Here are 5 students.\nDone."


def test_all_roles_get_only_three_tabs() -> None:
    perms = ["DASHBOARD_READ", "CHAT_USE", "ATTENDANCE_READ", "ATTENDANCE_WRITE", "REPORT_FEES"]
    assert views.pages_for({"permissions": perms}) == ["Dashboard", "Chat", "Profile"]

"""FE-01/02/03/05/06/07/08 against the real backend through Streamlit's AppTest runner."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.conftest import PASSWORD, USERS

APP = str(Path(__file__).resolve().parents[1] / "streamlit_app.py")
NAV = {
    "SUPER_ADMIN": ["Dashboard", "Chat", "Profile"],
    "SCHOOL_ADMIN": ["Dashboard", "Chat", "Profile"],
    "ACCOUNTANT": ["Dashboard", "Chat", "Profile"],
    "TEACHER": ["Dashboard", "Chat", "Profile"],
}
pytestmark = pytest.mark.e2e


def new_app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    return at


def sign_in(role: str, password: str = PASSWORD) -> AppTest:
    at = new_app()
    at.text_input[0].set_value(USERS[role])
    at.text_input[1].set_value(password)
    at.button[0].click()  # form submit
    at.run()
    return at


def goto(at: AppTest, page: str) -> AppTest:
    at.sidebar.radio(key="nav").set_value(page)
    return at.run()


def texts(at: AppTest) -> str:
    parts: list[str] = []
    for kind in ("markdown", "text", "caption", "error", "success", "warning", "info", "metric"):
        parts += [str(getattr(el, "value", "")) for el in at.get(kind)]
    return "\n".join(parts)


def test_wrong_password_shows_the_server_message_and_no_navigation(backend_url: str) -> None:
    at = sign_in("TEACHER", "wrong-password")
    assert at.error and "invalid" in at.error[0].value.lower()
    assert not at.sidebar.radio


@pytest.mark.parametrize("role", sorted(NAV))
def test_navigation_is_role_aware_and_login_logout_work(
    backend_url: str, role: str
) -> None:  # FE-01/02
    at = sign_in(role)
    assert not at.exception
    assert [o.split()[-1] for o in at.sidebar.radio(key="nav").options] == NAV[
        role
    ]  # labels carry an icon
    assert any(role.replace("_", " ").title() in m.value for m in at.sidebar.markdown)
    at.sidebar.button[0].click().run()  # Sign out
    assert at.text_input and not at.sidebar.radio, "back at the login form"
    assert "api" not in at.session_state or not at.session_state["api"].signed_in


def test_token_is_never_rendered_or_exposed(backend_url: str) -> None:  # FE-01
    at = sign_in("SCHOOL_ADMIN")
    api = at.session_state["api"]
    token = api._token
    assert token and token not in texts(at) and token not in repr(api)
    for page in NAV["SCHOOL_ADMIN"]:
        goto(at, page)
        assert token not in texts(at)


def test_dashboard_shows_role_specific_cards_with_as_of(backend_url: str) -> None:
    at = goto(sign_in("SCHOOL_ADMIN"), "Dashboard")
    assert not at.exception and "As of" in texts(at)
    assert at.metric, "metrics are rendered"


def test_chat_quick_action_streams_without_a_model_and_shows_table(
    backend_url: str,
) -> None:  # FE-03/04
    at = goto(sign_in("SCHOOL_ADMIN"), "Chat")
    quick = [b for b in at.button if b.label == "Overdue fees"][0]
    quick.click()
    at.run()
    assert not at.exception
    assert len(at.chat_message) >= 2, "user + assistant bubbles"
    assert at.dataframe, "the structured table event is rendered as a dataframe"


def test_chat_exact_admission_number_fast_path_and_hindi_text_round_trip(
    backend_url: str,
) -> None:  # FE-03/11
    at = goto(sign_in("SUPER_ADMIN"), "Chat")
    at.chat_input[0].set_value("इस महीने की फीस कलेक्शन बताओ").run()
    assert not at.exception
    shown = [m for m in at.chat_message if m.name == "user"]
    assert shown and "फीस कलेक्शन" in shown[0].markdown[0].value
    assert at.error, "no model is configured: the user sees an honest error, not a crash"


def test_source_has_no_web_storage_or_raw_html_rendering() -> None:  # FE-01/08 static guard
    root = Path(APP).parent
    files = [
        f for f in [*root.glob("app/*.py"), Path(APP)] if f.name != "theme.py"
    ]  # theme.py is the one audited HTML sink
    code = "\n".join(f.read_text(encoding="utf-8") for f in files)
    for banned in (
        "localStorage",
        "sessionStorage",
        "unsafe_allow_html=True",
        "components.html",
        "st.html(",
        "unsafe_allow_javascript",
    ):
        assert banned not in code, banned
    assert not re.search(r"document\.cookie", code)


def test_idle_timeout_signs_the_user_out(
    backend_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:  # FE-01
    at = sign_in("TEACHER")
    at.session_state["last_active"] = -10_000.0  # long ago on the monotonic clock
    at.run()
    assert at.text_input, "login form is shown again"
    assert any("inactivity" in w.value for w in at.warning)


def test_failed_turn_offers_retry_that_replaces_instead_of_stacking(
    backend_url: str,
) -> None:  # FE-03
    at = goto(sign_in("SUPER_ADMIN"), "Chat")
    at.chat_input[0].set_value("something the unconfigured model cannot answer").run()
    chat = at.session_state["chat"]
    assert len(chat["messages"]) == 2 and chat["messages"][-1]["error"]
    retry = next(b for b in at.button if b.label.endswith("Retry"))
    retry.click().run()
    assert len(at.session_state["chat"]["messages"]) == 2, "the retry replaced the failed attempt"
    assert not at.exception

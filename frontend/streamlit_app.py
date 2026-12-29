"""Streamlit entry point. Run: ``streamlit run streamlit_app.py`` (API_BASE_URL points at the backend)."""

from __future__ import annotations

import html
import os
import time

import streamlit as st

from app import theme, views
from app.api import Api, ApiError, SessionExpired

ICONS = {
    "Dashboard": ":material/dashboard:",
    "Chat": ":material/chat:",
    "Profile": ":material/person:",
}
IDLE_MINUTES = float(os.environ.get("FRONTEND_IDLE_MINUTES", "30"))


def _api() -> Api:
    if "api" not in st.session_state:
        # "_transport" is a test-only hook (httpx transport); production never sets it.
        st.session_state["api"] = Api(
            os.environ.get("API_BASE_URL", "http://localhost:8000"),
            transport=st.session_state.get("_transport"),
        )
    return st.session_state["api"]  # type: ignore[no-any-return]


def _sign_out(notice: str | None = None) -> None:
    api = st.session_state.get("api")
    if api is not None:
        api.logout()
    for key in list(st.session_state):
        if not str(key).startswith("_"):
            del st.session_state[key]
    if notice:
        st.session_state["notice"] = notice


def main() -> None:
    st.set_page_config(page_title="School Assistant", page_icon="🎓", layout="wide")
    api = _api()
    theme.apply()
    if not api.signed_in:
        views.login_view(api, st.session_state.pop("notice", None))
        return
    last = st.session_state.get("last_active", time.monotonic())
    if time.monotonic() - last > IDLE_MINUTES * 60:
        _sign_out("You were signed out after a period of inactivity.")
        st.rerun()
    st.session_state["last_active"] = time.monotonic()
    try:
        me = st.session_state.get("me") or api.me()
        st.session_state["me"] = me
        pages = views.pages_for(me)
        goto = st.session_state.pop("goto", None)
        if goto in pages:
            st.session_state["nav"] = goto  # must be set before the radio is created
        with st.sidebar:
            name = str(me.get("name", ""))
            theme.html_block(
                '<div class="brand"><div class="logo">🎓</div><div><div class="name">School Assistant</div>'
                '<div class="sub">Management console</div></div></div>'
                f'<div class="usercard"><div class="avatar">{html.escape(theme.initials(name))}</div>'
                f'<div><div class="who">{html.escape(name)}</div>'
                f'<div class="role">{html.escape(str(me.get("role", "")).replace("_", " ").title())}</div></div></div>'
            )
            theme.html_block('<div class="nav-label">Menu</div>')
            page = st.radio(
                "Go to",
                pages,
                key="nav",
                format_func=lambda p: f"{ICONS.get(p, '')}  {p}",
                label_visibility="collapsed",
            )
            st.divider()
            if st.button("Sign out"):
                _sign_out()
                st.rerun()
        views_map = {
            "Dashboard": views.dashboard_view, "Chat": views.chat_view, "Profile": views.profile_view,
        }  # fmt: skip
        views_map[page](api, me)
    except SessionExpired:
        _sign_out("Your session has ended. Please sign in again.")
        st.rerun()
    except ApiError as exc:
        views.fail(exc)


main()

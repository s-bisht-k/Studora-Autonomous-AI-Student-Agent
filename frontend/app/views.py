"""Streamlit screens. Every screen only renders what the API returned and only acts through the API."""

from __future__ import annotations

import datetime as dt
import html
import re
import time
import urllib.parse
from typing import Any

import streamlit as st

from app import theme, voice
from app.api import Api, ApiError
from app.safety import fmt_inr, is_money_column, safe_markdown
from app.turn import TurnState, report_message

QUICK = [
    ("school_summary", "School summary"),
    ("overdue_fees", "Overdue fees"),
    ("collection_this_month", "Fee collection this month"),
]


def has(me: dict[str, Any], perm: str) -> bool:
    return perm in me.get("permissions", [])


def pages_for(me: dict[str, Any]) -> list[str]:
    """Role-aware navigation (FE-02). Cosmetic only: the backend enforces every call."""
    if me.get("mfa_pending"):
        return ["Profile"]
    pages = []
    if has(me, "DASHBOARD_READ"):
        pages.append("Dashboard")
    if has(me, "CHAT_USE"):
        pages.append("Chat")
    return [*pages, "Profile"]


def fail(exc: ApiError) -> None:
    rid = f" (reference {exc.request_id})" if exc.request_id else ""
    st.error(f"{exc.message}{rid}")


# ------------------------------------------------------------------ login
def login_view(api: Api, notice: str | None = None) -> None:
    _, mid, _ = st.columns([1, 1.3, 1])
    with mid:
        theme.html_block(
            '<div class="login-brand"><div class="logo">🎓</div><h1>School Assistant</h1>'
            "<p>Sign in to look up students and fees</p></div>"
        )
        if notice:
            st.warning(notice)
        with st.form("login"):
            email = st.text_input("Email", autocomplete="username", placeholder="you@school.org")
            password = st.text_input(
                "Password", type="password", autocomplete="current-password", placeholder="••••••••"
            )
            code = st.text_input(
                "Authenticator code (only if you use one)", max_chars=10, placeholder="123456"
            )
            go = st.form_submit_button("Sign in")
        theme.html_block(
            '<div class="login-note">🔒 Your access is limited to what your role allows.</div>'
        )
    if go:
        try:
            with st.spinner("Signing you in…"):
                api.login(email.strip(), password, code.strip() or None)
        except ApiError as exc:
            st.error(exc.message)  # the server's message is identical for every login failure
            return
        st.session_state["me"] = api.me()
        st.session_state["last_active"] = time.monotonic()
        st.rerun()


# ------------------------------------------------------------------ dashboard
def _greeting() -> str:
    hour = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"


def dashboard_view(api: Api, me: dict[str, Any]) -> None:
    first = str(me.get("name", "")).split(" ")[0]
    left, right = st.columns([5, 1])
    with left:
        theme.page_head(
            f"{_greeting()}, {first}" if first else _greeting(), "Here is your school at a glance."
        )
    with right:
        st.write("")
        if st.button("↻ Refresh", key="refresh", use_container_width=True):
            st.rerun()
    with st.spinner("Loading dashboard…"):
        data = api.dashboard()
    st.caption(
        f"As of {data.get('date', '')} (school time)" + (" · cached" if data.get("cached") else "")
    )
    school = [
        (label, data[key])
        for key, label in (
            ("active_students", "Active students"),
            ("active_classes", "Active classes"),
        )
        if key in data
    ]
    _metric_rows(school)
    fees = data.get("fees")
    if isinstance(fees, dict):
        items = [
            (k.replace("_", " ").title(), fmt_inr(v) if is_money_column(k) else v)
            for k, v in fees.items()
            if k != "month" and isinstance(v, str | int | float)
        ]
        if items:
            theme.html_block('<div class="sect">Fees</div>')
            if fees.get("month"):
                st.caption(f"Month starting {fees['month']}")
            _metric_rows(items)
    rest = {
        k: v
        for k, v in data.items()
        if k
        not in {
            "role",
            "date",
            "cached",
            "active_students",
            "active_classes",
            "fees",
        }
    }
    if rest:
        with st.expander("More figures"):
            st.json(rest)
    theme.html_block('<div class="sect">Quick actions</div>')
    st.caption("Jump straight into the assistant with a ready-made question.")
    qcols = st.columns(len(QUICK))
    for col, (qid, label) in zip(qcols, QUICK, strict=True):
        if col.button(label, key=f"dq-{qid}", use_container_width=True):
            st.session_state["pending_quick"] = (qid, label)
            st.session_state["goto"] = "Chat"
            st.rerun()


def _metric_rows(items: list[tuple[str, Any]], per_row: int = 3) -> None:
    """Metric tiles on a fixed 3-column grid so every row lines up (short rows keep the same tile width)."""
    for row in range(0, len(items), per_row):
        cols = st.columns(per_row)
        for col, (label, value) in zip(cols, items[row : row + per_row], strict=False):
            col.metric(label, value)


# ------------------------------------------------------------------ tables
def _label(col: str) -> str:
    words = str(col).replace("_", " ").strip().split()
    return " ".join("ID" if w.lower() == "id" else w.capitalize() for w in words) or str(col)


def _cell(col: str, value: Any) -> Any:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return fmt_inr(value) if is_money_column(col) else value


def table_view(table: dict[str, Any], key: str) -> None:
    """Server-built table (rows are data, never HTML). st.dataframe virtualises long tables (FE-04)."""
    rows = table.get("rows", [])
    if not rows:
        st.info("No rows to show.")
        return
    cols = table.get("columns") or list(rows[0])
    shaped = [{_label(c): _cell(c, r.get(c)) for c in cols} for r in rows]
    st.dataframe(shaped, use_container_width=True, hide_index=True, key=f"tbl-{key}")
    total = (table.get("total") or {}).get("matched")
    if isinstance(total, int) and total > len(rows):
        st.caption(f"Showing {len(rows)} of {total}. Ask for the next page.")


# ------------------------------------------------------------------ confirmation card (FE-05)
def confirmation_card(api: Api, conf: dict[str, Any], key: str) -> None:
    state = conf.get("state", "pending")
    with st.container(border=True):
        st.markdown("**⚠️ This will change data**")
        st.write(safe_markdown(str(conf.get("preview", ""))))
        exp = _parse_dt(conf.get("expires_at"))
        if state == "pending" and exp:
            left = int((exp - dt.datetime.now(dt.UTC)).total_seconds())
            if left <= 0:
                conf["state"], state = "expired", "expired"
            else:
                st.caption(f"Expires in {left // 60} min {left % 60:02d} s")
        if state == "pending":
            c1, c2 = st.columns(2)
            if c1.button("Confirm", key=f"ok-{key}", type="primary"):
                _act(api, conf, confirm=True)
                st.rerun()
            if c2.button("Cancel", key=f"no-{key}"):
                _act(api, conf, confirm=False)
                st.rerun()
        elif state == "confirmed":
            st.success(conf.get("result", "Done. The change was saved."))
        elif state == "cancelled":
            st.info("Cancelled. Nothing was changed.")
        elif state == "expired":
            st.warning("This request expired. Ask again to prepare it anew.")
        else:
            st.error(conf.get("result", "The change could not be saved."))


def _act(api: Api, conf: dict[str, Any], *, confirm: bool) -> None:
    """Call the pending-action endpoint directly. Success is shown only after the backend says so."""
    try:
        out = (
            api.confirm_action(conf["action_id"])
            if confirm
            else api.cancel_action(conf["action_id"])
        )
    except ApiError as exc:
        conf["state"] = "expired" if exc.code in ("ACTION_EXPIRED", "EXPIRED") else "failed"
        conf["result"] = exc.message
        return
    status = out.get("status")
    if confirm and status == "CONFIRMED":
        conf["state"], conf["result"] = "confirmed", f"Done. {out.get('preview', '')}".strip()
    elif not confirm and status in ("CANCELLED", "CANCELED"):
        conf["state"] = "cancelled"
    elif status == "EXPIRED":
        conf["state"] = "expired"
    else:
        conf["state"], conf["result"] = "failed", f"Action status: {status}."


def _parse_dt(value: Any) -> dt.datetime | None:
    try:
        d = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.UTC)


# ------------------------------------------------------------------ chat
def new_chat() -> None:
    st.session_state["chat"] = {"session_id": None, "messages": []}


_FILE_REF = re.compile(r"\[[^\]]*\]\([^)]*\)|\S*/reports/\S*|\S+\.xlsx\b", re.IGNORECASE)


def hide_file_refs(text: str) -> str:
    """The Excel file is offered as a button, never as a link, path or file name inside the message."""
    kept = [ln for ln in text.splitlines() if not _FILE_REF.search(ln)]
    return "\n".join(kept).strip()


def report_button(api: Api, rep: dict[str, Any], key: str) -> None:
    """One button to get the Excel. The file is fetched only when pressed, through the API."""
    status = str(rep.get("status", "")).upper()
    rid = rep.get("report_id")
    if not rid:
        return
    if status not in ("COMPLETED", "READY", "SUCCESS"):
        st.caption("⏳ Your Excel is being prepared.")
        return
    data = rep.get("_bytes")
    if data is None:
        if st.button("📥 Get Excel", key=f"xl-{key}", type="primary"):
            try:
                rep["_bytes"] = api.download_report(str(rid))
            except ApiError as exc:
                st.error(report_message(exc.status, exc.code))
                return
            st.rerun()
        return
    st.download_button(
        "⬇️ Download Excel",
        data=data,
        file_name="report.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=f"dl-{key}",
    )


_RUPEE = re.compile(r"₹\s?(\d{4,}(?:\.\d+)?)")
EXAMPLES = [
    "Find student with admission number 2024-0153",
    "Pending fees above 10k",
    "Students with attendance below 75 percent",
]


def group_rupees(text: str) -> str:
    """Display only: 'Rs 1296552.50' in an answer becomes the Indian grouping used everywhere else."""
    return _RUPEE.sub(lambda m: fmt_inr(m.group(1)), text)


def split_definition(text: str) -> tuple[str, str]:
    """Show the answer first and the 'Definition: ...' wording as a quieter note under it."""
    head, sep, tail = text.partition("Definition:")
    return (head.strip(), f"Definition:{tail}".strip()) if sep and head.strip() else (text, "")


def avatar(kind: str, me: dict[str, Any] | None = None) -> str:
    """Small SVG data-URI avatar. Initials are reduced to letters, so nothing untrusted reaches the markup."""
    if kind == "assistant":
        label, bg = "AI", "#1d4ed8"
    else:
        raw = theme.initials(str((me or {}).get("name", "")))
        label, bg = "".join(c for c in raw if c.isalpha())[:2] or "U", "#60a5fa"
    fg = "#ffffff" if kind == "assistant" else "#0f1f4d"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><rect width="40" height="40" rx="20" '
        f'fill="{bg}"/><text x="20" y="25.5" text-anchor="middle" font-family="Segoe UI,Arial,sans-serif" '
        f'font-size="15" font-weight="700" fill="{fg}">{label}</text></svg>'
    )
    return "data:image/svg+xml;charset=utf-8," + urllib.parse.quote(svg)


def step_chips(tools: list[dict[str, Any]]) -> None:
    """What the assistant did for this answer (server tool labels, escaped), shown as small status chips."""
    seen: list[str] = []
    chips = []
    for t in tools:
        label = str(t.get("label", ""))
        if label in seen:
            continue
        seen.append(label)
        state = (
            "done" if t.get("state") == "done" else "failed" if t.get("state") == "failed" else ""
        )
        chips.append(f'<span class="step {state}">{html.escape(label)}</span>')
    if chips:
        theme.html_block(f'<div class="steps">{"".join(chips)}</div>')


def render_message(
    api: Api, msg: dict[str, Any], idx: int, me: dict[str, Any] | None = None
) -> None:
    with st.chat_message(msg["role"], avatar=avatar(msg["role"], me)):
        if msg["role"] == "assistant":
            step_chips(msg.get("tools", []))
        text = (
            hide_file_refs(msg["text"])
            if msg.get("reports") and msg.get("text")
            else msg.get("text")
        )
        if text:
            main, note = split_definition(group_rupees(text))
            st.markdown(safe_markdown(main))
            if note:
                st.caption(safe_markdown(note))
        for r_i, rep in enumerate(msg.get("reports", [])):
            report_button(api, rep, f"{idx}-{r_i}")
        for t_i, table in enumerate(msg.get("tables", [])):
            table_view(table, f"{idx}-{t_i}")
        for c_i, conf in enumerate(msg.get("confirmations", [])):
            confirmation_card(api, conf, f"{idx}-{c_i}")
        if msg.get("error"):
            st.error(safe_markdown(str(msg["error"].get("message", "Something went wrong."))))


def chat_view(api: Api, me: dict[str, Any]) -> None:
    chat = st.session_state.setdefault("chat", {"session_id": None, "messages": []})
    left, right = st.columns([5, 1], vertical_alignment="center")
    with left:
        theme.page_head("Assistant", "Ask in English, Hindi or Hinglish")
    with right:
        if st.button(
            "+ New chat", key="new_chat", use_container_width=True, disabled=not chat["messages"]
        ):
            new_chat()
            st.rerun()
    for i, msg in enumerate(chat["messages"]):
        render_message(api, msg, i, me)
    quick = st.session_state.pop("pending_quick", None)
    if quick:
        run_turn(api, chat, quick[1], event={"type": "quick_action", "id": quick[0]}, me=me)
        st.rerun()
    if not chat["messages"]:
        theme.html_block(
            '<div class="hero"><div class="big">🎓</div><h2>How can I help today?</h2>'
            "<p>Pick a quick action, try an example, or type your own question below.</p></div>"
        )
        theme.html_block('<div class="sect">Quick actions</div>')
        cols = st.columns(len(QUICK))
        for col, (qid, label) in zip(cols, QUICK, strict=True):
            if col.button(label, key=f"q-{qid}", use_container_width=True):
                run_turn(api, chat, label, event={"type": "quick_action", "id": qid}, me=me)
                st.rerun()
        theme.html_block('<div class="sect">Try asking</div>')
        for ex in EXAMPLES:
            if st.button(f"“{ex}”", key=f"ex-{ex}", use_container_width=True):
                run_turn(api, chat, ex, message=ex, me=me)
                st.rerun()
    last = chat["messages"][-1] if chat["messages"] else None
    if last and last.get("error") and chat.get("last_call") and st.button("↻ Retry", key="retry"):
        call = chat["last_call"]
        del chat["messages"][-2:]  # drop the failed question and its error; ask again
        run_turn(
            api, chat, call["shown"], message=call.get("message"), event=call.get("event"), me=me
        )
        st.rerun()
    prompt = st.chat_input("Type your question (English, Hindi or Hinglish)", max_chars=2000)
    if prompt:
        run_turn(api, chat, prompt, message=prompt, me=me)
        st.rerun()
    voice.composer_mic(api)


def run_turn(
    api: Api,
    chat: dict[str, Any],
    shown: str,
    *,
    message: str | None = None,
    event: dict[str, Any] | None = None,
    me: dict[str, Any] | None = None,
) -> None:
    chat["messages"].append({"role": "user", "text": shown})
    chat["last_call"] = {"shown": shown, "message": message, "event": event}
    turn = TurnState()
    try:
        with st.chat_message("user", avatar=avatar("user", me)):
            st.markdown(safe_markdown(shown))
        with st.chat_message("assistant", avatar=avatar("assistant")):
            chips, body = st.empty(), st.empty()
            for name, data in api.chat_stream(
                message=message, event=event, session_id=chat.get("session_id")
            ):
                turn.apply(name, data)
                chips.caption(("⏳ " + turn.status) if turn.status else "⏳ Thinking…")
                body.markdown(
                    safe_markdown(group_rupees(turn.text)) + ("▌" if not turn.done else "")
                )
            chips.empty()
            body.markdown(safe_markdown(group_rupees(turn.text)))
    except ApiError as exc:
        if exc.status == 401:
            raise
        turn.error = {"code": exc.code, "message": exc.message}
    except Exception:  # network drop mid-stream: keep what arrived, say so, allow retry
        turn.error = {
            "code": "STREAM_INTERRUPTED",
            "message": "The connection was interrupted. Please try again.",
        }
    chat["session_id"] = turn.session_id or chat.get("session_id")
    chat["messages"].append(turn.as_message())


# ------------------------------------------------------------------ profile
def profile_view(api: Api, me: dict[str, Any]) -> None:
    theme.page_head("Profile", "Your account and security settings")
    role = str(me.get("role", "")).replace("_", " ").title()
    with st.container(border=True):
        c1, c2 = st.columns([1, 9], vertical_alignment="center")
        with c1:
            theme.html_block(
                f'<div class="avatar" style="width:64px;height:64px;font-size:1.4rem">'
                f"{html.escape(theme.initials(str(me.get('name', ''))))}</div>"
            )
        c2.markdown(f"### {safe_markdown(str(me.get('name', '')))}")
        c2.caption(f"{safe_markdown(str(me.get('email', '')))} · {role}")
    theme.html_block('<div class="sect">Security</div>')
    with st.container(border=True):
        if me.get("mfa_pending"):
            st.warning("Two-step sign-in must be set up before you can use the app.")
        if me.get("mfa_enabled"):
            st.success("✅ Two-step sign-in is on.")
        else:
            st.write("Add a second step to protect your account.")
            if st.button("Set up two-step sign-in", type="primary"):
                try:
                    st.session_state["mfa"] = api.mfa_enroll()
                except ApiError as exc:
                    fail(exc)
        mfa = st.session_state.get("mfa")
        if mfa:
            st.code(mfa["secret"])
            st.caption("Add this key to your authenticator app, then enter the 6-digit code.")
            code = st.text_input("Code", max_chars=10, key="mfa_code")
            if st.button("Verify") and code:
                try:
                    out = api.mfa_verify(code)
                    st.success("Two-step sign-in is on. Save these recovery codes somewhere safe:")
                    st.code("\n".join(out.get("recovery_codes", [])))
                    st.session_state.pop("mfa", None)
                    st.session_state["me"] = api.me()
                except ApiError as exc:
                    fail(exc)

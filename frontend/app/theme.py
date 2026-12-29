"""Visual theme. Static, trusted CSS only: no user, model or database text is ever interpolated into it."""

from __future__ import annotations

import html

import streamlit as st

CSS = """
<style>
:root {
  --brand: #1d4ed8; --brand-dark: #1e3a8a; --ink: #0f172a; --muted: #475569;
  --line: #e2e8f0; --card: #ffffff; --soft: #eff4ff;
}
html, body, [class*="css"] { font-family: "Inter", "Segoe UI", system-ui, sans-serif; }
.stApp { background: #f5f7fb; }
header[data-testid="stHeader"] { background: transparent; }
.block-container { padding-top: 2rem; padding-bottom: 6rem; max-width: 1180px; }
h1, h2, h3 { color: var(--ink); letter-spacing: -0.01em; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] * { opacity: 1 !important; color: var(--muted); }
[data-testid="stMain"] a, [data-testid="stCaptionContainer"] a { color: var(--brand-dark) !important; }

/* sidebar */
section[data-testid="stSidebar"] { background: linear-gradient(180deg, #0f1f4d 0%, #172a63 100%); }
section[data-testid="stSidebar"] * { color: #e6ecff; }
section[data-testid="stSidebar"] hr { border-color: rgba(255,255,255,.15); }
.brand { display:flex; align-items:center; gap:.65rem; padding:.25rem 0 1rem; }
.brand .logo { width:38px; height:38px; border-radius:10px; background:#fff; display:flex;
  align-items:center; justify-content:center; font-size:1.3rem; }
.brand .name { font-weight:700; font-size:1.05rem; line-height:1.1; }
.brand .sub { font-size:.72rem; opacity:.7; }
.usercard { display:flex; align-items:center; gap:.7rem; padding:.7rem; border-radius:12px;
  background: rgba(255,255,255,.09); margin-bottom:1rem; }
.avatar { width:38px; height:38px; border-radius:50%; background:#60a5fa; color:#0f1f4d !important;
  font-weight:700; display:flex; align-items:center; justify-content:center; flex:none; }
.usercard .who { font-weight:600; font-size:.92rem; line-height:1.2; }
.usercard .role { font-size:.72rem; opacity:.75; }
section[data-testid="stSidebar"] div[role="radiogroup"] { gap:.2rem; }
section[data-testid="stSidebar"] div[role="radiogroup"] label {
  padding:.55rem .8rem; border-radius:10px; transition: background .15s ease; cursor:pointer; }
section[data-testid="stSidebar"] div[role="radiogroup"] label:hover { background: rgba(255,255,255,.1); }
section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) {
  background: rgba(255,255,255,.18); font-weight:600; }
section[data-testid="stSidebar"] label[data-testid="stRadioOption"] > div > div:first-child { display:none; }
section[data-testid="stSidebar"] label[data-testid="stRadioOption"] { width:100%; }
section[data-testid="stSidebar"] [data-testid="stWidgetLabel"] { display:none; }
section[data-testid="stSidebar"] .nav-label { font-size:.7rem; font-weight:700; letter-spacing:.08em;
  text-transform:uppercase; opacity:.6; margin:.2rem 0 .4rem .3rem; }
section[data-testid="stSidebar"] .stButton > button { background: rgba(255,255,255,.08);
  border:1px solid rgba(255,255,255,.25); color:#fff; width:100%; }
section[data-testid="stSidebar"] .stButton > button:hover { background: rgba(255,255,255,.2); }

/* page header */
.page-head { display:flex; justify-content:space-between; align-items:center; gap:1rem; margin-bottom:1.1rem; }
.page-head h1 { margin:0; padding:0; font-size:1.7rem; line-height:1.25; }
.page-head p { margin:.15rem 0 0; color: var(--muted); }
.pill { display:inline-block; padding:.2rem .65rem; border-radius:999px; background:var(--soft);
  color:var(--brand-dark); font-size:.75rem; font-weight:600; }

/* metric cards */
div[data-testid="stMetric"] { background: var(--card); border:1px solid var(--line);
  border-radius:14px; padding:1rem 1.2rem; box-shadow:0 1px 2px rgba(15,23,42,.04);
  min-height:112px; width:100%; transition: box-shadow .15s ease; }
div[data-testid="stMetric"]:hover { box-shadow:0 8px 20px rgba(29,78,216,.12); }
div[data-testid="stMetricLabel"] { color: var(--muted); font-weight:500; }
div[data-testid="stMetricValue"] { color: var(--brand-dark); font-weight:700; }


/* bordered containers / forms */
div[data-testid="stVerticalBlockBorderWrapper"], div[data-testid="stForm"] {
  background: var(--card); border-radius:14px; }
div[data-testid="stForm"] { border:1px solid var(--line); padding:1.4rem; box-shadow:0 10px 30px rgba(15,23,42,.06); }

/* buttons */
.stButton > button, .stFormSubmitButton > button, .stDownloadButton > button {
  border-radius:10px; font-weight:600; border:1px solid var(--line); transition: all .15s ease; }
.stButton > button:hover, .stDownloadButton > button:hover { border-color: var(--brand); color: var(--brand); transform: translateY(-1px); }
.stButton > button[kind="primary"], .stFormSubmitButton > button { background: var(--brand); color:#fff; border-color: var(--brand); }
.stButton > button[kind="primary"]:hover, .stFormSubmitButton > button:hover { background: var(--brand-dark); color:#fff; }
.stFormSubmitButton > button { width:100%; padding:.6rem 1rem; }

/* inputs */
div[data-baseweb="input"] { border-radius:10px; }
:focus-visible { outline: 2px solid var(--brand) !important; outline-offset: 2px; }

/* chat */
div[data-testid="stChatMessage"] { background: var(--card); border:1px solid var(--line);
  border-radius:14px; padding:.9rem 1.1rem; margin-bottom:.6rem; }
div[data-testid="stChatInput"] { border-radius:14px; }
.hero { text-align:center; padding:2rem 1rem 1.2rem; }
.hero .big { font-size:2.4rem; }
.hero h2 { margin:.3rem 0 .2rem; }
.hero p { color: var(--muted); margin:0; }
.sect { color: var(--muted); font-size:.78rem; font-weight:700; text-transform:uppercase;
  letter-spacing:.06em; margin:1.2rem 0 .5rem; }

/* login */
.login-brand { text-align:center; margin:3rem 0 1.2rem; }
.login-brand .logo { width:64px; height:64px; margin:0 auto .7rem; border-radius:18px;
  background: linear-gradient(135deg,#1d4ed8,#3b82f6); display:flex; align-items:center;
  justify-content:center; font-size:2rem; box-shadow:0 10px 24px rgba(29,78,216,.35); }
.login-brand h1 { margin:0; font-size:1.7rem; }
.login-brand p { color: var(--muted); margin:.3rem 0 0; }

/* inputs: visible borders, brand focus ring */
div[data-baseweb="input"], div[data-baseweb="base-input"], div[data-baseweb="textarea"] {
  background:#fff !important; border-radius:10px; }
div[data-baseweb="input"], [data-testid="stTextInputRootElement"] { border:1px solid #cbd5e1 !important; border-radius:10px; }
div[data-baseweb="input"]:focus-within, [data-testid="stTextInputRootElement"]:focus-within { border-color: var(--brand) !important; box-shadow:0 0 0 3px rgba(29,78,216,.15); }
div[data-baseweb="input"] input { padding-left:.85rem; }
div[data-testid="stForm"] label p { font-weight:600; color: var(--ink); font-size:.88rem; }
.stFormSubmitButton, .stFormSubmitButton > button, [data-testid="stFormSubmitButton"], [data-testid="stFormSubmitButton"] > button { width:100% !important; }
.login-note { text-align:center; color: var(--muted); font-size:.82rem; margin-top:.9rem; }
.login-brand { margin:2.5rem 0 1.4rem; }
.login-brand p { font-size:.95rem; }

div[data-testid="stElementContainer"]:has(.stFormSubmitButton), div[data-testid="stElementContainer"]:has([data-testid="stFormSubmitButton"]) { width:100% !important; }
button[data-testid="stBaseButton-secondaryFormSubmit"] { width:100% !important; justify-content:center; }

/* tiles & links */
[data-testid="stMain"] [data-testid="stHorizontalBlock"] { align-items: stretch; }
.usercard .who, .usercard .role { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:150px; }
[data-testid="stMain"] [data-testid="stCaptionContainer"] a { text-decoration:none; }

/* chat */
.chat-wrap { max-width: 920px; margin: 0 auto; }
div[data-testid="stChatMessage"] { box-shadow:0 1px 2px rgba(15,23,42,.04); gap:.9rem; align-items:flex-start; }
div[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
  background: var(--soft); border-color:#dbe6ff; }
div[data-testid="stChatMessage"] p { line-height:1.6; }
div[data-testid="stChatMessage"] [data-testid="stDataFrame"] { margin-top:.5rem; }
div[data-testid="stChatMessageAvatarUser"], div[data-testid="stChatMessageAvatarAssistant"] {
  background:transparent !important; }
.steps { display:flex; flex-wrap:wrap; gap:.35rem; margin:.1rem 0 .55rem; }
.step { font-size:.72rem; font-weight:600; padding:.15rem .6rem; border-radius:999px;
  background:#f1f5f9; color: var(--muted); border:1px solid var(--line); }
.step.done::before { content:"\\2713\\00a0"; color:#15803d; }
.step.failed::before { content:"\\2715\\00a0"; color:#b91c1c; }
.chat-hint { text-align:center; color: var(--muted); font-size:.82rem; margin-top:1rem; }
.hero { padding:1.6rem 1rem .6rem; }
.hero .big { width:56px; height:56px; margin:0 auto .5rem; border-radius:16px; font-size:1.7rem;
  background: linear-gradient(135deg,#1d4ed8,#3b82f6); display:flex; align-items:center; justify-content:center;
  box-shadow:0 8px 20px rgba(29,78,216,.28); }
.hero h2 { font-size:1.5rem; }
div[data-testid="stChatInput"] { border:1px solid #cbd5e1 !important; border-radius:14px; background:#fff;
  box-shadow:0 4px 16px rgba(15,23,42,.08); padding:.15rem .35rem; }
div[data-testid="stChatInput"] textarea { padding-left:.9rem !important; }
div[data-testid="stChatInput"] textarea:focus, div[data-testid="stChatInput"] textarea:focus-visible,
div[data-testid="stChatInput"] [data-baseweb="textarea"], div[data-testid="stChatInput"] [data-baseweb="base-input"] {
  outline:none !important; box-shadow:none !important; border:0 !important; }
div[data-testid="InputInstructions"], #stChatInputInstructions { display:none !important; }
div[data-testid="stChatInput"] button { border-radius:10px; }
div[data-testid="stBottom"] > div, [data-testid="stBottomBlockContainer"] { background:transparent; }
[data-testid="stBottomBlockContainer"] { max-width:1180px; padding-bottom:1.2rem; }
div[data-testid="stChatInput"]:focus-within { border-color: var(--brand); }

@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style>
"""


def html_block(markup: str) -> None:
    """The ONLY place raw HTML is rendered (FE-08). Callers must html.escape() every dynamic value."""
    st.markdown(markup, unsafe_allow_html=True)


def apply() -> None:
    html_block(CSS)


def page_head(title: str, subtitle: str = "", badge: str = "") -> None:
    """Escapes every argument, so callers may pass server data safely."""
    sub = f"<p>{html.escape(subtitle)}</p>" if subtitle else ""
    pill = f'<span class="pill">{html.escape(badge)}</span>' if badge else ""
    html_block(f'<div class="page-head"><div><h1>{html.escape(title)}</h1>{sub}</div>{pill}</div>')


def initials(name: str) -> str:
    parts = [p for p in name.split() if p]
    return ("".join(p[0] for p in parts[:2]) or "?").upper()

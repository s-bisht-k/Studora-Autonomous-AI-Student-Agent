"""Voice input inside the chat box: tap the mic, speak, tap again -> the words appear in the box.

A small browser component puts a mic button inside Streamlit's own chat input and records 16 kHz mono
WAV in the browser. The WAV goes to Python (never stored), Python asks the backend to transcribe it,
and the text is written into the chat box for the human to edit. Only pressing Send makes it a chat
message, so a mis-heard word can never reach the assistant unseen. The text is set as plain
``textarea.value`` (never as HTML).
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

import httpx
import streamlit as st

from app.api import Api, ApiError

MAX_BYTES = 2_000_000  # mirrors the backend VOICE_MAX_BYTES default; the backend is the real limit
MAX_CHARS = 2000
NETWORK_ERROR = "Could not reach the server. Please try again or type your request."
TOO_BIG = "That recording is too large. Please keep it short and try again."
KEY_STATE = "mic_state"  # {"nonce": int, "text": str, "error": str, "last_id": str}


def transcribe_recording(api: Api, data: bytes) -> tuple[str | None, str | None]:
    """Return ``(text, None)`` on success or ``(None, user-facing error)``. A 401 is re-raised."""
    if not data:
        return None, "The recording is empty. Please try again."
    if len(data) > MAX_BYTES:
        return None, TOO_BIG
    try:
        body = api.transcribe(data)
    except ApiError as exc:
        if exc.status == 401:
            raise
        return None, exc.message
    except httpx.HTTPError:
        return None, NETWORK_ERROR
    text = str(body.get("text", "")).strip()
    if not text:
        return None, "I could not hear any speech. Please try again."
    return text[:MAX_CHARS], None


JS = r"""
export default function (component) {
  const { data, setTriggerValue } = component;
  const W = window;
  const S = (W.__schoolMic = W.__schoolMic || { phase: "idle", nonce: -1 });
  S.send = (payload) => setTriggerValue("audio", payload);
  const MAX_SECONDS = 28;
  const MIC = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
  const STOP = '<svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
  const SPIN = '<span class="mic-spin" aria-hidden="true"></span>';
  const box = () => document.querySelector('[data-testid="stChatInput"]');
  const area = () => document.querySelector('[data-testid="stChatInput"] textarea');

  function setText(text) {
    const ta = area();
    if (!ta || !text) return;
    const cur = ta.value.trim();
    const next = cur ? cur + " " + text : text;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(ta, next);
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    ta.focus();
    ta.setSelectionRange(next.length, next.length);
  }

  function paint() {
    const b = S.btn, ta = area();
    if (!b) return;
    const ph = S.phase;
    b.className = "school-mic " + ph;
    b.disabled = ph === "transcribing";
    b.innerHTML = ph === "recording" ? STOP + '<span class="mic-time">' + (S.secs || 0) + "s</span>"
      : ph === "transcribing" ? SPIN : MIC;
    const label = ph === "recording" ? "Stop recording" : ph === "transcribing" ? "Transcribing"
      : S.error ? S.error : "Speak your question";
    b.title = label; b.setAttribute("aria-label", label);
    if (ta) {
      if (!S.placeholder) S.placeholder = ta.getAttribute("placeholder") || "";
      ta.setAttribute("placeholder", ph === "recording" ? "Listening… tap stop when you are done"
        : ph === "transcribing" ? "Transcribing…" : S.placeholder);
    }
    let note = S.note;
    if (!note && box()) { note = S.note = document.createElement("div"); note.className = "school-mic-note"; box().appendChild(note); }
    if (note) { note.textContent = ph === "idle" && S.error ? S.error : ""; note.style.display = note.textContent ? "block" : "none"; }
  }

  function attach() {
    const host = box();
    if (!host) return;
    if (!S.btn || !host.contains(S.btn)) {
      S.btn = document.createElement("button");
      S.btn.type = "button";
      S.btn.onclick = toggle;
      host.classList.add("school-mic-host");
      host.appendChild(S.btn);
      S.note = null;
    }
    paint();
  }

  function wavFrom(chunks, rate) {
    let n = 0; chunks.forEach((c) => (n += c.length));
    const buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
    const str = (o, t) => { for (let i = 0; i < t.length; i++) v.setUint8(o + i, t.charCodeAt(i)); };
    str(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); str(8, "WAVEfmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true);
    v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, n * 2, true);
    let o = 44;
    chunks.forEach((c) => { for (let i = 0; i < c.length; i++, o += 2) {
      const x = Math.max(-1, Math.min(1, c[i])); v.setInt16(o, x < 0 ? x * 0x8000 : x * 0x7fff, true); } });
    return new Uint8Array(buf);
  }

  function b64(bytes) {
    let s = ""; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }

  async function start() {
    S.error = ""; S.chunks = []; S.secs = 0;
    try {
      S.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) {
      S.error = "Microphone blocked. Allow it in the browser address bar, then try again.";
      S.phase = "idle"; paint(); return;
    }
    const Ctx = W.AudioContext || W.webkitAudioContext;
    S.ctx = new Ctx({ sampleRate: 16000 });
    S.rate = S.ctx.sampleRate;
    const src = S.ctx.createMediaStreamSource(S.stream);
    S.proc = S.ctx.createScriptProcessor(4096, 1, 1);
    S.proc.onaudioprocess = (ev) => S.chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
    src.connect(S.proc); S.proc.connect(S.ctx.destination);
    S.phase = "recording"; S.t0 = Date.now(); paint();
    S.timer = setInterval(() => {
      S.secs = Math.floor((Date.now() - S.t0) / 1000); paint();
      if (S.secs >= MAX_SECONDS) stop();
    }, 250);
  }

  async function stop() {
    if (S.phase !== "recording") return;
    clearInterval(S.timer);
    S.proc.disconnect(); S.stream.getTracks().forEach((t) => t.stop());
    const rate = S.rate, chunks = S.chunks;
    await S.ctx.close();
    S.phase = "transcribing"; paint();
    const wav = wavFrom(chunks, rate);
    S.sid = (S.sid || 0) + 1;
    S.send({ id: Date.now() + "-" + S.sid, wav: b64(wav), seconds: wav.length / 2 / rate });
  }

  function toggle() { if (S.phase === "idle") start(); else if (S.phase === "recording") stop(); }

  if (!S.keys) {
    S.keys = true;
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && S.phase === "recording") {
      clearInterval(S.timer); S.proc.disconnect(); S.stream.getTracks().forEach((t) => t.stop()); S.ctx.close();
      S.phase = "idle"; S.error = ""; paint(); } });
  }
  if (!S.obs) {
    S.obs = new MutationObserver(() => { const h = box(); if (h && (!S.btn || !h.contains(S.btn))) attach(); });
    S.obs.observe(document.body, { childList: true, subtree: true });
  }

  const d = data || {};
  if (d.nonce !== undefined && d.nonce !== S.nonce) {  // a new answer from Python
    S.nonce = d.nonce;
    if (S.phase === "transcribing" || d.nonce >= 0) {
      S.phase = "idle"; S.error = d.error || "";
      if (d.text) setText(d.text);
    }
  }
  attach();
}
"""

CSS = """
.school-mic-host { position: relative; }
.school-mic-host textarea { padding-right: 8.5rem !important; }
.school-mic { position: absolute; right: 3.9rem; bottom: .6rem; width: 2rem; height: 2rem; padding: 0;
  border-radius: 999px; border: 0; background: transparent; color: #475569; cursor: pointer; display: flex;
  flex: none; align-items: center; justify-content: center; font-size: .8rem; z-index: 2; }
.school-mic .mic-time { position: absolute; top: 50%; right: calc(100% + .4rem); transform: translateY(-50%);
  color: #475569; font-size: .75rem; font-weight: 600; white-space: nowrap; pointer-events: none; }
.school-mic:hover { background: #e2e8f0; color: #0f172a; }
.school-mic:focus-visible { outline: 2px solid #1d4ed8; outline-offset: 2px; }
.school-mic.recording { background: #dc2626; color: #fff; animation: mic-pulse 1.2s ease-in-out infinite; }
.school-mic.transcribing { cursor: progress; color: #1d4ed8; }
.mic-spin { width: 16px; height: 16px; border: 2px solid #bfdbfe; border-top-color: #1d4ed8; border-radius: 50%;
  animation: mic-rot .8s linear infinite; }
.school-mic-note { position: absolute; left: 1rem; top: -1.6rem; font-size: .8rem; color: #b91c1c; }
@keyframes mic-pulse { 50% { box-shadow: 0 0 0 6px rgba(220,38,38,.25); } }
@keyframes mic-rot { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .school-mic.recording, .mic-spin { animation: none; } }
"""


def _mic(**kw: Any) -> Any:
    """Register (idempotent per run) and mount the component; registering at call time keeps it valid
    for every Streamlit runtime, including the test runner."""
    return st.components.v2.component("school_mic", js=JS, css=CSS, isolate_styles=False)(**kw)


def decode_audio(payload: object) -> tuple[str, bytes] | None:
    """Pull ``(id, wav bytes)`` out of the browser's message; anything malformed is ignored."""
    if not isinstance(payload, dict):
        return None
    rid, raw = payload.get("id"), payload.get("wav")
    if not isinstance(rid, str) or not isinstance(raw, str) or len(raw) > MAX_BYTES * 4 // 3 + 8:
        return None
    try:
        return rid, base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None


def composer_mic(api: Api) -> None:
    """Mount the in-box mic. Transcribes a new recording once and hands the text back to the browser."""
    state: dict[str, object] = st.session_state.setdefault(
        KEY_STATE, {"nonce": 0, "text": "", "error": "", "last_id": ""}
    )
    result = _mic(
        key="school-mic",
        data={"nonce": state["nonce"], "text": state["text"], "error": state["error"]},
        on_audio_change=lambda: None,
    )
    got = decode_audio(result.audio) if result and result.audio else None
    if got is None or got[0] == state["last_id"]:
        return
    state["last_id"] = got[0]
    text, error = transcribe_recording(api, got[1])
    state.update(nonce=int(state["nonce"]) + 1, text=text or "", error=error or "")  # type: ignore[call-overload]
    st.rerun()

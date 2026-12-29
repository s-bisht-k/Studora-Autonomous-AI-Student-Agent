"""FE-01/08/09/10/12 in a real browser (Playwright + axe) against the real Streamlit server and backend.

Skipped (reported as such, never as a pass) when Chromium or Docker is not available.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import PASSWORD, USERS

pw = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
pytestmark = pytest.mark.e2e


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def app_url(backend_url: str) -> Iterator[str]:
    port = _free_port()
    proc = subprocess.Popen(
        [str(PY), "-m", "streamlit", "run", "streamlit_app.py", "--server.port", str(port), "--server.headless", "true", "--browser.gatherUsageStats", "false"],
        cwd=ROOT, env={**os.environ, "API_BASE_URL": backend_url}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                if httpx.get(f"{url}/_stcore/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        else:
            pytest.fail("streamlit did not start")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def playwright_instance() -> Iterator[Any]:
    with pw.sync_playwright() as p:  # one per process: Playwright's sync API cannot be nested
        yield p


@pytest.fixture(scope="session")
def browser(playwright_instance: Any) -> Iterator[Any]:
    try:
        b = playwright_instance.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Chromium not installed: {exc}")
    yield b
    b.close()


def login(page: Any, url: str, role: str = "SCHOOL_ADMIN") -> None:
    page.goto(url)
    page.get_by_label("Email").fill(USERS[role])
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("Dashboard", exact=False).first.wait_for(timeout=30000)


# Known, framework-owned violations we cannot fix from app code: Streamlit renders aria-expanded on a
# <section> (sidebar) and on its date-input <div> (BaseWeb). Reported in the gate report; every other
# serious/critical finding fails the test.
KNOWN = {
    ("aria-allowed-attr", 'data-testid="stSidebar"'),
    ("aria-allowed-attr", 'data-testid="stDateInputField"'),
}


def serious(results: Any) -> list[str]:
    out = []
    for v in results.response["violations"]:
        if v["impact"] not in ("serious", "critical"):
            continue
        nodes = [
            n
            for n in v["nodes"]
            if not any(v["id"] == rid and mark in n["html"] for rid, mark in KNOWN)
        ]
        if nodes:
            out.append(
                f"{v['id']}({v['impact']}): {v['help']} @ {[n['target'] for n in nodes][:3]}"
            )
    return out


@pytest.mark.parametrize("size", [{"width": 360, "height": 740}, {"width": 1280, "height": 800}])
def test_responsive_login_and_app_at_360_and_desktop(
    browser: Any, app_url: str, size: dict[str, int]
) -> None:  # FE-09
    page = browser.new_page(viewport=size)
    page.goto(app_url)
    page.get_by_role("button", name="Sign in").wait_for(timeout=30000)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), (
        "no horizontal scroll on login"
    )
    login(page, app_url)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), (
        "no horizontal scroll after sign-in"
    )
    page.close()


def test_keyboard_can_reach_and_use_the_login_form(browser: Any, app_url: str) -> None:  # FE-10
    page = browser.new_page()
    page.goto(app_url)
    page.get_by_label("Email").wait_for(timeout=30000)
    page.get_by_label("Email").focus()
    page.keyboard.type(USERS["TEACHER"])
    page.keyboard.press("Tab")
    page.keyboard.type(PASSWORD)
    for _ in range(4):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement && document.activeElement.innerText") == "Sign in":
            break
    assert page.evaluate("document.activeElement.innerText") == "Sign in", (
        "Sign in reachable by keyboard"
    )
    page.keyboard.press("Enter")
    page.get_by_text("Dashboard", exact=False).first.wait_for(timeout=30000)
    page.close()


def test_axe_login_and_dashboard_have_no_serious_violations(
    browser: Any, app_url: str
) -> None:  # FE-10
    from axe_playwright_python.sync_playwright import Axe

    page = browser.new_page()
    page.goto(app_url)
    page.get_by_role("button", name="Sign in").wait_for(timeout=30000)
    found = serious(Axe().run(page))
    login(page, app_url)
    for name in ("Dashboard", "Chat", "Profile"):
        page.get_by_text(name, exact=False).first.click()
        time.sleep(1)
        # Streamlit greys out elements while a rerun is in flight (data-stale); scan only the settled page.
        page.wait_for_function(
            "document.querySelectorAll('[data-stale=true]').length === 0", timeout=30000
        )
        time.sleep(0.5)
        found += [f"[{name}] {f}" for f in serious(Axe().run(page))]
    page.close()
    assert not found, found


def test_nothing_secret_in_browser_storage_or_cookies(browser: Any, app_url: str) -> None:  # FE-01
    ctx = browser.new_context()
    page = ctx.new_page()
    login(page, app_url)
    dump = page.evaluate(
        "JSON.stringify({l: {...localStorage}, s: {...sessionStorage}, c: document.cookie})"
    )
    cookies = [c["name"] for c in ctx.cookies()]
    assert not re.search(r"eyJ[A-Za-z0-9_-]{10,}\.", dump), (
        "no JWT in web storage or document.cookie"
    )
    assert "refresh_token" not in dump and "refresh_token" not in cookies, (
        "the refresh cookie never reaches the browser"
    )
    assert "access_token" not in dump
    html = page.content()
    assert not re.search(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.", html), "no JWT in the page"
    ctx.close()


def test_model_style_html_in_chat_is_rendered_as_inert_text(
    browser: Any, app_url: str
) -> None:  # FE-08
    page = browser.new_page()
    requested: list[str] = []
    page.on("request", lambda r: requested.append(r.url))
    login(page, app_url)
    page.locator("[data-testid=stSidebar]").get_by_text("Chat").first.click()
    box = page.get_by_placeholder("Type your question")
    box.wait_for(timeout=30000)
    box.fill(
        "<img src=x onerror=window.__pwn=1> ![t](http://127.0.0.1:9/pixel.png) [c](javascript:window.__pwn=2)"
    )
    box.press("Enter")
    time.sleep(3)  # let the turn finish rendering
    assert page.evaluate("window.__pwn === undefined"), "no injected script ran"
    assert not any("127.0.0.1:9" in u for u in requested), "no remote image was fetched"
    assert page.locator("[data-testid=stChatMessage] img[src*='pixel']").count() == 0
    assert page.locator("[data-testid=stChatMessage] a[href^='javascript']").count() == 0
    page.close()


def test_hindi_text_displays_in_the_browser(browser: Any, app_url: str) -> None:  # FE-11
    page = browser.new_page()
    login(page, app_url)
    page.locator("[data-testid=stSidebar]").get_by_text("Chat").first.click()
    box = page.get_by_placeholder("Type your question")
    box.wait_for(timeout=30000)
    box.fill("इस महीने की फीस कलेक्शन बताओ")
    box.press("Enter")
    page.get_by_text("इस महीने की फीस कलेक्शन बताओ").first.wait_for(timeout=30000)
    page.close()


def _nginx_available() -> bool:
    return subprocess.run(["docker", "version"], capture_output=True, check=False).returncode == 0


@pytest.fixture(scope="module")
def proxy_url(app_url: str) -> Iterator[str]:
    """The real nginx image with our template in front of the running Streamlit server."""
    if not _nginx_available():
        pytest.skip("docker not available")
    port = _free_port()
    upstream = f"host.docker.internal:{app_url.rsplit(':', 1)[1]}"
    name = f"fe-proxy-{port}"
    run = subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:8080", "--add-host", "host.docker.internal:host-gateway",
         "-e", f"UPSTREAM={upstream}", "-v", f"{ROOT / 'deploy' / 'default.conf.template'}:/etc/nginx/templates/default.conf.template:ro", "nginx:1.27-alpine"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if run.returncode != 0:
        pytest.skip(f"could not start nginx: {run.stderr.strip()[:200]}")
    try:
        url = f"http://127.0.0.1:{port}"
        for _ in range(30):
            try:
                httpx.get(url, timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(1)
        yield url
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True, check=False)


def test_proxy_sets_security_headers_and_websocket_works(
    browser: Any, proxy_url: str
) -> None:  # FE-12
    from scripts.check_headers import check

    assert check(proxy_url) == []
    page = (
        browser.new_page()
    )  # the login form only renders over the websocket: proves the proxy passes it
    page.goto(proxy_url)
    page.get_by_role("button", name="Sign in").wait_for(timeout=30000)
    page.close()


# ------------------------------------------------------------------ voice input (real microphone path)
@pytest.fixture
def mic_browser(playwright_instance: Any, tmp_path: Path) -> Iterator[Any]:
    """Chromium whose microphone is a fake device that plays a 3 s tone from a WAV file."""
    import math
    import struct
    import wave

    tone = tmp_path / "tone.wav"
    with wave.open(str(tone), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(9000 * math.sin(2 * math.pi * 440 * i / 16000)))
                for i in range(16000 * 3)
            )
        )
    try:
        b = playwright_instance.chromium.launch(
            args=[
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={tone}",
            ]
        )
    except Exception as exc:
        pytest.skip(f"Chromium not installed: {exc}")
    yield b
    b.close()


def test_mic_inside_the_chat_box_records_and_reports_failure_gracefully(
    mic_browser: Any, app_url: str
) -> None:  # VOICE: real mic -> in-box mic button -> authenticated upload -> backend validation
    """The e2e backend runs the scripted provider with no transcripts, so a *valid* upload ends in the
    backend's 502 VOICE_FAILED message. A malformed upload would show INVALID_AUDIO instead, and a
    blocked mic would never reach the backend, so this proves the whole path up to the speech model."""
    ctx = mic_browser.new_context(permissions=["microphone"])
    page = ctx.new_page()
    login(page, app_url, "TEACHER")
    page.locator("[data-testid=stSidebar]").get_by_text("Chat").first.click()
    mic = page.locator("[data-testid=stChatInput] button.school-mic")
    mic.wait_for(timeout=30000)  # the mic lives inside the message box itself
    assert page.get_by_text("Voice input").count() == 0, "the old expander panel is gone"
    idle_box = mic.bounding_box()
    assert idle_box is not None
    composer_box = page.locator("[data-testid=stChatInput]").bounding_box()
    assert composer_box is not None
    assert idle_box["width"] == pytest.approx(idle_box["height"])
    assert (
        composer_box["x"]
        < idle_box["x"]
        < idle_box["x"] + idle_box["width"]
        < composer_box["x"] + composer_box["width"]
    )
    mic.click()
    recording_mic = page.locator("button.school-mic.recording")
    recording_mic.wait_for(timeout=10000)
    recording_box = recording_mic.bounding_box()
    assert recording_box is not None
    assert recording_box["x"] == pytest.approx(idle_box["x"])
    assert recording_box["y"] == pytest.approx(idle_box["y"])
    assert recording_box["width"] == pytest.approx(idle_box["width"])
    assert recording_box["height"] == pytest.approx(idle_box["height"])
    page.wait_for_timeout(2500)  # let the fake mic produce audio
    recording_mic.click()
    page.get_by_text("Transcription failed", exact=False).wait_for(timeout=30000)
    assert page.get_by_text("not a valid WAV", exact=False).count() == 0
    assert page.locator("[data-testid=stChatMessage]").count() == 0  # nothing sent as a chat turn
    ctx.close()


@pytest.mark.skipif(
    os.environ.get("E2E_REAL_STT") != "1", reason="opt-in: E2E_REAL_STT=1 uses the real speech model"
)
def test_spoken_sentence_appears_in_the_chat_box_for_review(
    playwright_instance: Any, app_url: str
) -> None:  # VOICE: real speech -> in-box mic -> real transcription -> text in the box, not sent
    clip = Path(__file__).parent / "fixtures" / "pending_fees_8a.wav"
    b = playwright_instance.chromium.launch(
        args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
              f"--use-file-for-fake-audio-capture={clip}%noloop"]
    )  # fmt: skip
    ctx = b.new_context(permissions=["microphone"])
    page = ctx.new_page()
    login(page, app_url, "SCHOOL_ADMIN")
    page.locator("[data-testid=stSidebar]").get_by_text("Chat").first.click()
    mic = page.locator("[data-testid=stChatInput] button.school-mic")
    mic.wait_for(timeout=30000)
    mic.click()
    page.locator("button.school-mic.recording").wait_for(timeout=10000)
    page.wait_for_timeout(6500)  # the clip is ~5 s long, then silence
    page.locator("button.school-mic.recording").click()
    box = page.locator("[data-testid=stChatInput] textarea")
    page.wait_for_function(
        "document.querySelector('[data-testid=stChatInput] textarea').value.length > 0", timeout=60000
    )
    heard = box.input_value().lower()
    print("HEARD:", heard)
    for word in ("students", "class", "8a", "pending fees", "above"):
        assert word in heard, heard
    assert "10,000" in heard or "10000" in heard or "ten thousand" in heard, heard
    assert page.locator("[data-testid=stChatMessage]").count() == 0  # review first: nothing was sent
    page.locator("button.school-mic.idle").wait_for(timeout=5000)
    ctx.close()
    b.close()


def test_microphone_is_allowed_through_the_proxy_but_camera_is_not(
    mic_browser: Any, proxy_url: str
) -> None:  # VOICE: the old `microphone=()` policy would make getUserMedia fail here
    ctx = mic_browser.new_context(permissions=["microphone", "camera"])
    page = ctx.new_page()
    page.goto(proxy_url)
    page.get_by_role("button", name="Sign in").wait_for(timeout=30000)
    probe = """async (kind) => {
        try {
            const s = await navigator.mediaDevices.getUserMedia({[kind]: true});
            s.getTracks().forEach(t => t.stop());
            return "allowed";
        } catch (e) { return e.name; }
    }"""
    assert page.evaluate(probe, "audio") == "allowed"
    assert page.evaluate(probe, "video") == "NotAllowedError"  # camera stays blocked by policy
    ctx.close()

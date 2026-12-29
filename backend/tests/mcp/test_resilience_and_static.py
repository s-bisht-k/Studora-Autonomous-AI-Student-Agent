"""MCP-03, 07, 08: static guards, safe structured errors, timeouts/retries, connection reuse."""

from __future__ import annotations

import ast
import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from app.mcp_server.backend_client import BackendClient
from app.mcp_server.errors import ToolFailure
from app.mcp_server.gateway import McpGateway
from app.mcp_server.server import FORBIDDEN_NAMES, _token

from tests.mcp.conftest import Env

PKG = Path(__file__).resolve().parents[2] / "app" / "mcp_server"
FORBIDDEN_IMPORT_ROOTS = (
    "app.db",
    "app.models",
    "app.repositories",
    "sqlalchemy",
    "asyncpg",
    "psycopg",
)
FORBIDDEN_MODULES = {
    "subprocess",
    "socket",
    "ctypes",
    "pickle",
    "shutil",
    "urllib",
    "requests",
    "ftplib",
    "telnetlib",
}
TOKEN = "t" * 40


# ------------------------------------------------------------------ MCP-03
def _py_files() -> list[Path]:
    files = sorted(PKG.rglob("*.py"))
    assert len(files) >= 8
    return files


def test_mcp_package_has_no_database_or_dangerous_imports() -> None:
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for m in mods:
                assert not m.startswith(FORBIDDEN_IMPORT_ROOTS), f"{path.name} imports {m} (INV-4)"
                assert m.split(".")[0] not in FORBIDDEN_MODULES, f"{path.name} imports {m} (INV-1)"


def test_mcp_package_has_no_shell_eval_or_file_access() -> None:
    banned_calls = {"eval", "exec", "compile", "__import__", "open", "system", "popen"}
    for path in _py_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name):
                    assert fn.id not in banned_calls, f"{path.name}: call to {fn.id}()"
                elif isinstance(fn, ast.Attribute):  # re.compile is fine; process spawning is not
                    assert fn.attr not in {"system", "popen", "Popen", "spawn"}, path.name


def test_no_forbidden_tool_names_anywhere_in_the_package() -> None:
    from app.mcp_server.tools import TOOLS

    registered = {t.name for t in TOOLS}
    assert not registered & set(FORBIDDEN_NAMES)
    assert not any(
        any(bad in n for bad in ("sql", "shell", "fetch", "file", "exec")) for n in registered
    )


def test_import_linter_contract_names_the_mcp_package() -> None:
    cfg = (PKG.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'source_modules = ["app.mcp_server"]' in cfg and "INV-4" in cfg


# ------------------------------------------------------------------ token sources
def _ctx(headers: dict[str, str] | None = None, meta: dict[str, Any] | None = None) -> Any:
    request = (
        SimpleNamespace(headers={k.lower(): v for k, v in (headers or {}).items()})
        if headers is not None
        else None
    )
    return SimpleNamespace(request=request, meta=meta)


def test_token_comes_from_the_authorization_header_or_request_meta_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MCP_ACCESS_TOKEN", raising=False)
    assert _token(_ctx({"Authorization": f"Bearer {TOKEN}"})) == TOKEN
    assert _token(_ctx(meta={"bearer_token": TOKEN})) == TOKEN
    for bad in (
        _ctx({}),
        _ctx({"Authorization": "Basic abc"}),
        _ctx(meta={"bearer_token": "short"}),
        _ctx(meta={"user_id": "1"}),
    ):
        with pytest.raises(ToolFailure) as exc:
            _token(bad)
        assert exc.value.code == "UNAUTHENTICATED"
    monkeypatch.setenv("MCP_ACCESS_TOKEN", TOKEN)  # stdio only: no HTTP request object
    assert _token(_ctx(meta={})) == TOKEN
    with pytest.raises(ToolFailure):
        _token(_ctx({}))  # an HTTP request without a header never falls back to the env token


# ------------------------------------------------------------------ MCP-07 / MCP-08 with a scripted backend
def _backend(handler: Any, timeout: float = 10.0) -> BackendClient:
    return BackendClient(transport=httpx.MockTransport(handler), timeout_seconds=timeout)


def _me(
    role: str = "SUPER_ADMIN",
    perms: tuple[str, ...] = (
        "CLASS_READ",
        "STUDENT_READ",
        "INVOICE_READ",
        "ATTENDANCE_WRITE",
        "PAYMENT_RECORD",
    ),
) -> httpx.Response:
    return httpx.Response(
        200, json={"role": role, "permissions": list(perms), "mfa_pending": False}
    )


async def _run(
    handler: Any, tool: str, args: dict[str, Any], limit_s: float = 10.0
) -> dict[str, Any]:
    backend = _backend(handler, limit_s)
    gw = McpGateway(backend)
    await gw.start()
    try:
        return await gw.call_tool(tool, args, TOKEN)
    finally:
        await gw.stop()
        await backend.aclose()


async def test_backend_500_with_internal_detail_never_reaches_the_model() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/me"):
            return _me()
        return httpx.Response(
            500,
            json={
                "error": {
                    "code": "INTERNAL",
                    "message": "psycopg: relation users at C:\\secret\\db.py password=hunter2",
                }
            },
        )

    r = await _run(handler, "list_classes", {})
    assert r["ok"] is False and r["error"]["code"] == "BACKEND_ERROR"
    blob = json.dumps(r)
    for leak in ("psycopg", "secret", "hunter2", "relation users", "C:\\"):
        assert leak not in blob
    assert r["error"]["correlation_id"]


async def test_non_json_and_garbage_backend_replies_are_contained() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/me"):
            return _me()
        return httpx.Response(
            502, text="<html>Traceback (most recent call last): File '/app/x.py'</html>"
        )

    r = await _run(handler, "list_classes", {})
    assert r["ok"] is False and r["error"]["retryable"] is True
    assert "Traceback" not in json.dumps(r)


async def test_unexpected_exception_in_a_tool_becomes_a_generic_internal_error() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/me"):
            return _me()
        return httpx.Response(200, json={"unexpected": "shape"})  # tool expects a list of classes

    r = await _run(handler, "search_students", {})
    assert r["ok"] is False and r["error"]["code"] == "INTERNAL_ERROR"
    assert "KeyError" not in json.dumps(r) and "Traceback" not in json.dumps(r)


async def test_expired_token_maps_to_a_clean_unauthenticated_error() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"code": "INVALID_TOKEN", "message": "jwt expired at 12:00 key=abc"}},
        )

    r = await _run(handler, "list_classes", {})
    assert r["error"]["code"] == "UNAUTHENTICATED" and "jwt" not in json.dumps(r)


async def test_query_timeout_503_is_reported_as_retryable_with_a_hint() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/me"):
            return _me(perms=("FIND_STUDENTS_ATTENDANCE",))
        return httpx.Response(
            503,
            json={
                "error": {
                    "code": "QUERY_TIMEOUT",
                    "message": "The request took too long. Please try a narrower search.",
                }
            },
        )

    r = await _run(handler, "find_students", {"attendance_below": 50})
    assert r["error"]["code"] == "QUERY_TIMEOUT" and r["error"]["retryable"] is True


# ------------------------------------------------------------------ MCP-08 timeouts, retries, reuse
async def test_slow_backend_hits_the_timeout_and_is_retried_once_for_gets() -> None:
    calls: list[str] = []

    async def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/me"):
            return _me()
        calls.append(req.url.path)
        await asyncio.sleep(2)
        return httpx.Response(200, json=[])

    t0 = time.perf_counter()
    r = await _run(handler, "list_classes", {}, limit_s=0.2)
    elapsed = time.perf_counter() - t0
    assert (
        r["ok"] is False
        and r["error"]["code"] == "BACKEND_TIMEOUT"
        and r["error"]["retryable"] is True
    )
    assert len(calls) == 2, "a GET is retried exactly once"
    assert elapsed < 1.5, f"timeouts were not enforced ({elapsed:.2f}s)"


async def test_writes_are_never_retried() -> None:
    posts: list[str] = []

    async def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/me"):
            return _me()
        if req.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "11111111-1111-1111-1111-111111111111",
                        "grade": "8",
                        "section": "A",
                        "display_name": "8A",
                    }
                ],
            )
        posts.append(req.url.path)
        raise httpx.ReadTimeout("slow", request=req)

    r = await _run(handler, "prepare_mark_attendance", {"class": "8A", "date": "2026-12-18"})
    assert r["ok"] is False and r["error"]["code"] == "BACKEND_TIMEOUT"
    assert len(posts) == 1, "prepare (POST) must not be retried"


async def test_one_session_serves_many_calls_and_nothing_is_spawned(env: Env) -> None:
    tok = await env.token("SUPER_ADMIN")
    gw = env.gateway
    assert gw.sessions_opened == 1
    t0 = time.perf_counter()
    results = await asyncio.gather(*(gw.call_tool("list_classes", {}, tok) for _ in range(30)))
    elapsed = time.perf_counter() - t0
    assert all(r["ok"] for r in results)
    assert gw.sessions_opened == 1, "a new MCP session was opened per call"
    assert elapsed < 10  # 30 concurrent calls over one connection
    # the same gateway keeps different identities apart under concurrency
    admin_n, teacher_n = await asyncio.gather(
        gw.call_tool("list_classes", {}, tok),
        gw.call_tool("list_classes", {}, await env.token("TEACHER")),
    )
    assert admin_n["counts"]["classes"] > teacher_n["counts"]["classes"]


async def test_concurrent_calls_with_different_tokens_never_mix_identities(env: Env) -> None:
    tokens = {
        r: await env.token(r) for r in ("SUPER_ADMIN", "TEACHER", "ACCOUNTANT", "SCHOOL_ADMIN")
    }
    jobs = [(r, t) for r, t in tokens.items() for _ in range(8)]
    outs = await asyncio.gather(*(env.gateway.list_tools(t) for _, t in jobs))
    from tests.mcp.test_tools import VISIBLE

    for (role, _), tools in zip(jobs, outs, strict=True):
        assert {x["name"] for x in tools} == VISIBLE[role], role


async def test_gateway_start_stop_may_happen_in_different_tasks(env: Env) -> None:
    backend = BackendClient(transport=env.recorder)
    gw = McpGateway(backend)
    await asyncio.create_task(gw.start())
    assert (await gw.call_tool("list_classes", {}, await env.token("SUPER_ADMIN")))["ok"]
    await asyncio.create_task(gw.stop())
    with pytest.raises(RuntimeError):
        await gw.call_tool("list_classes", {}, TOKEN)
    await backend.aclose()

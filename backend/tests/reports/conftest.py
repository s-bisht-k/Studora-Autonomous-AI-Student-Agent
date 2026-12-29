"""Report test harness: real app + lifespan over httpx, private temp storage, token cache."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.main import create_app
from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook

from tests.api_helpers import SEED_USERS
from tests.conftest import FAST_AUTH, SEED_PASSWORD, make_settings

_TOKENS: dict[
    str, tuple[str, float]
] = {}  # one login per role (argon2 is slow), refreshed before the access token expires
TOKEN_MAX_AGE_S = 240.0


@dataclass
class RepEnv:
    app: Any
    http: httpx.AsyncClient
    db_url: str
    store_dir: Path
    settings: Any
    tokens: dict[str, str] = field(default_factory=dict)

    async def token(self, role: str) -> str:
        cached = _TOKENS.get(role)
        if cached is None or time.monotonic() - cached[1] > TOKEN_MAX_AGE_S:
            r = await self.http.post(
                "/api/v1/auth/login", json={"email": SEED_USERS[role], "password": SEED_PASSWORD}
            )
            assert r.status_code == 200, r.text
            _TOKENS[role] = (r.json()["access_token"], time.monotonic())
        return _TOKENS[role][0]

    async def call(self, role: str, method: str, path: str, **kw: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self.token(role)}", "X-CSRF-Protection": "1"}
        return await self.http.request(method, f"/api/v1{path}", headers=headers, **kw)

    async def make(self, role: str, spec: dict[str, Any]) -> dict[str, Any]:
        r = await self.call(role, "POST", "/reports", json={"spec": spec})
        assert r.status_code in (200, 202), r.text
        return dict(r.json())

    async def download(self, role: str, report_id: str) -> bytes:
        r = await self.call(role, "GET", f"/reports/{report_id}/download")
        assert r.status_code == 200, r.text
        return r.content

    async def sheet(
        self, role: str, spec: dict[str, Any]
    ) -> tuple[dict[str, Any], list[list[Any]], Workbook]:
        """Create (sync), download and open: returns (status, details rows without header, workbook)."""
        out = await self.make(role, spec)
        assert out["status"] == "COMPLETED", out
        data = await self.download(role, out["report_id"])
        path = self.store_dir.parent / f"{out['report_id']}.xlsx"
        path.write_bytes(data)
        wb = load_workbook(path)
        rows = [[c.value for c in row] for row in wb["Details"].iter_rows()]
        return out, rows[1:], wb


EnvFactory = Callable[..., Any]


@pytest.fixture
async def make_renv(mutable_db_url: str, tmp_path: Path) -> AsyncIterator[EnvFactory]:
    stack: list[Any] = []

    async def build(**overrides: Any) -> RepEnv:
        store = tmp_path / f"store{len(stack)}"
        cfg = make_settings(
            DATABASE_URL=mutable_db_url, LLM_PROVIDER="fake", REPORT_STORAGE_DIR=str(store),
            RATE_LIMIT_EXPENSIVE="10000/minute", **{"REPORT_DEDUPE_MINUTES": 0, **FAST_AUTH, **overrides},
        )  # fmt: skip
        app = create_app(cfg)
        cm = app.router.lifespan_context(app)
        await cm.__aenter__()
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        stack.append((cm, http))
        return RepEnv(app, http, mutable_db_url, store, cfg)

    yield build
    for cm, http in reversed(stack):
        await http.aclose()
        await cm.__aexit__(None, None, None)


def dump(obj: Any) -> str:
    return json.dumps(obj, default=str)

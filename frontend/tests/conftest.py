"""E2E harness: the real backend (uvicorn subprocess) on a throwaway copy of the seeded database."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
PY = BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
DB_CONTAINER = os.environ.get("E2E_DB_CONTAINER", "schoolmanagement-db-1")
E2E_DB = os.environ.get("E2E_DB_NAME", f"fe_e2e_{os.getpid()}")  # unique per run, so parallel runs never clash
SEED_TODAY = "2026-12-19"
PASSWORD = "test-only-seed-password"
USERS = {
    "SUPER_ADMIN": "super1@school.test",
    "SCHOOL_ADMIN": "admin1@school.test",
    "ACCOUNTANT": "accountant1@school.test",
    "TEACHER": "teacher1@school.test",
}


def _psql(sql: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "exec", DB_CONTAINER, "psql", "-U", "app", "-d", "postgres", "-c", sql],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


def e2e_sql(sql: str) -> None:
    """Run one statement on the throwaway e2e database (test setup only)."""
    out = subprocess.run(
        ["docker", "exec", DB_CONTAINER, "psql", "-U", "app", "-d", E2E_DB, "-c", sql],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert out.returncode == 0, out.stderr


def _real_llm_env() -> dict[str, str]:
    """Only the model settings from the repo's .env (never printed), for the opt-in real-speech test."""
    wanted = {"GEMINI_API_KEY", "LLM_MODEL_FAST", "LLM_MODEL_STRONG", "GOOGLE_CLOUD_PROJECT",
              "GOOGLE_CLOUD_LOCATION", "LLM_THINKING_LEVEL"}  # fmt: skip
    out = {"LLM_PROVIDER": "gemini"}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        key, sep, val = line.partition("=")
        if sep and key.strip() in wanted:
            out[key.strip()] = val.strip().strip("\"'")
    return out


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def backend_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    if not PY.exists():
        pytest.skip("backend virtualenv not found")
    probe = _psql("SELECT 1")
    if probe.returncode != 0:
        pytest.skip("Postgres container not reachable (docker exec failed)")
    _psql(f"DROP DATABASE IF EXISTS {E2E_DB}")
    made = _psql(f"CREATE DATABASE {E2E_DB}")
    if made.returncode != 0:
        pytest.skip(f"could not create the e2e database: {made.stderr.strip()[:200]}")
    migrate_env = {**os.environ, "ENVIRONMENT": "test", "APP_SECRET_KEY": "test-secret-not-for-production-0123456789",
                   "DATABASE_URL": f"postgresql+asyncpg://app:change-me@localhost:15432/{E2E_DB}"}  # fmt: skip
    up = subprocess.run(
        [str(PY), "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=migrate_env,
        capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip
    if up.returncode != 0:
        pytest.skip(f"could not migrate the e2e database: {up.stderr.strip()[-200:]}")
    seed = subprocess.run(
        [str(PY), "-m", "scripts.seed", "--profile", "dev", "--today", SEED_TODAY], cwd=BACKEND,
        env={**migrate_env, "SEED_PASSWORD": PASSWORD}, capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    if seed.returncode != 0:
        pytest.skip(
            f"could not seed the e2e database: {(seed.stderr + seed.stdout).strip()[-200:]}"
        )
    port = _free_port()
    store = tmp_path_factory.mktemp("reports")
    env = {
        **os.environ,
        "ENVIRONMENT": "test", "APP_SECRET_KEY": "test-secret-not-for-production-0123456789",
        "DATABASE_URL": f"postgresql+asyncpg://app:change-me@localhost:15432/{E2E_DB}",
        "COOKIE_SECURE": "false", "ARGON2_TIME_COST": "1", "ARGON2_MEMORY_KIB": "1024",
        "ARGON2_PARALLELISM": "1", "RATE_LIMIT_LOGIN": "1000/minute", "LOGIN_IP_LIMIT_PER_MINUTE": "10000",
        "RATE_LIMIT_EXPENSIVE": "10000/minute", "ACTOR_CACHE_SECONDS": "0", "LLM_PROVIDER": "fake",
        "REPORT_STORAGE_DIR": str(store), "REPORT_DEDUPE_MINUTES": "0",
    }  # fmt: skip
    if os.environ.get("E2E_REAL_STT") == "1":  # opt-in: use the real speech model from the repo .env
        env.update(_real_llm_env())
    proc = subprocess.Popen(
        [str(PY), "-m", "uvicorn", "app.main:create_app", "--factory", "--port", str(port), "--log-level", "warning"],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(90):
            try:
                if httpx.get(f"{url}/healthz", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        else:
            pytest.fail("backend did not start")
        os.environ["API_BASE_URL"] = url
        yield url
    finally:
        proc.terminate()  # only the process this fixture started
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        _psql(f"DROP DATABASE IF EXISTS {E2E_DB}")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "e2e: needs the real backend and Postgres")


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

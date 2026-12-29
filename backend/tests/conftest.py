from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

BACKEND = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://app:change-me@localhost:15432/school"
)
SEED_TODAY = "2026-12-19"
SEED_PASSWORD = "test-only-seed-password"


def make_settings(**overrides: Any) -> Settings:
    """Settings for tests: explicit values, never the developer's .env file."""
    values: dict[str, Any] = {
        "ENVIRONMENT": "test",
        "APP_SECRET_KEY": "test-secret-not-for-production-0123456789",
        "DATABASE_URL": TEST_DATABASE_URL,
        "COOKIE_SECURE": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def parse_log_lines(text: str) -> list[dict[str, Any]]:
    """Parse JSON log lines from captured stdout, ignoring non-JSON noise."""
    lines = []
    for raw in text.splitlines():
        try:
            lines.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return lines


# --------------------------------------------------------------------------------------
# Throwaway databases on the compose Postgres (real Postgres, never SQLite)
# --------------------------------------------------------------------------------------


def url_for(database: str) -> str:
    """TEST_DATABASE_URL with a different database name."""
    return make_url(TEST_DATABASE_URL).set(database=database).render_as_string(hide_password=False)


def _admin(sql: str) -> None:
    dsn = url_for("postgres").replace("postgresql+asyncpg://", "postgresql://")

    async def go() -> None:
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(sql)
        finally:
            await conn.close()

    # A worker thread has its own event loop, so this also works from inside async tests.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, go()).result()


def create_database() -> str:
    name = f"school_test_{uuid.uuid4().hex[:10]}"
    _admin(f'CREATE DATABASE "{name}"')
    return name


def drop_database(name: str) -> None:
    _admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def run_module(
    module: str, *args: str, database_url: str, **extra_env: str
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m <module>`` from backend/ against a database."""
    env = {**os.environ, "DATABASE_URL": database_url, **extra_env}
    return subprocess.run(  # noqa: S603 - fixed arguments, test-controlled values only
        [sys.executable, "-m", module, *args],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def alembic(*args: str, database_url: str) -> subprocess.CompletedProcess[str]:
    return run_module("alembic", *args, database_url=database_url)


@pytest.fixture(scope="session")
def migrated_db_url() -> Iterator[str]:
    """One empty database with migrations applied, shared (read-mostly) by the session."""
    name = create_database()
    url = url_for(name)
    result = alembic("upgrade", "head", database_url=url)
    assert result.returncode == 0, result.stderr
    yield url
    drop_database(name)


@pytest.fixture
def empty_db_url() -> Iterator[str]:
    """A brand-new database with nothing in it."""
    name = create_database()
    yield url_for(name)
    drop_database(name)


def _seeded_database() -> tuple[str, str]:
    name = create_database()
    url = url_for(name)
    assert alembic("upgrade", "head", database_url=url).returncode == 0
    result = run_module(
        "scripts.seed",
        "--profile",
        "dev",
        "--today",
        SEED_TODAY,
        database_url=url,
        SEED_PASSWORD=SEED_PASSWORD,
        ENVIRONMENT="test",
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return name, url


@pytest.fixture(scope="session")
def seeded_db_url() -> Iterator[str]:
    """Migrated database with the dev seed (fixed 'today'). Treat as read-only."""
    name, url = _seeded_database()
    yield url
    drop_database(name)


@pytest.fixture(scope="session")
def mutable_db_url() -> Iterator[str]:
    """A second, identical seeded database for tests that create users, log in, write audit rows.

    Kept apart from ``seeded_db_url`` so the seed tests keep seeing the pristine seed.
    """
    name, url = _seeded_database()
    yield url
    drop_database(name)


@pytest.fixture
async def conn(migrated_db_url: str) -> AsyncIterator[AsyncConnection]:
    """A connection inside a transaction that is always rolled back."""
    engine = create_async_engine(migrated_db_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            yield connection
        finally:
            await transaction.rollback()
    await engine.dispose()


@pytest.fixture
async def session(conn: AsyncConnection) -> AsyncIterator[AsyncSession]:
    """ORM session joined to the rolled-back transaction of ``conn``."""
    async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as s:
        yield s


@pytest.fixture
def client(migrated_db_url: str) -> Iterator[TestClient]:
    with TestClient(
        create_app(make_settings(DATABASE_URL=migrated_db_url)), raise_server_exceptions=False
    ) as c:
        yield c


# --------------------------------------------------------------------------------------
# API client against the seeded database (Phase 3+)
# --------------------------------------------------------------------------------------

# Cheap Argon2 and generous limits so functional tests are fast; limits/lockout have own tests.
FAST_AUTH: dict[str, Any] = {
    "ARGON2_TIME_COST": 1,
    "ARGON2_MEMORY_KIB": 1024,
    "ARGON2_PARALLELISM": 1,
    "RATE_LIMIT_LOGIN": "1000/minute",
    "LOGIN_IP_LIMIT_PER_MINUTE": 10_000,
    "ACTOR_CACHE_SECONDS": 0,
}


@pytest.fixture
def api_factory(mutable_db_url: str) -> Iterator[Any]:
    """Build TestClients (fresh app state each) against the seeded database."""
    clients: list[TestClient] = []

    def make(**overrides: Any) -> TestClient:
        cfg = make_settings(DATABASE_URL=mutable_db_url, **{**FAST_AUTH, **overrides})
        client = TestClient(create_app(cfg), raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def api(api_factory: Any) -> TestClient:
    client: TestClient = api_factory()
    return client

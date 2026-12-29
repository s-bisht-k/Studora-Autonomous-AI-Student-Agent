from __future__ import annotations

import pytest
from app.db.session import create_engine, create_session_factory
from sqlalchemy import text

from tests.conftest import make_settings

pytestmark = pytest.mark.integration


async def test_session_runs_query_and_applies_statement_timeout() -> None:
    engine = create_engine(make_settings(DB_STATEMENT_TIMEOUT_MS=1234))
    try:
        async with create_session_factory(engine)() as session:
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1
            shown = (await session.execute(text("SHOW statement_timeout"))).scalar_one()
        assert shown == "1234ms" or shown == "1.234s"
    finally:
        await engine.dispose()

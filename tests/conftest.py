from __future__ import annotations

import pytest

from dopamine.db.manager import DatabaseManager


@pytest.fixture
async def temp_db(tmp_path):
    db_path = str(tmp_path / "test_dopamine.db")
    db = DatabaseManager(db_path=db_path)
    await db.connect()
    await db.ensure_schema()
    yield db
    await db.close()

from __future__ import annotations

import asyncio

import pytest

from dopamine.db.manager import DatabaseManager
from dopamine.services.data_handlers import (
    delete_usage_guild,
    delete_usage_user,
    export_usage_guild,
    export_usage_user,
)


@pytest.mark.asyncio
async def test_database_execution(temp_db):
    await temp_db.execute(
        "INSERT INTO user_notes (user_id, note_name, note_content) VALUES (?, ?, ?)",
        (12345, "test_note", "Hello Dopamine"),
    )
    rows = await temp_db.execute(
        "SELECT note_content FROM user_notes WHERE user_id = ? AND note_name = ?",
        (12345, "test_note"),
    )
    assert len(rows) == 1
    assert rows[0]["note_content"] == "Hello Dopamine"


@pytest.mark.asyncio
async def test_database_edge_cases(temp_db):
    # Test executemany
    sql = "INSERT INTO user_notes (user_id, note_name, note_content) VALUES (?, ?, ?)"
    params_seq = [
        (111, "note1", "content1"),
        (222, "note2", "content2"),
    ]
    rowcount = await temp_db.executemany(sql, params_seq)
    assert rowcount >= 0

    # Test commit
    await temp_db.commit()

    # Test acquire_db async context manager
    async with temp_db.acquire_db() as proxy:
        res = await proxy.execute(
            "SELECT user_id FROM user_notes WHERE user_id IN (?, ?)", (111, 222)
        )
        assert len(res) == 2
        await proxy.executemany(sql, [(333, "note3", "content3")])
        await proxy.commit()

    # Test schema idempotency
    await temp_db.ensure_schema()


@pytest.mark.asyncio
async def test_database_sync_and_lifecycle(tmp_path):
    db_path = str(tmp_path / "sync_test.db")
    db_mgr = DatabaseManager(
        db_path=db_path, sync_url="dopamine://is-the-best-discord-bot", auth_token="dummy-token"
    )

    # Connect
    await db_mgr.connect()
    # Already connected early return
    await db_mgr.connect()

    # Mock conn pull and push
    db_mgr.conn.pull = lambda: True
    db_mgr.conn.push = lambda: None

    assert await db_mgr.pull() is True
    await db_mgr.push()

    # Test periodic sync cancellation
    sync_task = asyncio.create_task(db_mgr.start_periodic_sync(interval=0.01))
    await asyncio.sleep(0.05)
    sync_task.cancel()
    try:
        await sync_task
    except asyncio.CancelledError:
        pass

    # Close
    await db_mgr.close()
    assert db_mgr.conn is None


@pytest.mark.asyncio
async def test_data_handlers_usage(temp_db):
    await temp_db.execute(
        "INSERT INTO usage_daily (date, user_id, guild_id, feature_id, command_name, count) VALUES (?, ?, ?, ?, ?, ?)",
        ("2023-01-01", 123, None, "notes", "note", 2),
    )
    await temp_db.execute(
        "INSERT INTO usage_daily (date, user_id, guild_id, feature_id, command_name, count) VALUES (?, ?, ?, ?, ?, ?)",
        ("2023-01-01", 123, 999, "moderation", "ban", 1),
    )

    chunk_all = await export_usage_user(temp_db, 123, None)
    assert len(chunk_all.global_data.get("records", [])) == 1
    assert len(chunk_all.guild_data.get(999, {}).get("records", [])) == 1

    chunk_filtered = await export_usage_user(temp_db, 123, [999])
    assert len(chunk_filtered.guild_data.get(999, {}).get("records", [])) == 1

    chunk_empty = await export_usage_user(temp_db, 123, [])
    assert len(chunk_empty.guild_data) == 0

    g_chunk = await export_usage_guild(temp_db, 999)
    assert len(g_chunk.guild_data[999]["records"]) == 1

    del_g = await delete_usage_guild(temp_db, 999)
    assert del_g.deleted is True
    assert del_g.rows_affected == 1

    del_u = await delete_usage_user(temp_db, 123, None)
    assert del_u.deleted is True
    assert del_u.rows_affected == 1

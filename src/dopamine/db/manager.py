from __future__ import annotations

import asyncio
import logging
import os
import random
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger("discord")

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


class AsyncConnectionProxy:
    """Lightweight proxy yielding database operations within context blocks without holding locks."""

    def __init__(self, db_manager: DatabaseManager, conn: Any, in_transaction: bool = False):
        self.db_manager = db_manager
        self.conn = conn
        self.in_transaction = in_transaction

    async def execute(self, sql: str, params: tuple = ()) -> Any:
        return await self.db_manager._execute_on_conn(
            self.conn, sql, params, is_write=None, in_transaction=self.in_transaction
        )

    async def executemany(self, sql: str, seq_of_params: list) -> int:
        return await self.db_manager._execmany_on_conn(
            self.conn, sql, seq_of_params, in_transaction=self.in_transaction
        )

    async def commit(self):
        await asyncio.to_thread(self.conn.commit)


class DatabaseManager:
    def __init__(
        self,
        db_path: str,
        sync_url: str | None = None,
        auth_token: str | None = None,
        pool_size: int = 5,
        bulk_concurrency: int = 1,
    ):
        self.db_path = db_path
        self.sync_url = sync_url if (sync_url and auth_token) else None
        self.auth_token = auth_token if self.sync_url else None
        self.pool_size = pool_size
        self._pool: asyncio.Queue | None = None
        self._ready = asyncio.Event()
        self._lock = asyncio.Lock()
        self._schema_lock = asyncio.Lock()
        self._write_semaphore = asyncio.Semaphore(pool_size)
        self._bulk_semaphore = asyncio.Semaphore(bulk_concurrency)
        self.conflict_count = 0

    def _open_conn(self):
        import turso.lib_sync

        if (
            self.sync_url
            and self.auth_token
            and any(self.sync_url.startswith(s) for s in ("turso://", "http://", "https://"))
        ):
            try:
                return turso.lib_sync.connect_sync(
                    self.db_path,
                    remote_url=self.sync_url,
                    auth_token=self.auth_token,
                )
            except Exception as exc:
                logger.warning(
                    "Failed to connect to remote sync URL (%s), falling back to local SQLite execution: %s",
                    self.sync_url,
                    exc,
                )
        return turso.connect(self.db_path)

    async def connect(self):
        if self._pool is not None:
            return

        db_dir = os.path.dirname(self.db_path)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, exist_ok=True)
            logger.info("Created missing database directory: %s", db_dir)

        logger.info(
            "Connecting to database at %s with sync_url=%s (pool_size=%d)",
            self.db_path,
            self.sync_url,
            self.pool_size,
        )

        async with self._lock:
            if self._pool is not None:
                return

            self._pool = asyncio.Queue()

            def _init_one_conn():
                conn = self._open_conn()
                cursor = conn.cursor()
                res = cursor.execute("PRAGMA journal_mode = mvcc;").fetchall()
                mode = (
                    res[0]["journal_mode"]
                    if res and isinstance(res[0], dict)
                    else (res[0][0] if res else "")
                )
                if str(mode).lower() != "mvcc":
                    logger.warning("Failed to enable MVCC journal mode, got: %s", mode)
                cursor.execute("PRAGMA foreign_keys = ON;")
                conn.commit()
                cursor.close()
                return conn

            for _ in range(self.pool_size):
                conn = await asyncio.to_thread(_init_one_conn)
                await self._pool.put(conn)

            # Pull remote changes using a pooled connection
            try:
                conn = await asyncio.wait_for(self._pool.get(), timeout=2.0)
                try:
                    await self._pull_conn(conn)
                finally:
                    await self._pool.put(conn)
            except Exception as exc:
                logger.warning("Initial database pull skipped or failed: %s", exc)

        await self.ensure_schema()

    async def _pull_conn(self, conn) -> bool:
        if self.sync_url and hasattr(conn, "pull"):
            try:
                return await asyncio.wait_for(asyncio.to_thread(conn.pull), timeout=10.0)
            except Exception as exc:
                logger.warning("Database pull failed: %s", exc)
        return False

    async def _push_conn(self, conn):
        if self.sync_url and hasattr(conn, "push"):
            try:
                await asyncio.wait_for(asyncio.to_thread(conn.push), timeout=10.0)
            except Exception as exc:
                logger.warning("Database push failed: %s", exc)

    async def execute_schema(self, sql: str) -> None:
        """Execute DDL schema script safely without BEGIN CONCURRENT."""
        async with self._schema_lock:

            def _exec_schema():
                conn = self._open_conn()
                cursor = None
                try:
                    cursor = conn.cursor()
                    try:
                        cursor.execute("PRAGMA journal_mode = mvcc;")
                    except Exception:
                        pass

                    if hasattr(conn, "executescript"):
                        conn.executescript(sql)
                    elif cursor and hasattr(cursor, "executescript"):
                        cursor.executescript(sql)
                    else:
                        statements = [s.strip() for s in sql.split(";") if s.strip()]
                        for stmt in statements:
                            cursor.execute(stmt)
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                finally:
                    if cursor:
                        try:
                            cursor.close()
                        except Exception:
                            pass
                    try:
                        conn.close()
                    except Exception:
                        pass

            await asyncio.to_thread(_exec_schema)

            # Re-assert MVCC on pool connections safely without replacing the Queue instance
            async with self._lock:
                if self._pool is not None:
                    conns = []
                    while not self._pool.empty():
                        try:
                            conns.append(self._pool.get_nowait())
                        except Exception:
                            break
                    for c in conns:
                        try:
                            await asyncio.to_thread(c.close)
                        except Exception:
                            pass

                    for _ in range(self.pool_size):

                        def _init_one():
                            conn = self._open_conn()
                            cursor = conn.cursor()
                            try:
                                cursor.execute("PRAGMA journal_mode = mvcc;")
                                cursor.execute("PRAGMA foreign_keys = ON;")
                                conn.commit()
                            finally:
                                cursor.close()
                            return conn

                        conn = await asyncio.to_thread(_init_one)
                        await self._pool.put(conn)

    async def ensure_schema(self):
        """Ensure database schema is initialised from schema.sql."""
        sql = await asyncio.to_thread(SCHEMA_PATH.read_text, encoding="utf-8")
        await self.execute_schema(sql)
        await self.push()
        self._ready.set()

    async def wait_ready(self):
        """Ensure database schema setup completes before executing queries."""
        await self._ready.wait()

    def _dict_factory(self, cursor, row) -> dict[str, Any]:
        """Convert tuple SQL result rows into dictionary maps."""
        return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}

    async def _execute_on_conn(
        self,
        conn,
        sql: str,
        params: tuple = (),
        is_write: bool | None = None,
        in_transaction: bool = False,
    ) -> Any:
        if is_write is None:
            is_write = sql.strip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))

        def _exec():
            cursor = conn.cursor()
            if is_write and not in_transaction:
                try:
                    cursor.execute("BEGIN CONCURRENT;")
                except Exception as exc:
                    err_str = str(exc).lower()
                    if "mvcc" in err_str or "not supported" in err_str:
                        logger.error(
                            "BEGIN CONCURRENT failed due to unsupported MVCC configuration: %s", exc
                        )
                        raise
                    logger.warning("BEGIN CONCURRENT failed: %s", exc)
                    raise

            try:
                cursor.execute(sql, params)
                if cursor.description:
                    rows = cursor.fetchall()
                    cols = [col[0] for col in cursor.description]
                    res = [{cols[idx]: val for idx, val in enumerate(row)} for row in rows]
                    cursor.close()
                    return res

                if not in_transaction:
                    conn.commit()
                rowcount = cursor.rowcount
                cursor.close()
                return rowcount
            except Exception:
                if is_write or in_transaction:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                cursor.close()
                raise

        return await asyncio.to_thread(_exec)

    async def _execmany_on_conn(
        self, conn, sql: str, seq_of_params: list, in_transaction: bool = False
    ) -> int:
        def _execmany():
            cursor = conn.cursor()
            if not in_transaction:
                try:
                    cursor.execute("BEGIN CONCURRENT;")
                except Exception as exc:
                    err_str = str(exc).lower()
                    if "mvcc" in err_str or "not supported" in err_str:
                        logger.error("BEGIN CONCURRENT failed in executemany: %s", exc)
                        raise
                    logger.warning("BEGIN CONCURRENT failed in executemany: %s", exc)
                    raise

            try:
                cursor.executemany(sql, seq_of_params)
                if not in_transaction:
                    conn.commit()
                rowcount = cursor.rowcount
                cursor.close()
                return rowcount
            except Exception:
                if not in_transaction:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                cursor.close()
                raise

        return await asyncio.to_thread(_execmany)

    async def execute(self, sql: str, params: tuple = ()) -> Any:
        await self.wait_ready()
        conn = await self._pool.get()
        try:
            return await self._execute_on_conn(conn, sql, params, is_write=None)
        finally:
            await self._pool.put(conn)

    async def execute_write(self, sql: str, params: tuple = ()) -> int:
        await self.wait_ready()
        async with self._write_semaphore:
            conn = await self._pool.get()
            delay = 0.01
            try:
                for attempt in range(3):
                    try:
                        return await self._execute_on_conn(conn, sql, params, is_write=True)
                    except Exception as exc:
                        err_msg = str(exc).lower()
                        if ("conflict" in err_msg or "busy" in err_msg) and attempt < 2:
                            self.conflict_count += 1
                            logger.warning(
                                "Write-write conflict detected in execute_write (attempt %d/3), retrying: %s",
                                attempt + 1,
                                exc,
                            )
                            await asyncio.sleep(delay + random.uniform(0.01, 0.05 * (attempt + 1)))
                            delay = min(0.5, delay * 2)
                            continue
                        raise
            finally:
                await self._pool.put(conn)

    async def executemany(self, sql: str, seq_of_params: list) -> int:
        await self.wait_ready()
        async with self._bulk_semaphore:
            conn = await self._pool.get()
            delay = 0.01
            try:
                for attempt in range(3):
                    try:
                        return await self._execmany_on_conn(conn, sql, seq_of_params)
                    except Exception as exc:
                        err_msg = str(exc).lower()
                        if ("conflict" in err_msg or "busy" in err_msg) and attempt < 2:
                            self.conflict_count += 1
                            logger.warning(
                                "Write-write conflict detected in executemany (attempt %d/3), retrying: %s",
                                attempt + 1,
                                exc,
                            )
                            await asyncio.sleep(delay + random.uniform(0.01, 0.05 * (attempt + 1)))
                            delay = min(0.5, delay * 2)
                            continue
                        raise
            finally:
                await self._pool.put(conn)

    async def commit(self):
        logger.warning(
            "DatabaseManager.commit() called on pool level; prefer transaction() or connection-scoped commits."
        )
        await self.wait_ready()
        conn = await self._pool.get()
        try:
            await asyncio.to_thread(conn.commit)
        finally:
            await self._pool.put(conn)

    @asynccontextmanager
    async def transaction(self):
        """Async context manager pinning a dedicated pooled connection for an atomic transaction block."""
        await self.wait_ready()
        async with self._bulk_semaphore:
            conn = await self._pool.get()
            try:

                def _begin():
                    cursor = conn.cursor()
                    cursor.execute("BEGIN CONCURRENT;")
                    cursor.close()

                await asyncio.to_thread(_begin)

                proxy = AsyncConnectionProxy(self, conn, in_transaction=True)
                yield proxy
                await asyncio.to_thread(conn.commit)
            except Exception:
                try:
                    await asyncio.to_thread(conn.rollback)
                except Exception:
                    pass
                raise
            finally:
                await self._pool.put(conn)

    @asynccontextmanager
    async def acquire_db(self):
        """Yields an async proxy object utilizing a pooled connection."""
        await self.wait_ready()
        conn = await self._pool.get()
        try:
            yield AsyncConnectionProxy(self, conn)
        finally:
            await self._pool.put(conn)

    async def pull(self) -> bool:
        """Safely pulls remote DB changes from Turso Cloud with a non-blocking 10s network timeout."""
        if self.sync_url and self._pool:
            try:
                conn = await asyncio.wait_for(self._pool.get(), timeout=2.0)
            except TimeoutError:
                return False
            try:
                return await self._pull_conn(conn)
            finally:
                await self._pool.put(conn)
        return False

    async def push(self):
        """Safely pushes local DB commits to Turso Cloud with a non-blocking 10s network timeout."""
        if self.sync_url and self._pool:
            try:
                conn = await asyncio.wait_for(self._pool.get(), timeout=2.0)
            except TimeoutError:
                return
            try:
                await self._push_conn(conn)
            finally:
                await self._pool.put(conn)

    async def start_periodic_sync(self, interval: float = 300.0):
        """Background loop pulling remote changes and pushing local changes periodically."""
        while True:
            try:
                await asyncio.sleep(interval)
                await self.pull()
                await self.push()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Periodic sync task encountered error: %s", exc, exc_info=True)

    async def close(self):
        async with self._lock:
            pool = self._pool
            if pool is not None:
                self._pool = None
                if self.sync_url:
                    try:
                        conn = await asyncio.wait_for(pool.get(), timeout=2.0)
                        try:
                            await self._push_conn(conn)
                        finally:
                            await pool.put(conn)
                    except Exception:
                        pass

                while not pool.empty():
                    try:
                        conn = pool.get_nowait()
                        await asyncio.to_thread(conn.close)
                    except Exception:
                        pass
        self._ready.clear()

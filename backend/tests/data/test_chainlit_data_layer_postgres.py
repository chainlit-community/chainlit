"""Integration tests for ChainlitDataLayer pool resilience, against a real Postgres.

Set TEST_DATABASE_URL to a disposable database to run them. Backends are
terminated and queries are stalled, so never point it at a shared server.
"""

import asyncio
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit, urlunsplit

import asyncpg  # type: ignore
import pytest

import chainlit.data.chainlit_data_layer as cdl
from chainlit.data.chainlit_data_layer import ChainlitDataLayer

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="needs TEST_DATABASE_URL (a disposable Postgres)",
)

# A call that lands on a backend that was just terminated fails with one of
# these, depending on whether asyncpg has already noticed the closed socket.
CONNECTION_ERRORS = (
    asyncpg.exceptions.ConnectionDoesNotExistError,
    asyncpg.exceptions.InterfaceError,
    asyncpg.exceptions.InternalClientError,
    ConnectionError,
)


@asynccontextmanager
async def admin_connection():
    """A connection outside the layer's pool, used to terminate backends."""
    conn = await asyncpg.connect(TEST_DATABASE_URL)
    try:
        yield conn
    finally:
        await conn.close()


async def cancel_and_wait(*tasks: "asyncio.Future") -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class FreezableProxy:
    """TCP proxy to the test database whose traffic can be frozen.

    While frozen it stops forwarding in both directions but keeps both sockets
    open, which is what a half-dead network path looks like to a client: no
    error, no data.
    """

    def __init__(self, upstream_host: str, upstream_port: int):
        self._upstream = (upstream_host, upstream_port)
        self._running = asyncio.Event()
        self._running.set()
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        self._writers: list[asyncio.StreamWriter] = []
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    def freeze(self) -> None:
        self._running.clear()

    def thaw(self) -> None:
        self._running.set()

    async def _handle(self, reader, writer) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(*self._upstream)
        except OSError:
            writer.close()
            return
        self._writers += [writer, up_writer]
        for src, dst in ((reader, up_writer), (up_reader, writer)):
            task = asyncio.ensure_future(self._pump(src, dst))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _pump(self, src, dst) -> None:
        try:
            while data := await src.read(65536):
                await self._running.wait()
                dst.write(data)
                await dst.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            dst.close()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        await cancel_and_wait(*self._tasks)
        for writer in self._writers:
            writer.close()
        for writer in self._writers:
            try:
                await writer.wait_closed()
            except Exception:
                pass
        if self._server is not None:
            await self._server.wait_closed()


def proxied_url(port: int) -> str:
    parts = urlsplit(TEST_DATABASE_URL)
    userinfo = parts.netloc.rpartition("@")[0]
    netloc = f"{userinfo}@127.0.0.1:{port}" if userinfo else f"127.0.0.1:{port}"
    return urlunsplit(parts._replace(netloc=netloc))


@pytest.mark.asyncio
async def test_dropped_connection_does_not_close_pool_while_another_is_busy(
    monkeypatch,
):
    # asyncpg 0.31 can leak a pool slot when a query hits a connection the server
    # just terminated; close() must stay bounded even then.
    monkeypatch.setattr(cdl, "POOL_CLOSE_TIMEOUT", 2.0)
    layer = ChainlitDataLayer(TEST_DATABASE_URL)
    busy = None
    try:
        await layer.execute_query("SELECT 1")  # opens the pool, min_size idle conns
        busy = asyncio.ensure_future(layer.execute_query("SELECT pg_sleep(3)"))
        await asyncio.sleep(0.3)  # let it take its connection

        # With the busy connection borrowed, this one is another, idle, backend.
        rows = await layer.execute_query("SELECT pg_backend_pid() AS pid")
        async with admin_connection() as admin:
            await admin.fetchval("SELECT pg_terminate_backend($1)", rows[0]["pid"])

        # The dead connection may fail one call; the pool must then recover
        # while the other connection is still busy.
        failures = 0
        for _ in range(10):
            try:
                result = await asyncio.wait_for(
                    layer.execute_query("SELECT 1 AS ok"), 2
                )
            except CONNECTION_ERRORS:
                failures += 1
                continue
            assert result == [{"ok": 1}]
        assert failures <= 1
        assert not busy.done()
        assert layer.pool is not None
        assert not layer.pool.is_closing()

        assert await asyncio.wait_for(busy, 5)

        start = time.monotonic()
        await layer.close()
        assert time.monotonic() - start < cdl.POOL_CLOSE_TIMEOUT + 2
    finally:
        if busy is not None:
            await cancel_and_wait(busy)
        await layer.close()


class _LegacyLayer(ChainlitDataLayer):
    """Closes the whole pool on a connection error, as the layer used to."""

    async def cleanup(self):
        pool = self.pool
        if pool:
            await pool.close()  # waits for every borrowed connection
            self.pool = None

    async def execute_query(self, query, params=None):
        if not self.pool:
            await self.connect()
        try:
            async with self.pool.acquire() as connection:  # type: ignore[union-attr]
                records = await connection.fetch(query)
                return [dict(record) for record in records]
        except CONNECTION_ERRORS:
            await self.cleanup()
            raise


@pytest.mark.asyncio
async def test_closing_pool_on_connection_error_wedges_it():
    """Regression proof, against real asyncpg: closing the whole pool on a
    connection error leaves it closing, and unusable, for as long as any other
    query is running."""
    layer = _LegacyLayer(TEST_DATABASE_URL)
    busy = victim = None
    pool = None
    try:
        await layer.execute_query("SELECT 1")
        pool = layer.pool
        assert pool is not None
        busy = asyncio.ensure_future(layer.execute_query("SELECT pg_sleep(5)"))
        victim = asyncio.ensure_future(layer.execute_query("SELECT pg_sleep(4)"))
        await asyncio.sleep(0.5)  # both queries are now running

        async with admin_connection() as admin:
            killed = await admin.fetchval(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                "WHERE query LIKE '%pg_sleep(4)%' AND pid <> pg_backend_pid()"
            )
        assert killed == 1

        # The victim's error makes it close the pool, which waits for `busy`.
        deadline = time.monotonic() + 3
        while not pool.is_closing() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert pool.is_closing()

        # Nothing here re-enters Pool.close(): cancelling that would make
        # asyncpg terminate the pool and hide the wedge.
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            assert pool.is_closing()
            assert not busy.done()
            assert not victim.done()  # still blocked inside cleanup()
            await asyncio.sleep(0.05)
        with pytest.raises(asyncpg.exceptions.InterfaceError, match="closing"):
            await pool.acquire(timeout=1)
        assert not victim.done()
    finally:
        if pool is not None:
            pool.terminate()
        tasks = [t for t in (busy, victim) if t is not None]
        await cancel_and_wait(*tasks)
        await layer.close()


@pytest.mark.asyncio
async def test_query_past_command_timeout_raises_and_pool_recovers():
    layer = ChainlitDataLayer(TEST_DATABASE_URL, command_timeout=1)
    try:
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            await layer.execute_query("SELECT pg_sleep(3)")
        # Well below the 3 s the query would otherwise take.
        assert time.monotonic() - start < 2.5

        start = time.monotonic()
        assert await asyncio.wait_for(layer.execute_query("SELECT 1 AS ok"), 5) == [
            {"ok": 1}
        ]
        assert time.monotonic() - start < 4
        assert layer.pool is not None
        assert not layer.pool.is_closing()
    finally:
        await layer.close()


@pytest.mark.asyncio
async def test_half_dead_socket_is_bounded_and_recovers(monkeypatch):
    monkeypatch.setattr(cdl, "POOL_CLOSE_TIMEOUT", 2.0)
    parts = urlsplit(TEST_DATABASE_URL)
    proxy = FreezableProxy(parts.hostname or "localhost", parts.port or 5432)
    await proxy.start()
    layer = ChainlitDataLayer(proxied_url(proxy.port), command_timeout=1)
    # No command timeout: only the bounded close can end a stuck query.
    unbounded = ChainlitDataLayer(proxied_url(proxy.port), command_timeout=None)
    stuck = None
    try:
        assert await layer.execute_query("SELECT 1 AS ok") == [{"ok": 1}]

        proxy.freeze()
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            await layer.execute_query("SELECT 1 AS ok")
        # Query timeout, then the release waits on the cancel and gives up.
        # A hang would never return.
        assert time.monotonic() - start < 6

        proxy.thaw()
        start = time.monotonic()
        assert await asyncio.wait_for(layer.execute_query("SELECT 1 AS ok"), 6) == [
            {"ok": 1}
        ]
        assert time.monotonic() - start < 6

        assert await unbounded.execute_query("SELECT 1 AS ok") == [{"ok": 1}]
        proxy.freeze()
        stuck = asyncio.ensure_future(unbounded.execute_query("SELECT 1 AS ok"))
        await asyncio.sleep(0.3)  # the query is now in flight on a frozen socket
        start = time.monotonic()
        # The outer timeout only turns a missing bound into a failure.
        await asyncio.wait_for(unbounded.cleanup(), cdl.POOL_CLOSE_TIMEOUT + 5)
        assert time.monotonic() - start < cdl.POOL_CLOSE_TIMEOUT + 3
        assert unbounded.pool is None
    finally:
        if stuck is not None:
            await cancel_and_wait(stuck)
        proxy.thaw()
        await unbounded.close()
        await layer.close()
        await proxy.close()


@pytest.mark.asyncio
async def test_query_after_close_opens_a_new_pool():
    layer = ChainlitDataLayer(TEST_DATABASE_URL)
    try:
        await layer.execute_query("SELECT 1")
        first = layer.pool
        await layer.close()
        assert layer.pool is None

        assert await layer.execute_query("SELECT 1 AS ok") == [{"ok": 1}]
        assert layer.pool is not None
        assert layer.pool is not first
        assert not layer.pool.is_closing()
    finally:
        await layer.close()

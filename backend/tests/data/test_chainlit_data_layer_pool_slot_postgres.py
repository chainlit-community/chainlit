"""Guards the asyncpg floor: a pool slot must not leak when a query races a
server-side termination, against a real Postgres.

Before asyncpg 0.32 (MagicStack/asyncpg#1307), a query that started after the
server's FATAL message arrived but before the socket closed failed with
``InternalClientError`` and left the connection aborted without telling the
pool. The pool slot then stayed in use forever and ``Pool.close()`` never
finished.

Set TEST_DATABASE_URL to a disposable database to run it. Backends are
terminated, so never point it at a shared server.
"""

import asyncio
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit, urlunsplit

import asyncpg  # type: ignore
import pytest

from chainlit.data.chainlit_data_layer import ChainlitDataLayer

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="needs TEST_DATABASE_URL (a disposable Postgres)",
)

ATTEMPTS = 5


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


class LateCloseProxy:
    """TCP proxy to the test database that can delay closing client sockets.

    While ``hold_close`` is set, the server's last bytes (the FATAL message of
    a terminated backend) reach the client but its socket stays open. That
    makes asyncpg see the message before the connection loss, the window the
    race needs, instead of hitting it by luck.
    """

    def __init__(self, upstream_host: str, upstream_port: int):
        self._upstream = (upstream_host, upstream_port)
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        self._writers: list[asyncio.StreamWriter] = []
        self._held: list[asyncio.StreamWriter] = []
        self.hold_close = False
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(*self._upstream)
        except OSError:
            writer.close()
            return
        self._writers += [writer, up_writer]
        for src, dst, from_server in (
            (reader, up_writer, False),
            (up_reader, writer, True),
        ):
            task = asyncio.ensure_future(self._pump(src, dst, from_server))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _pump(self, src, dst, from_server: bool) -> None:
        try:
            while data := await src.read(65536):
                dst.write(data)
                await dst.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        if from_server and self.hold_close:
            self._held.append(dst)
        else:
            dst.close()

    def release_held(self) -> None:
        for writer in self._held:
            writer.close()
        self._held.clear()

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


class _SmallPoolLayer(ChainlitDataLayer):
    """Two connections, so a leaked slot is easy to see."""

    async def connect(self):
        if not self.pool:
            self.pool = await asyncpg.create_pool(
                self.database_url, min_size=2, max_size=2, command_timeout=60
            )


def _slots_in_use(pool) -> int:
    # No public API tells whether a borrowed connection was given back.
    return sum(holder._in_use is not None for holder in pool._holders)


@pytest.mark.asyncio
async def test_query_racing_a_server_side_termination_does_not_leak_its_slot():
    parts = urlsplit(TEST_DATABASE_URL)
    proxy = LateCloseProxy(parts.hostname or "localhost", parts.port or 5432)
    await proxy.start()
    layer = _SmallPoolLayer(proxied_url(proxy.port))
    hits = 0
    try:
        for attempt in range(1, ATTEMPTS + 1):
            proxy.hold_close = True
            pid = (await layer.execute_query("SELECT pg_backend_pid() AS pid"))[0][
                "pid"
            ]
            pool = layer.pool
            assert pool is not None
            async with admin_connection() as admin:
                await admin.fetchval("SELECT pg_terminate_backend($1)", pid)
            await asyncio.sleep(0.2)  # the FATAL message has reached the client

            # The pool reuses the connection it was just given back, so this
            # query starts on the terminated connection.
            try:
                await asyncio.wait_for(layer.execute_query("SELECT 1 AS ok"), 5)
            except asyncpg.exceptions.InternalClientError:
                hits += 1
            except Exception:
                pass
            proxy.release_held()
            proxy.hold_close = False

            deadline = time.monotonic() + 0.5
            while _slots_in_use(pool) and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert _slots_in_use(pool) == 0, (
                f"pool slot leaked on attempt {attempt} "
                f"({hits} InternalClientError so far)"
            )

        if hits == 0:
            pytest.skip(
                f"the termination race was not hit in {ATTEMPTS} attempts; "
                "nothing was verified"
            )

        start = time.monotonic()
        await asyncio.wait_for(layer.close(), 5)
        assert time.monotonic() - start < 1
    finally:
        # Never leave a stuck pool behind, whatever happened above.
        if layer.pool is not None:
            layer.pool.terminate()
            layer.pool = None
        await proxy.close()

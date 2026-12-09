"""End-to-end reproduction of GHSA-w7w2-j8v2-346m against a real
`SQLAlchemyDataLayer` (SQLite) behind the actual PUT/DELETE
`/project/element` handlers -- not just the handler-level or data-layer-level
unit tests in test_server.py / test_sql_alchemy.py.

Alice has a persisted thread and element. Bob, authenticated with his own
valid session, calls the real endpoints naming Alice's thread or Alice's
element id. Afterwards Alice's row (and stored file) must be unchanged.

Everything here -- the test, the ASGI request, and the aiosqlite-backed
data layer -- runs on the *same* event loop (via `httpx.ASGITransport`
rather than the synchronous, separate-thread `TestClient`), since an
aiosqlite connection is bound to the loop that created it.
"""

from pathlib import Path
from typing import Callable, cast
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from chainlit.auth import get_current_user
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer
from chainlit.data.storage_clients.base import BaseStorageClient
from chainlit.element import Text as TextElement
from chainlit.server import app
from chainlit.user import PersistedUser
from tests.test_server import _request_and_drain_tasks

ALICE_THREAD = "alice-thread-e2e"
BOB_THREAD = "bob-thread-e2e"
BOB_SESSION_ID = "bob-session-e2e"
ALICE_ELEMENT_ID = "alice-elem-e2e"


@pytest.fixture
async def real_data_layer(
    tmp_path: Path, mock_storage_client: BaseStorageClient
) -> SQLAlchemyDataLayer:
    db_file = tmp_path / "e2e.sqlite"
    conninfo = f"sqlite+aiosqlite:///{db_file}"

    engine = create_async_engine(conninfo)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    "id" UUID PRIMARY KEY,
                    "createdAt" TEXT,
                    "name" TEXT,
                    "userId" UUID,
                    "userIdentifier" TEXT,
                    "tags" TEXT[],
                    "metadata" JSONB NOT NULL DEFAULT '{}'
                );
                """
            )
        )
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS elements (
                    "id" UUID PRIMARY KEY,
                    "threadId" UUID,
                    "type" TEXT,
                    "url" TEXT,
                    "chainlitKey" TEXT,
                    "name" TEXT NOT NULL,
                    "display" TEXT,
                    "objectKey" TEXT,
                    "size" TEXT,
                    "page" INT,
                    "language" TEXT,
                    "forId" UUID,
                    "mime" TEXT,
                    "props" JSONB
                );
                """
            )
        )
    await engine.dispose()

    return SQLAlchemyDataLayer(conninfo, storage_provider=mock_storage_client)


@pytest.fixture
async def alice_element(mock_chainlit_context, real_data_layer: SQLAlchemyDataLayer):
    element = TextElement(
        id=ALICE_ELEMENT_ID,
        name="alice.txt",
        mime="text/plain",
        content="alice's secret content",
        for_id="alice-step",
        thread_id=ALICE_THREAD,
    )
    async with mock_chainlit_context:
        await real_data_layer.create_element(element)
    return element


@pytest.fixture
def bob() -> PersistedUser:
    import datetime

    return PersistedUser(
        id="bob_id", createdAt=datetime.datetime.now().isoformat(), identifier="bob"
    )


@pytest.fixture(autouse=True)
def as_bob(bob: PersistedUser):
    app.dependency_overrides[get_current_user] = lambda: bob
    yield
    del app.dependency_overrides[get_current_user]


@pytest.fixture(autouse=True)
def bob_session(
    bob: PersistedUser,
    mock_session_factory: Callable[..., Mock],
    monkeypatch: pytest.MonkeyPatch,
) -> Mock:
    session = mock_session_factory(id=BOB_SESSION_ID, user=bob, thread_id=BOB_THREAD)
    session.persist_file = AsyncMock(return_value={"id": "chainlit-key"})
    monkeypatch.setattr(
        "chainlit.session.WebsocketSession.get_by_id",
        lambda sid: session if sid == BOB_SESSION_ID else None,
    )
    return session


@pytest.fixture(autouse=True)
def wired_data_layer(
    real_data_layer: SQLAlchemyDataLayer, monkeypatch: pytest.MonkeyPatch
) -> SQLAlchemyDataLayer:
    # Bob owns BOB_THREAD; Alice owns ALICE_THREAD, for `is_thread_author`.
    async def get_thread_author(thread_id: str) -> str:
        return "bob" if thread_id == BOB_THREAD else "alice"

    monkeypatch.setattr(real_data_layer, "get_thread_author", get_thread_author)

    for target in (
        "chainlit.server.get_data_layer",
        "chainlit.data.acl.get_data_layer",
        "chainlit.element.get_data_layer",
    ):
        monkeypatch.setattr(target, lambda: real_data_layer)
    return real_data_layer


async def _alice_row(data_layer: SQLAlchemyDataLayer) -> dict | None:
    rows = await data_layer.execute_sql(
        """SELECT "threadId", "name", "url", "objectKey", "props"
        FROM elements WHERE "id" = :id""",
        {"id": ALICE_ELEMENT_ID},
    )
    return rows[0] if isinstance(rows, list) and rows else None


def _assert_alice_untouched(
    before: dict | None, after: dict | None, storage: BaseStorageClient
) -> None:
    assert after is not None, "Alice's element row was deleted"
    assert after == before, "Alice's element row was modified or moved"
    # Only Alice's own upload, when her element was created.
    assert cast(AsyncMock, storage.upload_file).await_count == 1
    cast(AsyncMock, storage.delete_file).assert_not_called()


def _payload(thread_id: str, element_id: str = ALICE_ELEMENT_ID) -> dict:
    return {
        "sessionId": BOB_SESSION_ID,
        "element": {
            "id": element_id,
            "type": "custom",
            "threadId": thread_id,
            "forId": "bob-step",
            "name": "bob.txt",
            "display": "inline",
            "props": {"from": "bob"},
        },
    }


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_foreign_thread_is_refused(
    method: str,
    alice_element,
    real_data_layer: SQLAlchemyDataLayer,
    mock_storage_client: BaseStorageClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """Bob names Alice's thread and Alice's element id."""
    before = await _alice_row(real_data_layer)

    response = await _request_and_drain_tasks(
        monkeypatch, method, _payload(ALICE_THREAD)
    )

    assert response.status_code == 401
    _assert_alice_untouched(
        before, await _alice_row(real_data_layer), mock_storage_client
    )


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_own_thread_does_not_reach_alice_element(
    method: str,
    alice_element,
    real_data_layer: SQLAlchemyDataLayer,
    mock_storage_client: BaseStorageClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """Bob names his own thread but Alice's element id."""
    before = await _alice_row(real_data_layer)

    response = await _request_and_drain_tasks(monkeypatch, method, _payload(BOB_THREAD))

    assert response.status_code == 200
    _assert_alice_untouched(
        before, await _alice_row(real_data_layer), mock_storage_client
    )


async def test_own_non_custom_element_can_still_be_deleted(
    mock_chainlit_context,
    real_data_layer: SQLAlchemyDataLayer,
    monkeypatch: pytest.MonkeyPatch,
):
    """Bob deletes an element of his own thread that isn't custom, so its
    row has no `props`: still allowed, as before."""
    bob_element = TextElement(
        id="bob-elem-e2e",
        name="bob.txt",
        mime="text/plain",
        content="bob's content",
        for_id="bob-step",
        thread_id=BOB_THREAD,
    )
    async with mock_chainlit_context:
        await real_data_layer.create_element(bob_element)

    response = await _request_and_drain_tasks(
        monkeypatch, "DELETE", _payload(BOB_THREAD, element_id=bob_element.id)
    )

    assert response.status_code == 200
    rows = await real_data_layer.execute_sql(
        """SELECT "id" FROM elements WHERE "id" = :id""", {"id": bob_element.id}
    )
    assert rows == []

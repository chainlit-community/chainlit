import json
import uuid
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from chainlit import User
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer
from chainlit.data.storage_clients.base import BaseStorageClient
from chainlit.element import Image, Pdf, Text


@pytest.fixture
async def data_layer(mock_storage_client: BaseStorageClient, tmp_path: Path):
    db_file = tmp_path / "test_db.sqlite"
    conninfo = f"sqlite+aiosqlite:///{db_file}"

    # Create async engine
    engine = create_async_engine(conninfo)

    # Execute initialization statements
    # Ref: https://docs.chainlit.io/data-persistence/custom#sql-alchemy-data-layer
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE users (
                    "id" UUID PRIMARY KEY,
                    "identifier" TEXT NOT NULL UNIQUE,
                    "metadata" JSONB NOT NULL,
                    "createdAt" TEXT
                );
        """
            )
        )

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
                    "metadata" JSONB NOT NULL DEFAULT '{}',
                    FOREIGN KEY ("userId") REFERENCES users("id") ON DELETE CASCADE
                );
        """
            )
        )

        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS steps (
                    "id" UUID PRIMARY KEY,
                    "name" TEXT NOT NULL,
                    "type" TEXT NOT NULL,
                    "threadId" UUID NOT NULL,
                    "parentId" UUID,
                    "disableFeedback" BOOLEAN NOT NULL,
                    "streaming" BOOLEAN NOT NULL,
                    "waitForAnswer" BOOLEAN,
                    "isError" BOOLEAN,
                    "metadata" JSONB,
                    "tags" TEXT[],
                    "input" TEXT,
                    "output" TEXT,
                    "createdAt" TEXT,
                    "start" TEXT,
                    "end" TEXT,
                    "generation" JSONB,
                    "showInput" TEXT,
                    "language" TEXT,
                    "indent" INT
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
                    "mime" TEXT
                );
        """
            )
        )

        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS feedbacks (
                    "id" UUID PRIMARY KEY,
                    "forId" UUID NOT NULL,
                    "threadId" UUID NOT NULL,
                    "value" INT NOT NULL,
                    "comment" TEXT
                );
        """
            )
        )

    # Create SQLAlchemyDataLayer instance
    data_layer = SQLAlchemyDataLayer(conninfo, storage_provider=mock_storage_client)

    return data_layer


async def test_create_and_get_element(
    mock_chainlit_context, data_layer: SQLAlchemyDataLayer
):
    async with mock_chainlit_context:
        text_element = Text(
            id=str(uuid.uuid4()),
            name="test.txt",
            mime="text/plain",
            content="test content",
            for_id="test_step_id",
        )

        # Needs context because of wrapper in utils.py
        await data_layer.create_element(text_element)

    retrieved_element = await data_layer.get_element(
        text_element.thread_id, text_element.id
    )
    assert retrieved_element is not None
    assert retrieved_element["id"] == text_element.id
    assert retrieved_element["name"] == text_element.name
    assert retrieved_element["mime"] == text_element.mime
    # The 'content' field is not part of the ElementDict, so we remove this assertion


async def _element_ids(data_layer: SQLAlchemyDataLayer) -> list[str]:
    async with data_layer.engine.connect() as conn:
        rows = (await conn.execute(text("SELECT id FROM elements"))).all()
    return [str(row[0]) for row in rows]


def _text_element(thread_id: str, element_id: str | None = None) -> Text:
    return Text(
        id=element_id or str(uuid.uuid4()),
        name="test.txt",
        mime="text/plain",
        content="test content",
        for_id="test_step_id",
        thread_id=thread_id,
    )


async def test_delete_element_ignores_element_of_other_thread(
    mock_chainlit_context,
    data_layer: SQLAlchemyDataLayer,
    mock_storage_client: BaseStorageClient,
):
    """A delete scoped to a thread the element doesn't belong to must leave
    the row and the storage object alone."""
    element = _text_element(thread_id=str(uuid.uuid4()))

    async with mock_chainlit_context:
        await data_layer.create_element(element)
        await data_layer.delete_element(element.id, thread_id=str(uuid.uuid4()))

    assert element.id in await _element_ids(data_layer)
    mock_storage_client.delete_file.assert_not_called()  # type: ignore[attr-defined]


async def test_delete_element_in_its_own_thread(
    mock_chainlit_context,
    data_layer: SQLAlchemyDataLayer,
    mock_storage_client: BaseStorageClient,
):
    element = _text_element(thread_id=str(uuid.uuid4()))

    async with mock_chainlit_context:
        await data_layer.create_element(element)
        await data_layer.delete_element(element.id, thread_id=element.thread_id)

    assert element.id not in await _element_ids(data_layer)
    mock_storage_client.delete_file.assert_awaited_once()  # type: ignore[attr-defined]


async def test_delete_element_without_thread_id_is_unchanged(
    mock_chainlit_context,
    data_layer: SQLAlchemyDataLayer,
    mock_storage_client: BaseStorageClient,
):
    """Back-compat: a caller that doesn't pass `thread_id` keeps the old,
    unscoped delete."""
    element = _text_element(thread_id=str(uuid.uuid4()))

    async with mock_chainlit_context:
        await data_layer.create_element(element)
        await data_layer.delete_element(element.id)

    assert element.id not in await _element_ids(data_layer)
    mock_storage_client.delete_file.assert_awaited_once()  # type: ignore[attr-defined]


async def test_create_element_does_not_overwrite_element_of_other_thread(
    mock_chainlit_context,
    data_layer: SQLAlchemyDataLayer,
    mock_storage_client: BaseStorageClient,
):
    """Creating an element whose id already belongs to another thread's row
    must neither move nor overwrite that row, nor upload over its stored
    file -- even when both threads have no associated user and therefore
    resolve to the same "unknown" storage key prefix.
    """
    original = _text_element(thread_id=str(uuid.uuid4()))
    intruder = _text_element(thread_id=str(uuid.uuid4()), element_id=original.id)
    intruder.name = "intruder.txt"

    async with mock_chainlit_context:
        await data_layer.create_element(original)
        await data_layer.create_element(intruder)

    stored = await data_layer.get_element(original.thread_id, original.id)
    assert stored is not None
    assert stored["name"] == "test.txt"
    upload_file = cast(AsyncMock, mock_storage_client.upload_file)
    assert upload_file.await_count == 1


async def test_create_element_upsert_keeps_row_of_other_thread(
    mock_chainlit_context,
    data_layer: SQLAlchemyDataLayer,
    monkeypatch: pytest.MonkeyPatch,
):
    """Backstop: if the row of another thread appears after the check made
    before the upload (a concurrent create), the upsert still leaves it."""
    original = _text_element(thread_id=str(uuid.uuid4()))
    intruder = _text_element(thread_id=str(uuid.uuid4()), element_id=original.id)
    intruder.name = "intruder.txt"

    async with mock_chainlit_context:
        await data_layer.create_element(original)

        execute_sql = data_layer.execute_sql

        async def stale_check(query: str, parameters: dict):
            if query.startswith('SELECT "threadId" FROM elements'):
                return []  # as if the row didn't exist yet
            return await execute_sql(query, parameters)

        monkeypatch.setattr(data_layer, "execute_sql", stale_check)
        await data_layer.create_element(intruder)
        monkeypatch.setattr(data_layer, "execute_sql", execute_sql)

    stored = await data_layer.get_element(original.thread_id, original.id)
    assert stored is not None
    assert stored["name"] == "test.txt"


async def test_create_element_updates_element_of_same_thread(
    mock_chainlit_context, data_layer: SQLAlchemyDataLayer
):
    original = _text_element(thread_id=str(uuid.uuid4()))
    updated = _text_element(thread_id=original.thread_id, element_id=original.id)
    updated.name = "updated.txt"

    async with mock_chainlit_context:
        await data_layer.create_element(original)
        await data_layer.create_element(updated)

    stored = await data_layer.get_element(original.thread_id, original.id)
    assert stored is not None
    assert stored["name"] == "updated.txt"


@pytest.mark.parametrize(
    ("claimed", "name", "mime", "disposition"),
    [
        ("image/png", "p.png", "image/png", None),
        ("image/svg+xml", "e.svg", "image/svg+xml", 'attachment; filename="e.svg"'),
        (
            "video/mp4, text/html",
            "v.mp4",
            "application/octet-stream",
            'attachment; filename="v.mp4"',
        ),
    ],
)
async def test_create_element_stores_with_safe_serving_headers(
    mock_chainlit_context,
    data_layer: SQLAlchemyDataLayer,
    mock_storage_client,
    claimed,
    name,
    mime,
    disposition,
):
    """Same serving policy as /project/file (CVE-2026-110699)."""
    from unittest.mock import create_autospec

    from chainlit.data.storage_clients.base import BaseStorageClient

    # The in-tree clients declare `content_disposition`; a plain spec'd mock
    # shows `**kwargs`, which may hide a legacy client.
    storage = create_autospec(BaseStorageClient, instance=True)
    storage.upload_file.return_value = {"url": "https://x", "object_key": "k"}
    data_layer.storage_provider = storage
    async with mock_chainlit_context:
        element = Text(
            id=str(uuid.uuid4()),
            name=name,
            mime=claimed,
            content="<svg><script>alert(1)</script></svg>",
            for_id="test_step_id",
        )
        await data_layer.create_element(element)

    kwargs = storage.upload_file.call_args.kwargs
    assert kwargs["mime"] == mime
    assert kwargs.get("content_disposition") == disposition


async def test_create_element_pdf_inline_disposition(
    mock_chainlit_context, data_layer: SQLAlchemyDataLayer
):
    """PDF elements must get content_disposition=inline for Azure Blob iframe rendering."""
    from unittest.mock import create_autospec

    from chainlit.data.storage_clients.base import BaseStorageClient

    # The in-tree clients declare `content_disposition`; a plain spec'd mock
    # shows `**kwargs`, which may hide a legacy client (see the parametrized
    # test above).
    storage = create_autospec(BaseStorageClient, instance=True)
    storage.upload_file.return_value = {"url": "https://x", "object_key": "k"}
    data_layer.storage_provider = storage

    async with mock_chainlit_context:
        pdf_element = Pdf(
            id=str(uuid.uuid4()),
            name="test.pdf",
            mime="application/pdf",
            content=b"%PDF-1.4 fake",
            for_id="test_step_id",
        )
        await data_layer.create_element(pdf_element)

    upload_file = cast(AsyncMock, storage.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs.get("content_disposition") == (
        'inline; filename="test.pdf"'
    ), f"Expected inline content_disposition for PDF, got {upload_call.kwargs}"


async def test_create_element_text_default_disposition(
    mock_chainlit_context, data_layer: SQLAlchemyDataLayer
):
    """Non-renderable elements must keep content_disposition=None (default)."""
    async with mock_chainlit_context:
        text_element = Text(
            id=str(uuid.uuid4()),
            name="test.txt",
            mime="text/plain",
            content="test content",
            for_id="test_step_id",
        )
        await data_layer.create_element(text_element)

    assert data_layer.storage_provider is not None
    upload_file = cast(AsyncMock, data_layer.storage_provider.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs.get("content_disposition") is None, (
        f"Expected content_disposition=None for text/plain, got {upload_call.kwargs}"
    )


async def test_create_element_image_inline_disposition(
    mock_chainlit_context, data_layer: SQLAlchemyDataLayer
):
    """Image elements must get content_disposition=inline."""
    from unittest.mock import create_autospec

    from chainlit.data.storage_clients.base import BaseStorageClient

    storage = create_autospec(BaseStorageClient, instance=True)
    storage.upload_file.return_value = {"url": "https://x", "object_key": "k"}
    data_layer.storage_provider = storage

    async with mock_chainlit_context:
        img_element = Image(
            id=str(uuid.uuid4()),
            name="test.png",
            mime="image/png",
            content=b"fake png",
            for_id="test_step_id",
        )
        await data_layer.create_element(img_element)

    upload_file = cast(AsyncMock, storage.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs.get("content_disposition") == (
        'inline; filename="test.png"'
    ), f"Expected inline content_disposition for image/png, got {upload_call.kwargs}"


async def test_create_element_svg_image_keeps_attachment_disposition(
    mock_chainlit_context, data_layer: SQLAlchemyDataLayer
):
    """An "image" element whose content is SVG must never get
    content_disposition=inline (CVE-2026-110699): SVG can run script, so
    chainlit.file_serving's policy always serves it as a download,
    regardless of the element's type.
    """
    from unittest.mock import create_autospec

    from chainlit.data.storage_clients.base import BaseStorageClient

    storage = create_autospec(BaseStorageClient, instance=True)
    storage.upload_file.return_value = {"url": "https://x", "object_key": "k"}
    data_layer.storage_provider = storage

    async with mock_chainlit_context:
        svg_element = Image(
            id=str(uuid.uuid4()),
            name="logo.svg",
            mime="image/svg+xml",
            content=b"<svg></svg>",
            for_id="test_step_id",
        )
        await data_layer.create_element(svg_element)

    upload_file = cast(AsyncMock, storage.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs.get("content_disposition") == (
        'attachment; filename="logo.svg"'
    ), f"Expected attachment content_disposition for SVG, got {upload_call.kwargs}"


async def test_get_current_timestamp(data_layer: SQLAlchemyDataLayer):
    timestamp = await data_layer.get_current_timestamp()
    assert isinstance(timestamp, str)


async def test_get_user(test_user: User, data_layer: SQLAlchemyDataLayer):
    persisted_user = await data_layer.create_user(test_user)
    assert persisted_user

    fetched_user = await data_layer.get_user(persisted_user.identifier)

    assert fetched_user
    assert fetched_user.createdAt == persisted_user.createdAt
    assert fetched_user.id == persisted_user.id

    nonexistent_user = await data_layer.get_user("nonexistent")
    assert nonexistent_user is None


async def test_create_user(test_user: User, data_layer: SQLAlchemyDataLayer):
    persisted_user = await data_layer.create_user(test_user)

    assert persisted_user
    assert persisted_user.identifier == test_user.identifier
    assert persisted_user.createdAt
    assert persisted_user.id

    # Assert id is valid uuid
    assert uuid.UUID(persisted_user.id)


async def test_update_thread(test_user: User, data_layer: SQLAlchemyDataLayer):
    persisted_user = await data_layer.create_user(test_user)
    assert persisted_user

    await data_layer.update_thread("test_thread")


async def test_get_thread_author(test_user: User, data_layer: SQLAlchemyDataLayer):
    persisted_user = await data_layer.create_user(test_user)
    assert persisted_user

    await data_layer.update_thread("test_thread", user_id=persisted_user.id)
    author = await data_layer.get_thread_author("test_thread")

    assert author == persisted_user.identifier


async def test_get_thread(test_user: User, data_layer: SQLAlchemyDataLayer):
    persisted_user = await data_layer.create_user(test_user)
    assert persisted_user

    await data_layer.update_thread("test_thread")
    result = await data_layer.get_thread("test_thread")
    assert result is not None

    result = await data_layer.get_thread("nonexisting_thread")
    assert result is None


async def test_delete_thread(test_user: User, data_layer: SQLAlchemyDataLayer):
    persisted_user = await data_layer.create_user(test_user)
    assert persisted_user

    await data_layer.update_thread("test_thread", "test_user")
    await data_layer.delete_thread("test_thread")
    thread = await data_layer.get_thread("test_thread")
    assert thread is None


async def _get_thread_metadata_raw(
    data_layer: SQLAlchemyDataLayer, thread_id: str
) -> str | None:
    result = await data_layer.execute_sql(
        query='SELECT "metadata" FROM threads WHERE "id" = :id',
        parameters={"id": thread_id},
    )
    if isinstance(result, list) and result:
        return result[0].get("metadata")
    return None


async def test_update_thread_without_metadata_stores_empty_dict(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread("thread_no_meta")

    raw = await _get_thread_metadata_raw(data_layer, "thread_no_meta")
    assert raw is not None
    assert json.loads(raw) == {}


async def test_update_thread_with_explicit_metadata(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread(
        "thread_meta", metadata={"key": "value", "count": 42}
    )

    raw = await _get_thread_metadata_raw(data_layer, "thread_meta")
    assert raw is not None
    assert json.loads(raw) == {"key": "value", "count": 42}


async def test_update_thread_with_empty_metadata(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread("thread_empty_meta", metadata={})

    raw = await _get_thread_metadata_raw(data_layer, "thread_empty_meta")
    assert raw is not None
    assert json.loads(raw) == {}


async def test_update_thread_preserves_metadata_on_noop_call(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread("thread_preserve", metadata={"important": "data"})

    await data_layer.update_thread("thread_preserve")

    raw = await _get_thread_metadata_raw(data_layer, "thread_preserve")
    assert raw is not None
    assert json.loads(raw) == {"important": "data"}


async def test_update_thread_merges_metadata(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread(
        "thread_merge", metadata={"existing": "old", "keep": "me"}
    )

    await data_layer.update_thread(
        "thread_merge", metadata={"existing": "new", "added": "field"}
    )

    raw = await _get_thread_metadata_raw(data_layer, "thread_merge")
    assert raw is not None
    merged = json.loads(raw)
    assert merged == {"existing": "new", "keep": "me", "added": "field"}


async def test_update_thread_deletes_metadata_keys_via_none(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread(
        "thread_delete_key", metadata={"a": 1, "b": 2, "c": 3}
    )

    await data_layer.update_thread("thread_delete_key", metadata={"b": None})

    raw = await _get_thread_metadata_raw(data_layer, "thread_delete_key")
    assert raw is not None
    result = json.loads(raw)
    assert result == {"a": 1, "c": 3}


async def test_update_thread_name_update_preserves_metadata(
    data_layer: SQLAlchemyDataLayer,
):
    await data_layer.update_thread("thread_name_meta", metadata={"saved": True})

    await data_layer.update_thread("thread_name_meta", name="New Name")

    raw = await _get_thread_metadata_raw(data_layer, "thread_name_meta")
    assert raw is not None
    assert json.loads(raw) == {"saved": True}

    result = await data_layer.execute_sql(
        query='SELECT "name" FROM threads WHERE "id" = :id',
        parameters={"id": "thread_name_meta"},
    )
    assert isinstance(result, list)
    assert result
    assert result[0]["name"] == "New Name"


@pytest.mark.parametrize(
    ("stored_props", "expected"),
    [
        ('{"key": "value"}', {"key": "value"}),  # JSON text (SQLite)
        (b'{"key": "value"}', {"key": "value"}),  # JSON stored as a BLOB
        ({"key": "value"}, {"key": "value"}),  # decoded JSONB (PostgreSQL)
        (None, {}),  # elements that aren't custom
    ],
)
async def test_get_element_reads_props_as_stored(
    data_layer: SQLAlchemyDataLayer,
    monkeypatch: pytest.MonkeyPatch,
    stored_props,
    expected,
):
    row = {
        "id": "element-id",
        "threadId": "thread-id",
        "type": "custom",
        "name": "custom",
        "display": "inline",
        "props": stored_props,
    }
    monkeypatch.setattr(data_layer, "execute_sql", AsyncMock(return_value=[row]))

    element = await data_layer.get_element("thread-id", "element-id")

    assert element is not None
    assert element["props"] == expected

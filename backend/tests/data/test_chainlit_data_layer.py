import asyncio
import json
import logging
import time
from datetime import datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock, Mock

import asyncpg  # type: ignore
import pytest

import chainlit.data.chainlit_data_layer as cdl
from chainlit.data.chainlit_data_layer import ChainlitDataLayer
from chainlit.data.dynamodb import DynamoDBDataLayer
from chainlit.data.storage_clients.base import BaseStorageClient
from chainlit.element import Element, File, Image, Pdf


class TestConvertElementRowToDict:
    """Test suite for ChainlitDataLayer._convert_element_row_to_dict."""

    def _make_layer(self):
        return ChainlitDataLayer(database_url="postgresql://fake", storage_client=None)

    def _make_row(self, **overrides):
        row = {
            "id": "elem-1",
            "threadId": "thread-1",
            "stepId": "step-1",
            "metadata": json.dumps({"type": "file"}),
            "url": None,
            "name": "test_file.txt",
            "mime": "text/plain",
            "objectKey": None,
            "chainlitKey": None,
            "display": "inline",
            "size": None,
            "language": None,
            "page": None,
            "autoPlay": None,
            "playerConfig": None,
            "props": "{}",
        }
        row.update(overrides)
        return row

    def test_convert_element_row_with_none_url(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(self._make_row(url=None))
        assert result["url"] is None

    def test_convert_element_row_with_none_object_key(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(self._make_row(objectKey=None))
        assert result["objectKey"] is None

    def test_convert_element_row_with_valid_url(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(
            self._make_row(url="https://storage.example.com/file.txt")
        )
        assert result["url"] == "https://storage.example.com/file.txt"

    def test_convert_element_row_preserves_chainlit_key(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(
            self._make_row(chainlitKey="file-abc-123")
        )
        assert result["chainlitKey"] == "file-abc-123"

    def test_convert_element_row_type_from_metadata(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(
            self._make_row(metadata=json.dumps({"type": "image"}))
        )
        assert result["type"] == "image"

    def test_convert_element_row_default_type(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(
            self._make_row(metadata=json.dumps({}))
        )
        assert result["type"] == "file"

    def test_convert_element_row_full_data(self):
        layer = self._make_layer()
        result = layer._convert_element_row_to_dict(
            self._make_row(
                url="https://storage.example.com/file.txt",
                objectKey="threads/thread-1/files/elem-1",
                chainlitKey="file-abc-123",
                display="side",
                size="large",
                language="python",
                page=3,
                mime="application/pdf",
                props=json.dumps({"custom": "value"}),
            )
        )
        assert result["id"] == "elem-1"
        assert result["url"] == "https://storage.example.com/file.txt"
        assert result["objectKey"] == "threads/thread-1/files/elem-1"
        assert result["chainlitKey"] == "file-abc-123"
        assert result["props"] == {"custom": "value"}


class TestGetElementNoneHandling:
    """Test that get_element does not convert None values to 'None' strings."""

    def _make_layer(self):
        return ChainlitDataLayer(database_url="postgresql://fake", storage_client=None)

    @pytest.mark.asyncio
    async def test_get_element_returns_none_url_not_string(self):
        layer = self._make_layer()
        layer.execute_query = AsyncMock(
            return_value=[
                {
                    "id": "elem-1",
                    "threadId": "thread-1",
                    "stepId": "step-1",
                    "metadata": json.dumps({"type": "file"}),
                    "url": None,
                    "name": "test.txt",
                    "mime": None,
                    "objectKey": None,
                    "chainlitKey": "ck-1",
                    "display": "inline",
                    "size": None,
                    "language": None,
                    "page": None,
                    "autoPlay": None,
                    "playerConfig": None,
                    "props": "{}",
                }
            ]
        )
        result = await layer.get_element("thread-1", "elem-1")
        assert result is not None
        assert result["url"] is None
        assert result["objectKey"] is None
        assert result["mime"] is None

    @pytest.mark.asyncio
    async def test_get_element_not_found(self):
        layer = self._make_layer()
        layer.execute_query = AsyncMock(return_value=[])
        result = await layer.get_element("thread-1", "nonexistent")
        assert result is None


class _FakeDynamoClient:
    def __init__(self, items):
        self.items = items

    def query(self, **_kwargs):
        return {"Items": self.items}


class _FailingStorageProvider:
    async def get_read_url(self, object_key: str):
        raise RuntimeError(f"failed for {object_key}")


class TestDynamoThreadElementUrlFailure:
    @pytest.mark.asyncio
    async def test_get_thread_tolerates_storage_read_url_error(self):
        bootstrap = DynamoDBDataLayer(
            table_name="test-table", client=_FakeDynamoClient([])
        )

        thread_item = bootstrap._serialize_item(
            {
                "PK": "THREAD#thread-1",
                "SK": "THREAD",
                "id": "thread-1",
                "createdAt": "2026-01-01T00:00:00Z",
                "name": "name",
            }
        )
        element_item = bootstrap._serialize_item(
            {
                "PK": "THREAD#thread-1",
                "SK": "ELEMENT#elem-1",
                "id": "elem-1",
                "objectKey": "threads/thread-1/files/elem-1",
                "type": "file",
                "name": "file.txt",
            }
        )

        layer = DynamoDBDataLayer(
            table_name="test-table",
            client=_FakeDynamoClient([thread_item, element_item]),
            storage_provider=_FailingStorageProvider(),
        )

        thread = await layer.get_thread("thread-1")

        assert thread is not None
        assert thread["id"] == "thread-1"
        assert len(thread["elements"]) == 1
        assert thread["elements"][0]["id"] == "elem-1"


@pytest.mark.asyncio
async def test_chainlit_get_thread_tolerates_storage_read_url_error():
    layer = ChainlitDataLayer(
        database_url="postgresql://fake", storage_client=_FailingStorageProvider()
    )
    thread_row = {
        "id": "thread-1",
        "createdAt": datetime(2026, 1, 1),
        "name": "name",
        "userId": None,
        "user_identifier": None,
        "metadata": "{}",
    }
    element_row = TestConvertElementRowToDict()._make_row(
        objectKey="threads/thread-1/files/elem-1"
    )

    async def mock_execute_query(query, params):
        if 'FROM "Thread"' in query:
            return [thread_row]
        if 'FROM "Element"' in query:
            return [element_row]
        return []

    layer.execute_query = AsyncMock(side_effect=mock_execute_query)

    thread = await layer.get_thread("thread-1")

    assert thread is not None
    assert [e["id"] for e in thread["elements"]] == ["elem-1"]
    assert thread["elements"][0]["url"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("element_type", "mime"), [(Image, "image/png"), (Pdf, "application/pdf")]
)
async def test_create_element_uses_inline_disposition_for_browser_rendered_types(
    monkeypatch: pytest.MonkeyPatch,
    mock_chainlit_context,
    mock_storage_client: BaseStorageClient,
    element_type: type[Element],
    mime: str,
):
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test",
        storage_client=mock_storage_client,
        show_logger=False,
    )
    monkeypatch.setattr(
        data_layer, "execute_query", AsyncMock(return_value=[{"id": "existing"}])
    )

    async with mock_chainlit_context:
        element = element_type(
            name="rendered-element",
            content=b"content",
            for_id="test-step",
            mime=mime,
        )
        await data_layer.create_element(element)

    upload_file = cast(AsyncMock, mock_storage_client.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs["content_disposition"] == (
        'inline; filename="rendered-element"'
    )


@pytest.mark.asyncio
async def test_create_element_does_not_inline_svg_even_for_image_type(
    monkeypatch: pytest.MonkeyPatch,
    mock_chainlit_context,
    mock_storage_client: BaseStorageClient,
):
    """An "image" element whose actual content is SVG must never be served
    inline (CVE-2026-110699): the SVG mime type can run script, regardless
    of the element's type. See chainlit.file_serving.is_active_document and
    Element.get_content_disposition.
    """
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test",
        storage_client=mock_storage_client,
        show_logger=False,
    )
    monkeypatch.setattr(
        data_layer, "execute_query", AsyncMock(return_value=[{"id": "existing"}])
    )

    async with mock_chainlit_context:
        element = Image(
            name="logo.svg",
            content=b"<svg></svg>",
            for_id="test-step",
            mime="image/svg+xml",
        )
        await data_layer.create_element(element)

    upload_file = cast(AsyncMock, mock_storage_client.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs["content_disposition"] == (
        'attachment; filename="logo.svg"'
    )


@pytest.mark.asyncio
async def test_create_element_preserves_attachment_disposition_for_generic_files(
    monkeypatch: pytest.MonkeyPatch,
    mock_chainlit_context,
    mock_storage_client: BaseStorageClient,
):
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test",
        storage_client=mock_storage_client,
        show_logger=False,
    )
    monkeypatch.setattr(
        data_layer, "execute_query", AsyncMock(return_value=[{"id": "existing"}])
    )

    async with mock_chainlit_context:
        element = File(
            name="report.txt",
            content=b"content",
            for_id="test-step",
        )
        await data_layer.create_element(element)

    upload_file = cast(AsyncMock, mock_storage_client.upload_file)
    upload_file.assert_awaited_once()
    upload_call = upload_file.await_args
    assert upload_call is not None
    assert upload_call.kwargs["content_disposition"] == (
        'attachment; filename="report.txt"'
    )


@pytest.mark.asyncio
async def test_update_thread_preserves_metadata_when_none_existing_thread():
    """Test that update_thread preserves existing metadata when metadata=None on an existing thread."""
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test", storage_client=None, show_logger=False
    )

    existing_metadata = {"important": "data", "keep": "me"}

    async def mock_execute_query(query, params):
        if "SELECT" in query and "metadata" in query:
            return [{"metadata": json.dumps(existing_metadata)}]
        return None

    data_layer.execute_query = AsyncMock(side_effect=mock_execute_query)

    await data_layer.update_thread(thread_id="test-thread-123", name="Updated Name")

    assert data_layer.execute_query.call_count == 2

    update_call = data_layer.execute_query.call_args_list[1]
    update_params = update_call[0][1]

    metadata_json = None
    for value in update_params.values():
        if isinstance(value, str) and value.startswith("{"):
            try:
                metadata_json = json.loads(value)
                break
            except json.JSONDecodeError:
                pass

    assert metadata_json == existing_metadata


@pytest.mark.asyncio
async def test_update_thread_noop_skips_upsert_on_existing_thread():
    """Test that update_thread with no arguments early-returns for an existing thread."""
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test", storage_client=None, show_logger=False
    )

    async def mock_execute_query(query, params):
        if "SELECT" in query and "metadata" in query:
            return [{"metadata": json.dumps({"existing": "data"})}]
        return None

    data_layer.execute_query = AsyncMock(side_effect=mock_execute_query)

    await data_layer.update_thread(thread_id="test-thread-123")

    assert data_layer.execute_query.call_count == 1


@pytest.mark.asyncio
async def test_update_thread_new_thread_includes_empty_metadata():
    """Test that update_thread includes metadata='{}' for a new thread (NOT NULL safe)."""
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test", storage_client=None, show_logger=False
    )

    async def mock_execute_query(query, params):
        if "SELECT" in query and "metadata" in query:
            return []
        return None

    data_layer.execute_query = AsyncMock(side_effect=mock_execute_query)

    await data_layer.update_thread(thread_id="new-thread", name="New Chat")

    assert data_layer.execute_query.call_count == 2

    update_call = data_layer.execute_query.call_args_list[1]
    update_query = update_call[0][0]
    update_params = update_call[0][1]

    assert "metadata" in update_query.lower()

    metadata_json = None
    for value in update_params.values():
        if isinstance(value, str) and value.startswith("{"):
            try:
                metadata_json = json.loads(value)
                break
            except json.JSONDecodeError:
                pass

    assert metadata_json == {}


@pytest.mark.asyncio
async def test_update_thread_merges_metadata_when_provided():
    """Test that update_thread merges metadata correctly when provided."""
    # Create a mock data layer
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test", storage_client=None, show_logger=False
    )

    # Mock the execute_query method to return existing metadata
    existing_metadata = {"is_shared": True, "custom_field": "original"}

    async def mock_execute_query(query, params):
        if "SELECT" in query and "metadata" in query:
            # Return existing thread metadata
            return [{"metadata": json.dumps(existing_metadata)}]
        # For the UPDATE/INSERT, return None
        return None

    data_layer.execute_query = AsyncMock(side_effect=mock_execute_query)

    # Call update_thread with partial metadata update
    new_metadata = {"custom_field": "updated", "new_field": "added"}
    await data_layer.update_thread(
        thread_id="test-thread-123", name="Updated Name", metadata=new_metadata
    )

    # Verify execute_query was called twice (once for SELECT, once for UPDATE)
    assert data_layer.execute_query.call_count == 2

    # Get the UPDATE call
    update_call = data_layer.execute_query.call_args_list[1]
    update_params = update_call[0][1]

    # The metadata should be merged
    # Expected: {"is_shared": True, "custom_field": "updated", "new_field": "added"}
    # Find the JSON metadata in the params
    metadata_json = None
    for value in update_params.values():
        if isinstance(value, str) and value.startswith("{"):
            try:
                metadata_json = json.loads(value)
                break
            except json.JSONDecodeError:
                pass

    assert metadata_json is not None
    assert metadata_json.get("is_shared") is True
    assert metadata_json.get("custom_field") == "updated"
    assert metadata_json.get("new_field") == "added"


@pytest.mark.asyncio
async def test_update_thread_deletes_keys_with_none_values():
    """Test that update_thread deletes keys when value is None."""
    # Create a mock data layer
    data_layer = ChainlitDataLayer(
        database_url="postgresql://test", storage_client=None, show_logger=False
    )

    # Mock the execute_query method to return existing metadata
    existing_metadata = {
        "is_shared": True,
        "to_delete": "will be removed",
        "keep": "stays",
    }

    async def mock_execute_query(query, params):
        if "SELECT" in query and "metadata" in query:
            # Return existing thread metadata
            return [{"metadata": json.dumps(existing_metadata)}]
        # For the UPDATE/INSERT, return None
        return None

    data_layer.execute_query = AsyncMock(side_effect=mock_execute_query)

    # Call update_thread with None value to delete a key
    new_metadata = {"to_delete": None, "new_field": "added"}
    await data_layer.update_thread(thread_id="test-thread-123", metadata=new_metadata)

    # Verify execute_query was called twice
    assert data_layer.execute_query.call_count == 2

    # Get the UPDATE call
    update_call = data_layer.execute_query.call_args_list[1]
    update_params = update_call[0][1]

    # The metadata should have deleted "to_delete" key and added "new_field"
    # Expected: {"is_shared": True, "keep": "stays", "new_field": "added"}
    metadata_json = None
    for value in update_params.values():
        if isinstance(value, str) and value.startswith("{"):
            try:
                metadata_json = json.loads(value)
                break
            except json.JSONDecodeError:
                pass

    if metadata_json:
        # Verify "to_delete" is not in the merged metadata
        assert "to_delete" not in metadata_json
        # Verify "new_field" was added
        assert metadata_json.get("new_field") == "added"
        # Verify "is_shared" and "keep" are preserved
        assert metadata_json.get("is_shared") is True
        assert metadata_json.get("keep") == "stays"


@pytest.mark.asyncio
async def test_create_step_uses_nullif_for_output_and_input():
    """Empty-string output/input should not overwrite existing content.

    Regression test for https://github.com/Chainlit/chainlit/issues/2789
    The SQL uses NULLIF(EXCLUDED.output, '') so that an empty string from the
    initial Step.send() is treated as NULL by COALESCE, preventing it from
    overwriting non-empty content saved by a subsequent Step.update().
    """
    import inspect

    source = inspect.getsource(ChainlitDataLayer.create_step)

    assert "NULLIF(EXCLUDED.output, '')" in source, (
        "output should use NULLIF to treat empty string as NULL"
    )
    assert "NULLIF(EXCLUDED.input, '')" in source, (
        "input should use NULLIF to treat empty string as NULL"
    )


# --- Pool resilience -------------------------------------------------------


class FakeConnection:
    def __init__(self, side_effect=None):
        if side_effect is None:
            self.fetch = AsyncMock(return_value=[{"ok": 1}])
        else:
            self.fetch = AsyncMock(side_effect=side_effect)


class _FakeAcquire:
    def __init__(self, pool, timeout):
        self.pool = pool
        self.timeout = timeout

    async def __aenter__(self):
        self.pool.acquire_timeouts.append(self.timeout)
        if self.pool.acquire_error is not None:
            raise self.pool.acquire_error
        self.pool.acquired += 1
        return self.pool.connection

    async def __aexit__(self, *exc_info):
        return False


class FakePool:
    def __init__(self, connection=None, close=None):
        self.connection = connection or FakeConnection()
        self.closing = False
        self.acquire_error = None
        self.acquired = 0
        self.acquire_timeouts = []
        self.close = close or AsyncMock()
        self.terminate = Mock()

    def acquire(self, timeout=None):
        return _FakeAcquire(self, timeout)

    def is_closing(self):
        return self.closing


def _layer_with_pool(pool, **kwargs):
    layer = ChainlitDataLayer("postgresql://fake", **kwargs)
    layer.pool = pool  # type: ignore[assignment]
    return layer


def _gated_close():
    """A pool close() that blocks until the returned event is set."""
    release = asyncio.Event()
    started = asyncio.Event()

    async def close():
        started.set()
        await release.wait()

    return close, started, release


@pytest.fixture
def fake_create_pool(monkeypatch):
    calls = []

    async def create_pool(dsn, **kwargs):
        calls.append(kwargs)
        await asyncio.sleep(0.05)
        return FakePool()

    monkeypatch.setattr(cdl.asyncpg, "create_pool", create_pool)
    return calls


class TestPoolResilience:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            asyncpg.exceptions.ConnectionDoesNotExistError(
                "connection was closed in the middle of operation"
            ),
            asyncpg.exceptions.InterfaceError("connection is closed"),
        ],
    )
    async def test_connection_error_is_reraised_and_pool_kept(self, error, caplog):
        pool = FakePool(FakeConnection(side_effect=[error, [{"ok": 1}]]))
        layer = _layer_with_pool(pool)

        with caplog.at_level(logging.ERROR, logger="chainlit"):
            with pytest.raises(type(error)):
                await layer.execute_query("SELECT 1")

        pool.close.assert_not_called()
        pool.terminate.assert_not_called()
        assert layer.pool is pool
        assert await layer.execute_query("SELECT 1") == [{"ok": 1}]
        assert "Connection error" in caplog.text

    @pytest.mark.asyncio
    async def test_acquire_interface_error_is_reraised_and_pool_kept(self):
        pool = FakePool()
        pool.acquire_error = asyncpg.exceptions.InterfaceError("connection is closed")
        layer = _layer_with_pool(pool)

        with pytest.raises(asyncpg.exceptions.InterfaceError):
            await layer.execute_query("SELECT 1")

        pool.close.assert_not_called()
        pool.terminate.assert_not_called()
        assert layer.pool is pool

    @pytest.mark.asyncio
    async def test_closing_pool_is_replaced(self, monkeypatch, caplog):
        old_pool = FakePool()
        old_pool.closing = True
        new_pool = FakePool()

        async def create_pool(dsn, **kwargs):
            return new_pool

        monkeypatch.setattr(cdl.asyncpg, "create_pool", create_pool)
        layer = _layer_with_pool(old_pool)

        with caplog.at_level(logging.WARNING, logger="chainlit"):
            assert await layer.execute_query("SELECT 1") == [{"ok": 1}]

        assert layer.pool is new_pool
        assert new_pool.acquired == 1
        assert old_pool.acquired == 0
        old_pool.close.assert_not_awaited()
        assert "opening a new one" in caplog.text

    @pytest.mark.asyncio
    async def test_single_pool_created_under_concurrency(self, fake_create_pool):
        layer = ChainlitDataLayer("postgresql://fake")

        results = await asyncio.gather(
            *[layer.execute_query("SELECT 1") for _ in range(5)]
        )

        assert len(fake_create_pool) == 1
        assert results == [[{"ok": 1}]] * 5
        assert layer.pool.acquired == 5  # type: ignore[union-attr]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [({}, 60.0), ({"command_timeout": 5}, 5.0), ({"command_timeout": None}, None)],
    )
    async def test_timeouts_are_passed_through(
        self, fake_create_pool, kwargs, expected
    ):
        layer = ChainlitDataLayer("postgresql://fake", **kwargs)

        await layer.execute_query("SELECT 1")

        assert fake_create_pool == [{"command_timeout": expected}]
        assert layer.command_timeout == expected
        assert layer.pool.acquire_timeouts == [expected]  # type: ignore[union-attr]

    @pytest.mark.parametrize("value", [0, -1, True, float("nan"), float("inf"), "abc"])
    def test_constructor_rejects_invalid_timeout(self, value):
        with pytest.raises(ValueError, match="command_timeout"):
            ChainlitDataLayer("postgresql://fake", command_timeout=value)

    def test_positional_constructor_keeps_default_timeout(self):
        layer = ChainlitDataLayer("postgresql://x", None, False)

        assert layer.database_url == "postgresql://x"
        assert layer.storage_client is None
        assert layer.show_logger is False
        assert layer.command_timeout == 60.0

    @pytest.mark.asyncio
    async def test_subclass_without_super_init_can_query(self):
        class CustomLayer(ChainlitDataLayer):
            def __init__(self, database_url):
                self.database_url = database_url

            async def connect(self):
                self.pool = FakePool()  # type: ignore[assignment]

        layer = CustomLayer("postgresql://fake")

        assert await layer.execute_query("SELECT 1") == [{"ok": 1}]
        assert layer.pool.acquire_timeouts == [60.0]  # type: ignore[union-attr]

    @pytest.mark.asyncio
    async def test_subclass_connect_without_pool_raises(self):
        class NoPoolLayer(ChainlitDataLayer):
            async def connect(self):
                pass

        layer = NoPoolLayer("postgresql://fake")

        with pytest.raises(RuntimeError, match="did not create a connection pool"):
            await layer.execute_query("SELECT 1")

    @pytest.mark.asyncio
    async def test_cleanup_is_bounded(self, monkeypatch):
        # raising=False so the test fails on the hang, not the name, on old code.
        monkeypatch.setattr(cdl, "POOL_CLOSE_TIMEOUT", 0.05, raising=False)

        async def close_forever():
            await asyncio.Event().wait()

        pool = FakePool(close=close_forever)
        layer = _layer_with_pool(pool)

        await asyncio.wait_for(layer.cleanup(), 1)

        pool.terminate.assert_called_once()
        assert layer.pool is None

        await asyncio.wait_for(layer.cleanup(), 1)
        pool.terminate.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_does_not_overwrite_new_pool(self):
        close, started, release = _gated_close()
        old_pool = FakePool(close=close)
        new_pool = FakePool()
        layer = _layer_with_pool(old_pool)

        task = asyncio.create_task(layer.cleanup())
        await asyncio.wait_for(started.wait(), 1)
        layer.pool = new_pool  # type: ignore[assignment]
        release.set()
        await asyncio.wait_for(task, 1)

        assert layer.pool is new_pool
        old_pool.terminate.assert_not_called()

    @pytest.mark.asyncio
    async def test_close_cleans_up_when_storage_close_fails(self):
        storage_client = Mock()
        storage_client.close = AsyncMock(side_effect=RuntimeError("storage down"))
        pool = FakePool()
        layer = _layer_with_pool(pool, storage_client=storage_client)

        with pytest.raises(RuntimeError, match="storage down"):
            await layer.close()

        pool.close.assert_awaited_once()
        assert layer.pool is None

    @pytest.mark.asyncio
    async def test_timeout_is_reraised_and_pool_kept(self, caplog):
        pool = FakePool(FakeConnection(side_effect=[TimeoutError()]))
        layer = _layer_with_pool(pool)

        with caplog.at_level(logging.ERROR, logger="chainlit"):
            with pytest.raises(TimeoutError):
                await layer.execute_query("SELECT 1")

        pool.close.assert_not_called()
        assert layer.pool is pool
        assert "Database timeout" in caplog.text

    def test_pool_lock_works_across_event_loops(self, fake_create_pool):
        layer = ChainlitDataLayer("postgresql://fake")

        async def first_queries():
            # Two concurrent first queries contend for the pool lock.
            return await asyncio.gather(
                layer.execute_query("SELECT 1"), layer.execute_query("SELECT 1")
            )

        assert asyncio.run(first_queries()) == [[{"ok": 1}]] * 2
        asyncio.run(layer.cleanup())
        assert asyncio.run(first_queries()) == [[{"ok": 1}]] * 2
        assert len(fake_create_pool) == 2

    @pytest.mark.asyncio
    async def test_wait_for_pool_lock_is_bounded(self, caplog):
        connecting = asyncio.Event()
        never = asyncio.Event()

        class SlowConnectLayer(ChainlitDataLayer):
            async def connect(self):
                connecting.set()
                await never.wait()

        layer = SlowConnectLayer("postgresql://fake", command_timeout=0.1)
        first = asyncio.create_task(layer.execute_query("SELECT 1"))
        try:
            await asyncio.wait_for(connecting.wait(), 1)
            started = time.monotonic()
            with caplog.at_level(logging.ERROR, logger="chainlit"):
                with pytest.raises(TimeoutError):
                    await layer.execute_query("SELECT 1")
            assert time.monotonic() - started < 0.5
            assert "waiting for the database connection pool" in caplog.text
        finally:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first

        # The cancelled holder released the lock.
        assert not layer._pool_lock.locked()  # type: ignore[union-attr]

    @pytest.mark.asyncio
    async def test_failed_connects_are_not_serialised(self, monkeypatch):
        async def failing_create_pool(dsn, **kwargs):
            await asyncio.sleep(0.3)
            raise OSError("connection refused")

        monkeypatch.setattr(cdl.asyncpg, "create_pool", failing_create_pool)
        layer = ChainlitDataLayer("postgresql://fake", command_timeout=0.5)

        started = time.monotonic()
        results = await asyncio.gather(
            *[layer.execute_query("SELECT 1") for _ in range(5)],
            return_exceptions=True,
        )
        elapsed = time.monotonic() - started

        # Serialised, five 0.3 s attempts would take 1.5 s; bounded, the
        # callers still queued at 0.5 s give up then. Expect about 0.6 s.
        assert elapsed < 1.1
        assert all(isinstance(r, (OSError, TimeoutError)) for r in results)
        assert any(isinstance(r, TimeoutError) for r in results)
        assert layer.pool is None

    @pytest.mark.asyncio
    async def test_mock_pool_is_kept(self, monkeypatch):
        monkeypatch.setattr(
            cdl.asyncpg, "create_pool", AsyncMock(side_effect=AssertionError)
        )
        connection = MagicMock()
        connection.fetch = AsyncMock(return_value=[{"ok": 1}])
        pool = MagicMock()
        pool.acquire.return_value.__aenter__.return_value = connection
        layer = _layer_with_pool(pool)

        assert await layer.execute_query("SELECT 1") == [{"ok": 1}]
        assert layer.pool is pool
        pool.acquire.assert_called_once_with(timeout=60.0)

    @pytest.mark.asyncio
    async def test_pool_without_is_closing_is_kept(self, monkeypatch):
        monkeypatch.setattr(
            cdl.asyncpg, "create_pool", AsyncMock(side_effect=AssertionError)
        )
        inner = FakePool()

        class BarePool:
            def acquire(self, timeout=None):
                return inner.acquire(timeout)

        pool = BarePool()
        layer = _layer_with_pool(pool)

        assert await layer.execute_query("SELECT 1") == [{"ok": 1}]
        assert layer.pool is pool
        assert inner.acquired == 1

    @pytest.mark.asyncio
    async def test_timeout_log_without_limit(self, caplog):
        pool = FakePool(FakeConnection(side_effect=[TimeoutError()]))
        layer = _layer_with_pool(pool, command_timeout=None)

        with caplog.at_level(logging.ERROR, logger="chainlit"):
            with pytest.raises(TimeoutError):
                await layer.execute_query("SELECT 1")

        assert "Database timeout:" in caplog.text
        assert "None" not in caplog.text


class TestElementThreadScope:
    """Element deletes and upserts must stay within the element's thread."""

    STORED = {"id": "element-id", "objectKey": "alice/file.pdf", "threadId": "alice"}

    def _data_layer(self, storage_client=None) -> ChainlitDataLayer:
        data_layer = ChainlitDataLayer(
            database_url="postgresql://test",
            storage_client=storage_client,
            show_logger=False,
        )

        async def execute_query(query, params=None):
            params = params or {}
            if query.lstrip().startswith("SELECT"):
                # Emulate the database: honour a thread filter when one is given.
                if "thread_id" in params and params["thread_id"] != "alice":
                    return []
                return [self.STORED]
            return []

        data_layer.execute_query = AsyncMock(side_effect=execute_query)  # type: ignore[method-assign]
        return data_layer

    @pytest.mark.asyncio
    async def test_delete_element_keeps_storage_object_of_other_thread(
        self, mock_chainlit_context
    ):
        storage_client = AsyncMock()
        data_layer = self._data_layer(storage_client)

        async with mock_chainlit_context:
            await data_layer.delete_element("element-id", thread_id="bob")

        storage_client.delete_file.assert_not_called()

    @pytest.mark.asyncio
    async def test_delete_element_select_is_thread_scoped(self, mock_chainlit_context):
        """The SELECT that looks up the storage object to delete must itself
        be scoped to `thread_id`, with the placeholder parameters supplied
        in the order the `$1`/`$2` positions expect. A data layer that only
        scopes the final DELETE can still leak another thread's stored
        file: it is looked up (and deleted) via this SELECT first.
        """
        storage_client = AsyncMock()
        data_layer = self._data_layer(storage_client)

        async with mock_chainlit_context:
            await data_layer.delete_element("element-id", thread_id="bob")

        select_call = next(
            call
            for call in data_layer.execute_query.call_args_list
            if call.args[0].lstrip().startswith("SELECT")
        )
        query, params = select_call.args
        assert '"threadId" = $2' in query
        assert list(params.keys()) == ["id", "thread_id"]
        assert params["thread_id"] == "bob"

    @pytest.mark.asyncio
    async def test_delete_element_delete_is_thread_scoped(self, mock_chainlit_context):
        data_layer = self._data_layer(AsyncMock())

        async with mock_chainlit_context:
            await data_layer.delete_element("element-id", thread_id="bob")

        delete_call = next(
            call
            for call in data_layer.execute_query.call_args_list
            if call.args[0].lstrip().startswith("DELETE")
        )
        query, params = delete_call.args
        assert '"threadId" = $2' in query
        assert list(params.items()) == [("id", "element-id"), ("thread_id", "bob")]

    @pytest.mark.asyncio
    async def test_delete_element_in_its_own_thread(self, mock_chainlit_context):
        storage_client = AsyncMock()
        data_layer = self._data_layer(storage_client)

        async with mock_chainlit_context:
            await data_layer.delete_element("element-id", thread_id="alice")

        storage_client.delete_file.assert_awaited_once_with(object_key="alice/file.pdf")

    @pytest.mark.asyncio
    async def test_delete_element_without_thread_id_is_unchanged(
        self, mock_chainlit_context
    ):
        """Back-compat: no `thread_id` keeps the old, unscoped delete."""
        storage_client = AsyncMock()
        data_layer = self._data_layer(storage_client)

        async with mock_chainlit_context:
            await data_layer.delete_element("element-id")

        storage_client.delete_file.assert_awaited_once_with(object_key="alice/file.pdf")

    @pytest.mark.asyncio
    async def test_create_element_upsert_is_thread_scoped(self, mock_chainlit_context):
        from chainlit.element import CustomElement

        data_layer = self._data_layer()

        async with mock_chainlit_context:
            element = CustomElement(
                id="element-id", for_id="step-id", thread_id="bob", props={}
            )
            await data_layer.create_element(element)

        upsert = next(
            call.args[0]
            for call in data_layer.execute_query.call_args_list
            if 'INSERT INTO "Element"' in call.args[0]
        )
        assert 'WHERE "Element"."threadId" = EXCLUDED."threadId"' in upsert


class TestCommandTimeoutFromEnv:
    def test_unset_gives_default(self, monkeypatch):
        monkeypatch.delenv("DATABASE_COMMAND_TIMEOUT", raising=False)
        assert cdl.command_timeout_from_env() == 60.0

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("", 60.0),
            ("  ", 60.0),
            ("0", None),
            ("0.0", None),
            ("00", None),
            ("none", None),
            ("None", None),
            ("2.5", 2.5),
        ],
    )
    def test_valid_values(self, monkeypatch, raw, expected):
        monkeypatch.setenv("DATABASE_COMMAND_TIMEOUT", raw)
        assert cdl.command_timeout_from_env() == expected

    @pytest.mark.parametrize("raw", ["-1", "abc", "nan", "inf"])
    def test_invalid_values(self, monkeypatch, raw):
        monkeypatch.setenv("DATABASE_COMMAND_TIMEOUT", raw)
        with pytest.raises(ValueError, match="DATABASE_COMMAND_TIMEOUT"):
            cdl.command_timeout_from_env()


@pytest.mark.asyncio
async def test_get_element_without_props():
    """Rows with SQL NULL `props` load, as they do in the thread reader."""
    data_layer = ChainlitDataLayer(database_url="postgresql://test", show_logger=False)
    row = {
        "id": "element-id",
        "threadId": "thread-id",
        "stepId": "step-id",
        "metadata": "{}",
        "name": "file.txt",
        "display": "inline",
        "size": None,
        "language": None,
        "page": None,
        "props": None,
    }
    data_layer.execute_query = AsyncMock(return_value=[row])  # type: ignore[method-assign]

    element = await data_layer.get_element("thread-id", "element-id")

    assert element is not None
    assert element["props"] == {}

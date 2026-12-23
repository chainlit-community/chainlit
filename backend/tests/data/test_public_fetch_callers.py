"""Call-site tests for chainlit.security.public_fetch.fetch_public_url."""

import importlib
import sys
import types
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from chainlit.data.dynamodb import DynamoDBDataLayer
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer
from chainlit.data.storage_clients.base import BaseStorageClient
from chainlit.element import Text


@pytest.fixture
def url_element():
    return Text(
        id="element-url-1",
        name="file.txt",
        mime="text/plain",
        url="https://cdn.example/file.txt",
        for_id="step-1",
        thread_id="thread-1",
    )


async def test_sql_alchemy_create_element_fetches_url_via_public_fetch(
    monkeypatch, mock_chainlit_context, mock_storage_client, url_element
):
    fetch = AsyncMock(return_value=b"remote-bytes")
    monkeypatch.setattr("chainlit.data.sql_alchemy.fetch_public_url", fetch)

    layer = SQLAlchemyDataLayer.__new__(SQLAlchemyDataLayer)
    layer.show_logger = False
    layer.storage_provider = mock_storage_client
    layer.execute_sql = AsyncMock(return_value=[])
    layer._get_user_id_by_thread = AsyncMock(return_value="user-1")

    async with mock_chainlit_context:
        await layer.create_element(url_element)

    fetch.assert_awaited_once_with(url_element.url)
    mock_storage_client.upload_file.assert_awaited_once()
    assert mock_storage_client.upload_file.await_args.kwargs["data"] == b"remote-bytes"


async def test_dynamodb_create_element_fetches_url_via_public_fetch(
    monkeypatch, mock_chainlit_context, url_element
):
    fetch = AsyncMock(return_value=b"remote-bytes")
    monkeypatch.setattr("chainlit.data.dynamodb.fetch_public_url", fetch)

    storage = AsyncMock(spec=BaseStorageClient)
    storage.upload_file.return_value = {
        "url": "https://storage.example/uploaded.txt",
        "object_key": "key",
    }
    client = MagicMock()
    layer = DynamoDBDataLayer(
        table_name="test-table", client=client, storage_provider=storage
    )

    async with mock_chainlit_context:
        await layer.create_element(url_element)

    fetch.assert_awaited_once_with(url_element.url)
    storage.upload_file.assert_awaited_once()
    assert storage.upload_file.await_args.kwargs["data"] == b"remote-bytes"
    client.put_item.assert_called_once()


async def test_slack_send_element_fetches_url_via_public_fetch(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake-bot-token")
    from chainlit.slack.app import SlackEmitter

    fetch = AsyncMock(return_value=b"slack-bytes")
    monkeypatch.setattr("chainlit.slack.app.fetch_public_url", fetch)

    session = Mock()
    session.files = {}
    app = Mock()
    app.client.files_upload_v2 = AsyncMock()
    emitter = SlackEmitter(session, app, "channel-1", AsyncMock(), thread_ts="ts-1")

    await emitter.send_element(
        {
            "display": "inline",
            "url": "https://cdn.example/file.txt",
            "name": "file.txt",
        }
    )

    fetch.assert_awaited_once_with("https://cdn.example/file.txt")
    app.client.files_upload_v2.assert_awaited_once()
    assert app.client.files_upload_v2.await_args.kwargs["file"] == b"slack-bytes"


async def test_discord_send_element_fetches_url_via_public_fetch(monkeypatch):
    from chainlit.discord.app import DiscordEmitter

    fetch = AsyncMock(return_value=b"discord-bytes")
    monkeypatch.setattr("chainlit.discord.app.fetch_public_url", fetch)

    session = Mock()
    session.files = {}
    channel = AsyncMock()
    emitter = DiscordEmitter(session, channel)

    await emitter.send_element(
        {
            "display": "inline",
            "url": "https://cdn.example/file.txt",
            "name": "file.txt",
        }
    )

    fetch.assert_awaited_once_with("https://cdn.example/file.txt")
    channel.send.assert_awaited_once()
    assert "file" in channel.send.await_args.kwargs


async def test_langflow_load_flow_sets_http_timeout(monkeypatch):
    import chainlit.utils as utils

    monkeypatch.setattr(utils, "check_module_version", lambda *args, **kwargs: True)
    fake_langflow = types.ModuleType("langflow")
    fake_langflow.load_flow_from_json = Mock(return_value="flow-object")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "langflow", fake_langflow)

    sys.modules.pop("chainlit.langflow", None)
    module = importlib.import_module("chainlit.langflow")
    try:
        response = Mock(status_code=200, text="")
        response.json.return_value = {"nodes": []}
        client = AsyncMock()
        client.get.return_value = response
        client_context = AsyncMock()
        client_context.__aenter__.return_value = client
        client_context.__aexit__.return_value = False
        monkeypatch.setattr(module.httpx, "AsyncClient", lambda *a, **k: client_context)

        flow = await module.load_flow("https://schema.example/flow.json")

        assert flow == "flow-object"
        client.get.assert_awaited_once_with(
            "https://schema.example/flow.json", timeout=30.0
        )
        fake_langflow.load_flow_from_json.assert_called_once_with(
            flow={"nodes": []}, tweaks=None
        )
    finally:
        sys.modules.pop("chainlit.langflow", None)

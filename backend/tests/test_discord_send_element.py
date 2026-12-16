# tests/test_discord_send_element.py
from unittest.mock import AsyncMock, Mock, patch

import pytest

from chainlit.discord.app import DiscordEmitter
from chainlit.session import HTTPSession


@pytest.mark.asyncio
async def test_send_element_downloads_url_via_httpx2():
    """
    send_element should download a non-persisted element's `url` with
    httpx2 and forward the bytes to the channel as a discord.File.
    """
    session = HTTPSession(id="sess-1", client_type="discord")
    channel = Mock()
    channel.send = AsyncMock()
    emitter = DiscordEmitter(session=session, channel=channel)

    mock_response = Mock(status_code=200, content=b"file-bytes")
    with patch("httpx2.AsyncClient") as mock_client:
        mock_client.return_value.__aenter__.return_value.get = AsyncMock(
            return_value=mock_response
        )
        await emitter.send_element(
            {
                "display": "inline",
                "url": "https://example.com/file.bin",
                "name": "file.bin",
                "chainlitKey": None,
            }
        )
        mock_client.return_value.__aenter__.return_value.get.assert_awaited_once_with(
            "https://example.com/file.bin"
        )

    channel.send.assert_awaited_once()
    file_obj = channel.send.await_args.kwargs["file"]
    assert file_obj.fp.getvalue() == b"file-bytes"
    assert file_obj.filename == "file.bin"

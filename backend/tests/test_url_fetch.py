"""SSRF-safe URL fetching for element persistence and Langflow schemas."""

import socket
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web

import chainlit.url_fetch as url_fetch


@pytest.fixture(autouse=True)
def clear_url_fetch_environment(monkeypatch):
    for name in (
        "CHAINLIT_URL_FETCH_ALLOW_PRIVATE",
        "CHAINLIT_URL_FETCH_ALLOW_USERINFO",
        "CHAINLIT_URL_FETCH_TIMEOUT",
        "CHAINLIT_URL_FETCH_MAX_BYTES",
    ):
        monkeypatch.delenv(name, raising=False)


def dns_result(address, port):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


def public_dns(monkeypatch):
    original = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        if host in {"public.test", "other.test"}:
            return dns_result("93.184.216.34", port)
        return original(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@asynccontextmanager
async def local_server(handler):
    app_ = web.Application()
    app_.router.add_route("*", "/{path:.*}", handler)
    runner = web.AppRunner(app_)
    await runner.setup()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    site = web.SockSite(runner, listener)
    await site.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        await runner.cleanup()
        listener.close()


class FakeContent:
    def __init__(self, chunks=()):
        self.chunks = chunks

    async def iter_chunked(self, chunk_size):
        assert chunk_size > 0
        for chunk in self.chunks:
            yield chunk


class FakeResponse:
    def __init__(self, status=200, headers=None, chunks=()):
        self.status = status
        self.headers = headers or {}
        self.content = FakeContent(chunks)
        self.content_length = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/secret",
        "http://localhost/secret",
        "http://10.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/secret",
        "http://[::ffff:127.0.0.1]/secret",
        "file:///etc/passwd",
        "ftp://127.0.0.1/file",
    ],
)
async def test_fetch_rejects_internal_targets_before_request(monkeypatch, url):
    get = AsyncMock()
    monkeypatch.setattr(aiohttp.ClientSession, "get", get)

    with pytest.raises(url_fetch.URLFetchPolicyError):
        await url_fetch.fetch_url_bytes(url)

    get.assert_not_awaited()


async def test_fetch_rejects_mixed_public_and_private_dns(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: (
            dns_result("93.184.216.34", port) + dns_result("127.0.0.1", port)
        ),
    )
    get = AsyncMock()
    monkeypatch.setattr(aiohttp.ClientSession, "get", get)

    with pytest.raises(url_fetch.URLFetchPolicyError):
        await url_fetch.fetch_url_bytes("http://public.test/resource")

    get.assert_not_awaited()


async def test_fetch_enforces_byte_cap(monkeypatch):
    public_dns(monkeypatch)
    get = AsyncMock(return_value=FakeResponse(chunks=[b"x" * 64]))
    monkeypatch.setattr(aiohttp.ClientSession, "get", get)

    with pytest.raises(url_fetch.URLFetchTooLargeError):
        await url_fetch.fetch_url_bytes("http://public.test/big", max_bytes=8)


async def test_fetch_blocks_redirect_to_private_address(monkeypatch):
    public_dns(monkeypatch)
    target_requests = []

    async def handler(request):
        target_requests.append(request.path)
        return web.Response(body=b"secret")

    get = AsyncMock(
        return_value=FakeResponse(
            status=302,
            headers={"Location": "http://127.0.0.1/secret"},
        )
    )
    monkeypatch.setattr(aiohttp.ClientSession, "get", get)

    async with local_server(handler) as base_url:
        get.return_value = FakeResponse(
            status=302, headers={"Location": f"{base_url}/secret"}
        )
        with pytest.raises(url_fetch.URLFetchPolicyError):
            await url_fetch.fetch_url_bytes("http://public.test/start")

    assert get.await_count == 1
    assert target_requests == []


async def test_fetch_allows_same_origin_redirect(monkeypatch):
    public_dns(monkeypatch)
    get = AsyncMock(
        side_effect=[
            FakeResponse(status=302, headers={"Location": "/final"}),
            FakeResponse(chunks=[b"redirected"]),
        ]
    )
    monkeypatch.setattr(aiohttp.ClientSession, "get", get)

    result = await url_fetch.fetch_url_bytes("http://public.test/start")

    assert result == b"redirected"


async def test_fetch_private_opt_in_allows_local_server(monkeypatch):
    async def handler(request):
        return web.Response(body=b"local-content")

    public_dns(monkeypatch)
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "true")

    async with local_server(handler) as base_url:
        result = await url_fetch.fetch_url_bytes(
            f"{base_url.replace('127.0.0.1', 'localhost')}/file"
        )

    assert result == b"local-content"

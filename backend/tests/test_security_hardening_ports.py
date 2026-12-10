"""Regression tests for security fixes ported from the chainlit-ng fork.

Covers: SSRF-safe element URL fetching, browser Origin/CSRF guard,
session-cookie validation, cookie Secure flag, fail-closed auth
configuration, bounded thread pagination, and bounded MCP tool listing.
"""

import logging
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from aiohttp import web
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

import chainlit.auth as auth_module
import chainlit.mcp_protocol as mcp_protocol
import chainlit.url_fetch as url_fetch
from chainlit.auth import ensure_auth_configuration, ensure_jwt_secret
from chainlit.auth.cookie import _get_cookie_secure, _secure_for_request
from chainlit.config import config
from chainlit.origin_guard import _csrf_guard, _require_same_origin
from chainlit.server import app
from chainlit.types import Pagination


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


def make_request(method="POST", path="/project/file", origin=None, scheme="https"):
    headers = [(b"host", b"app.example")]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "scheme": scheme,
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope)


def test_require_same_origin_allows_same_and_absent_origin():
    _require_same_origin(make_request(origin="https://app.example"))
    _require_same_origin(make_request(origin=None))


def test_require_same_origin_rejects_cross_origin():
    with pytest.raises(HTTPException) as excinfo:
        _require_same_origin(make_request(origin="https://evil.example"))
    assert excinfo.value.status_code == 403


def test_require_same_origin_rejects_https_downgrade():
    with pytest.raises(HTTPException):
        _require_same_origin(make_request(origin="http://app.example", scheme="https"))


def test_require_same_origin_wildcard_allowlist_does_not_bypass(monkeypatch):
    monkeypatch.setattr(config.project, "allow_origins", ["*"])
    with pytest.raises(HTTPException):
        _require_same_origin(make_request(origin="https://evil.example"))


def test_require_same_origin_explicit_allowlist_entry_is_trusted(monkeypatch):
    monkeypatch.setattr(config.project, "allow_origins", ["https://portal.example"])
    _require_same_origin(make_request(origin="https://portal.example"))


async def test_csrf_guard_skips_safe_methods_and_webhooks():
    await _csrf_guard(make_request(method="GET", origin="https://evil.example"))
    await _csrf_guard(
        make_request(method="POST", path="/slack/events", origin="https://evil.example")
    )
    with pytest.raises(HTTPException):
        await _csrf_guard(make_request(method="POST", origin="https://evil.example"))


@pytest.fixture
def client():
    return TestClient(app, base_url="http://internal:8000")


def test_set_session_cookie_rejects_invalid_session_id(client):
    response = client.post("/set-session-cookie", json={"session_id": "bad/session"})
    assert response.status_code == 400


def test_set_session_cookie_accepts_valid_session_id(client, monkeypatch):
    monkeypatch.delenv("CHAINLIT_URL", raising=False)
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "Secure" not in set_cookie
    assert "SameSite=lax" in set_cookie


def test_set_session_cookie_rejects_cross_origin(client):
    response = client.post(
        "/set-session-cookie",
        headers={"Origin": "https://evil.example"},
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 403


def test_set_session_cookie_is_secure_behind_https_proxy(client, monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL", "https://public.example")
    response = client.post(
        "/set-session-cookie",
        headers={"Origin": "https://public.example", "Host": "internal:8000"},
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 200
    assert "Secure" in response.headers["set-cookie"]


def test_get_cookie_secure_env_forcing(monkeypatch):
    monkeypatch.setattr("chainlit.auth.cookie._cookie_samesite", "lax")
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "true")
    assert _get_cookie_secure() is True
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    assert _get_cookie_secure() is False
    monkeypatch.delenv("CHAINLIT_COOKIE_SECURE")
    assert _get_cookie_secure() is False
    monkeypatch.setattr("chainlit.auth.cookie._cookie_samesite", "none")
    assert _get_cookie_secure() is True
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "sometimes")
    with pytest.raises(ValueError, match="CHAINLIT_COOKIE_SECURE"):
        _get_cookie_secure()


def test_secure_for_request_detects_https(monkeypatch):
    monkeypatch.setattr("chainlit.auth.cookie._cookie_secure", False)
    monkeypatch.delenv("CHAINLIT_URL", raising=False)
    https_request = SimpleNamespace(url=SimpleNamespace(scheme="https"))
    http_request = SimpleNamespace(url=SimpleNamespace(scheme="http"))
    assert _secure_for_request(https_request) is True
    assert _secure_for_request(http_request) is False
    monkeypatch.setenv("CHAINLIT_URL", "https://public.example")
    assert _secure_for_request(http_request) is True


def test_short_jwt_secret_warns_when_login_is_required(monkeypatch, caplog):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "too-short")
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=True))
    with caplog.at_level(logging.WARNING, logger="chainlit"):
        assert ensure_jwt_secret() is None
    assert "shorter than 32 characters" in caplog.text


def test_short_jwt_secret_is_tolerated_without_login(monkeypatch):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "too-short")
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=False))
    assert ensure_jwt_secret() is None


def test_long_jwt_secret_passes_when_login_required(monkeypatch):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "x" * 64)
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=True))
    assert ensure_jwt_secret() is None


def test_oauth_callback_without_provider_fails_closed(monkeypatch):
    monkeypatch.delenv("CHAINLIT_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.delenv("CHAINLIT_CUSTOM_AUTH", raising=False)
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=False))
    monkeypatch.setattr(auth_module, "is_oauth_enabled", Mock(return_value=False))
    monkeypatch.setattr(config.code, "oauth_callback", object())
    monkeypatch.setattr(config.code, "password_auth_callback", None)
    monkeypatch.setattr(config.code, "header_auth_callback", None)
    with pytest.raises(ValueError, match="OAuth callback is registered"):
        ensure_auth_configuration()


def test_oauth_misconfiguration_can_be_opted_out_explicitly(monkeypatch):
    monkeypatch.setenv("CHAINLIT_ALLOW_ANONYMOUS", "1")
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=False))
    monkeypatch.setattr(auth_module, "is_oauth_enabled", Mock(return_value=False))
    monkeypatch.setattr(config.code, "oauth_callback", object())
    monkeypatch.setattr(config.code, "password_auth_callback", None)
    monkeypatch.setattr(config.code, "header_auth_callback", None)
    assert ensure_auth_configuration() is None


def test_pagination_first_is_bounded():
    assert Pagination(first=1).first == 1
    assert Pagination(first=1000).first == 1000
    with pytest.raises(ValidationError):
        Pagination(first=0)
    with pytest.raises(ValidationError):
        Pagination(first=1001)
    with pytest.raises(ValidationError):
        Pagination(first=2147483647)


class FakeMcpSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    async def list_tools(self, params=None):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        tools, cursor = page
        return SimpleNamespace(tools=tools, next_cursor=cursor)


def tool_page(count):
    return [SimpleNamespace(name=f"tool-{i}") for i in range(count)]


async def test_mcp_listing_truncates_at_item_cap():
    session = FakeMcpSession([(tool_page(600), "a"), (tool_page(600), None)])
    tools = await mcp_protocol.list_all_tools(session)
    assert len(tools) == mcp_protocol.MCP_MAX_LIST_ITEMS


async def test_mcp_listing_truncates_cursor_loops_at_page_cap():
    session = FakeMcpSession([(tool_page(1), "x")])
    tools = await mcp_protocol.list_all_tools(session)
    assert len(tools) == mcp_protocol.MCP_MAX_LIST_PAGES


async def test_mcp_listing_times_out_with_empty_list(monkeypatch):
    monkeypatch.setattr(mcp_protocol, "MCP_REQUEST_TIMEOUT_SECONDS", 0.05)

    class SlowSession:
        async def list_tools(self, params=None):
            await asyncio_sleep()

    async def asyncio_sleep():
        import asyncio

        await asyncio.sleep(10)

    tools = await mcp_protocol.list_tools_bounded(SlowSession(), "slow")
    assert tools == []

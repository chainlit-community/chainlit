# Cross-origin protection tests.
#
# The decision-rules table is adapted from Go's net/http.CrossOriginProtection
# tests: Copyright 2009 The Go Authors. All rights reserved. Use of this
# source code is governed by a BSD-style license (https://go.dev/LICENSE).
# The ASGI middleware approach follows modern-csrf and
# asgi-cross-origin-protection (both MIT).

import pytest
from fastapi.testclient import TestClient

from chainlit.config import config
from chainlit.security.csrf import CrossOriginProtectionMiddleware, _is_allowed
from chainlit.server import app


@pytest.fixture(autouse=True)
def reset_allow_origins(monkeypatch):
    monkeypatch.setattr(config.project, "allow_origins", ["*"])


def make_scope(
    method="POST",
    path="/project/file",
    origin=None,
    host="app.example",
    sec_fetch_site=None,
    scheme="http",
):
    headers = []
    if host is not None:
        headers.append((b"host", host.encode("latin-1")))
    if origin is not None:
        headers.append((b"origin", origin.encode("latin-1")))
    if sec_fetch_site is not None:
        headers.append((b"sec-fetch-site", sec_fetch_site.encode("latin-1")))
    return {
        "type": "http",
        "method": method,
        "path": path,
        "scheme": scheme,
        "headers": headers,
        "query_string": b"",
    }


# ── Decision-rules table ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("label", "scope_kwargs", "allow_origins", "expected"),
    [
        # Neither header: non-browser/API clients are allowed.
        ("no headers", {}, ["*"], True),
        # Safe methods are never checked.
        (
            "GET cross-site",
            {
                "method": "GET",
                "origin": "https://evil.example",
                "sec_fetch_site": "cross-site",
            },
            ["*"],
            True,
        ),
        (
            "OPTIONS cross-site",
            {
                "method": "OPTIONS",
                "origin": "https://evil.example",
                "sec_fetch_site": "cross-site",
            },
            ["*"],
            True,
        ),
        # Same-host origin matches regardless of scheme (TLS proxy case).
        (
            "scheme mismatch proxy",
            {"origin": "https://app.example", "scheme": "http"},
            ["*"],
            True,
        ),
        (
            "http origin on https host",
            {"origin": "http://app.example", "scheme": "https"},
            ["*"],
            True,
        ),
        (
            "same host and port",
            {"origin": "https://app.example:8443", "host": "app.example:8443"},
            ["*"],
            True,
        ),
        (
            "default origin port vs host with no port",
            {"origin": "https://app.example:443", "host": "app.example"},
            ["*"],
            True,
        ),
        (
            "origin with no port vs host default port",
            {"origin": "https://app.example", "host": "app.example:443"},
            ["*"],
            True,
        ),
        # Different host/port rejected.
        (
            "different host",
            {"origin": "https://evil.example"},
            ["*"],
            False,
        ),
        (
            "different port on origin",
            {"origin": "https://app.example:8443", "host": "app.example"},
            ["*"],
            False,
        ),
        (
            "different port on host",
            {"origin": "https://app.example", "host": "app.example:8443"},
            ["*"],
            False,
        ),
        (
            "missing host header with origin",
            {"origin": "https://app.example", "host": None},
            ["*"],
            False,
        ),
        (
            "invalid origin",
            {"origin": "null"},
            ["*"],
            False,
        ),
        # Sec-Fetch-Site takes precedence unless the origin is allowlisted.
        (
            "sec-fetch same-origin without origin",
            {"sec_fetch_site": "same-origin"},
            ["*"],
            True,
        ),
        (
            "sec-fetch none without origin",
            {"sec_fetch_site": "none"},
            ["*"],
            True,
        ),
        (
            "sec-fetch same-site rejected",
            {"origin": "https://app.example", "sec_fetch_site": "same-site"},
            ["*"],
            False,
        ),
        (
            "sec-fetch cross-site rejected",
            {"origin": "https://app.example", "sec_fetch_site": "cross-site"},
            ["*"],
            False,
        ),
        # Explicit allowlist trusts cross-site browser frontends.
        (
            "copilot allowlisted cross-site",
            {"origin": "https://copilot.example", "sec_fetch_site": "cross-site"},
            ["https://copilot.example"],
            True,
        ),
        (
            "allowlist default port normalization",
            {"origin": "https://copilot.example"},
            ["https://copilot.example:443"],
            True,
        ),
        (
            "allowlist is scheme sensitive",
            {"origin": "http://copilot.example"},
            ["https://copilot.example"],
            False,
        ),
        (
            "wildcard does not bypass",
            {"origin": "https://copilot.example", "sec_fetch_site": "cross-site"},
            ["*"],
            False,
        ),
        # Webhook / OAuth callback exemptions.
        (
            "slack webhook exempt",
            {
                "path": "/slack/events",
                "origin": "https://slack.example",
                "sec_fetch_site": "cross-site",
            },
            ["*"],
            True,
        ),
        (
            "teams webhook exempt",
            {
                "path": "/teams/events",
                "origin": "https://teams.example",
                "sec_fetch_site": "cross-site",
            },
            ["*"],
            True,
        ),
        (
            "azure hybrid callback exempt",
            {
                "path": "/auth/oauth/azure-ad-hybrid/callback",
                "origin": "https://login.microsoftonline.com",
                "sec_fetch_site": "cross-site",
            },
            ["*"],
            True,
        ),
    ],
)
def test_cross_origin_decision_table(
    monkeypatch, label, scope_kwargs, allow_origins, expected
):
    monkeypatch.setattr(config.project, "allow_origins", allow_origins)
    scope = make_scope(**scope_kwargs)
    assert _is_allowed(scope) is expected, label


# ── Real-app tests ──────────────────────────────────────────────────────────


def make_client(base_url="http://app.example"):
    return TestClient(app, base_url=base_url)


def test_app_allows_same_origin_state_change():
    response = make_client().post(
        "/set-session-cookie",
        headers={"Origin": "http://app.example"},
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 200, response.text


def test_app_allows_https_origin_behind_http_tls_proxy():
    # The ASGI scheme is http behind the proxy; the browser sends https.
    response = make_client("http://app.example").post(
        "/set-session-cookie",
        headers={"Origin": "https://app.example"},
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 200, response.text


def test_app_rejects_unlisted_copilot_origin(monkeypatch):
    monkeypatch.setattr(config.project, "allow_origins", [])
    response = make_client().post(
        "/set-session-cookie",
        headers={
            "Origin": "https://copilot.example",
            "Sec-Fetch-Site": "cross-site",
        },
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-origin request rejected"


def test_app_allows_listed_copilot_origin(monkeypatch):
    monkeypatch.setattr(config.project, "allow_origins", ["https://copilot.example"])
    response = make_client().post(
        "/set-session-cookie",
        headers={
            "Origin": "https://copilot.example",
            "Sec-Fetch-Site": "cross-site",
        },
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 200, response.text


def test_app_rejects_cross_origin_upload_before_body_parsing():
    response = make_client().post(
        "/project/file",
        headers={
            "Origin": "https://evil.example",
            "Content-Type": "multipart/form-data; boundary=not-a-real-boundary",
        },
        content=b"this is not a valid multipart body",
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-origin request rejected"


def test_app_allows_same_origin_upload_past_origin_middleware():
    response = make_client().post(
        "/project/file",
        headers={
            "Origin": "http://app.example",
            "Content-Type": "multipart/form-data; boundary=not-a-real-boundary",
        },
        content=b"this is not a valid multipart body",
    )
    # The request reaches FastAPI (and fails body/session validation), rather
    # than being rejected by the origin middleware.
    assert response.status_code != 403


def test_set_session_cookie_rejects_invalid_session_id():
    response = make_client().post(
        "/set-session-cookie", json={"session_id": "bad/session"}
    )
    assert response.status_code == 400


# ── ASGI middleware behaviour ───────────────────────────────────────────────


async def test_middleware_rejects_without_calling_inner_app_or_body():
    inner_called = False

    async def inner_app(scope, receive, send):
        nonlocal inner_called
        inner_called = True

    async def receive():
        raise AssertionError("request body should not be read")

    messages = []

    async def send(message):
        messages.append(message)

    middleware = CrossOriginProtectionMiddleware(inner_app)
    await middleware(
        make_scope(origin="https://evil.example"),
        receive,
        send,
    )

    assert inner_called is False
    assert messages[0]["type"] == "http.response.start"
    assert messages[0]["status"] == 403
    assert messages[1]["body"] == b'{"detail":"Cross-origin request rejected"}'


async def test_middleware_passes_allowed_requests_to_inner_app():
    called = False

    async def inner_app(scope, receive, send):
        nonlocal called
        called = True
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    messages = []

    async def send(message):
        messages.append(message)

    middleware = CrossOriginProtectionMiddleware(inner_app)
    await middleware(make_scope(origin="https://app.example"), receive, send)

    assert called is True
    assert messages[0]["status"] == 204

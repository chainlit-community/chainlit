"""Browser Origin/CSRF guard and session-cookie validation."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from chainlit.config import config
from chainlit.origin_guard import _csrf_guard, _require_same_origin
from chainlit.server import app


@pytest.fixture(autouse=True)
def clear_chainlit_url(monkeypatch):
    monkeypatch.delenv("CHAINLIT_URL", raising=False)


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


def test_require_same_origin_allows_explicit_default_port_in_chainlit_url(monkeypatch):
    # Browsers serialize https://app.example (no :443); CHAINLIT_URL often
    # carries the explicit port. They are the same origin.
    monkeypatch.setenv("CHAINLIT_URL", "https://app.example:443")
    _require_same_origin(make_request(origin="https://app.example"))


def test_require_same_origin_allows_explicit_default_port_in_origin(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL", "http://app.example")
    _require_same_origin(make_request(origin="http://app.example:80", scheme="http"))


def test_require_same_origin_allows_explicit_default_port_in_allowlist(monkeypatch):
    monkeypatch.setattr(config.project, "allow_origins", ["https://portal.example:443"])
    _require_same_origin(make_request(origin="https://portal.example"))


def test_require_same_origin_rejects_nondefault_port_mismatch(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL", "https://app.example:443")
    with pytest.raises(HTTPException) as excinfo:
        _require_same_origin(make_request(origin="https://app.example:8443"))
    assert excinfo.value.status_code == 403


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


def test_set_session_cookie_accepts_valid_session_id(client):
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    assert "X-Chainlit-Session-id=valid-session" in response.headers["set-cookie"]


def test_set_session_cookie_rejects_cross_origin(client):
    response = client.post(
        "/set-session-cookie",
        headers={"Origin": "https://evil.example"},
        json={"session_id": "valid-session"},
    )
    assert response.status_code == 403

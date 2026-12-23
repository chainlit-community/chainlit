"""Auth cookie Secure modes, OAuth state cookie, sticky cookie, JWT warning."""

import logging
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

import chainlit.auth as auth_module
import chainlit.auth.cookie as cookie_module
from chainlit.auth import ensure_jwt_secret
from chainlit.auth.cookie import (
    _cookie_secure_mode,
    _secure_for_request,
    clear_oauth_state_cookie,
    set_auth_cookie,
    set_oauth_state_cookie,
)
from chainlit.server import app


@pytest.fixture(autouse=True)
def clear_cookie_environment(monkeypatch):
    for name in (
        "CHAINLIT_URL",
        "CHAINLIT_COOKIE_SECURE",
        "CHAINLIT_COOKIE_SAMESITE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cookie_module, "_cookie_samesite", "lax")


def make_request(
    scheme="http",
    host="app.example",
    headers=None,
    client_host="127.0.0.1",
):
    raw_headers = [(b"host", host.encode())]
    for key, value in (headers or {}).items():
        raw_headers.append((key.lower().encode(), value.encode()))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "scheme": scheme,
        "headers": raw_headers,
        "query_string": b"",
        "server": ("app.example", 80),
        "client": (client_host, 50000),
        "root_path": "",
    }
    return Request(scope)


# ── CHAINLIT_COOKIE_SECURE parsing ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "auto"),
        ("", "auto"),
        ("   ", "auto"),
        ("auto", "auto"),
        ("AUTO", "auto"),
        ("true", "true"),
        ("1", "true"),
        ("false", "false"),
        ("0", "false"),
    ],
)
def test_cookie_secure_mode_parsing(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("CHAINLIT_COOKIE_SECURE", raising=False)
    else:
        monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", raw)
    assert _cookie_secure_mode() == expected


def test_cookie_secure_mode_invalid_raises(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "sometimes")
    with pytest.raises(ValueError, match="CHAINLIT_COOKIE_SECURE"):
        _cookie_secure_mode()


# ── _secure_for_request auto/explicit behaviour ────────────────────────────


def test_secure_for_request_auto_http_is_not_secure():
    assert _secure_for_request(make_request()) is False


def test_secure_for_request_auto_https_scheme():
    assert _secure_for_request(make_request(scheme="https")) is True


def test_secure_for_request_auto_chainlit_url_https(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL", "https://public.example")
    assert _secure_for_request(make_request()) is True


def test_secure_for_request_auto_forwarded_proto_https():
    assert (
        _secure_for_request(make_request(headers={"x-forwarded-proto": "https"}))
        is True
    )
    assert (
        _secure_for_request(make_request(headers={"x-forwarded-proto": "https, http"}))
        is True
    )


def test_secure_for_request_auto_https_origin_same_host():
    assert (
        _secure_for_request(
            make_request(
                host="app.example",
                headers={"origin": "https://app.example"},
            )
        )
        is True
    )


@pytest.mark.parametrize(
    "origin",
    [
        "https://other.example",
        "http://app.example",
        "not a url",
    ],
)
def test_secure_for_request_auto_rejects_mismatched_or_http_origin(origin):
    assert _secure_for_request(make_request(headers={"origin": origin})) is False


def test_secure_for_request_explicit_true_forces_secure(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "true")
    assert _secure_for_request(make_request(scheme="http")) is True


def test_secure_for_request_explicit_false_disables_auto_detection(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    https_request = make_request(
        scheme="https",
        headers={
            "x-forwarded-proto": "https",
            "origin": "https://app.example",
        },
    )
    monkeypatch.setenv("CHAINLIT_URL", "https://public.example")
    assert _secure_for_request(https_request) is False


def test_samesite_none_forces_secure_even_when_false(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    monkeypatch.setattr(cookie_module, "_cookie_samesite", "none")
    assert _secure_for_request(make_request()) is True


def test_set_auth_cookie_applies_auto_secure(monkeypatch):
    response = Response()
    set_auth_cookie(
        make_request(headers={"x-forwarded-proto": "https"}), response, "tok"
    )
    assert "Secure" in response.headers["set-cookie"]


# ── OAuth state cookie uses same logic ──────────────────────────────────────


def test_oauth_state_cookie_auto_secure_with_forwarded_https():
    response = Response()
    set_oauth_state_cookie(
        make_request(headers={"x-forwarded-proto": "https"}), response, "state"
    )
    assert "Secure" in response.headers["set-cookie"]


def test_oauth_state_cookie_plain_http_not_secure():
    response = Response()
    set_oauth_state_cookie(make_request(), response, "state")
    assert "Secure" not in response.headers["set-cookie"]


def test_oauth_state_cookie_explicit_false_disables_secure(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    response = Response()
    set_oauth_state_cookie(make_request(scheme="https"), response, "state")
    assert "Secure" not in response.headers["set-cookie"]


def test_clear_oauth_state_cookie_matches_secure_logic():
    response = Response()
    clear_oauth_state_cookie(make_request(scheme="https"), response)
    assert "Secure" in response.headers["set-cookie"]


# ── Sticky session cookie stays as before ──────────────────────────────────


def make_client(client_host="127.0.0.1"):
    return TestClient(
        app,
        base_url="http://internal:8000",
        client=(client_host, 50000),
    )


def test_set_session_cookie_local_loopback_is_lax_not_secure():
    for host in ("127.0.0.1", "localhost"):
        client = make_client(host)
        response = client.post(
            "/set-session-cookie", json={"session_id": "valid-session"}
        )
        assert response.status_code == 200
        set_cookie = response.headers["set-cookie"]
        assert "SameSite=lax" in set_cookie
        assert "Secure" not in set_cookie


@pytest.mark.parametrize("host", ["10.0.0.5", "::1", "127.0.0.2"])
def test_set_session_cookie_nonlocal_is_none_and_secure(host):
    client = make_client(host)
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "SameSite=none" in set_cookie
    assert "Secure" in set_cookie


def test_set_session_cookie_ignores_cookie_samesite_and_secure_env(monkeypatch):
    monkeypatch.setattr(cookie_module, "_cookie_samesite", "strict")
    monkeypatch.setenv("CHAINLIT_COOKIE_SAMESITE", "strict")
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    client = make_client("10.0.0.5")
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "SameSite=none" in set_cookie
    assert "Secure" in set_cookie


# ── JWT secret warning ──────────────────────────────────────────────────────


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


def test_missing_jwt_secret_still_raises_when_login_required(monkeypatch):
    monkeypatch.delenv("CHAINLIT_AUTH_SECRET", raising=False)
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=True))
    monkeypatch.setattr(auth_module, "get_jwt_secret", Mock(return_value=None))
    with pytest.raises(ValueError, match="JWT secret"):
        ensure_jwt_secret()

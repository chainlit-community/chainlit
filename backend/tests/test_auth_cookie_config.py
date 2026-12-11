"""Auth cookie flags, fail-closed auth config, sticky session cookie."""

import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

import chainlit.auth as auth_module
import chainlit.auth.cookie as cookie_module
from chainlit.auth import ensure_auth_configuration, ensure_jwt_secret
from chainlit.auth.cookie import (
    _get_cookie_secure,
    _secure_for_request,
    _session_cookie_samesite,
    _session_cookie_secure,
)
from chainlit.config import config
from chainlit.server import app


@pytest.fixture(autouse=True)
def clear_cookie_environment(monkeypatch):
    for name in ("CHAINLIT_URL", "CHAINLIT_COOKIE_SECURE", "CHAINLIT_COOKIE_SAMESITE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cookie_module, "_cookie_samesite", "lax")
    monkeypatch.setattr(cookie_module, "_cookie_secure", False)


def make_request(scheme="http", client_host="127.0.0.1"):
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/set-session-cookie",
        "scheme": scheme,
        "headers": [(b"host", b"internal:8000")],
        "query_string": b"",
        "client": (client_host, 50000),
        "server": ("internal", 8000),
    }
    return Request(scope)


def sticky_params(request):
    samesite = _session_cookie_samesite(request)
    return _session_cookie_secure(request, samesite), samesite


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


def test_sticky_cookie_loopback_http_keeps_lax_without_secure():
    assert sticky_params(make_request()) == (False, "lax")
    assert sticky_params(make_request(client_host="::1")) == (False, "lax")


def test_sticky_cookie_nonlocal_proxy_http_keeps_secure_none():
    # TLS terminates at a non-loopback proxy, ASGI scheme stays http, and no
    # CHAINLIT_URL / CHAINLIT_COOKIE_SECURE is configured: the pre-hardening
    # Secure + SameSite=None behaviour must be preserved.
    assert sticky_params(make_request(client_host="10.0.0.5")) == (True, "none")


def test_sticky_cookie_https_proxy_loopback_keeps_none(monkeypatch):
    # Cross-site copilot behind a loopback proxy on an HTTPS deployment
    # (CHAINLIT_URL=https): the cookie must still be sendable cross-site.
    monkeypatch.setenv("CHAINLIT_URL", "https://public.example")
    assert sticky_params(make_request()) == (True, "none")


def test_sticky_cookie_https_scheme_keeps_none():
    assert sticky_params(make_request(scheme="https")) == (True, "none")


def test_sticky_cookie_explicit_samesite_env_wins(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SAMESITE", "strict")
    monkeypatch.setattr(cookie_module, "_cookie_samesite", "strict")
    assert sticky_params(make_request()) == (False, "strict")


def test_sticky_cookie_explicit_secure_false_respected(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    assert sticky_params(make_request()) == (False, "lax")


def test_sticky_cookie_samesite_none_forces_secure(monkeypatch):
    monkeypatch.setenv("CHAINLIT_COOKIE_SAMESITE", "none")
    monkeypatch.setenv("CHAINLIT_COOKIE_SECURE", "false")
    monkeypatch.setattr(cookie_module, "_cookie_samesite", "none")
    assert sticky_params(make_request()) == (True, "none")


def test_set_session_cookie_loopback_client_is_lax_not_secure():
    client = TestClient(
        app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
    )
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "SameSite=lax" in set_cookie
    assert "Secure" not in set_cookie


def test_set_session_cookie_nonlocal_client_is_none_and_secure():
    client = TestClient(
        app, base_url="http://internal:8000", client=("10.0.0.5", 50000)
    )
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "SameSite=none" in set_cookie
    assert "Secure" in set_cookie


def test_set_session_cookie_is_secure_behind_https_proxy(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL", "https://public.example")
    client = TestClient(
        app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
    )
    response = client.post("/set-session-cookie", json={"session_id": "valid-session"})
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "Secure" in set_cookie
    assert "SameSite=none" in set_cookie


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

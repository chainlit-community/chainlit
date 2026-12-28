"""Auth startup configuration: JWT secret requirements."""

from unittest.mock import Mock

import pytest

import chainlit.auth as auth_module
from chainlit.auth import ensure_jwt_secret


def test_short_jwt_secret_raises_when_login_is_required(monkeypatch):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "x" * 31)
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=True))
    with pytest.raises(ValueError, match="at least 32 characters") as excinfo:
        ensure_jwt_secret()
    assert "chainlit create-secret" in str(excinfo.value)


def test_short_jwt_secret_is_tolerated_without_login(monkeypatch):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "too-short")
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=False))
    assert ensure_jwt_secret() is None


def test_32_character_jwt_secret_passes_when_login_required(monkeypatch):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "x" * 32)
    monkeypatch.setattr(auth_module, "require_login", Mock(return_value=True))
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

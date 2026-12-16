"""The implementation-coupled part of this test harness, together with
`conftest.py`'s `oauth_provider_env` fixture: the OAuth state cookie's
name, the auth cookie's name and path (read live from
`chainlit.auth.cookie`'s own cached globals, which `oauth_provider_env`
keeps in sync with env), and the one helper that checks the state
cookie's value against what the start redirect sent. Every other test
module only imports from here, never reaches into `chainlit.auth.cookie`
directly.
"""

from __future__ import annotations

import http.cookies
from typing import Dict

import httpx2

import chainlit.auth.cookie

STATE_COOKIE_NAME = "oauth_state"  # chainlit/auth/cookie.py's `_state_cookie_name`.


def auth_cookie_name() -> str:
    """The configured auth cookie's name, read live (not hardcoded) from
    `chainlit.auth.cookie`'s own cached value -- see `conftest.py`'s
    `oauth_provider_env`, which keeps it in sync with env."""

    return chainlit.auth.cookie._auth_cookie_name


def auth_cookie_path() -> str:
    """The configured auth cookie's path, read live for the same reason."""

    return chainlit.auth.cookie._cookie_path


def parse_set_cookie_headers(response: httpx2.Response) -> Dict[str, str]:
    """Every cookie a response's `Set-Cookie` headers set, decoded properly
    (a value can contain characters Python's cookie encoder quotes and
    backslash-escapes, e.g. a comma from `chainlit.secret.random_secret`).
    """

    cookies: Dict[str, str] = {}
    for header in response.headers.get_list("set-cookie"):
        parsed = http.cookies.SimpleCookie()
        parsed.load(header)
        for name, morsel in parsed.items():
            cookies[name] = morsel.value
    return cookies


def assert_state_cookie_matches(response: httpx2.Response, expected_state: str) -> None:
    """The one place this package checks the OAuth state cookie's value
    against the `state` the start redirect sent, plus the two attributes
    that matter for a cookie meant to be read back only by the server on
    the callback that follows: `HttpOnly`, and a lifetime that hasn't
    already expired (`Max-Age > 0`, or an `Expires` in the future).
    Nothing here asserts `SameSite`/`Secure`: those vary with deployment
    (see `assert_oauth_cookie`).
    """

    cookies = parse_set_cookie_headers(response)
    assert STATE_COOKIE_NAME in cookies, cookies
    assert cookies[STATE_COOKIE_NAME] == expected_state

    for header in response.headers.get_list("set-cookie"):
        parsed = http.cookies.SimpleCookie()
        parsed.load(header)
        if STATE_COOKIE_NAME not in parsed:
            continue
        morsel = parsed[STATE_COOKIE_NAME]
        assert morsel["httponly"], morsel

        max_age = morsel["max-age"]
        expires = morsel["expires"]
        assert (max_age and int(max_age) > 0) or expires, morsel
        if expires:
            assert "1970" not in expires, morsel
        break

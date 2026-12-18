"""The login driver: drives one OAuth login through the *real* Chainlit
routes (`GET /auth/oauth/{id}`, then the GET or (hybrid) POST callback),
using a `FakeAuthorizationServer` to stand in for the provider.

Tests call `drive_login`; they should not need to know how the app talks to
the provider under the hood, only the provider's public HTTP contract: its
routes, env vars, cookies and callback shape.
"""

from __future__ import annotations

import http.cookies
import os
import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx2
from fastapi.testclient import TestClient

import chainlit.config
from chainlit.auth.jwt import decode_jwt

from .coupling import (
    STATE_COOKIE_NAME,
    auth_cookie_name,
    auth_cookie_path,
    parse_set_cookie_headers,
)
from .fakes.providers import ProviderSpec
from .fakes.server import FakeAuthorizationServer


@dataclass
class AuthorizeRequest:
    """The parsed `GET /auth/oauth/{id}` redirect (what the browser would see)."""

    url: str
    host: str
    path: str
    params: Dict[str, str]
    state: str

    @property
    def scopes(self) -> set:
        return set((self.params.get("scope") or "").split())


@dataclass
class LoginResult:
    start_response: httpx2.Response
    authorize: AuthorizeRequest
    callback_response: httpx2.Response
    callback_calls: List[Dict[str, Any]]
    fake: FakeAuthorizationServer


def parse_authorize_redirect(location: str) -> AuthorizeRequest:
    split = urllib.parse.urlsplit(location)
    params = {k: v for k, v in urllib.parse.parse_qsl(split.query)}
    return AuthorizeRequest(
        url=location,
        host=split.netloc,
        path=split.path,
        params=params,
        state=params.get("state", ""),
    )


def start_login(
    client: TestClient, spec: ProviderSpec, *, root_path: str = ""
) -> httpx2.Response:
    return client.get(f"{root_path}/auth/oauth/{spec.id}", follow_redirects=False)


def drive_login(
    client: TestClient,
    spec: ProviderSpec,
    fake: FakeAuthorizationServer,
    *,
    callback_calls: List[Dict[str, Any]],
    root_path: str = "",
    override_state: Optional[str] = None,
    omit_state: bool = False,
    include_state_cookie: bool = True,
    include_code: bool = True,
    callback_error: Optional[str] = None,
    callback_error_in_query: bool = False,
    callback_headers: Optional[Dict[str, str]] = None,
) -> LoginResult:
    """Drive one login to completion (or to its failure redirect).

    `override_state`/`omit_state`/`include_state_cookie`/`include_code`/
    `callback_error` let a test construct the GET-callback failure cases
    (bad/missing state, missing code, provider error) without reaching
    into the app's internals. `omit_state` leaves `state` out of the
    callback request entirely (distinct from `override_state=""`, which
    sends an empty one).

    Carries the cookies the start response set to the callback request
    itself, rather than trusting the TestClient's own httpx-based cookie
    jar: that jar follows the `Secure` attribute literally and would refuse
    to store (or send) a `Secure` cookie for `http://testserver`, but a
    browser sends a `Secure` cookie to `http://localhost` anyway (it is a
    secure context) -- this driver models that browser, not the jar.
    `SameSite` isn't modeled: every request it makes is first-party.
    """

    start_response = start_login(client, spec, root_path=root_path)
    assert start_response.status_code in (302, 307), (
        f"expected a redirect to start login, got {start_response.status_code}: "
        f"{start_response.text}"
    )
    location = start_response.headers["location"]
    authorize = parse_authorize_redirect(location)

    code = None
    id_token = None
    if include_code:
        code = fake.issue_code(
            client_id=authorize.params.get("client_id", ""),
            redirect_uri=authorize.params.get("redirect_uri", ""),
            nonce=authorize.params.get("nonce"),
            code_challenge=authorize.params.get("code_challenge"),
            code_challenge_method=authorize.params.get("code_challenge_method"),
            scope=authorize.params.get("scope", ""),
            response_type=authorize.params.get("response_type", "code"),
        )
        if spec.is_hybrid:
            id_token = fake.mint_front_channel_id_token(
                nonce=authorize.params.get("nonce"),
                client_id=authorize.params.get("client_id", ""),
                code=code,
            )

    state = (
        None
        if omit_state
        else (override_state if override_state is not None else authorize.state)
    )

    # Set the cookies the start response sent on the client itself (not via
    # a per-request `cookies=`, which Starlette deprecates), with no
    # `secure`/`domain` flags, so they are always sent to the callback --
    # modeling the browser-on-localhost behaviour described above. A
    # missing state cookie drops every cookie the start response set, not
    # just the named one: a browser with no stored state cookie has no
    # other leftover cookies from this flow either.
    browser_cookies = (
        {} if not include_state_cookie else parse_set_cookie_headers(start_response)
    )
    client.cookies.clear()
    for cookie_name, cookie_value in browser_cookies.items():
        client.cookies.set(cookie_name, cookie_value)

    callback_path = f"{root_path}/auth/oauth/{spec.id}/callback"

    if spec.is_hybrid:
        form: Dict[str, str] = {}
        query_params: Dict[str, str] = {}
        if callback_error is not None:
            if callback_error_in_query:
                query_params["error"] = callback_error
            else:
                form["error"] = callback_error
        if code is not None:
            form["code"] = code
        if state is not None:
            form["state"] = state
        if id_token is not None:
            form["id_token"] = id_token
        callback_response = client.post(
            callback_path,
            data=form,
            params=query_params,
            headers=callback_headers,
            follow_redirects=False,
        )
    else:
        query: Dict[str, str] = {}
        if callback_error is not None:
            query["error"] = callback_error
        if code is not None:
            query["code"] = code
        if state is not None:
            query["state"] = state
        callback_response = client.get(
            callback_path,
            params=query,
            headers=callback_headers,
            follow_redirects=False,
        )

    return LoginResult(
        start_response=start_response,
        authorize=authorize,
        callback_response=callback_response,
        callback_calls=callback_calls,
        fake=fake,
    )


def _find_cookie(response: httpx2.Response, name: str) -> http.cookies.Morsel:
    for header in response.headers.get_list("set-cookie"):
        parsed = http.cookies.SimpleCookie()
        parsed.load(header)
        if name in parsed:
            return parsed[name]
    raise AssertionError(
        f"no Set-Cookie for {name!r} in {response.headers.get_list('set-cookie')!r}"
    )


def session_timeout() -> int:
    """`config.project.user_session_timeout`, read live so a test that
    overrides it isn't duplicating the number here."""

    return chainlit.config.config.project.user_session_timeout


def assert_oauth_cookie(
    response: httpx2.Response,
    *,
    name: str,
    path: str = "/",
    same_site: str = "lax",
    expect_secure: Optional[bool] = None,
    expected_max_age: Optional[int] = None,
) -> None:
    """Check name, exact path, HttpOnly, SameSite and Max-Age on a cookie's
    Set-Cookie header. `Secure` is only asserted for the default plain-HTTP
    setup tested here, where it is off; deployments behind HTTPS may turn it
    on, so the caller opts in with `expect_secure` instead of this helper
    assuming either value. `expected_max_age`, when given, checks the exact
    number of seconds rather than just that one was set.
    """

    morsel = _find_cookie(response, name)

    assert morsel["httponly"]
    assert morsel["samesite"].lower() == same_site.lower(), morsel
    assert morsel["path"] == path, morsel

    if expected_max_age is not None:
        assert str(morsel["max-age"]) == str(expected_max_age), morsel
    else:
        assert morsel["max-age"], morsel

    if expect_secure is True:
        assert morsel["secure"], morsel
    elif expect_secure is False:
        assert not morsel["secure"], morsel


def assert_state_cookie_expired(
    start_response: httpx2.Response, callback_response: httpx2.Response
) -> None:
    """On success the state cookie must actually be cleared -- `Max-Age=0`
    or an `Expires` in the past, at the *same* `Path` (and `Domain`, if one
    was set) the start response's own state cookie used -- not merely
    present with some other value or path."""

    original = _find_cookie(start_response, STATE_COOKIE_NAME)
    deletion = _find_cookie(callback_response, STATE_COOKIE_NAME)

    assert deletion["path"] == original["path"], (deletion, original)
    assert deletion["domain"] == original["domain"], (deletion, original)

    max_age = deletion["max-age"]
    expires = deletion["expires"]
    assert max_age == "0" or (expires and "1970" in expires), deletion


def assert_login_failed(
    response: httpx2.Response, *, expected_status: int, root_path: str = ""
) -> None:
    """The one assertion every failure-path test shares: the expected
    redirect status and destination, and no auth cookie set -- a failed
    login must never leave a session behind.

    The destination is checked properly, not by substring: the path must
    be exactly the login route, the query must carry `error=oauthSignin`
    and nothing claiming `success`, and the location must not be a
    foreign origin (either relative, or the app's own scheme+host).
    """

    assert response.status_code == expected_status, response.text
    location = response.headers["location"]
    split = urllib.parse.urlsplit(location)
    params = dict(urllib.parse.parse_qsl(split.query))

    assert split.path == f"{root_path}/login", location
    assert params.get("error") == "oauthSignin", location
    assert "success" not in params, location
    if split.netloc:
        app_origin = urllib.parse.urlsplit(str(response.request.url)).netloc
        assert split.netloc == app_origin, location

    name = auth_cookie_name()
    set_cookie_headers = response.headers.get_list("set-cookie")
    assert not any(
        h.startswith((f"{name}=", f"{name}_")) for h in set_cookie_headers
    ), set_cookie_headers


def assert_login_succeeded(
    result: LoginResult,
    *,
    root_path: Optional[str] = None,
    same_site: str = "lax",
) -> None:
    """The one assertion every successful full-login test shares: the
    success redirect, the auth cookie's exact attributes, exactly one
    callback call, and a JWT that carries the `User` the callback actually
    returned (not just "some" user).

    `root_path` defaults to the live `CHAINLIT_ROOT_PATH` (the
    `oauth_harness` fixture always pulls in `test_config`, which sets it to
    a temp dir, whether or not a test asks for `test_config` itself) --
    pass it explicitly only to assert a different one.
    """

    if root_path is None:
        root_path = os.environ.get("CHAINLIT_ROOT_PATH", "")
        root_path = "" if root_path == "/" else root_path

    response = result.callback_response
    assert response.status_code == 302, response.text
    assert response.headers["location"] == f"{root_path}/login/callback?success=True"

    assert_oauth_cookie(
        response,
        name=auth_cookie_name(),
        path=auth_cookie_path(),
        same_site=same_site,
        expect_secure=False,
        expected_max_age=session_timeout(),
    )
    assert_state_cookie_expired(result.start_response, response)

    assert len(result.callback_calls) == 1
    returned_user = result.callback_calls[0]["returned_user"]

    token = _find_cookie(response, auth_cookie_name()).value
    jwt_user = decode_jwt(token)
    assert jwt_user.identifier == returned_user.identifier
    assert jwt_user.display_name == returned_user.display_name
    assert jwt_user.metadata == returned_user.metadata

"""Fixtures for the OAuth provider test harness.

`oauth_provider_env` is the **only** fixture coupled to today's
implementation (env-at-import, reload-to-pick-up), together with
`coupling.py`. A future PR that moves the OAuth client to Authlib should
only need to change those two and the URL-building callables on
`ProviderSpec` -- every test module stays as-is, because it asserts the
provider *contract* (routes, env vars, user shape, cookies), not how the
app talks to the provider.
"""

from __future__ import annotations

import importlib
import json
import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

import pytest
from fastapi.testclient import TestClient

import chainlit.auth.cookie
import chainlit.oauth_providers
from chainlit.server import app as chainlit_app

from .fakes.oidc import SigningKey, generate_signing_key, jwks_document
from .fakes.providers import FIXTURES_DIR, ProviderSpec
from .fakes.server import FakeAuthorizationServer


@pytest.fixture(autouse=True)
def _reset_data_layer_cache():
    """`chainlit.data.get_data_layer()` caches its result in module globals
    on first call, for the life of the process -- not per test. Reset them
    around every test in this package so a login here always re-reads
    `config.code.data_layer` (picking up `mock_get_data_layer`, when a test
    uses it) instead of returning whatever an earlier, unrelated test's
    login already cached; restore the original values after so this
    package doesn't leak its own cache into the rest of the suite either.
    """

    import chainlit.data as data_module

    original_layer = data_module._data_layer
    original_initialized = data_module._data_layer_initialized
    data_module._data_layer = None
    data_module._data_layer_initialized = False
    yield
    data_module._data_layer = original_layer
    data_module._data_layer_initialized = original_initialized


@pytest.fixture(autouse=True)
def _no_real_data_layer(monkeypatch: pytest.MonkeyPatch):
    """Every test in this package drives a real login through
    `_authenticate_user`, which calls `get_data_layer()`. Strip every env
    var that function reads to pick a *real* data layer
    (`chainlit/data/__init__.py`): `DATABASE_URL` selects the built-in
    SQL/DynamoDB-backed layer, and `LITERAL_API_KEY` used to select the
    (now-removed) Literal AI one. A developer's own `.env` or shell must
    never make a login in this package upsert into a real database; a test
    that wants a data layer registers `mock_get_data_layer` explicitly.
    """

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("LITERAL_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def oauth_auth_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    """Every login that reaches `_authenticate_user` needs a JWT secret
    (`chainlit.auth.jwt.create_jwt` asserts on it); none of this package's
    tests care about its value, so set a fixed placeholder for all of them.
    """

    secret = "test-chainlit-auth-secret-at-least-32-bytes-long"
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", secret)
    return secret


@pytest.fixture(scope="session")
def oidc_signing_key() -> SigningKey:
    """One RSA keypair for the whole test session, generated fresh here and
    never committed to disk. Reused across tests purely for speed; it never
    leaves the process and signs only fake tokens."""

    return generate_signing_key()


# Env this package scrubs before applying a spec's own env, so a developer's
# real shell/`.env` can never leak a stray provider credential or cookie
# setting into a test. `CHAINLIT_ROOT_PATH`, `CHAINLIT_APP_ROOT` and
# `CHAINLIT_AUTH_SECRET` are deliberately not here: other fixtures
# (`test_config`, `oauth_auth_secret`) own those.
_ENV_PREFIXES_TO_SCRUB = ("OAUTH_",)
_ENV_VARS_TO_SCRUB = (
    "CHAINLIT_URL",
    "CHAINLIT_COOKIE_SAMESITE",
    "CHAINLIT_AUTH_COOKIE_NAME",
    "CHAINLIT_AUTH_COOKIE_PATH",
    "CHAINLIT_STATE_COOKIE_LIFETIME",
    "CHAINLIT_CUSTOM_AUTH",
)


def _should_scrub(key: str) -> bool:
    # Every OAUTH_* var is scrubbed, prompts included: a test that wants a
    # prompt passes it through oauth_provider_env's own overrides (same as
    # a provider's required env), not a separate ambient setting.
    return key.startswith(_ENV_PREFIXES_TO_SCRUB) or key in _ENV_VARS_TO_SCRUB


def _sync_cookie_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """`chainlit/auth/cookie.py` computes `_cookie_samesite`, `_cookie_secure`,
    `_cookie_path`, `_state_cookie_lifetime` and `_auth_cookie_name` once, at
    first import, from `os.environ` -- they do not re-read it later. Mirror
    that same computation here, against the env this fixture just finished
    scrubbing and (re)setting, and monkeypatch the module's cached values to
    match: otherwise a `CHAINLIT_COOKIE_SAMESITE`/`CHAINLIT_AUTH_COOKIE_NAME`
    already set in the ambient environment before the test process started
    would keep whatever value it had at that first import, ignoring both the
    scrub and any override a test asks for through this fixture.
    """

    samesite = os.environ.get("CHAINLIT_COOKIE_SAMESITE", "lax")
    monkeypatch.setattr(chainlit.auth.cookie, "_cookie_samesite", samesite)
    monkeypatch.setattr(chainlit.auth.cookie, "_cookie_secure", samesite == "none")

    root_path = os.environ.get("CHAINLIT_ROOT_PATH")
    cookie_path = root_path or os.environ.get("CHAINLIT_AUTH_COOKIE_PATH", "/")
    monkeypatch.setattr(chainlit.auth.cookie, "_cookie_path", cookie_path)

    lifetime = int(os.environ.get("CHAINLIT_STATE_COOKIE_LIFETIME", str(3 * 60)))
    monkeypatch.setattr(chainlit.auth.cookie, "_state_cookie_lifetime", lifetime)

    cookie_name = os.environ.get("CHAINLIT_AUTH_COOKIE_NAME", "access_token")
    monkeypatch.setattr(chainlit.auth.cookie, "_auth_cookie_name", cookie_name)


@pytest.fixture
def oauth_provider_env(monkeypatch: pytest.MonkeyPatch):
    """Factory fixture: `oauth_provider_env(spec, **overrides)` scrubs
    provider-selecting env, sets env for one provider (or, given a list,
    several at once -- see `test_auth_config_lists_providers_in_registry_
    order`), reloads `chainlit.oauth_providers` so its env-read-at-import
    class attributes (and the `providers` registry) pick it up, and
    resyncs `chainlit.auth.cookie`'s own cached, env-read-at-import values
    (see `_sync_cookie_module`).

    `chainlit.server` and `chainlit.callbacks` both do
    `from chainlit.oauth_providers import ...`; reload() re-executes the
    module *in place* (same module dict), and a plain Python function looks
    up globals through that same dict at call time, so those old bindings
    see the new `providers` list without reloading them too.

    On teardown: undo the env changes first, then reload/resync again, so
    the next test starts from a clean, unconfigured module built from its
    own (restored) env.
    """

    def _apply(
        spec_or_specs: Union[ProviderSpec, Sequence[ProviderSpec]], **overrides: str
    ) -> Dict[str, str]:
        specs = (
            list(spec_or_specs)
            if isinstance(spec_or_specs, (list, tuple))
            else [spec_or_specs]
        )

        for key in list(os.environ):
            if _should_scrub(key):
                monkeypatch.delenv(key, raising=False)

        env: Dict[str, str] = {}
        for spec in specs:
            env.update(spec.env())
        env.update(overrides)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        importlib.reload(chainlit.oauth_providers)
        _sync_cookie_module(monkeypatch)
        return env

    yield _apply

    monkeypatch.undo()
    importlib.reload(chainlit.oauth_providers)
    _sync_cookie_module(monkeypatch)


@pytest.fixture
def register_oauth_callback(test_config):
    """Factory fixture: register a `@cl.oauth_callback` function and record
    every call it receives into the list the caller passes in.
    """

    def _register(
        callback_calls: List[Dict[str, Any]],
        *,
        five_params: bool = True,
        result: Any = "__default_user__",
        raise_exc: Optional[BaseException] = None,
    ) -> Callable:
        import chainlit as cl

        def _resolve(default_user):
            if raise_exc is not None:
                raise raise_exc
            if result == "__default_user__":
                return default_user
            return result

        async def _callback_five_params(
            provider_id, token, raw_user_data, default_user, id_token=None
        ):
            call = {
                "provider_id": provider_id,
                "token": token,
                "raw_user_data": raw_user_data,
                "default_user": default_user,
                "id_token": id_token,
            }
            callback_calls.append(call)
            returned = _resolve(default_user)
            call["returned_user"] = returned
            return returned

        async def _callback_four_params(
            provider_id, token, raw_user_data, default_user
        ):
            call = {
                "provider_id": provider_id,
                "token": token,
                "raw_user_data": raw_user_data,
                "default_user": default_user,
            }
            callback_calls.append(call)
            returned = _resolve(default_user)
            call["returned_user"] = returned
            return returned

        callback = _callback_five_params if five_params else _callback_four_params
        # The 4-param variant is deliberately the "wrong" arity, to test
        # that `chainlit.utils.wrap_user_function` (which matches
        # parameters by name and drops extra args) still accepts it.
        cl.oauth_callback(callback)  # type: ignore[arg-type]
        return callback

    yield _register

    test_config.code.oauth_callback = None


@dataclass
class OAuthHarness:
    client: TestClient
    spec: ProviderSpec
    fake: FakeAuthorizationServer
    env: Dict[str, str]
    callback_calls: List[Dict[str, Any]] = field(default_factory=list)


def _rehost(url: str, origin: str) -> str:
    """`url` with its scheme/host replaced by `origin`'s, keeping its own
    path and query untouched."""

    parts = urllib.parse.urlsplit(url)
    origin_parts = urllib.parse.urlsplit(origin)
    return urllib.parse.urlunsplit(
        (origin_parts.scheme, origin_parts.netloc, parts.path, parts.query, "")
    )


def _rewritten_discovery_document(spec: ProviderSpec, env: Dict[str, str]) -> dict:
    """The spec's discovery fixture, with only the placeholder host/domain/
    tenant the spec itself configures substituted in -- not invented from
    `authorize_host`. `token_endpoint`/`userinfo_endpoint` become the exact
    URLs the fake actually serves (so the document is self-consistent with
    what this login's respx routes do); `jwks_uri`/`authorization_endpoint`
    keep the fixture's own documented path, rehosted onto the same origin as
    `discovery_url`/`authorize_host` respectively. `issuer` becomes the
    concrete `id_token_issuer`, except for Microsoft, whose real discovery
    document keeps the generic `{tenantid}` template even for a
    tenant-specific request.
    """

    assert spec.discovery_fixture is not None
    document = dict(json.loads(spec.discovery_fixture.read_text()))
    document["token_endpoint"] = spec.token_url(env)
    document["userinfo_endpoint"] = spec.userinfo_url(env)

    discovery_origin = (
        "https://" + urllib.parse.urlsplit(spec.discovery_url(env)).netloc
    )
    if "jwks_uri" in document:
        document["jwks_uri"] = _rehost(document["jwks_uri"], discovery_origin)
    if "authorization_endpoint" in document:
        document["authorization_endpoint"] = _rehost(
            document["authorization_endpoint"], f"https://{spec.authorize_host}"
        )
    if not spec.discovery_issuer_is_template:
        document["issuer"] = spec.id_token_issuer(env)
    return document


@pytest.fixture
def oauth_harness(
    oauth_provider_env,
    register_oauth_callback,
    respx_mock,
    oidc_signing_key: SigningKey,
):
    """Factory fixture: `oauth_harness(spec, **kwargs)` configures one
    provider's env, wires its token/userinfo (and GitHub emails / Azure
    photo / discovery / jwks) endpoints into `respx_mock` via a fresh
    `FakeAuthorizationServer`, and registers a default recording
    `@cl.oauth_callback`.
    """

    def _make(
        spec: ProviderSpec,
        *,
        env_overrides: Optional[Dict[str, str]] = None,
        userinfo_overrides: Optional[Dict[str, Any]] = None,
        issue_refresh_token: bool = True,
        five_params: bool = True,
        callback_result: Any = "__default_user__",
        callback_raises: Optional[BaseException] = None,
    ) -> OAuthHarness:
        env = oauth_provider_env(spec, **(env_overrides or {}))

        client_id_key = spec.client_id_env_key
        client_secret_key = spec.client_secret_env_key

        userinfo = json.loads(spec.userinfo_fixture.read_text())
        if userinfo_overrides:
            userinfo = {**userinfo, **userinfo_overrides}

        fake = FakeAuthorizationServer(
            spec,
            client_id=env[client_id_key],
            client_secret=env[client_secret_key],
            userinfo=userinfo,
            signing_key=oidc_signing_key,
            issuer=spec.id_token_issuer(env),
        )
        fake.issue_refresh_token = issue_refresh_token
        fake.id_token_extra_claims = spec.id_token_extra_claims(env)

        token_url = spec.token_url(env)
        userinfo_url = spec.userinfo_url(env)
        respx_mock.post(token_url).mock(side_effect=fake.handle_token_request)
        respx_mock.get(userinfo_url).mock(side_effect=fake.handle_userinfo_request)

        if spec.id == "github":
            emails = json.loads((FIXTURES_DIR / "github" / "emails.json").read_text())

            def _emails_side_effect(request, _emails=emails):
                return fake.handle_github_emails_request(request, _emails)

            respx_mock.get(f"{userinfo_url}/emails").mock(
                side_effect=_emails_side_effect
            )

        if spec.id in ("azure-ad", "azure-ad-hybrid"):
            photo_url = "https://graph.microsoft.com/v1.0/me/photos/48x48/$value"
            respx_mock.get(photo_url).mock(side_effect=fake.handle_azure_photo_request)

        if spec.discovery_fixture is not None:
            discovery_document = _rewritten_discovery_document(spec, env)
            jwks_doc = jwks_document(oidc_signing_key)

            def _discovery_side_effect(request, _document=discovery_document):
                return fake.handle_discovery_request(request, _document)

            def _jwks_side_effect(request, _document=jwks_doc):
                return fake.handle_jwks_request(request, _document)

            respx_mock.get(spec.discovery_url(env)).mock(
                side_effect=_discovery_side_effect
            )
            respx_mock.get(discovery_document["jwks_uri"]).mock(
                side_effect=_jwks_side_effect
            )

        client = TestClient(chainlit_app)

        callback_calls: List[Dict[str, Any]] = []
        register_oauth_callback(
            callback_calls,
            five_params=five_params,
            result=callback_result,
            raise_exc=callback_raises,
        )

        return OAuthHarness(
            client=client, spec=spec, fake=fake, env=env, callback_calls=callback_calls
        )

    return _make

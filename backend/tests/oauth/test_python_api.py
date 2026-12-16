"""Pins the `chainlit.oauth_providers` Python API: the module's importable
names, the `OAuthProvider` base class's documented methods and attributes,
and the provider instance methods/attributes an app or a custom subclass
may read today (`get_raw_token_response`, `get_token`, `get_user_info`,
`is_configured`, `get_env_prefix`, `get_prompt`, and the refresh-token
attributes). None of this is documented as a public extension point, but
it works mechanically and must keep working -- see the module docstrings
in this package for what the real login flow (routes, user shape, cookies)
already proves; this module is only about `chainlit.oauth_providers`' own
objects.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from chainlit.oauth_providers import (
    Auth0OAuthProvider,
    AWSCognitoOAuthProvider,
    AzureADHybridOAuthProvider,
    AzureADOAuthProvider,
    DescopeOAuthProvider,
    GenericOAuthProvider,
    GithubOAuthProvider,
    GitlabOAuthProvider,
    GoogleOAuthProvider,
    KeycloakOAuthProvider,
    OAuthProvider,
    OktaOAuthProvider,
    get_configured_oauth_providers,
    get_oauth_provider,
    providers,
)
from chainlit.server import app as chainlit_app
from chainlit.user import User

from .coupling import parse_set_cookie_headers
from .fakes.providers import (
    ALL_SPECS,
    AZURE_AD,
    AZURE_AD_HYBRID,
    GITHUB,
    GOOGLE,
    KEYCLOAK,
)
from .login import (
    LoginResult,
    assert_login_failed,
    assert_login_succeeded,
    parse_authorize_redirect,
)

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)


def test_module_exports_every_provider_class_and_the_registry():
    for provider_class in (
        GithubOAuthProvider,
        GoogleOAuthProvider,
        AzureADOAuthProvider,
        AzureADHybridOAuthProvider,
        OktaOAuthProvider,
        Auth0OAuthProvider,
        DescopeOAuthProvider,
        AWSCognitoOAuthProvider,
        GitlabOAuthProvider,
        KeycloakOAuthProvider,
        GenericOAuthProvider,
    ):
        assert issubclass(provider_class, OAuthProvider)

    assert isinstance(providers, list)
    assert callable(get_oauth_provider)
    assert callable(get_configured_oauth_providers)


def test_every_registered_provider_has_the_documented_attributes(oauth_provider_env):
    env = oauth_provider_env(ALL_SPECS)
    specs_by_id = {spec.id: spec for spec in ALL_SPECS}

    import chainlit.oauth_providers as oauth_module

    for provider in oauth_module.providers:
        assert isinstance(provider.id, str)
        assert provider.id
        assert isinstance(provider.env, list)
        assert all(isinstance(item, str) for item in provider.env)
        assert isinstance(provider.authorize_url, str)
        assert provider.authorize_url
        assert isinstance(provider.authorize_params, dict)

        # A subclass overriding `get_raw_token_response` reads these, so
        # they're part of the API too.
        spec = specs_by_id[provider.id]
        assert provider.client_id == env[spec.client_id_env_key]
        assert provider.client_secret == env[spec.client_secret_env_key]


def test_base_provider_is_configured_reflects_its_own_env_list():
    provider = OAuthProvider()
    provider.env = ["A_MISSING_TEST_VAR", "ANOTHER_MISSING_TEST_VAR"]
    assert provider.is_configured() is False

    provider.env = ["A_PRESENT_TEST_VAR", "ANOTHER_PRESENT_TEST_VAR"]
    with patch.dict(
        os.environ,
        {"A_PRESENT_TEST_VAR": "value1", "ANOTHER_PRESENT_TEST_VAR": "value2"},
    ):
        assert provider.is_configured() is True


def test_base_provider_get_env_prefix():
    provider = OAuthProvider()
    provider.id = "azure-ad"
    assert provider.get_env_prefix() == "AZURE_AD"


def test_base_provider_get_prompt_returns_its_own_default_when_no_env_is_set():
    provider = OAuthProvider()
    provider.id = "a-custom-test-provider"
    provider.default_prompt = "login"

    with patch.dict(os.environ, {}, clear=True):
        assert provider.get_prompt() == "login"


@pytest.mark.asyncio
async def test_base_provider_methods_raise_not_implemented():
    provider = OAuthProvider()

    with pytest.raises(NotImplementedError):
        await provider.get_raw_token_response("a-code", "https://app.example/callback")

    with pytest.raises(NotImplementedError):
        await provider.get_token("a-code", "https://app.example/callback")

    with pytest.raises(NotImplementedError):
        await provider.get_user_info("a-token")


def test_get_oauth_provider_returns_the_matching_instance():
    provider = get_oauth_provider("github")
    assert provider is not None
    assert provider.id == "github"


def test_get_oauth_provider_returns_none_for_an_unknown_id():
    assert get_oauth_provider("a-provider-id-that-does-not-exist") is None


def test_get_configured_oauth_providers_is_empty_with_no_provider_env(
    oauth_provider_env,
):
    oauth_provider_env([])

    import chainlit.oauth_providers as oauth_module

    assert oauth_module.get_configured_oauth_providers() == []


def test_get_configured_oauth_providers_returns_the_configured_ids(oauth_provider_env):
    oauth_provider_env([GITHUB, GOOGLE])

    import chainlit.oauth_providers as oauth_module

    configured = oauth_module.get_configured_oauth_providers()
    assert "github" in configured
    assert "google" in configured


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
async def test_provider_methods_return_documented_shapes(spec, oauth_harness):
    """`get_raw_token_response(code, url) -> dict`, `get_token(code, url)
    -> str` and `get_user_info(token) -> (dict, User)`, called directly
    against the fake rather than through the route."""

    harness = oauth_harness(spec)
    provider = get_oauth_provider(spec.id)
    redirect_uri = "https://app.example/callback"

    raw_code = harness.fake.issue_code(
        client_id=harness.env[spec.client_id_env_key], redirect_uri=redirect_uri
    )
    raw_token_response = await provider.get_raw_token_response(raw_code, redirect_uri)
    assert isinstance(raw_token_response, dict)
    issued_for_raw_code = next(
        info for info in harness.fake.issued_tokens.values() if info.code == raw_code
    )
    if spec.id == "github":
        # GitHub's response is `urllib.parse.parse_qs`-based: every value
        # is a list.
        assert raw_token_response["access_token"] == [issued_for_raw_code.access_token]
    else:
        assert raw_token_response["access_token"] == issued_for_raw_code.access_token

    token_code = harness.fake.issue_code(
        client_id=harness.env[spec.client_id_env_key], redirect_uri=redirect_uri
    )
    token = await provider.get_token(token_code, redirect_uri)
    assert isinstance(token, str)
    assert token

    user_info = await provider.get_user_info(token)
    assert isinstance(user_info, tuple)
    assert len(user_info) == 2
    raw_user_data, user = user_info
    assert isinstance(raw_user_data, dict)
    assert isinstance(user, User)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("spec", "attribute"),
    [
        (AZURE_AD, "_refresh_token"),
        (AZURE_AD_HYBRID, "_refresh_token"),
        (KEYCLOAK, "refresh_token"),
    ],
    ids=["azure-ad", "azure-ad-hybrid", "keycloak"],
)
async def test_refresh_token_attribute_after_get_token(spec, attribute, oauth_harness):
    harness = oauth_harness(spec)
    provider = get_oauth_provider(spec.id)

    code = harness.fake.issue_code(
        client_id=harness.env[spec.client_id_env_key],
        redirect_uri="https://app.example/callback",
    )
    token = await provider.get_token(code, "https://app.example/callback")

    issued = harness.fake.issued_tokens[token]
    assert issued.refresh_token is not None
    assert getattr(provider, attribute) == issued.refresh_token


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", [AZURE_AD, AZURE_AD_HYBRID], ids=lambda s: s.id)
async def test_refresh_token_attribute_appears_in_user_metadata(spec, oauth_harness):
    harness = oauth_harness(spec)
    provider = get_oauth_provider(spec.id)

    code = harness.fake.issue_code(
        client_id=harness.env[spec.client_id_env_key],
        redirect_uri="https://app.example/callback",
    )
    token = await provider.get_token(code, "https://app.example/callback")
    provider._refresh_token = "a-placeholder-refresh-token"

    _, user = await provider.get_user_info(token)
    assert user.metadata["refresh_token"] == "a-placeholder-refresh-token"


def test_custom_subclass_logs_in_end_to_end(
    oauth_provider_env, register_oauth_callback
):
    """Subclassing `OAuthProvider`, implementing `get_token`/`get_user_info`
    and appending the instance to `providers` is not documented, but it
    works mechanically and must keep working."""

    oauth_provider_env([])

    import chainlit.oauth_providers as oauth_module

    class _CustomTestProvider(oauth_module.OAuthProvider):
        id = "custom-test-provider"
        env: list = []

        def __init__(self):
            self.client_id = "test-client-id"
            self.client_secret = "test-client-secret"
            self.authorize_url = "https://custom.example.com/oauth/authorize"
            self.authorize_params = {"scope": "openid"}

        async def get_token(self, code, url):
            return "custom-test-access-token"

        async def get_user_info(self, token):
            user = User(
                identifier="custom-test-user@example.com",
                metadata={"provider": self.id},
            )
            return ({"sub": "custom-test-user@example.com"}, user)

    custom_provider = _CustomTestProvider()
    oauth_module.providers.append(custom_provider)
    try:
        callback_calls: list = []
        register_oauth_callback(callback_calls)

        client = TestClient(chainlit_app)
        start_response = client.get(
            "/auth/oauth/custom-test-provider", follow_redirects=False
        )
        assert start_response.status_code in (302, 307)
        authorize = parse_authorize_redirect(start_response.headers["location"])

        for name, value in parse_set_cookie_headers(start_response).items():
            client.cookies.set(name, value)

        callback_response = client.get(
            "/auth/oauth/custom-test-provider/callback",
            params={"code": "a-code", "state": authorize.state},
            follow_redirects=False,
        )

        result = LoginResult(
            start_response=start_response,
            authorize=authorize,
            callback_response=callback_response,
            callback_calls=callback_calls,
            fake=None,
        )
        assert_login_succeeded(result)
        assert callback_calls[0]["token"] == "custom-test-access-token"
        assert (
            callback_calls[0]["default_user"].identifier
            == "custom-test-user@example.com"
        )
    finally:
        oauth_module.providers.remove(custom_provider)


def test_subclass_with_unimplemented_methods_fails_oauthSignin(
    oauth_provider_env, register_oauth_callback
):
    """A subclass that doesn't override `get_token`/`get_user_info` at all
    inherits the base class's `NotImplementedError`; the callback route
    catches that the same way it catches any other callback error, and
    redirects to the usual failed-login destination."""

    oauth_provider_env([])

    import chainlit.oauth_providers as oauth_module

    class _UnimplementedTestProvider(oauth_module.OAuthProvider):
        id = "unimplemented-test-provider"
        env: list = []

        def __init__(self):
            self.client_id = "test-client-id"
            self.client_secret = "test-client-secret"
            self.authorize_url = "https://custom.example.com/oauth/authorize"
            self.authorize_params = {}

    unimplemented_provider = _UnimplementedTestProvider()
    oauth_module.providers.append(unimplemented_provider)
    try:
        callback_calls: list = []
        register_oauth_callback(callback_calls)

        client = TestClient(chainlit_app)
        start_response = client.get(
            "/auth/oauth/unimplemented-test-provider", follow_redirects=False
        )
        authorize = parse_authorize_redirect(start_response.headers["location"])

        for name, value in parse_set_cookie_headers(start_response).items():
            client.cookies.set(name, value)

        callback_response = client.get(
            "/auth/oauth/unimplemented-test-provider/callback",
            params={"code": "a-code", "state": authorize.state},
            follow_redirects=False,
        )
        assert_login_failed(callback_response, expected_status=302)
        assert callback_calls == []
    finally:
        oauth_module.providers.remove(unimplemented_provider)

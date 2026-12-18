"""The OAuth env var contract: per-provider required/optional vars, the
Okta authorization-server-id and Azure single-tenant variants, lazy
provider configuration, `GET /auth/config`'s registry order, and `.env`
still configuring a provider (needs a subprocess: `.env` loads at
`chainlit/__init__.py` import time, from the process's cwd).

Every check here goes through a public surface (the start redirect or
`GET /auth/config`), not `chainlit.oauth_providers`' own objects or
`importlib.reload` directly -- `oauth_provider_env` (see conftest.py) is
the only fixture that needs to know about reloading.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import chainlit
from chainlit.server import app as chainlit_app

from .fakes.providers import (
    ALL_SPECS,
    AUTH0,
    AWS_COGNITO,
    AZURE_AD,
    AZURE_AD_HYBRID,
    GENERIC,
    GITHUB,
    GITLAB,
    GOOGLE,
    KEYCLOAK,
    OKTA,
)
from .login import assert_login_succeeded, drive_login

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)

REGISTRY_ORDER = [spec.id for spec in ALL_SPECS]


@pytest.fixture
def patch_auth_module_config(monkeypatch: pytest.MonkeyPatch, test_config):
    """`chainlit/auth/__init__.py` does `from chainlit.config import config`
    at module level, so it keeps its own reference to whichever config
    object existed when it was first imported -- patching
    `chainlit.config.config` (what `test_config` does) doesn't change that
    reference. `GET /auth/config` reads it, so point it at `test_config`
    too for the tests in this module that hit that route.
    """

    monkeypatch.setattr("chainlit.auth.config", test_config)


@pytest.mark.parametrize(
    ("server_id_env", "expected_segment"),
    [
        (None, "/default"),
        # chainlit/oauth_providers.py's get_authorization_server_path treats
        # an empty string exactly like unset (falsy check); the sentinel that
        # drops the segment entirely is the literal string "false".
        ("false", ""),
        ("", "/default"),
        ("my-custom-server", "/my-custom-server"),
    ],
)
def test_okta_authorization_server_id_variants(
    server_id_env, expected_segment, oauth_harness
):
    overrides = {}
    if server_id_env is not None:
        overrides["OAUTH_OKTA_AUTHORIZATION_SERVER_ID"] = server_id_env
    harness = oauth_harness(OKTA, env_overrides=overrides)

    response = harness.client.get("/auth/oauth/okta", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert f"/oauth2{expected_segment}/v1/authorize" in response.headers["location"]


@pytest.mark.parametrize("spec", [AZURE_AD, AZURE_AD_HYBRID], ids=lambda s: s.id)
def test_azure_single_tenant_variant_uses_tenant_url(spec, oauth_harness):
    tenant_key = f"OAUTH_{spec.env_prefix}_TENANT_ID"
    single_tenant_key = f"OAUTH_{spec.env_prefix}_ENABLE_SINGLE_TENANT"
    harness = oauth_harness(spec, env_overrides={single_tenant_key: "true"})

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )
    tenant = harness.env[tenant_key]
    assert f"/{tenant}/oauth2/v2.0/authorize" in result.authorize.url
    assert_login_succeeded(result)

    token_request = harness.fake.token_requests[-1]
    assert f"/{tenant}/oauth2/v2.0/token" in token_request.url


def test_azure_common_tenant_is_the_default(oauth_harness):
    harness = oauth_harness(AZURE_AD)  # OAUTH_AZURE_AD_ENABLE_SINGLE_TENANT not set
    response = harness.client.get("/auth/oauth/azure-ad", follow_redirects=False)
    assert "/common/oauth2/v2.0/authorize" in response.headers["location"]


def test_generic_custom_name_changes_the_route(oauth_harness):
    harness = oauth_harness(GENERIC, env_overrides={"OAUTH_GENERIC_NAME": "my-sso"})

    assert (
        harness.client.get("/auth/oauth/generic", follow_redirects=False).status_code
        == 404
    )
    response = harness.client.get("/auth/oauth/my-sso", follow_redirects=False)
    assert response.status_code in (302, 307)


def test_is_configured_reads_env_lazily(
    oauth_harness, patch_auth_module_config, monkeypatch
):
    """A provider's configured-ness is read fresh from `os.environ` on
    every call, through `GET /auth/config`'s `oauthProviders` list, with no
    reload needed to pick up a later env change."""

    harness = oauth_harness(GOOGLE)
    assert "google" in harness.client.get("/auth/config").json()["oauthProviders"]

    monkeypatch.delenv("OAUTH_GOOGLE_CLIENT_SECRET")
    assert "google" not in harness.client.get("/auth/config").json()["oauthProviders"]

    monkeypatch.setenv(
        "OAUTH_GOOGLE_CLIENT_SECRET", harness.env["OAUTH_GOOGLE_CLIENT_SECRET"]
    )
    assert "google" in harness.client.get("/auth/config").json()["oauthProviders"]


def test_auth_config_lists_providers_in_registry_order(
    oauth_provider_env, patch_auth_module_config, register_oauth_callback, respx_mock
):
    # oauth_provider_env takes a list of specs so this doesn't need to
    # reload chainlit.oauth_providers by hand.
    oauth_provider_env([KEYCLOAK, GITHUB, GOOGLE])

    client = TestClient(chainlit_app)
    register_oauth_callback([])

    response = client.get("/auth/config")
    assert response.status_code == 200

    listed = response.json()["oauthProviders"]
    assert listed == [p for p in REGISTRY_ORDER if p in listed]
    assert set(listed) == {"github", "google", "keycloak"}


def test_no_oauth_callback_defined_gives_400(oauth_provider_env, respx_mock):
    """`GET /auth/oauth/{id}` 400s until an app registers `@cl.oauth_callback`
    -- even for a fully-configured provider."""

    oauth_provider_env(GOOGLE)
    client = TestClient(chainlit_app)

    response = client.get("/auth/oauth/google", follow_redirects=False)
    assert response.status_code == 400
    assert response.json()["detail"] == "No oauth_callback defined"


def test_github_enterprise_urls_and_emails_endpoint(oauth_harness):
    harness = oauth_harness(
        GITHUB,
        env_overrides=GITHUB.optional_env,  # the *_AUTH_URL/_TOKEN_URL/_USER_INFO_URL trio
    )

    result = drive_login(
        harness.client, GITHUB, harness.fake, callback_calls=harness.callback_calls
    )

    enterprise_auth_url = GITHUB.optional_env["OAUTH_GITHUB_AUTH_URL"]
    assert result.authorize.url.startswith(enterprise_auth_url)
    assert_login_succeeded(result)

    enterprise_user_info_url = GITHUB.optional_env["OAUTH_GITHUB_USER_INFO_URL"]
    emails_request = next(
        c
        for c in harness.fake.call_log
        if c.url == f"{enterprise_user_info_url}/emails"
    )
    assert emails_request.method == "GET"


@pytest.mark.parametrize("spec", [AUTH0, GITLAB], ids=lambda s: s.id)
def test_domain_env_var_trailing_slash_is_stripped(spec, oauth_harness):
    """A `_DOMAIN` env var with a trailing slash must still resolve to the
    provider's documented URLs -- checked by driving a full login, which
    only succeeds if the authorize/token/userinfo URLs the app builds
    match the ones this harness's fake registers from the same (stripped)
    domain.
    """

    domain_key = next(k for k in spec.required_env if k.endswith("_DOMAIN"))
    harness = oauth_harness(
        spec, env_overrides={domain_key: spec.required_env[domain_key] + "/"}
    )

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )

    assert result.authorize.host == spec.authorize_host
    assert result.authorize.path in spec.authorize_paths
    assert_login_succeeded(result)


def test_auth0_original_domain_used_for_userinfo(oauth_harness):
    harness = oauth_harness(
        AUTH0,
        env_overrides={"OAUTH_AUTH0_ORIGINAL_DOMAIN": "original.example.auth0.com"},
    )

    result = drive_login(
        harness.client, AUTH0, harness.fake, callback_calls=harness.callback_calls
    )
    assert_login_succeeded(result)

    userinfo_request = next(
        c for c in harness.fake.call_log if "/userinfo" in c.url and c.method == "GET"
    )
    assert userinfo_request.url.startswith("https://original.example.auth0.com/")


def test_cognito_scope_override_is_sent(oauth_harness):
    harness = oauth_harness(
        AWS_COGNITO,
        env_overrides=AWS_COGNITO.optional_env,  # OAUTH_COGNITO_SCOPE
    )
    result = drive_login(
        harness.client, AWS_COGNITO, harness.fake, callback_calls=harness.callback_calls
    )
    assert result.authorize.scopes == set(
        AWS_COGNITO.optional_env["OAUTH_COGNITO_SCOPE"].split()
    )
    assert_login_succeeded(result)


def test_cognito_scope_override_can_drop_a_default_scope(oauth_harness):
    """The override replaces the default scope set outright; it isn't
    merged with it."""

    harness = oauth_harness(
        AWS_COGNITO, env_overrides={"OAUTH_COGNITO_SCOPE": "openid email phone"}
    )
    result = drive_login(
        harness.client, AWS_COGNITO, harness.fake, callback_calls=harness.callback_calls
    )
    assert result.authorize.scopes == {"openid", "email", "phone"}
    assert_login_succeeded(result)


@pytest.mark.parametrize(
    ("spec", "scopes_env_var"),
    [
        (AZURE_AD, "OAUTH_AZURE_AD_SCOPES"),
        (AZURE_AD_HYBRID, "OAUTH_AZURE_AD_HYBRID_SCOPES"),
    ],
    ids=["azure-ad", "azure-ad-hybrid"],
)
def test_azure_scopes_override_is_sent(spec, scopes_env_var, oauth_harness):
    harness = oauth_harness(spec, env_overrides=spec.optional_env)
    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )
    assert result.authorize.scopes == set(spec.optional_env[scopes_env_var].split())
    assert_login_succeeded(result)


_DOTENV_PROBE_SCRIPT = textwrap.dedent(
    """
    import chainlit as cl  # loads .env from the current working directory
    from chainlit.server import app
    from fastapi.testclient import TestClient


    @cl.oauth_callback
    async def oauth_callback(provider_id, token, raw_user_data, default_user):
        return default_user


    client = TestClient(app)
    response = client.get("/auth/config")
    print(repr(response.json()["oauthProviders"]))
    """
)


def test_dotenv_in_app_root_configures_a_provider(tmp_path: Path):
    """`.env` loading happens once, at `chainlit/__init__.py` import time,
    from `os.getcwd()` -- a real `.env` only takes effect in a fresh
    process, not by setting env vars in the current one. Observed through
    `GET /auth/config`, the same public surface the other tests here use.
    """

    (tmp_path / ".env").write_text(
        "OAUTH_GOOGLE_CLIENT_ID=test-client-id\n"
        "OAUTH_GOOGLE_CLIENT_SECRET=test-client-secret\n"
    )

    package_parent = str(Path(chainlit.__file__).resolve().parents[1])
    python_path = os.pathsep.join(
        filter(None, [package_parent, os.environ.get("PYTHONPATH")])
    )
    # Strip every env var that could configure a provider, pick a data
    # layer, point `.env`/the app root somewhere other than the temporary
    # directory this test built, or disable dotenv loading outright --
    # only that directory's `.env` may configure a provider in the child.
    stripped_prefixes = ("OAUTH_", "CHAINLIT_")
    stripped_exact = ("DATABASE_URL", "PYTHON_DOTENV_DISABLED", "LITERAL_API_KEY")
    child_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(stripped_prefixes) and k not in stripped_exact
    }
    child_env["PYTHONPATH"] = python_path
    child_env["CHAINLIT_APP_ROOT"] = str(tmp_path)

    result = subprocess.run(
        [sys.executable, "-c", _DOTENV_PROBE_SCRIPT],
        cwd=tmp_path,
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == repr(["google"])

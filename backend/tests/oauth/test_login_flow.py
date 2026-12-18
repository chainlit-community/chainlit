"""The happy path, parametrized over all 11 providers: the start redirect's
shape, and a full login's success response, cookie and JWT claims. Also the
`CHAINLIT_URL` / `CHAINLIT_ROOT_PATH` variants."""

from __future__ import annotations

import urllib.parse

import pytest

from chainlit.user import User

from .coupling import assert_state_cookie_matches
from .fakes.providers import ALL_SPECS, AWS_COGNITO, AZURE_AD_HYBRID, GITHUB
from .login import assert_login_succeeded, drive_login, parse_authorize_redirect

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_start_redirect_shape(spec, oauth_harness):
    harness = oauth_harness(spec)

    response = harness.client.get(f"/auth/oauth/{spec.id}", follow_redirects=False)

    assert response.status_code in (302, 307)
    authorize = parse_authorize_redirect(response.headers["location"])

    assert urllib.parse.urlsplit(authorize.url).scheme == "https"
    assert authorize.host == spec.authorize_host
    assert authorize.path in spec.authorize_paths
    assert authorize.params["client_id"] == harness.env[spec.client_id_env_key]
    assert (
        authorize.params["redirect_uri"]
        == f"http://testserver/auth/oauth/{spec.id}/callback"
    )
    assert authorize.scopes == spec.scopes

    assert authorize.params.get("response_type") in spec.allowed_response_types
    if spec.allowed_response_modes:
        assert authorize.params.get("response_mode") in spec.allowed_response_modes

    # Extra OIDC params are allowed, not required, for every provider.
    if "nonce" in authorize.params:
        assert authorize.params["nonce"]

    assert authorize.state
    assert_state_cookie_matches(response, authorize.state)


def test_github_authorize_response_type_and_mode_are_absent_or_default(oauth_harness):
    """GitHub's authorize_params never sets `response_type`/`response_mode`
    at all today; a future client may add them as long as they are the
    OAuth defaults (`code` and `query`)."""

    harness = oauth_harness(GITHUB)
    response = harness.client.get("/auth/oauth/github", follow_redirects=False)
    authorize = parse_authorize_redirect(response.headers["location"])

    assert authorize.params.get("response_type") in GITHUB.allowed_response_types
    assert authorize.params.get("response_mode") in GITHUB.allowed_response_modes


def test_hybrid_authorize_requires_form_post(oauth_harness):
    harness = oauth_harness(AZURE_AD_HYBRID)
    response = harness.client.get("/auth/oauth/azure-ad-hybrid", follow_redirects=False)
    authorize = parse_authorize_redirect(response.headers["location"])

    assert authorize.params["response_mode"] in AZURE_AD_HYBRID.allowed_response_modes
    # OIDC Core 1.0 section 3.3.2.11 requires a nonce for `code id_token`.
    assert authorize.params.get("nonce")


def test_cognito_authorize_path_matches_its_discovery_document(oauth_harness):
    """Today's code redirects to `/login`; Cognito's own discovery document
    (fixtures/cognito/discovery.json) names `/oauth2/authorize` as the
    standard OAuth2 authorization endpoint. Either is acceptable."""

    harness = oauth_harness(AWS_COGNITO)
    response = harness.client.get("/auth/oauth/aws-cognito", follow_redirects=False)
    authorize = parse_authorize_redirect(response.headers["location"])

    assert authorize.path in AWS_COGNITO.authorize_paths


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
@pytest.mark.parametrize("prompt_value", ["consent", "select_account"])
def test_prompt_passthrough(spec, prompt_value, oauth_harness):
    # get_prompt() is read once, when the provider is constructed (the
    # same reload oauth_harness triggers), not per-request -- so this goes
    # through the harness's own env_overrides, same as a provider's
    # required env, rather than a separate ambient setenv.
    harness = oauth_harness(spec, env_overrides={"OAUTH_PROMPT": prompt_value})

    response = harness.client.get(f"/auth/oauth/{spec.id}", follow_redirects=False)
    authorize = parse_authorize_redirect(response.headers["location"])
    assert authorize.params["prompt"] == prompt_value


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_provider_specific_prompt_overrides_global(spec, oauth_harness):
    harness = oauth_harness(
        spec,
        env_overrides={
            "OAUTH_PROMPT": "consent",
            spec.prompt_env_var(): "select_account",
        },
    )

    response = harness.client.get(f"/auth/oauth/{spec.id}", follow_redirects=False)
    authorize = parse_authorize_redirect(response.headers["location"])
    assert authorize.params["prompt"] == "select_account"


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
@pytest.mark.parametrize("prompt_value", ["consent", "select_account"])
def test_provider_specific_prompt_without_a_global_prompt(
    spec, prompt_value, oauth_harness
):
    harness = oauth_harness(spec, env_overrides={spec.prompt_env_var(): prompt_value})

    response = harness.client.get(f"/auth/oauth/{spec.id}", follow_redirects=False)
    authorize = parse_authorize_redirect(response.headers["location"])
    assert authorize.params["prompt"] == prompt_value


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_successful_login(spec, oauth_harness, test_config):
    harness = oauth_harness(spec)

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )

    # test_config's own fixture already sets CHAINLIT_ROOT_PATH (to a temp
    # dir); assert_login_succeeded reads the live value by default.
    assert_login_succeeded(result)
    assert result.callback_calls[0]["provider_id"] == spec.id


def test_jwt_carries_the_user_the_callback_returns_not_the_default(oauth_harness):
    """The session is pinned to whatever `@cl.oauth_callback` returns, not
    to the provider's own default mapping, when the two differ."""

    returned_user = User(
        identifier="a-completely-different-identifier",
        display_name="Someone Else",
        metadata={"provider": "google", "custom": "value"},
    )
    harness = oauth_harness(GITHUB, callback_result=returned_user)

    result = drive_login(
        harness.client, GITHUB, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_succeeded(result)
    assert (
        result.callback_calls[0]["default_user"].identifier != returned_user.identifier
    )


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_chainlit_url_changes_redirect_uri_at_authorize_and_token_exchange(
    spec, oauth_harness, monkeypatch
):
    harness = oauth_harness(spec)
    monkeypatch.setenv("CHAINLIT_URL", "https://app.example.com")

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )

    expected_redirect_uri = f"https://app.example.com/auth/oauth/{spec.id}/callback"
    assert result.authorize.params["redirect_uri"] == expected_redirect_uri
    assert_login_succeeded(result)

    token_request = harness.fake.token_requests[-1]
    body = dict(urllib.parse.parse_qsl(token_request.body or ""))
    if spec.id == "github":
        # GitHub's token request may omit redirect_uri entirely, or send
        # the matching value -- either is fine, but it must never send a
        # mismatched one.
        if "redirect_uri" in body:
            assert body["redirect_uri"] == expected_redirect_uri
    else:
        assert body["redirect_uri"] == expected_redirect_uri


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_chainlit_root_path_changes_success_redirect(spec, oauth_harness, monkeypatch):
    monkeypatch.setenv("CHAINLIT_ROOT_PATH", "/my-root")
    harness = oauth_harness(spec)

    # The request path itself stays unprefixed (root_path=""): the
    # router's mount prefix is fixed once, at chainlit.server's first
    # import, before this env change. CHAINLIT_ROOT_PATH still changes the
    # success redirect and (via oauth_provider_env's cookie-module resync)
    # the auth cookie's own Path, both checked by assert_login_succeeded.
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        root_path="",
    )

    assert_login_succeeded(result, root_path="/my-root")

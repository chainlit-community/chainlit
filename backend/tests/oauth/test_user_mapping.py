"""The `User`/`raw_user_data` shape per provider --
`User(identifier, display_name=None, metadata={})`. These are the fields a
data layer persists on every login, so changing them splits a deployment's
user history; this module pins the exact shape today's code produces.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from chainlit.user import User

from .fakes.providers import (
    ALL_SPECS,
    AUTH0,
    AWS_COGNITO,
    AZURE_AD,
    AZURE_AD_HYBRID,
    DESCOPE,
    FIXTURES_DIR,
    GENERIC,
    GITHUB,
    GITLAB,
    GOOGLE,
    KEYCLOAK,
    OKTA,
)
from .login import assert_login_succeeded, drive_login

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)


def _login(spec, oauth_harness, **kwargs):
    harness = oauth_harness(spec, **kwargs)
    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )
    assert_login_succeeded(result)
    assert isinstance(result.callback_calls[0]["default_user"], User)
    return result


def _assert_token_and_identifier(spec, result, expected_raw_user_data):
    """The checks every provider's login shares: the `token` the app's
    callback received is the access token the fake issued for this login,
    `raw_user_data` is exactly the provider's documented response, the
    identifier comes from `identifier_field`, and `metadata["provider"]`
    is the spec's tag (its own id, unless `provider_tag` overrides it)."""

    call = result.callback_calls[0]
    issued = next(iter(result.fake.issued_tokens.values()))
    assert call["token"] == issued.access_token
    assert call["raw_user_data"] == expected_raw_user_data

    user = call["default_user"]
    assert user.identifier == str(expected_raw_user_data[spec.identifier_field])
    assert user.metadata["provider"] == (spec.provider_tag or spec.id)


def test_github_user_shape(oauth_harness):
    result = _login(GITHUB, oauth_harness)
    call = result.callback_calls[0]
    user = call["default_user"]

    github_user = json.loads(GITHUB.userinfo_fixture.read_text())
    emails = json.loads((FIXTURES_DIR / "github" / "emails.json").read_text())
    expected_raw_user_data = {**github_user, "emails": emails}
    _assert_token_and_identifier(GITHUB, result, expected_raw_user_data)

    assert user.identifier == "alice"  # the `login` field, not `id` or email.
    assert user.metadata == {
        "image": "https://github.com/images/error/octocat_happy.gif",
        "provider": "github",
    }


def test_google_user_shape(oauth_harness):
    result = _login(GOOGLE, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(GOOGLE.userinfo_fixture.read_text())
    _assert_token_and_identifier(GOOGLE, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    assert user.metadata == {
        "image": "https://lh3.googleusercontent.com/a/ACg8ocExample=s96-c",
        "provider": "google",
    }


def test_azure_ad_user_shape_with_photo(oauth_harness):
    harness = oauth_harness(AZURE_AD)
    result = drive_login(
        harness.client, AZURE_AD, harness.fake, callback_calls=harness.callback_calls
    )
    assert_login_succeeded(result)
    call = result.callback_calls[0]
    user = call["default_user"]

    # AzureADOAuthProvider.get_user_info() mutates the Graph response in
    # place, adding "image": today's behaviour keeps the photo's data URL
    # in the app-visible raw_user_data too, not only in User.metadata.
    expected_raw_user_data = {
        **json.loads(AZURE_AD.userinfo_fixture.read_text()),
        "image": "data:image/jpeg;base64,/9j/2Q==",  # base64 of b"\xff\xd8\xff\xd9"
    }
    issued = next(iter(result.fake.issued_tokens.values()))
    assert call["token"] == issued.access_token
    assert call["raw_user_data"] == expected_raw_user_data

    assert user.identifier == "alice_example.com#EXT#@example.onmicrosoft.com"
    assert user.metadata["provider"] == "azure-ad"
    assert user.metadata["image"] == expected_raw_user_data["image"]
    # metadata["refresh_token"] is the token the fake issued for this login's code.
    assert user.metadata["refresh_token"] == issued.refresh_token
    assert user.metadata["refresh_token"] is not None


def test_azure_ad_user_shape_without_photo_transport_error(oauth_harness):
    """A real network failure reaching Graph's photo endpoint: the app's
    exception-swallowing fallback leaves `image` unset (-> None)."""

    harness = oauth_harness(AZURE_AD)
    harness.fake.photo_unreachable = True
    result = drive_login(
        harness.client, AZURE_AD, harness.fake, callback_calls=harness.callback_calls
    )
    assert_login_succeeded(result)
    user = result.callback_calls[0]["default_user"]

    assert user.metadata["image"] is None


@pytest.mark.xfail(
    strict=True,
    reason=(
        "AzureADOAuthProvider.get_user_info() reads the photo response body "
        "and base64-encodes it into a data URL without checking the status "
        "code first, so a faithful 404-with-a-JSON-body 'no photo' response "
        "(rather than a transport failure) turns into a bogus "
        "data:application/json;... URL instead of leaving image unset. "
        "See test_azure_ad_user_shape_without_photo_transport_error for the "
        "case that does produce image=None."
    ),
)
def test_azure_ad_user_shape_without_photo_via_404(oauth_harness):
    harness = oauth_harness(AZURE_AD)
    harness.fake.photo_bytes = None  # a real, faithful "no photo" 404.
    result = drive_login(
        harness.client, AZURE_AD, harness.fake, callback_calls=harness.callback_calls
    )
    assert_login_succeeded(result)
    user = result.callback_calls[0]["default_user"]

    assert user.metadata["image"] is None


def test_azure_ad_hybrid_user_shape_keeps_azure_ad_provider_tag(oauth_harness):
    result = _login(AZURE_AD_HYBRID, oauth_harness)
    call = result.callback_calls[0]
    user = call["default_user"]

    expected_raw_user_data = {
        **json.loads(AZURE_AD_HYBRID.userinfo_fixture.read_text()),
        "image": "data:image/jpeg;base64,/9j/2Q==",  # base64 of b"\xff\xd8\xff\xd9"
    }
    issued = next(iter(result.fake.issued_tokens.values()))
    assert call["token"] == issued.access_token
    assert call["raw_user_data"] == expected_raw_user_data

    assert user.identifier == "alice_example.com#EXT#@example.onmicrosoft.com"
    # hybrid's metadata["provider"] is "azure-ad", not "azure-ad-hybrid".
    assert user.metadata["provider"] == "azure-ad"
    assert user.metadata["image"] == expected_raw_user_data["image"]
    assert user.metadata["refresh_token"] == issued.refresh_token
    assert user.metadata["refresh_token"] is not None


def test_okta_user_shape(oauth_harness):
    result = _login(OKTA, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(OKTA.userinfo_fixture.read_text())
    _assert_token_and_identifier(OKTA, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    assert user.metadata == {"image": "", "provider": "okta"}


def test_auth0_user_shape(oauth_harness):
    result = _login(AUTH0, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(AUTH0.userinfo_fixture.read_text())
    _assert_token_and_identifier(AUTH0, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    assert user.metadata == {
        "image": "https://s.gravatar.com/avatar/0000000000000000000000000000000.png",
        "provider": "auth0",
    }


def test_descope_user_shape(oauth_harness):
    result = _login(DESCOPE, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(DESCOPE.userinfo_fixture.read_text())
    _assert_token_and_identifier(DESCOPE, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    assert user.metadata == {"image": "", "provider": "descope"}


def test_aws_cognito_user_shape(oauth_harness):
    result = _login(AWS_COGNITO, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(AWS_COGNITO.userinfo_fixture.read_text())
    _assert_token_and_identifier(AWS_COGNITO, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    assert user.metadata == {
        "image": "https://example.com/alice.jpg",
        "provider": "aws-cognito",
    }


def test_gitlab_user_shape(oauth_harness):
    result = _login(GITLAB, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(GITLAB.userinfo_fixture.read_text())
    _assert_token_and_identifier(GITLAB, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    assert user.metadata == {
        "image": "https://secure.gravatar.com/avatar/0000000000000000000000000000000",
        "provider": "gitlab",
    }


def test_keycloak_user_shape(oauth_harness):
    result = _login(KEYCLOAK, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(KEYCLOAK.userinfo_fixture.read_text())
    _assert_token_and_identifier(KEYCLOAK, result, expected_raw_user_data)

    assert user.identifier == "alice@example.com"
    # Always the literal "keycloak", no "image" key, even if
    # OAUTH_KEYCLOAK_NAME renames the id (see the next test).
    assert user.metadata == {"provider": "keycloak"}


def test_keycloak_user_shape_with_custom_name(oauth_harness):
    harness = oauth_harness(KEYCLOAK, env_overrides={"OAUTH_KEYCLOAK_NAME": "mycloak"})

    # The real provider's id (and therefore its route) follows
    # OAUTH_KEYCLOAK_NAME; the old "keycloak" route 404s now.
    assert (
        harness.client.get("/auth/oauth/keycloak", follow_redirects=False).status_code
        == 404
    )

    renamed_spec = dataclasses.replace(KEYCLOAK, id="mycloak")
    result = drive_login(
        harness.client,
        renamed_spec,
        harness.fake,
        callback_calls=harness.callback_calls,
    )
    assert_login_succeeded(result)
    user = result.callback_calls[0]["default_user"]
    # metadata["provider"] stays the literal "keycloak", not the custom name.
    assert user.metadata == {"provider": "keycloak"}


def test_generic_user_shape(oauth_harness):
    result = _login(GENERIC, oauth_harness)
    user = result.callback_calls[0]["default_user"]

    expected_raw_user_data = json.loads(GENERIC.userinfo_fixture.read_text())
    _assert_token_and_identifier(GENERIC, result, expected_raw_user_data)

    assert (
        user.identifier == "alice@example.com"
    )  # OAUTH_GENERIC_USER_IDENTIFIER default "email"
    assert user.metadata == {"provider": "generic"}


def test_generic_user_identifier_is_configurable(oauth_harness):
    harness = oauth_harness(
        GENERIC, env_overrides={"OAUTH_GENERIC_USER_IDENTIFIER": "sub"}
    )
    result = drive_login(
        harness.client, GENERIC, harness.fake, callback_calls=harness.callback_calls
    )
    assert_login_succeeded(result)
    user = result.callback_calls[0]["default_user"]
    assert (
        user.identifier == "00000000-0000-0000-0000-000000000000"
    )  # the fixture's "sub"


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_every_provider_sets_identifier(spec, oauth_harness):
    """A blanket check across all 11: every login produces a non-empty
    identifier, whatever the specific shape (the rest is covered above)."""

    result = _login(spec, oauth_harness)
    assert result.callback_calls[0]["default_user"].identifier

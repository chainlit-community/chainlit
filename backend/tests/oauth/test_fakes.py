"""Self-test of the fakes: these exercise `FakeAuthorizationServer` and the
id_token minting directly (no respx, no app), including protocol rules
today's code never triggers (PKCE, id_token validation), so the fake is
ready for a future move to Authlib too.
"""

from __future__ import annotations

import json

import httpx2
import jwt
import pytest

from .fakes.oidc import c_hash, generate_signing_key, jwks_document, mint_id_token
from .fakes.providers import (
    ALL_SPECS,
    AWS_COGNITO,
    AZURE_AD,
    GITHUB,
    GOOGLE,
    KEYCLOAK,
    OKTA,
)
from .fakes.server import FakeAuthorizationServer


def _make_fake(spec=GOOGLE, **kwargs) -> FakeAuthorizationServer:
    userinfo = json.loads(spec.userinfo_fixture.read_text())
    defaults = dict(
        client_id="test-client-id",
        client_secret="test-client-secret",
        userinfo=userinfo,
    )
    defaults.update(kwargs)
    return FakeAuthorizationServer(spec, **defaults)


def _token_request(form: dict, *, headers: dict | None = None) -> httpx2.Request:
    return httpx2.Request(
        "POST",
        "https://example.com/token",
        data=form,
        headers=headers or {},
    )


def test_codes_are_single_use():
    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )

    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    first = fake.handle_token_request(_token_request(form))
    assert first.status_code == 200
    assert "access_token" in first.json()

    second = fake.handle_token_request(_token_request(form))
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"


def test_pkce_mismatch_rejected():
    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        code_challenge="expected-challenge",
        code_challenge_method="plain",
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
        "code_verifier": "wrong-verifier",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_pkce_s256_match_accepted():
    import base64
    import hashlib

    fake = _make_fake()
    verifier = "a" * 48
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        code_challenge=challenge,
        code_challenge_method="S256",
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
        "code_verifier": verifier,
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 200


def test_pkce_unknown_method_rejected():
    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        code_challenge="some-challenge",
        code_challenge_method="S512",  # not a method RFC 7636 defines.
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
        "code_verifier": "some-challenge",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("spec", [GITHUB, AWS_COGNITO, OKTA], ids=lambda s: s.id)
def test_pkce_plain_rejected_where_only_s256_is_supported(spec):
    """GitHub and AWS Cognito document supporting only S256, not `plain`;
    Okta's discovery fixture declares `code_challenge_methods_supported:
    ["S256"]`, to the same effect."""

    fake = _make_fake(spec=spec, userinfo=json.loads(spec.userinfo_fixture.read_text()))
    verifier = "a" * 48
    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        code_challenge=verifier,
        code_challenge_method="plain",
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
        "code_verifier": verifier,
    }
    if spec.id == "github":
        response = fake.handle_token_request(
            _token_request(form, headers={"accept": "application/json"})
        )
        assert response.status_code == 200
        assert response.json()["error"] == "bad_verification_code"
    else:
        response = fake.handle_token_request(_token_request(form))
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_grant"


def test_pkce_plain_accepted_where_s256_is_not_the_only_method():
    fake = _make_fake()  # defaults to GOOGLE, which has no S256-only restriction.
    verifier = "a" * 48
    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        code_challenge=verifier,
        code_challenge_method="plain",
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
        "code_verifier": verifier,
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 200


def test_github_redirect_uri_mismatch_is_a_documented_error():
    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/a-different-callback",
    }
    response = fake.handle_token_request(
        _token_request(form, headers={"accept": "application/json"})
    )
    assert response.status_code == 200
    assert response.json()["error"] == "redirect_uri_mismatch"


def test_wrong_client_secret_rejected():
    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "wrong-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


def test_missing_grant_type_rejected():
    """RFC 6749 section 5.2: a missing required parameter is
    `invalid_request`, distinct from an `unsupported_grant_type` (a
    `grant_type` that was sent, just not one this endpoint accepts --
    see `test_wrong_grant_type_rejected`)."""

    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


def test_wrong_grant_type_rejected():
    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "grant_type": "client_credentials",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_grant_type"


def test_mismatched_redirect_uri_rejected():
    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/a-different-callback",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_code_issued_to_a_different_client_is_rejected():
    """RFC 6749 section 4.1.3: the code must have been issued to the
    client now authenticating, even if that client's own credentials are
    otherwise correct."""

    fake = _make_fake()
    code = fake.issue_code(
        client_id="a-different-client-id",
        redirect_uri="https://app.example/callback",
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    response = fake.handle_token_request(_token_request(form))
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_github_redirect_uri_is_optional():
    """GitHub documents `redirect_uri` as optional on the token request;
    today's code never sends it there at all."""

    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        # No redirect_uri at all, unlike the generic handler's requirement.
    }
    response = fake.handle_token_request(
        _token_request(form, headers={"accept": "application/json"})
    )
    assert response.status_code == 200
    assert response.json()["access_token"]


def test_github_code_issued_to_a_different_client_is_rejected():
    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    code = fake.issue_code(
        client_id="a-different-client-id",
        redirect_uri="https://app.example/callback",
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
    }
    response = fake.handle_token_request(
        _token_request(form, headers={"accept": "application/json"})
    )
    assert response.status_code == 200  # GitHub's own quirk: 200 + error field.
    assert response.json()["error"] == "bad_verification_code"


@pytest.mark.parametrize("error_mode", ["4xx", "5xx", "timeout"])
def test_github_token_endpoint_error_is_a_real_transport_failure(error_mode):
    """Unlike a bad grant (always a 200 + `error` field), a 5xx or a
    timeout at GitHub's token endpoint is a real transport-level failure,
    the same as for any other provider."""

    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    fake.token_error = error_mode
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
    }

    if error_mode == "timeout":
        with pytest.raises(httpx2.TimeoutException):
            fake.handle_token_request(_token_request(form))
        return

    response = fake.handle_token_request(_token_request(form))
    assert response.status_code in (400, 500)


def test_client_secret_basic_auth_accepted():
    import base64

    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    basic = base64.b64encode(b"test-client-id:test-client-secret").decode()
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    response = fake.handle_token_request(
        _token_request(form, headers={"authorization": f"Basic {basic}"})
    )
    assert response.status_code == 200


def test_duplicate_client_credentials_are_not_rejected():
    """Sending both `client_secret_basic` (the header) and
    `client_secret_post` (the body) is not an error here -- the header
    wins -- since pinning that would assert an implementation detail a
    future Authlib client may not replicate."""

    import base64

    fake = _make_fake()
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    basic = base64.b64encode(b"test-client-id:test-client-secret").decode()
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    response = fake.handle_token_request(
        _token_request(form, headers={"authorization": f"Basic {basic}"})
    )
    assert response.status_code == 200


def test_userinfo_accepts_both_token_and_bearer_schemes_for_github():
    """GitHub's REST API documents accepting both its own `token` scheme
    and `Bearer`:
    https://docs.github.com/en/rest/authentication/authenticating-to-the-rest-api
    """

    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    token_response = fake.handle_token_request(
        _token_request(
            {
                "client_id": "test-client-id",
                "client_secret": "test-client-secret",
                "code": code,
            },
            headers={"accept": "application/json"},
        )
    )
    access_token = token_response.json()["access_token"]

    for scheme in ("Bearer", "token"):
        response = fake.handle_userinfo_request(
            httpx2.Request(
                "GET",
                "https://api.github.com/user",
                headers={"authorization": f"{scheme} {access_token}"},
            )
        )
        assert response.status_code == 200, scheme

    wrong_token_response = fake.handle_userinfo_request(
        httpx2.Request(
            "GET",
            "https://api.github.com/user",
            headers={"authorization": "Bearer not-the-issued-token"},
        )
    )
    assert wrong_token_response.status_code == 401


def test_userinfo_rejects_token_scheme_for_non_github_providers():
    fake = _make_fake()  # defaults to GOOGLE
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    response = fake.handle_token_request(
        _token_request(
            {
                "grant_type": "authorization_code",
                "client_id": "test-client-id",
                "client_secret": "test-client-secret",
                "code": code,
                "redirect_uri": "https://app.example/callback",
            }
        )
    )
    access_token = response.json()["access_token"]

    token_scheme_response = fake.handle_userinfo_request(
        httpx2.Request(
            "GET",
            "https://www.googleapis.com/userinfo/v2/me",
            headers={"authorization": f"token {access_token}"},
        )
    )
    assert token_scheme_response.status_code == 401


@pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)
@pytest.mark.parametrize(
    "spec",
    [GOOGLE, AZURE_AD, OKTA, KEYCLOAK, AWS_COGNITO],
    ids=lambda s: s.id,
)
def test_discovery_and_jwks_routes_are_served_at_their_documented_urls(
    spec, oauth_harness
):
    """These are optional routes today's app never calls, but the fake
    serves them -- through the real respx-mocked route, not by calling the
    handler directly with an invented document -- at each provider's own
    documented well-known URL, with a faithful issuer."""

    harness = oauth_harness(spec)

    with httpx2.Client() as client:
        discovery_response = client.get(spec.discovery_url(harness.env))
        assert discovery_response.status_code == 200
        document = discovery_response.json()

        jwks_response = client.get(document["jwks_uri"])
        assert jwks_response.status_code == 200
        served_jwk = jwks_response.json()["keys"][0]
        assert served_jwk["kid"] == harness.fake.signing_key.kid

    if spec.discovery_issuer_is_template:
        assert "{tenantid}" in document["issuer"]
    else:
        assert document["issuer"] == spec.id_token_issuer(harness.env)

    if spec is GOOGLE:
        assert document["issuer"] == "https://accounts.google.com"
    if spec is OKTA:
        assert "/oauth2/default" in spec.discovery_url(harness.env)
    if spec is KEYCLOAK:
        assert "/realms/chainlit" in spec.discovery_url(harness.env)
    if spec is AWS_COGNITO:
        assert "cognito-idp.us-east-1.amazonaws.com" in document["issuer"]


def _public_key_for(key):
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers

    jwk = jwks_document(key)["keys"][0]
    n = int.from_bytes(jwt.utils.base64url_decode(jwk["n"] + "=="), "big")
    e = int.from_bytes(jwt.utils.base64url_decode(jwk["e"] + "=="), "big")
    return RSAPublicNumbers(e, n).public_key()


@pytest.mark.parametrize(
    ("tamper", "expect_ok"),
    [
        (None, True),
        ("bad_sig", False),
        ("wrong_aud", False),
        ("wrong_iss", False),
        ("wrong_nonce", False),
        ("expired", False),
    ],
)
def test_id_token_validated_against_jwks(tamper, expect_ok):
    key = generate_signing_key()
    token = mint_id_token(
        key,
        issuer="https://issuer.example.com/",
        audience="test-client-id",
        subject="fake-subject",
        nonce="expected-nonce",
        tamper=tamper,
    )

    public_key = _public_key_for(key)

    header = jwt.get_unverified_header(token)
    assert header["kid"] == key.kid

    if expect_ok:
        claims = jwt.decode(
            token, public_key, algorithms=["RS256"], audience="test-client-id"
        )
        assert claims["nonce"] == "expected-nonce"
        assert claims["iss"] == "https://issuer.example.com/"
        return

    if tamper == "bad_sig":
        with pytest.raises(jwt.InvalidSignatureError):
            jwt.decode(
                token, public_key, algorithms=["RS256"], audience="test-client-id"
            )
    elif tamper == "wrong_aud":
        with pytest.raises(jwt.InvalidAudienceError):
            jwt.decode(
                token, public_key, algorithms=["RS256"], audience="test-client-id"
            )
    elif tamper == "wrong_iss":
        claims = jwt.decode(
            token, public_key, algorithms=["RS256"], audience="test-client-id"
        )
        assert claims["iss"] != "https://issuer.example.com/"
    elif tamper == "wrong_nonce":
        claims = jwt.decode(
            token, public_key, algorithms=["RS256"], audience="test-client-id"
        )
        assert claims["nonce"] != "expected-nonce"
    elif tamper == "expired":
        with pytest.raises(jwt.ExpiredSignatureError):
            jwt.decode(
                token, public_key, algorithms=["RS256"], audience="test-client-id"
            )


def test_github_token_endpoint_form_encoded_by_default():
    """Source: https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps
    -- GitHub's token endpoint answers form-encoded unless the request sends
    `Accept: application/json`.
    """

    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
    }

    response = fake.handle_token_request(_token_request(form))
    assert response.headers["content-type"].startswith(
        "application/x-www-form-urlencoded"
    )
    assert "access_token=" in response.text


def test_github_token_endpoint_json_with_accept_header():
    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    code = fake.issue_code(
        client_id="test-client-id", redirect_uri="https://app.example/callback"
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
    }

    response = fake.handle_token_request(
        _token_request(form, headers={"accept": "application/json"})
    )
    assert response.json()["access_token"]


def test_github_error_is_http_200_with_error_field():
    """GitHub never answers a bad grant with a 4xx/5xx status."""

    fake = _make_fake(
        spec=GITHUB, userinfo=json.loads(GITHUB.userinfo_fixture.read_text())
    )
    form = {
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": "not-a-real-code",
    }
    response = fake.handle_token_request(
        _token_request(form, headers={"accept": "application/json"})
    )
    assert response.status_code == 200
    assert response.json()["error"] == "bad_verification_code"


def test_userinfo_requires_the_issued_bearer_token():
    fake = _make_fake()
    response = fake.handle_userinfo_request(
        httpx2.Request(
            "GET",
            "https://example.com/userinfo",
            headers={"authorization": "Bearer nope"},
        )
    )
    assert response.status_code == 401


# -- back-channel id_token: OIDC Core 1.0 section 3.1.3.3 --------------------


def _issue_and_redeem(fake, *, scope="", response_type="code"):
    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        scope=scope,
        response_type=response_type,
    )
    form = {
        "grant_type": "authorization_code",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "code": code,
        "redirect_uri": "https://app.example/callback",
    }
    return fake.handle_token_request(_token_request(form))


def test_backchannel_id_token_included_when_scope_has_openid():
    fake = _make_fake(signing_key=generate_signing_key())
    response = _issue_and_redeem(fake, scope="openid profile email")
    assert response.status_code == 200
    assert "id_token" in response.json()


def test_backchannel_id_token_absent_without_openid_scope():
    fake = _make_fake(signing_key=generate_signing_key())
    response = _issue_and_redeem(
        fake, scope="https://www.googleapis.com/auth/userinfo.email"
    )
    assert response.status_code == 200
    assert "id_token" not in response.json()


def test_backchannel_id_token_included_for_microsoft_resource_qualified_scope():
    """A scope like `https://graph.microsoft.com/openid` counts as asking
    for `openid`, the same as the bare scope would."""

    fake = _make_fake(signing_key=generate_signing_key())
    response = _issue_and_redeem(
        fake,
        scope="https://graph.microsoft.com/User.Read https://graph.microsoft.com/openid offline_access",
    )
    assert response.status_code == 200
    assert "id_token" in response.json()


def test_backchannel_id_token_included_when_response_type_has_id_token():
    """Microsoft's hybrid flow (`code id_token`) returns an id_token at the
    token endpoint too, on top of the one its authorize redirect's form
    POST already carries."""

    fake = _make_fake(signing_key=generate_signing_key())
    response = _issue_and_redeem(fake, scope="", response_type="code id_token")
    assert response.status_code == 200
    assert "id_token" in response.json()


def test_backchannel_id_token_has_at_hash_and_extra_claims():
    fake = _make_fake(
        signing_key=generate_signing_key(), issuer="https://issuer.example.com/"
    )
    fake.id_token_extra_claims = {"tid": "00000000-0000-0000-0000-000000000000"}
    response = _issue_and_redeem(fake, scope="openid")
    id_token = response.json()["id_token"]

    claims = jwt.decode(id_token, options={"verify_signature": False})
    assert claims["iss"] == "https://issuer.example.com/"
    assert claims["aud"] == "test-client-id"
    assert claims["tid"] == "00000000-0000-0000-0000-000000000000"
    assert "at_hash" in claims


@pytest.mark.parametrize(
    "tamper",
    ["bad_sig", "wrong_aud", "wrong_iss", "wrong_nonce", "expired"],
)
def test_backchannel_id_token_tamper_switch_is_independent_of_front_channel(tamper):
    """The back-channel defect switch (`id_token_tamper`) injects exactly
    the defect it names, verified against the fake's own JWKS, and must
    not affect a front-channel id_token minted directly alongside it."""

    fake = _make_fake(
        signing_key=generate_signing_key(), issuer="https://issuer.example.com/"
    )
    fake.id_token_tamper = tamper

    code = fake.issue_code(
        client_id="test-client-id",
        redirect_uri="https://app.example/callback",
        nonce="expected-nonce",
        scope="openid",
    )
    response = fake.handle_token_request(
        _token_request(
            {
                "grant_type": "authorization_code",
                "client_id": "test-client-id",
                "client_secret": "test-client-secret",
                "code": code,
                "redirect_uri": "https://app.example/callback",
            }
        )
    )
    tampered = response.json()["id_token"]
    public_key = _public_key_for(fake.signing_key)

    if tamper == "bad_sig":
        with pytest.raises(jwt.InvalidSignatureError):
            jwt.decode(
                tampered, public_key, algorithms=["RS256"], audience="test-client-id"
            )
    elif tamper == "wrong_aud":
        with pytest.raises(jwt.InvalidAudienceError):
            jwt.decode(
                tampered, public_key, algorithms=["RS256"], audience="test-client-id"
            )
    elif tamper == "wrong_iss":
        claims = jwt.decode(
            tampered, public_key, algorithms=["RS256"], audience="test-client-id"
        )
        assert claims["iss"] != fake.issuer
    elif tamper == "wrong_nonce":
        claims = jwt.decode(
            tampered, public_key, algorithms=["RS256"], audience="test-client-id"
        )
        assert claims["nonce"] != "expected-nonce"
    elif tamper == "expired":
        with pytest.raises(jwt.ExpiredSignatureError):
            jwt.decode(
                tampered, public_key, algorithms=["RS256"], audience="test-client-id"
            )

    # The untouched front-channel token, minted alongside it, still
    # validates cleanly against the same key.
    front_channel = fake.mint_front_channel_id_token(
        nonce="front-channel-nonce", client_id="test-client-id", code="unused-code"
    )
    front_channel_claims = jwt.decode(
        front_channel, public_key, algorithms=["RS256"], audience="test-client-id"
    )
    assert front_channel_claims["nonce"] == "front-channel-nonce"
    assert front_channel_claims["iss"] == fake.issuer


def test_hybrid_front_channel_id_token_has_correct_c_hash():
    """OIDC Core 1.0 section 3.3.2.11 requires `c_hash` on an id_token
    issued alongside a code (the `code id_token` response type)."""

    fake = _make_fake(signing_key=generate_signing_key())
    code = "a-fake-authorization-code"

    token = fake.mint_front_channel_id_token(
        nonce="a-nonce", client_id="test-client-id", code=code
    )
    claims = jwt.decode(token, options={"verify_signature": False})

    assert claims["c_hash"] == c_hash(code)


def _spec_wants_id_token(spec) -> bool:
    """Whether this spec's own (default) configured scope/response_type
    would make the fake mint an id_token for it -- the same rule
    `IssuedCode.wants_id_token` applies to a real login's scope string."""

    if "openid" in spec.scopes:
        return True
    if any(s.rsplit("/", 1)[-1] == "openid" for s in spec.scopes):
        return True
    return spec.is_hybrid


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_every_id_token_issuing_spec_has_a_non_empty_https_issuer(spec):
    """Every spec whose default scope/response_type gets it an id_token
    (per `_spec_wants_id_token`) must configure a real, non-empty `https`
    issuer for the fake to mint it with -- not the empty string the
    `ProviderSpec.id_token_issuer` field defaults to."""

    if not _spec_wants_id_token(spec):
        pytest.skip(f"{spec.id} does not request an id_token by default")

    issuer = spec.id_token_issuer(spec.env())
    assert issuer, spec.id
    assert issuer.startswith("https://"), (spec.id, issuer)

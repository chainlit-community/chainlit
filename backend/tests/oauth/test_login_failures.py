"""Every GET-callback and hybrid-callback failure path: a provider error, a
missing code or state, a mismatched or missing state cookie, a
token-endpoint error, a userinfo failure, or a raising callback, all
redirect to `oauthSignin` (GET: 302, hybrid: 303) and leave no session
cookie behind (see `login.assert_login_failed`).
"""

from __future__ import annotations

import pytest

from .fakes.providers import ALL_SPECS, GITHUB
from .login import assert_login_failed, drive_login

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)

NON_HYBRID_SPECS = [s for s in ALL_SPECS if not s.is_hybrid]
HYBRID_SPECS = [s for s in ALL_SPECS if s.is_hybrid]


def _expected_failure_status(spec) -> int:
    return 303 if spec.is_hybrid else 302


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_provider_error_redirects_oauthSignin(spec, oauth_harness):
    """The realistic shape: a provider denying consent sends `error` and no
    `code` at all (see test_provider_error_with_a_valid_code_is_still_
    rejected for the defensive, `error` *and* a valid `code`, case)."""

    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_error="access_denied",
        include_code=False,
    )

    assert_login_failed(
        result.callback_response, expected_status=_expected_failure_status(spec)
    )
    assert result.callback_calls == []


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_provider_error_with_a_valid_code_is_still_rejected(spec, oauth_harness):
    """A provider that (misbehaving, or just defensively tested) sends both
    an `error` and a valid `code` must still be rejected without ever
    reaching the token endpoint -- `error` always wins."""

    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_error="access_denied",
        include_code=True,
    )

    assert_login_failed(
        result.callback_response, expected_status=_expected_failure_status(spec)
    )
    assert result.callback_calls == []
    assert not harness.fake.token_requests
    assert not harness.fake.userinfo_requests


@pytest.mark.parametrize("spec", HYBRID_SPECS, ids=lambda s: s.id)
def test_hybrid_query_error_with_a_valid_code_is_still_rejected(spec, oauth_harness):
    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_error="access_denied",
        callback_error_in_query=True,
        include_code=True,
    )

    assert_login_failed(result.callback_response, expected_status=303)
    assert not harness.fake.token_requests
    assert not harness.fake.userinfo_requests


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_missing_code_redirects_oauthSignin(spec, oauth_harness):
    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        include_code=False,
    )

    assert_login_failed(
        result.callback_response, expected_status=_expected_failure_status(spec)
    )
    assert result.callback_calls == []


@pytest.mark.parametrize("spec", NON_HYBRID_SPECS, ids=lambda s: s.id)
def test_missing_state_redirects_oauthSignin(spec, oauth_harness):
    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        override_state="",
    )

    assert_login_failed(result.callback_response, expected_status=302)
    assert not harness.fake.token_requests
    assert not harness.fake.userinfo_requests


@pytest.mark.parametrize("spec", NON_HYBRID_SPECS, ids=lambda s: s.id)
def test_state_omitted_entirely_redirects_oauthSignin(spec, oauth_harness):
    """Distinct from `test_missing_state_redirects_oauthSignin`'s empty
    `state=""`: no `state` query param at all."""

    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        omit_state=True,
    )

    assert_login_failed(result.callback_response, expected_status=302)
    assert not harness.fake.token_requests
    assert not harness.fake.userinfo_requests


@pytest.mark.parametrize("spec", NON_HYBRID_SPECS, ids=lambda s: s.id)
def test_mismatched_state_redirects_oauthSignin(spec, oauth_harness):
    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        override_state="a-completely-different-state-value",
    )

    assert_login_failed(result.callback_response, expected_status=302)
    assert not harness.fake.token_requests
    assert not harness.fake.userinfo_requests


@pytest.mark.parametrize("spec", NON_HYBRID_SPECS, ids=lambda s: s.id)
def test_missing_state_cookie_redirects_oauthSignin(spec, oauth_harness):
    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        include_state_cookie=False,
    )

    assert_login_failed(result.callback_response, expected_status=302)
    assert not harness.fake.token_requests
    assert not harness.fake.userinfo_requests


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
@pytest.mark.parametrize("error_mode", ["4xx", "5xx", "timeout"])
def test_token_endpoint_error_redirects_oauthSignin(spec, error_mode, oauth_harness):
    """A real transport-level failure at the token endpoint, for every
    provider including GitHub (a 5xx or a timeout is still possible there,
    even though a bad *grant* is a 200 with an `error` field -- see
    test_fakes.py's test_github_error_is_http_200_with_error_field)."""

    harness = oauth_harness(spec)
    harness.fake.token_error = error_mode

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_failed(
        result.callback_response, expected_status=_expected_failure_status(spec)
    )
    assert result.callback_calls == []


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
def test_token_response_missing_access_token_redirects_oauthSignin(spec, oauth_harness):
    """A token endpoint response that omits `access_token` entirely is a
    malformed response, distinct from a transport-level failure (see
    test_token_endpoint_error_redirects_oauthSignin)."""

    harness = oauth_harness(spec)
    harness.fake.token_omit_access_token = True

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_failed(
        result.callback_response, expected_status=_expected_failure_status(spec)
    )
    assert harness.fake.token_requests


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.id)
@pytest.mark.parametrize("error_mode", ["401", "5xx"])
def test_userinfo_failure_redirects_oauthSignin(spec, error_mode, oauth_harness):
    harness = oauth_harness(spec)
    harness.fake.userinfo_error = error_mode

    result = drive_login(
        harness.client, spec, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_failed(
        result.callback_response, expected_status=_expected_failure_status(spec)
    )
    assert result.callback_calls == []


@pytest.mark.parametrize("spec", HYBRID_SPECS, ids=lambda s: s.id)
def test_hybrid_form_error_redirects_303(spec, oauth_harness):
    """The realistic shape: no `code` alongside the form `error` (see
    test_hybrid_query_error_with_a_valid_code_is_still_rejected for the
    defensive, `error` *and* a valid `code`, case)."""

    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_error="access_denied",
        callback_error_in_query=False,
        include_code=False,
    )

    assert_login_failed(result.callback_response, expected_status=303)


@pytest.mark.parametrize("spec", HYBRID_SPECS, ids=lambda s: s.id)
def test_hybrid_query_error_redirects_303(spec, oauth_harness):
    """`oauth_azure_hf_callback` accepts `error` as a query param too, kept
    for backward compatibility alongside the form field."""

    harness = oauth_harness(spec)
    result = drive_login(
        harness.client,
        spec,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_error="access_denied",
        callback_error_in_query=True,
        include_code=False,
    )

    assert_login_failed(result.callback_response, expected_status=303)


def test_callback_exception_redirects_oauthSignin_with_no_session_cookie(
    oauth_harness,
):
    """A regression guard for `assert_login_failed` itself: an exception
    inside the app's callback must not leave an access_token cookie behind
    either (see test_callback_contract.py for the fuller callback-contract
    coverage)."""

    harness = oauth_harness(GITHUB, callback_raises=RuntimeError("boom"))
    result = drive_login(
        harness.client, GITHUB, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_failed(result.callback_response, expected_status=302)

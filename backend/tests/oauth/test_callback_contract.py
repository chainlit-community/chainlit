"""The `@cl.oauth_callback` contract: 4- and 5-parameter callbacks both
work, a falsy return redirects to `oauthSignin`, an exception is swallowed
the same way, and `create_user` is called (and its own exceptions are
swallowed) on success.
"""

from __future__ import annotations

import pytest

from .fakes.providers import AZURE_AD_HYBRID, GOOGLE
from .login import assert_login_failed, assert_login_succeeded, drive_login

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)


def test_four_param_callback_works(oauth_harness):
    harness = oauth_harness(GOOGLE, five_params=False)
    result = drive_login(
        harness.client, GOOGLE, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_succeeded(result)
    assert "id_token" not in result.callback_calls[0]


def test_five_param_callback_works(oauth_harness):
    harness = oauth_harness(GOOGLE, five_params=True)
    result = drive_login(
        harness.client, GOOGLE, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_succeeded(result)
    # Google's is a GET callback (no id_token sent); a 5-param callback's
    # `id_token=None` default is used.
    assert result.callback_calls[0]["id_token"] is None


def test_five_param_callback_works_on_azure_ad_hybrid(oauth_harness):
    harness = oauth_harness(AZURE_AD_HYBRID, five_params=True)
    result = drive_login(
        harness.client,
        AZURE_AD_HYBRID,
        harness.fake,
        callback_calls=harness.callback_calls,
    )

    assert_login_succeeded(result)


def test_four_param_callback_works_on_azure_ad_hybrid(oauth_harness):
    harness = oauth_harness(AZURE_AD_HYBRID, five_params=False)
    result = drive_login(
        harness.client,
        AZURE_AD_HYBRID,
        harness.fake,
        callback_calls=harness.callback_calls,
    )

    assert_login_succeeded(result)


def test_callback_returning_none_redirects_oauthSignin(oauth_harness):
    harness = oauth_harness(GOOGLE, callback_result=None)
    result = drive_login(
        harness.client, GOOGLE, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_failed(result.callback_response, expected_status=302)
    assert len(result.callback_calls) == 1  # the callback *was* called


def test_callback_exception_redirects_oauthSignin(oauth_harness):
    harness = oauth_harness(GOOGLE, callback_raises=RuntimeError("boom"))
    result = drive_login(
        harness.client, GOOGLE, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_failed(result.callback_response, expected_status=302)


def test_hybrid_callback_returning_none_redirects_oauthSignin_303(oauth_harness):
    """The hybrid callback denies the login the same way as the GET one,
    but its failure status is 303."""

    harness = oauth_harness(AZURE_AD_HYBRID, callback_result=None)
    result = drive_login(
        harness.client,
        AZURE_AD_HYBRID,
        harness.fake,
        callback_calls=harness.callback_calls,
    )

    assert_login_failed(result.callback_response, expected_status=303)
    assert len(result.callback_calls) == 1


def test_create_user_is_called_on_success(
    oauth_harness, mock_get_data_layer, mock_data_layer
):
    harness = oauth_harness(GOOGLE)
    result = drive_login(
        harness.client, GOOGLE, harness.fake, callback_calls=harness.callback_calls
    )

    assert_login_succeeded(result)
    mock_data_layer.create_user.assert_awaited_once()
    (created_user,), _ = mock_data_layer.create_user.call_args
    assert created_user.identifier == "alice@example.com"


def test_create_user_exception_is_swallowed(
    oauth_harness, mock_get_data_layer, mock_data_layer
):
    mock_data_layer.create_user.side_effect = RuntimeError("db unavailable")

    harness = oauth_harness(GOOGLE)
    result = drive_login(
        harness.client, GOOGLE, harness.fake, callback_calls=harness.callback_calls
    )

    # The user still logs in; create_user's error is only logged.
    assert_login_succeeded(result)

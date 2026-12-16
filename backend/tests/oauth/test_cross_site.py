"""The OAuth callback routes are the one place a cross-site request is
expected and must succeed: the provider's own redirect (GET) or POST (the
hybrid flow's `form_post`) to the callback must not be rejected merely for
carrying a cross-site `Sec-Fetch-Site`/`Origin`.
"""

from __future__ import annotations

import pytest

from .fakes.providers import AZURE_AD_HYBRID, GOOGLE
from .login import assert_login_succeeded, drive_login

pytestmark = pytest.mark.respx(assert_all_mocked=True, assert_all_called=False)


def test_hybrid_callback_succeeds_cross_site(oauth_harness):
    harness = oauth_harness(AZURE_AD_HYBRID)

    result = drive_login(
        harness.client,
        AZURE_AD_HYBRID,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_headers={
            "Origin": "https://login.microsoftonline.com",
            "Sec-Fetch-Site": "cross-site",
        },
    )

    assert_login_succeeded(result)


def test_get_callback_succeeds_cross_site(oauth_harness):
    harness = oauth_harness(GOOGLE)

    result = drive_login(
        harness.client,
        GOOGLE,
        harness.fake,
        callback_calls=harness.callback_calls,
        callback_headers={"Sec-Fetch-Site": "cross-site"},
    )

    assert_login_succeeded(result)

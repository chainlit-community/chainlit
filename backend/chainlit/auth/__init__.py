import os

from fastapi import Depends, HTTPException

from chainlit.config import config
from chainlit.data import get_data_layer
from chainlit.logger import logger
from chainlit.oauth_providers import get_configured_oauth_providers

from .cookie import (
    OAuth2PasswordBearerWithCookie,
    clear_auth_cookie,
    get_token_from_cookies,
    set_auth_cookie,
)
from .jwt import create_jwt, decode_jwt, get_jwt_secret

reuseable_oauth = OAuth2PasswordBearerWithCookie(tokenUrl="/login", auto_error=False)


def ensure_jwt_secret():
    """Fail closed when login is on but the JWT secret is missing or weak.

    HS256 tokens are only as strong as this secret: anyone holding a token
    (any logged-in user) can brute-force a short one offline and forge
    sessions as any user. ``chainlit create-secret`` generates 64 chars.
    """
    if not require_login():
        return
    secret = get_jwt_secret()
    if secret is None:
        raise ValueError(
            "You must provide a JWT secret in the environment to use authentication. Run `chainlit create-secret` to generate one."
        )
    if 32 > len(secret):
        raise ValueError(
            "CHAINLIT_AUTH_SECRET (the JWT secret) must be at least 32 characters "
            "when authentication is enabled; shorter secrets can be brute-forced "
            "offline from any issued token. Run `chainlit create-secret` to "
            "generate a strong one."
        )


def _anonymous_opt_in() -> bool:
    return os.environ.get("CHAINLIT_ALLOW_ANONYMOUS", "").strip().lower() in (
        "1",
        "true",
    )


def ensure_auth_configuration():
    """Fail closed on auth misconfiguration instead of serving anonymously.

    An OAuth callback registered without any configured provider (and no
    other login method) leaves ``require_login()`` false, which silently
    turns every private route anonymous. Refuse to start unless the operator
    explicitly opts in with ``CHAINLIT_ALLOW_ANONYMOUS=1`` (the legacy
    incremental-setup flow). Intentional no-login apps (no OAuth callback)
    are unaffected.
    """
    ensure_jwt_secret()
    if _anonymous_opt_in():
        return
    if (
        config.code.oauth_callback is not None
        and not is_oauth_enabled()
        and config.code.password_auth_callback is None
        and config.code.header_auth_callback is None
        and not os.environ.get("CHAINLIT_CUSTOM_AUTH")
    ):
        raise ValueError(
            "An OAuth callback is registered but no OAuth provider is configured. "
            "Login is disabled and private routes would be anonymous; configure a "
            "provider (for example OAUTH_GITHUB_CLIENT_ID/SECRET), remove the "
            "callback, or set CHAINLIT_ALLOW_ANONYMOUS=1 to run without login."
        )


def is_oauth_enabled():
    return config.code.oauth_callback and len(get_configured_oauth_providers()) > 0


def require_login():
    return (
        bool(os.environ.get("CHAINLIT_CUSTOM_AUTH"))
        or config.code.password_auth_callback is not None
        or config.code.header_auth_callback is not None
        or is_oauth_enabled()
    )


def get_configuration():
    return {
        "requireLogin": require_login(),
        "passwordAuth": config.code.password_auth_callback is not None,
        "headerAuth": config.code.header_auth_callback is not None,
        "oauthProviders": (
            get_configured_oauth_providers() if is_oauth_enabled() else []
        ),
        "default_theme": config.ui.default_theme,
        "ui": {
            "login_page_image": config.ui.login_page_image,
            "login_page_image_filter": config.ui.login_page_image_filter,
            "login_page_image_dark_filter": config.ui.login_page_image_dark_filter,
        },
    }


async def authenticate_user(token: str = Depends(reuseable_oauth)):
    try:
        user = decode_jwt(token)
    except Exception as e:
        raise HTTPException(
            status_code=401, detail="Invalid authentication token"
        ) from e

    if data_layer := get_data_layer():
        # Get or create persistent user if we've a data layer available.
        try:
            persisted_user = await data_layer.get_user(user.identifier)
            if persisted_user is None:
                persisted_user = await data_layer.create_user(user)
                assert persisted_user
        except Exception as e:
            logger.exception("Unable to get persisted_user from data layer: %s", e)
            return user

        if user and user.display_name:
            # Copy ephemeral display_name from authenticated user to persistent user.
            persisted_user.display_name = user.display_name

        return persisted_user

    return user


async def get_current_user(token: str = Depends(reuseable_oauth)):
    if not require_login():
        return None

    return await authenticate_user(token)


__all__ = [
    "clear_auth_cookie",
    "create_jwt",
    "ensure_auth_configuration",
    "ensure_jwt_secret",
    "get_configuration",
    "get_current_user",
    "get_token_from_cookies",
    "set_auth_cookie",
]

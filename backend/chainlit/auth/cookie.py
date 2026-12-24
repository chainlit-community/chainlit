import hmac
import os
import urllib.parse
from typing import Any, Literal, Optional, cast

from fastapi import Request, Response
from fastapi.exceptions import HTTPException
from fastapi.openapi.models import OAuth2 as OAuth2Model, OAuthFlows as OAuthFlowsModel
from fastapi.security.base import SecurityBase
from fastapi.security.utils import get_authorization_scheme_param
from starlette.status import HTTP_401_UNAUTHORIZED

from chainlit.config import config

""" Module level cookie settings. """
_cookie_samesite = cast(
    Literal["lax", "strict", "none"],
    os.environ.get("CHAINLIT_COOKIE_SAMESITE", "lax"),
)

assert _cookie_samesite in [
    "lax",
    "strict",
    "none",
], (
    "Invalid value for CHAINLIT_COOKIE_SAMESITE. Must be one of 'lax', 'strict' or 'none'."
)


def _cookie_secure_mode() -> Literal["true", "false", "auto"]:
    """Resolve CHAINLIT_COOKIE_SECURE to true / false / auto (default auto).

    Empty values are treated as unset (common when Docker Compose passes an
    unset variable as an empty string). Auto turns Secure on when HTTPS is
    detected; explicit true/false wins except SameSite=None always requires
    Secure.
    """
    raw = os.environ.get("CHAINLIT_COOKIE_SECURE")
    if raw is None or not raw.strip():
        return "auto"

    value = raw.strip().lower()
    if value in ("true", "1"):
        return "true"
    if value in ("false", "0"):
        return "false"
    if value == "auto":
        return "auto"

    raise ValueError(
        "Invalid value for CHAINLIT_COOKIE_SECURE. Must be 'true', '1', 'false', '0' or 'auto'."
    )


# Fail at startup, like CHAINLIT_COOKIE_SAMESITE above, rather than on the
# first login or OAuth request.
_cookie_secure_mode()

if _cookie_root_path := os.environ.get("CHAINLIT_ROOT_PATH", None):
    _cookie_path = _cookie_root_path
else:
    _cookie_path = os.environ.get("CHAINLIT_AUTH_COOKIE_PATH", "/")
_state_cookie_lifetime = int(
    os.environ.get("CHAINLIT_STATE_COOKIE_LIFETIME", str(3 * 60))
)
_auth_cookie_name = os.environ.get("CHAINLIT_AUTH_COOKIE_NAME", "access_token")
# Up to 2.12.0 the auth cookies were always set with this path, whatever the
# configured one. Where the configured path differs, browsers keep sending such
# a cookie next to the current one, and Starlette keeps the last of two cookies
# with the same name, which is the one with the shorter path. So it is removed
# whenever the auth cookies are set or cleared.
_legacy_cookie_path = "/"
_state_cookie_name = "oauth_state"


class OAuth2PasswordBearerWithCookie(SecurityBase):
    """
    OAuth2 password flow with cookie support with fallback to bearer token.
    """

    def __init__(
        self,
        tokenUrl: str,
        scheme_name: Optional[str] = None,
        auto_error: bool = True,
    ):
        self.tokenUrl = tokenUrl
        self.scheme_name = scheme_name or self.__class__.__name__
        self.auto_error = auto_error
        self.model = OAuth2Model(
            flows=OAuthFlowsModel(
                password=cast(Any, {"tokenUrl": tokenUrl, "scopes": {}})
            )
        )

    async def __call__(self, request: Request) -> Optional[str]:
        # First try to get the token from the cookie
        token = get_token_from_cookies(request.cookies)

        # If no cookie, try the Authorization header as fallback
        if not token:
            # TODO: Only bother to check if cookie auth is explicitly disabled.
            authorization = request.headers.get("Authorization")
            if authorization:
                scheme, token = get_authorization_scheme_param(authorization)
                if scheme.lower() != "bearer":
                    if self.auto_error:
                        raise HTTPException(
                            status_code=HTTP_401_UNAUTHORIZED,
                            detail="Invalid authentication credentials",
                            headers={"WWW-Authenticate": "Bearer"},
                        )
                    else:
                        return None
            else:
                if self.auto_error:
                    raise HTTPException(
                        status_code=HTTP_401_UNAUTHORIZED,
                        detail="Not authenticated",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                else:
                    return None

        return token


def _get_chunked_cookie(cookies: dict[str, str], name: str) -> Optional[str]:
    # Gather all auth_chunk_i cookies, sorted by their index
    chunk_parts = []

    i = 0
    while True:
        cookie_key = f"{_auth_cookie_name}_{i}"
        if cookie_key not in cookies:
            break

        chunk_parts.append(cookies[cookie_key])
        i += 1

    joined = "".join(chunk_parts)

    return joined if joined != "" else None


def get_token_from_cookies(cookies: dict[str, str]) -> Optional[str]:
    """
    Read all chunk cookies and reconstruct the token
    """

    # Default/unchunked cookies
    if value := cookies.get(_auth_cookie_name):
        return value

    return _get_chunked_cookie(cookies, _auth_cookie_name)


def _origin_is_https_for_host(request: Request) -> bool:
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if not origin or not host:
        return False
    try:
        parsed_origin = urllib.parse.urlsplit(origin)
        parsed_host = urllib.parse.urlsplit(f"//{host}")
    except ValueError:
        return False
    if parsed_origin.scheme.lower() != "https":
        return False
    origin_host = (parsed_origin.hostname or "").lower()
    request_host = (parsed_host.hostname or "").lower()
    return bool(origin_host) and origin_host == request_host


def _secure_for_request(request: Request) -> bool:
    """Resolve the Secure flag for the auth and OAuth-state cookies.

    SameSite=None always requires Secure. Otherwise CHAINLIT_COOKIE_SECURE
    wins: true forces it, false disables it (opt-out for plain-HTTP
    deployments), and auto (default) sets it when HTTPS is detected from the
    ASGI scheme, an https CHAINLIT_URL, X-Forwarded-Proto: https, or an
    https Origin whose host matches the request Host.
    """
    if _cookie_samesite == "none":
        return True
    mode = _cookie_secure_mode()
    if mode == "true":
        return True
    if mode == "false":
        return False
    if request.url.scheme == "https":
        return True
    chainlit_url = os.environ.get("CHAINLIT_URL")
    if chainlit_url and chainlit_url.lower().startswith("https://"):
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto")
    if forwarded_proto and forwarded_proto.split(",", 1)[0].strip().lower() == "https":
        return True
    return _origin_is_https_for_host(request)


def set_auth_cookie(request: Request, response: Response, token: str):
    """
    Helper function to set the authentication cookie with secure parameters
    and remove any leftover chunks from a previously larger token.
    """

    _chunk_size = 3000
    secure = _secure_for_request(request)

    existing_cookies = {
        k for k in request.cookies.keys() if k.startswith(_auth_cookie_name)
    }

    if len(token) > _chunk_size:
        chunks = [token[i : i + _chunk_size] for i in range(0, len(token), _chunk_size)]

        for i, chunk in enumerate(chunks):
            k = f"{_auth_cookie_name}_{i}"

            response.set_cookie(
                key=k,
                value=chunk,
                httponly=True,
                secure=secure,
                samesite=_cookie_samesite,
                max_age=config.project.user_session_timeout,
                path=_cookie_path,
            )

            existing_cookies.discard(k)
    else:
        # Default (shorter cookies)
        response.set_cookie(
            key=_auth_cookie_name,
            value=token,
            httponly=True,
            secure=secure,
            samesite=_cookie_samesite,
            max_age=config.project.user_session_timeout,
            path=_cookie_path,
        )

        existing_cookies.discard(_auth_cookie_name)

    # Delete remaining prior cookies/cookie chunks
    for k in existing_cookies:
        response.delete_cookie(
            key=k, path=_cookie_path, secure=secure, samesite=_cookie_samesite
        )

    _delete_legacy_auth_cookies(request, response)


def clear_auth_cookie(request: Request, response: Response):
    """
    Helper function to clear the authentication cookie
    """

    secure = _secure_for_request(request)

    existing_cookies = {
        k for k in request.cookies.keys() if k.startswith(_auth_cookie_name)
    }

    for k in existing_cookies:
        response.delete_cookie(
            key=k, path=_cookie_path, secure=secure, samesite=_cookie_samesite
        )

    _delete_legacy_auth_cookies(request, response)


def _delete_legacy_auth_cookies(request: Request, response: Response):
    """Delete auth cookies left at the legacy path by a version before 3.0.0."""

    if _cookie_path == _legacy_cookie_path:
        return

    for k in request.cookies.keys():
        if k.startswith(_auth_cookie_name):
            response.delete_cookie(
                key=k,
                path=_legacy_cookie_path,
                secure=_secure_for_request(request),
                samesite=_cookie_samesite,
            )


def set_oauth_state_cookie(request: Request, response: Response, token: str):
    response.set_cookie(
        _state_cookie_name,
        token,
        httponly=True,
        samesite=_cookie_samesite,
        secure=_secure_for_request(request),
        max_age=_state_cookie_lifetime,
    )


def validate_oauth_state_cookie(request: Request, state: str):
    """Check the state from the oauth provider against the browser cookie.

    Uses ``hmac.compare_digest`` for constant-time comparison to prevent
    timing-based side-channel leakage of the expected state value.
    """

    oauth_state = request.cookies.get(_state_cookie_name)

    if oauth_state is None or not hmac.compare_digest(oauth_state, state):
        raise Exception("oauth state does not correspond")


def clear_oauth_state_cookie(request: Request, response: Response):
    """Oauth complete, delete state token."""
    response.delete_cookie(
        _state_cookie_name,
        secure=_secure_for_request(request),
        httponly=True,
        samesite=_cookie_samesite,
    )

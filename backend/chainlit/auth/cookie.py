import hmac
import ipaddress
import os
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


def _get_cookie_secure() -> bool:
    """Resolve the Secure flag; SameSite=None always requires it.

    CHAINLIT_COOKIE_SECURE=true forces Secure on HTTPS deployments. The flag is
    opt-in because Secure cookies are dropped by browsers on plain HTTP. Leave
    it unset for HTTP deployments; CHAINLIT_COOKIE_SAMESITE=none still forces
    Secure on its own because browsers reject SameSite=None without it.
    """
    raw = os.environ.get("CHAINLIT_COOKIE_SECURE")
    if raw is None:
        return _cookie_samesite == "none"

    value = raw.strip().lower()
    if value in ("true", "1"):
        return True
    if value in ("false", "0"):
        return _cookie_samesite == "none"

    raise ValueError(
        "Invalid value for CHAINLIT_COOKIE_SECURE. Must be 'true', '1', 'false' or '0'."
    )


_cookie_secure = _get_cookie_secure()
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


def _secure_for_request(request: Request) -> bool:
    """Mark the auth cookie Secure whenever the app is served over HTTPS.

    CHAINLIT_COOKIE_SECURE still forces or disables the flag. Auto-detection
    covers the common direct-HTTPS and CHAINLIT_URL deployments without
    breaking plain-HTTP development, where a Secure cookie would be dropped.
    """
    if _cookie_secure:
        return True
    if request.url.scheme == "https":
        return True
    chainlit_url = os.environ.get("CHAINLIT_URL")
    return bool(chainlit_url and chainlit_url.lower().startswith("https://"))


def _is_loopback_client(request: Request) -> bool:
    host = request.client.host if request.client else None
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _session_cookie_samesite(request: Request) -> Literal["lax", "strict", "none"]:
    """SameSite value for the ``X-Chainlit-Session-id`` sticky cookie.

    The sticky cookie lets a load balancer pin a browser to the process
    holding its ``WebsocketSession``, including copilot/custom clients on
    another site, so it must not silently inherit the auth cookie's ``lax``
    default: before the cookie hardening it was ``SameSite=None`` for
    non-local clients. An explicitly configured ``CHAINLIT_COOKIE_SAMESITE``
    wins; otherwise non-local and HTTPS-detected requests keep ``none`` and
    only plain-HTTP loopback development gets ``lax``.
    """
    if "CHAINLIT_COOKIE_SAMESITE" in os.environ:
        return _cookie_samesite
    if _is_loopback_client(request) and not _secure_for_request(request):
        return "lax"
    return "none"


def _session_cookie_secure(
    request: Request, samesite: Literal["lax", "strict", "none"]
) -> bool:
    """Secure flag for the sticky session cookie.

    ``SameSite=None`` always requires ``Secure``. An explicit
    ``CHAINLIT_COOKIE_SECURE=false`` is honoured otherwise. When TLS
    terminates at a non-loopback proxy the ASGI scheme stays ``http`` and
    neither ``CHAINLIT_URL`` nor ``CHAINLIT_COOKIE_SECURE`` may be set; the
    pre-hardening behaviour marked every non-local response ``Secure``, so
    that fallback is preserved to keep the session id off cleartext.
    """
    if samesite == "none":
        return True
    raw = os.environ.get("CHAINLIT_COOKIE_SECURE")
    if raw is not None and raw.strip().lower() in ("false", "0"):
        return False
    if _cookie_secure or _secure_for_request(request):
        return True
    return not _is_loopback_client(request)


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
                secure=_cookie_secure,
                samesite=_cookie_samesite,
            )


def set_oauth_state_cookie(response: Response, token: str):
    response.set_cookie(
        _state_cookie_name,
        token,
        httponly=True,
        samesite=_cookie_samesite,
        secure=_cookie_secure,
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


def clear_oauth_state_cookie(response: Response):
    """Oauth complete, delete state token."""
    response.delete_cookie(_state_cookie_name)  # Do we set path here?

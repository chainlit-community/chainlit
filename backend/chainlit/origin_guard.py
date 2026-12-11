"""Browser-origin and CSRF checks for cookie-authenticated HTTP routes."""

import os
import urllib.parse
from typing import Optional

from fastapi import HTTPException
from starlette.datastructures import URL
from starlette.requests import Request

from chainlit.config import config


def _normalized_origin(scheme: str, netloc: str) -> Optional[tuple[str, str, int]]:
    """Normalize an origin to (scheme, hostname, effective port).

    Browsers serialize a default port away (``https://host`` for :443), while
    operators routinely configure the explicit form (``https://host:443`` in
    ``CHAINLIT_URL`` or an allowlist entry). Comparing raw netloc strings
    would reject those equivalent origins, so both sides are reduced to the
    effective port here.
    """
    scheme = scheme.lower()
    if scheme not in ("http", "https") or not netloc:
        return None
    try:
        parsed = urllib.parse.urlsplit(f"//{netloc}")
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not hostname:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, hostname.lower(), port


def _configured_external_origin(request: Request) -> Optional[tuple[str, str, int]]:
    """Return the browser origin this deployment expects, or None.

    ``CHAINLIT_URL`` is authoritative when configured. A reverse proxy may
    present a different Host/scheme to the app than the browser used, so the
    configured external URL must win over the request-derived origin.
    """
    chainlit_url = os.environ.get("CHAINLIT_URL")
    if chainlit_url:
        parsed = urllib.parse.urlsplit(chainlit_url)
        return _normalized_origin(parsed.scheme, parsed.netloc)

    host = request.headers.get("host")
    if not host:
        return None
    return _normalized_origin(request.url.scheme, host)


def _is_json_same_origin(request: Request) -> bool:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    parsed = urllib.parse.urlsplit(origin)
    origin_tuple = _normalized_origin(parsed.scheme, parsed.netloc)
    if origin_tuple is None:
        return False
    # An HTTPS request must not accept an HTTP Origin solely because
    # CHAINLIT_URL was configured as HTTP.
    if request.url.scheme == "https" and origin_tuple[0] != "https":
        return False
    expected = _configured_external_origin(request)
    return expected is not None and origin_tuple == expected


def _require_same_origin(request: Request) -> None:
    """Reject a present cross-origin Origin header on state-changing routes.

    An absent Origin (CLI/API clients) is allowed. Explicit entries in
    ``project.allow_origins`` are trusted for cross-origin frontends; a
    wildcard is deliberately not, because it would make the check a no-op.
    Scheme is part of the comparison: an HTTP page on the HTTPS host must not
    be able to drive a credentialed request.
    """
    origin = request.headers.get("origin")
    if not origin:
        return

    try:
        parsed = URL(origin)
        origin_tuple = _normalized_origin(parsed.scheme, parsed.netloc)
    except Exception:
        origin_tuple = None

    if origin_tuple is None:
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")

    # Keep the downgrade protection: an HTTPS request must not be driven by
    # an HTTP browser origin, even if the configured external URL or an
    # explicit allowlist says HTTP.
    if request.url.scheme == "https" and origin_tuple[0] != "https":
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")

    expected = _configured_external_origin(request)
    if expected is not None:
        if expected[0] == "https" and origin_tuple[0] != "https":
            raise HTTPException(status_code=403, detail="Cross-origin request rejected")
        if origin_tuple == expected:
            return

    for entry in config.project.allow_origins:
        if entry == "*":
            continue
        try:
            allowed = URL(entry)
        except Exception:
            continue
        if _normalized_origin(allowed.scheme, allowed.netloc) == origin_tuple:
            return

    raise HTTPException(status_code=403, detail="Cross-origin request rejected")


_CSRF_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CSRF_EXEMPT_SUFFIXES = (
    "/slack/events",
    "/teams/events",
    "/auth/oauth/azure-ad-hybrid/callback",
)


async def _csrf_guard(request: Request) -> None:
    """Require a trusted Origin for every state-changing browser route."""
    if request.method not in _CSRF_METHODS:
        return
    path = request.url.path.rstrip("/") or "/"
    if path.endswith(_CSRF_EXEMPT_SUFFIXES):
        return
    _require_same_origin(request)

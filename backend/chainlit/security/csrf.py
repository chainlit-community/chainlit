"""ASGI browser-origin protection for state-changing HTTP requests.

The decision rules follow Go's ``net/http.CrossOriginProtection``:

1. Safe HTTP methods are never rejected.
2. An ``Origin`` explicitly listed in ``config.project.allow_origins`` is
   trusted. A ``*`` wildcard is deliberately not trusted because it would
   make the check a no-op.
3. When ``Sec-Fetch-Site`` is present, only ``same-origin`` and ``none`` are
   allowed.
4. Otherwise the host and port of ``Origin`` are compared with the ``Host``
   header, ignoring the scheme (so a TLS-terminating reverse proxy that makes
   the ASGI request look like ``http`` still matches an ``https`` browser
   origin).
5. A request carrying neither header is allowed (non-browser API clients).

Running as ASGI middleware rejects a request before FastAPI parses its body,
which matters for uploads and other large state-changing requests.

The protection model is adapted from modern-csrf (MIT) and
asgi-cross-origin-protection (MIT); the cross-origin rules follow Go's
net/http.CrossOriginProtection (BSD-3-Clause, Copyright 2009 The Go Authors).
"""

import urllib.parse
from typing import Optional, Tuple

from starlette.types import ASGIApp, Receive, Scope, Send

from chainlit.config import config

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_EXEMPT_SUFFIXES = (
    "/slack/events",
    "/teams/events",
    "/auth/oauth/azure-ad-hybrid/callback",
)
_REJECT_BODY = b'{"detail":"Cross-origin request rejected"}'


def _get_header(scope: Scope, name: str) -> Optional[str]:
    target = name.lower().encode("latin-1")
    for key, value in scope.get("headers", []):
        if key.lower() == target:
            return value.decode("latin-1")
    return None


def _parse_origin(value: str) -> Optional[Tuple[str, str, int]]:
    """Parse an Origin/allowlist value to (scheme, hostname, effective port)."""
    if not value or not value.strip():
        return None
    try:
        parsed = urllib.parse.urlsplit(value.strip())
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if scheme not in ("http", "https") or not hostname:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, hostname.lower(), port


def _origin_is_allowlisted(origin: Tuple[str, str, int]) -> bool:
    for entry in config.project.allow_origins:
        if entry == "*":
            continue
        parsed = _parse_origin(entry)
        if parsed == origin:
            return True
    return False


def _host_matches_origin(
    origin: Tuple[str, str, int], host_header: Optional[str]
) -> bool:
    if not host_header:
        return False
    try:
        parsed_host = urllib.parse.urlsplit(f"//{host_header.strip()}")
        hostname = parsed_host.hostname
        host_port = parsed_host.port
    except ValueError:
        return False
    if not hostname or hostname.lower() != origin[1]:
        return False
    if host_port is None:
        # The Host header omitted its port; accept only default HTTP(S) ports
        # because the scheme may differ behind a TLS-terminating proxy.
        return origin[2] in (80, 443)
    return host_port == origin[2]


def _is_exempt_path(scope: Scope) -> bool:
    path = str(scope.get("path", "")).rstrip("/") or "/"
    return path.endswith(_EXEMPT_SUFFIXES)


def _is_allowed(scope: Scope) -> bool:
    method = str(scope.get("method", "")).upper()
    if method in _SAFE_METHODS:
        return True
    if _is_exempt_path(scope):
        return True

    origin_header = _get_header(scope, "origin")
    fetch_site = _get_header(scope, "sec-fetch-site")
    if origin_header is None and fetch_site is None:
        return True

    origin: Optional[Tuple[str, str, int]] = None
    if origin_header is not None:
        origin = _parse_origin(origin_header)
        if origin is None:
            return False
        if _origin_is_allowlisted(origin):
            return True

    if fetch_site is not None:
        return fetch_site.strip().lower() in ("same-origin", "none")

    return origin is not None and _host_matches_origin(
        origin, _get_header(scope, "host")
    )


async def _send_rejected(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_REJECT_BODY)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _REJECT_BODY})


class CrossOriginProtectionMiddleware:
    """Reject cross-origin state-changing HTTP requests before body parsing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not _is_allowed(scope):
            await _send_rejected(send)
            return
        await self.app(scope, receive, send)

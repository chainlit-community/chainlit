"""SSRF-safe fetching for application-mediated element URLs.

Only http(s) URLs that resolve exclusively to public addresses are fetched.
DNS is resolved once per hop, the validated address is pinned for the TCP
connection while the original hostname stays in the Host header and TLS SNI,
and every redirect hop is re-validated. Proxy environment variables are
ignored so a proxy cannot bypass the address check.

This follows the protections of safehttpx
(https://github.com/gradio-app/safehttpx) and httpx-secure. safehttpx may
replace this module later (see
https://github.com/chainlit-community/chainlit/issues/91).
"""

import asyncio
import base64
import ipaddress
import math
import os
import socket
from dataclasses import dataclass
from typing import AsyncIterable, Dict, List, Optional, Protocol, Set, Tuple, cast
from urllib.parse import urljoin

import httpcore
import httpx

_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_BYTES = 50 * 1024 * 1024
_MAX_REDIRECTS = 3
_READ_CHUNK_SIZE = 64 * 1024
_CONNECT_STAGGER_SECONDS = 0.25
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_SITE_LOCAL_V6 = ipaddress.ip_network("fec0::/10")
_SIX_TO_FOUR_RELAY_V4 = ipaddress.ip_network("192.88.99.0/24")


class PublicFetchError(ValueError):
    """Base error for application-mediated URL fetches."""


class PublicFetchPolicyError(PublicFetchError):
    """The URL or one of its resolved addresses violates fetch policy."""


class PublicFetchConfigurationError(PublicFetchError):
    """A fetch limit is invalid."""


class PublicFetchTimeoutError(PublicFetchError, TimeoutError):
    """The fetch exceeded its total timeout."""


class PublicFetchTooLargeError(PublicFetchError):
    """The response exceeded the configured byte cap."""


class PublicFetchHTTPError(PublicFetchError):
    """The server returned a non-success status without a redirect."""

    def __init__(self, status: int):
        self.status = status
        super().__init__(f"URL fetch failed with HTTP status {status}")


@dataclass(frozen=True)
class _Target:
    url: httpx.URL
    host: str
    port: int
    origin: Tuple[str, str, int]
    auth: Optional[str]


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("true", "1")


def _timeout_value(timeout: Optional[float]) -> float:
    value = _DEFAULT_TIMEOUT if timeout is None else timeout
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PublicFetchConfigurationError(
            "URL fetch timeout must be a positive number"
        )
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise PublicFetchConfigurationError(
            "URL fetch timeout must be a positive number"
        )
    return value


def _environment_timeout() -> float:
    raw = os.environ.get("CHAINLIT_URL_FETCH_TIMEOUT")
    if raw is None:
        return _DEFAULT_TIMEOUT
    try:
        return _timeout_value(float(raw))
    except (TypeError, ValueError):
        raise PublicFetchConfigurationError(
            "CHAINLIT_URL_FETCH_TIMEOUT must be a positive number"
        ) from None


def _max_bytes_value(max_bytes: Optional[int]) -> int:
    if max_bytes is not None:
        if (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int)
            or max_bytes <= 0
        ):
            raise PublicFetchConfigurationError(
                "URL fetch max_bytes must be a positive integer"
            )
        return max_bytes

    raw = os.environ.get("CHAINLIT_URL_FETCH_MAX_BYTES")
    if raw is None:
        return _DEFAULT_MAX_BYTES
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise PublicFetchConfigurationError(
            "CHAINLIT_URL_FETCH_MAX_BYTES must be a positive integer"
        ) from None
    if value <= 0:
        raise PublicFetchConfigurationError(
            "CHAINLIT_URL_FETCH_MAX_BYTES must be a positive integer"
        )
    return value


def _parse_target(url: str, allow_userinfo: bool) -> _Target:
    if not isinstance(url, str) or not url or url != url.strip():
        raise PublicFetchPolicyError("Invalid URL")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in url):
        raise PublicFetchPolicyError("Invalid URL")

    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, UnicodeError, ValueError):
        raise PublicFetchPolicyError("Invalid URL") from None

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise PublicFetchPolicyError("Only HTTP and HTTPS URLs are allowed")

    raw_host = parsed.raw_host
    if not raw_host:
        raise PublicFetchPolicyError("URL host is required")
    try:
        host = raw_host.decode("ascii").lower()
    except UnicodeError:
        raise PublicFetchPolicyError("Invalid URL host") from None

    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    if not 1 <= port <= 65535:
        raise PublicFetchPolicyError("Invalid URL port")

    has_userinfo = bool(parsed.userinfo)
    if has_userinfo and not allow_userinfo:
        raise PublicFetchPolicyError("URL credentials are not allowed")

    auth = None
    if has_userinfo:
        try:
            login = parsed.username or ""
            password = parsed.password or ""
            if ":" in login:
                raise ValueError
            credentials = base64.b64encode(f"{login}:{password}".encode())
            auth = f"Basic {credentials.decode('ascii')}"
        except (TypeError, ValueError, UnicodeError):
            raise PublicFetchPolicyError("Invalid URL credentials") from None

    # Drop userinfo (sent as Authorization) and fragment; keep the hostname
    # so Host and TLS SNI stay the original one while the transport pins IPs.
    clean_url = parsed.copy_with(userinfo=b"", fragment=None)
    return _Target(
        url=clean_url,
        host=host,
        port=port,
        origin=(scheme, host, port),
        auth=auth,
    )


def _validate_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    allow_private: bool,
) -> None:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped

    if allow_private:
        # Private-network access must not reopen metadata, link-local,
        # multicast or unspecified targets.
        if address.is_link_local or address.is_multicast or address.is_unspecified:
            raise PublicFetchPolicyError("URL resolves to a blocked address")
        return

    if (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
        or (isinstance(address, ipaddress.IPv6Address) and address.is_site_local)
        or (
            isinstance(address, ipaddress.IPv4Address)
            and address in _SIX_TO_FOUR_RELAY_V4
        )
        or (isinstance(address, ipaddress.IPv6Address) and address in _SITE_LOCAL_V6)
    ):
        raise PublicFetchPolicyError("URL resolves to a non-public address")


async def _resolve_and_validate(host: str, port: int, allow_private: bool) -> List[str]:
    try:
        records = await asyncio.to_thread(
            socket.getaddrinfo,
            host,
            port,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
        )
    except (OSError, UnicodeError):
        raise PublicFetchError("URL fetch failed during address resolution") from None

    if not records:
        raise PublicFetchPolicyError("URL host did not resolve")

    addresses: List[str] = []
    for _family, _socktype, _protocol, _canonical_name, sockaddr in records:
        raw_host = sockaddr[0]
        if not isinstance(raw_host, str):
            raise PublicFetchPolicyError("URL resolved to an invalid address")
        try:
            address = ipaddress.ip_address(raw_host.split("%", 1)[0])
        except (ValueError, IndexError):
            raise PublicFetchPolicyError("URL resolved to an invalid address") from None
        _validate_address(address, allow_private)
        if raw_host not in addresses:
            addresses.append(raw_host)
    return addresses


def _new_network_backend() -> httpcore.AsyncNetworkBackend:
    from httpcore._backends.auto import AutoBackend

    return AutoBackend()


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect only to a validated IP while httpcore keeps the URL hostname.

    Attempts are staggered like Happy Eyeballs so a broken first address
    (for example an unreachable IPv6 path on a dual-stack host) does not
    consume the whole timeout before the next validated address is tried.
    Only addresses validated for this hop are ever passed to the transport.
    """

    def __init__(self, targets: Dict[Tuple[str, int], List[str]]):
        self._targets = targets
        self._backend = _new_network_backend()

    @staticmethod
    async def _close_stream(stream: httpcore.AsyncNetworkStream) -> None:
        try:
            await stream.aclose()
        except Exception:
            pass

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = self._targets.get((host.lower(), port))
        if not addresses:
            raise httpcore.ConnectError("No validated address is available")

        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + max(timeout, 0.0)
        pending: Set[asyncio.Task[httpcore.AsyncNetworkStream]] = set()
        next_index = 0
        next_launch = loop.time()
        launch_now = True
        last_error: Optional[Exception] = None

        def start_next() -> None:
            nonlocal next_index, next_launch, launch_now
            if next_index >= len(addresses):
                return
            remaining: Optional[float] = None
            if deadline is not None:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return
            address = addresses[next_index]
            next_index += 1
            pending.add(
                loop.create_task(
                    self._backend.connect_tcp(
                        address,
                        port,
                        timeout=remaining,
                        local_address=local_address,
                        socket_options=socket_options,
                    )
                )
            )
            next_launch = loop.time() + _CONNECT_STAGGER_SECONDS
            launch_now = False

        try:
            start_next()
            while pending or next_index < len(addresses):
                if next_index < len(addresses) and (
                    launch_now or loop.time() >= next_launch
                ):
                    start_next()
                if not pending:
                    if deadline is not None and loop.time() >= deadline:
                        last_error = httpcore.ConnectTimeout("Connection timed out")
                        break
                    continue

                wait_timeout: Optional[float] = None
                if next_index < len(addresses):
                    wait_timeout = max(0.0, next_launch - loop.time())
                    if deadline is not None:
                        wait_timeout = min(
                            wait_timeout, max(0.0, deadline - loop.time())
                        )

                done, pending = await asyncio.wait(
                    pending,
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    if deadline is not None and loop.time() >= deadline:
                        last_error = httpcore.ConnectTimeout("Connection timed out")
                        break
                    continue

                streams: List[httpcore.AsyncNetworkStream] = []
                for task in done:
                    try:
                        stream = task.result()
                    except (
                        httpcore.NetworkError,
                        httpcore.TimeoutException,
                        OSError,
                    ) as exc:
                        last_error = exc
                        launch_now = True
                    else:
                        streams.append(stream)

                if streams:
                    winner = streams.pop(0)
                    for stream in streams:
                        await self._close_stream(stream)
                    return winner

                if not pending and next_index >= len(addresses):
                    break

            if last_error is not None:
                raise last_error
            raise httpcore.ConnectError("No validated address is available")
        finally:
            for task in pending:
                task.cancel()
            if pending:
                results = await asyncio.gather(*pending, return_exceptions=True)
                for result in results:
                    if not isinstance(result, BaseException) and hasattr(
                        result, "aclose"
                    ):
                        await self._close_stream(result)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: Optional[float] = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix sockets are not supported")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


class _ClosableAsyncStream(AsyncIterable[bytes], Protocol):
    async def aclose(self) -> None: ...


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream: _ClosableAsyncStream):
        self._stream = stream

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class _PinnedTransport(httpx.AsyncBaseTransport):
    """httpx transport backed by an httpcore pool using the pinned backend."""

    def __init__(self, targets: Dict[Tuple[str, int], List[str]]):
        # trust_env=True here only lets httpx honor SSL_CERT_FILE/SSL_CERT_DIR
        # (custom CA bundles). Proxy environment variables stay disabled on
        # the AsyncClient below, so they cannot bypass the address check.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=True),
            max_connections=1,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            network_backend=_PinnedNetworkBackend(targets),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            resp = await self._pool.handle_async_request(req)
        except httpcore.TimeoutException as exc:
            raise httpx.TimeoutException(str(exc)) from exc
        except (httpcore.NetworkError, httpcore.ProtocolError) as exc:
            raise httpx.TransportError(str(exc)) from exc

        return httpx.Response(
            status_code=resp.status,
            headers=resp.headers,
            stream=_ResponseStream(cast(_ClosableAsyncStream, resp.stream)),
            extensions=resp.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


async def _read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            length = int(content_length)
        except ValueError:
            length = None
        if length is not None and length > max_bytes:
            raise PublicFetchTooLargeError("URL response exceeds the byte cap")

    body = bytearray()
    async for chunk in response.aiter_bytes(_READ_CHUNK_SIZE):
        if len(chunk) > max_bytes - len(body):
            raise PublicFetchTooLargeError("URL response exceeds the byte cap")
        body.extend(chunk)
    return bytes(body)


async def _fetch(
    url: str,
    max_bytes: int,
    timeout: float,
    allow_private: bool,
    allow_userinfo: bool,
) -> bytes:
    target = _parse_target(url, allow_userinfo)
    auth = target.auth
    redirects = 0
    targets: Dict[Tuple[str, int], List[str]] = {}
    transport = _PinnedTransport(targets)
    timeout_config = httpx.Timeout(timeout)

    async with httpx.AsyncClient(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=timeout_config,
    ) as client:
        while True:
            addresses = await _resolve_and_validate(
                target.host, target.port, allow_private
            )
            targets.clear()
            targets[(target.host, target.port)] = addresses

            headers = {"Authorization": auth} if auth else None
            async with client.stream(
                "GET", str(target.url), headers=headers
            ) as response:
                if response.status_code == 200:
                    return await _read_capped(response, max_bytes)

                if response.status_code in _REDIRECT_STATUSES:
                    if redirects >= _MAX_REDIRECTS:
                        raise PublicFetchError("URL fetch exceeded the redirect limit")
                    location = response.headers.get("Location")
                    if not location:
                        raise PublicFetchPolicyError(
                            "Redirect is missing a Location header"
                        )
                    next_target = _parse_target(
                        urljoin(str(target.url), location), allow_userinfo
                    )
                    if next_target.origin != target.origin:
                        auth = None
                        # Never forward cookies (or auth) to another origin.
                        client.cookies.clear()
                    elif next_target.auth is not None:
                        auth = next_target.auth
                    target = next_target
                    redirects += 1
                    continue

                raise PublicFetchHTTPError(response.status_code)


async def fetch_public_url(
    url: str,
    *,
    max_bytes: Optional[int] = None,
    timeout: Optional[float] = None,
) -> bytes:
    """Fetch an HTTP(S) URL under the public-address SSRF policy.

    Environment settings (final names):
    - ``CHAINLIT_URL_FETCH_ALLOW_PRIVATE=true|1`` allows private addresses
      while still blocking link-local, multicast and unspecified targets.
    - ``CHAINLIT_URL_FETCH_ALLOW_USERINFO=true|1`` allows credentials embedded
      in the URL (sent as Basic Authorization to that URL's origin only).
    - ``CHAINLIT_URL_FETCH_TIMEOUT`` and ``CHAINLIT_URL_FETCH_MAX_BYTES`` tune
      the total timeout and response size cap (30s / 50MiB by default).
    """
    timeout_value = (
        _environment_timeout() if timeout is None else _timeout_value(timeout)
    )
    max_bytes_value = _max_bytes_value(max_bytes)
    allow_private = _env_flag("CHAINLIT_URL_FETCH_ALLOW_PRIVATE")
    allow_userinfo = _env_flag("CHAINLIT_URL_FETCH_ALLOW_USERINFO")

    try:
        return await asyncio.wait_for(
            _fetch(
                url,
                max_bytes_value,
                timeout_value,
                allow_private,
                allow_userinfo,
            ),
            timeout=timeout_value,
        )
    except PublicFetchError:
        raise
    except (httpx.TimeoutException, httpcore.TimeoutException, TimeoutError):
        raise PublicFetchTimeoutError("URL fetch exceeded its timeout") from None
    except (
        httpx.HTTPError,
        httpcore.NetworkError,
        httpcore.ProtocolError,
        OSError,
        ValueError,
    ):
        raise PublicFetchError("URL fetch failed") from None

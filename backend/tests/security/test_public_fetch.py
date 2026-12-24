"""Tests for chainlit.security.public_fetch."""

import asyncio
import datetime
import http.server
import ipaddress
import shutil
import socket
import ssl
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import httpcore
import httpx
import pytest
from httpcore._backends.auto import AutoBackend

import chainlit.security.public_fetch as public_fetch


@pytest.fixture(autouse=True)
def clear_public_fetch_environment(monkeypatch):
    for name in (
        "CHAINLIT_URL_FETCH_ALLOW_PRIVATE",
        "CHAINLIT_URL_FETCH_ALLOW_USERINFO",
        "CHAINLIT_URL_FETCH_TIMEOUT",
        "CHAINLIT_URL_FETCH_MAX_BYTES",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)


def dns_result(address: str, port: int):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)


def install_dns(monkeypatch, mapping):
    """Map hostnames to an address or a callable(address) sequence."""
    original = socket.getaddrinfo
    calls: List[Tuple[str, int]] = []

    def resolve(host, port, *args, **kwargs):
        calls.append((host, port))
        if host in mapping:
            value = mapping[host]
            ips = value(port) if callable(value) else value
            if isinstance(ips, str):
                ips = [ips]
            return [dns_result(ip, port) for ip in ips]
        return original(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return calls


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        request = {
            "path": self.path,
            "headers": {key.lower(): value for key, value in self.headers.items()},
        }
        self.server.requests.append(request)
        result = self.server.callback(self.path, self.headers)
        if result is None:
            self.close_connection = True
            return
        status, headers, body = result
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        has_length = any(key.lower() == "content-length" for key, _ in headers)
        if not has_length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format, *args):
        pass


class _HTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, callback):
        super().__init__(server_address, _Handler)
        self.callback: Callable = callback
        self.requests: List[dict] = []


@contextmanager
def local_http_server(callback, host="127.0.0.1", ssl_context=None):
    server = _HTTPServer((host, 0), callback)
    if ssl_context is not None:
        server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    port = server.server_address[1]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield f"http://{host}:{port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class RecordingBackend(httpcore.AsyncNetworkBackend):
    """Records the address handed to the underlying TCP connect."""

    def __init__(self):
        self._inner = AutoBackend()
        self.connect_calls: List[Tuple[str, int]] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        self.connect_calls.append((host, port))
        return await self._inner.connect_tcp(
            host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self, path: str, timeout: Optional[float] = None, socket_options=None
    ):
        raise httpcore.ConnectError("Unix sockets are not supported")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


# ── URL and address policy ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "192.88.99.1",
        "::1",
        "::",
        "::ffff:127.0.0.1",
        "fe80::1",
        "ff02::1",
        "fec0::1",
    ],
)
def test_validate_address_rejects_non_public_by_default(address):
    with pytest.raises(public_fetch.PublicFetchPolicyError):
        public_fetch._validate_address(ipaddress.ip_address(address), False)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "::1"])
def test_allow_private_permits_private_and_loopback(address):
    public_fetch._validate_address(ipaddress.ip_address(address), True)


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "fe80::1",
        "224.0.0.1",
        "ff02::1",
        "0.0.0.0",
        "::",
    ],
)
def test_allow_private_still_blocks_link_local_multicast_unspecified(address):
    with pytest.raises(public_fetch.PublicFetchPolicyError):
        public_fetch._validate_address(ipaddress.ip_address(address), True)


async def test_fetch_rejects_non_http_schemes_and_embedded_credentials(monkeypatch):
    called = False

    def fail_backend():
        nonlocal called
        called = True
        raise AssertionError("should not create network backend")

    monkeypatch.setattr(public_fetch, "_new_network_backend", fail_backend)

    for url in (
        "file:///etc/passwd",
        "ftp://127.0.0.1/file",
        "http://user:pass@example.com/file",
        "https://example.com/file\n",
    ):
        with pytest.raises(public_fetch.PublicFetchPolicyError):
            await public_fetch.fetch_public_url(url)
    assert not called


async def test_fetch_rejects_mixed_public_and_private_dns(monkeypatch):
    install_dns(
        monkeypatch,
        {"mixed.test": ["93.184.216.34", "127.0.0.1"]},
    )
    backend = RecordingBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    with pytest.raises(public_fetch.PublicFetchPolicyError):
        await public_fetch.fetch_public_url("http://mixed.test/resource")

    assert backend.connect_calls == []


async def test_fetch_rejects_internal_host_before_connecting(monkeypatch):
    install_dns(
        monkeypatch,
        {
            "internal.test": ["169.254.169.254"],
            "private.test": ["10.0.0.1"],
            "six-to-four.test": ["192.88.99.1"],
            "site-local.test": ["fec0::1"],
        },
    )
    backend = RecordingBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    for host in (
        "internal.test",
        "private.test",
        "six-to-four.test",
        "site-local.test",
    ):
        with pytest.raises(public_fetch.PublicFetchPolicyError):
            await public_fetch.fetch_public_url(f"http://{host}/")
    assert backend.connect_calls == []


# ── Network behaviour ───────────────────────────────────────────────────────


async def test_public_fetch_connects_to_validated_address_and_keeps_host(
    monkeypatch,
):
    # First resolution is allowed; a second resolution would differ. The
    # connection must use the address validated by the first lookup.
    answers = ["127.0.0.1", "127.0.0.2"]
    resolved = []

    def next_ip(port):
        ip = answers[min(len(resolved), len(answers) - 1)]
        resolved.append(ip)
        return [ip]

    calls = install_dns(monkeypatch, {"rebind.test": next_ip})
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    backend = RecordingBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    def callback(path, headers):
        return 200, [], b"pinned"

    with local_http_server(callback) as (_base_url, server):
        port = server.server_address[1]
        result = await public_fetch.fetch_public_url(f"http://rebind.test:{port}/x")

    assert result == b"pinned"
    assert resolved == ["127.0.0.1"]
    assert [host for host, _ in calls if host == "rebind.test"] == ["rebind.test"]
    assert backend.connect_calls == [("127.0.0.1", port)]
    assert server.requests[0]["headers"]["host"] == f"rebind.test:{port}"


async def test_public_fetch_normalizes_internationalized_host_for_dns(monkeypatch):
    calls = install_dns(monkeypatch, {"xn--fa-hia.de": ["127.0.0.1"]})
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        return 200, [], b"idn"

    with local_http_server(callback) as (_base_url, server):
        port = server.server_address[1]
        result = await public_fetch.fetch_public_url(f"http://faß.de:{port}/file")

    assert result == b"idn"
    assert any(host == "xn--fa-hia.de" for host, _ in calls)
    assert server.requests[0]["headers"]["host"] == f"xn--fa-hia.de:{port}"


async def test_public_fetch_preserves_cookie_across_same_origin_redirect(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        if path == "/start":
            return (
                302,
                [
                    ("Location", "/final"),
                    ("Set-Cookie", "session=abc; Path=/"),
                ],
                b"",
            )
        if path == "/final":
            return 200, [], headers.get("Cookie", "")
        return 404, [], b"missing"

    with local_http_server(callback) as (base_url, server):
        result = await public_fetch.fetch_public_url(f"{base_url}/start")

    assert result == b"session=abc"
    assert [r["path"] for r in server.requests] == ["/start", "/final"]


async def test_cross_origin_redirect_drops_cookie_and_authorization(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_USERINFO", "1")
    seen = {}

    def second(path, headers):
        seen["second_headers"] = {k.lower(): v for k, v in headers.items()}
        return 200, [], b"cross-origin-ok"

    with local_http_server(second) as (second_url, _):

        def first(path, headers):
            seen["first_headers"] = {k.lower(): v for k, v in headers.items()}
            return (
                302,
                [
                    ("Location", f"{second_url}/final"),
                    ("Set-Cookie", "session=secret; Path=/"),
                ],
                b"",
            )

        with local_http_server(first) as (first_url, _):
            port = first_url.rsplit(":", 1)[1]
            result = await public_fetch.fetch_public_url(
                f"http://user:pass@127.0.0.1:{port}/start"
            )

    assert result == b"cross-origin-ok"
    assert seen["first_headers"].get("authorization") == "Basic dXNlcjpwYXNz"
    assert "authorization" not in seen["second_headers"]
    assert "cookie" not in seen["second_headers"]


async def test_redirect_to_link_local_is_blocked_even_with_allow_private(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        return 302, [("Location", "http://169.254.169.254/latest/meta-data")], b""

    backend = RecordingBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    with local_http_server(callback) as (base_url, server):
        with pytest.raises(public_fetch.PublicFetchPolicyError):
            await public_fetch.fetch_public_url(f"{base_url}/start")

    assert [host for host, _ in backend.connect_calls] == ["127.0.0.1"]
    assert len(server.requests) == 1


async def test_redirect_limit(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        return 302, [("Location", "/loop")], b""

    with local_http_server(callback) as (base_url, server):
        with pytest.raises(public_fetch.PublicFetchError, match="redirect limit"):
            await public_fetch.fetch_public_url(f"{base_url}/loop")

    assert len(server.requests) == 4


async def test_redirect_missing_location_is_policy_error(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        return 302, [], b""

    with local_http_server(callback) as (base_url, _):
        with pytest.raises(public_fetch.PublicFetchPolicyError):
            await public_fetch.fetch_public_url(f"{base_url}/start")


async def test_byte_cap(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        return 200, [], b"x" * 64

    with local_http_server(callback) as (base_url, _):
        with pytest.raises(public_fetch.PublicFetchTooLargeError):
            await public_fetch.fetch_public_url(f"{base_url}/big", max_bytes=8)


async def test_timeout(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    def callback(path, headers):
        time.sleep(0.5)
        return 200, [], b"late"

    with local_http_server(callback) as (base_url, _):
        start = time.monotonic()
        with pytest.raises(public_fetch.PublicFetchTimeoutError):
            await public_fetch.fetch_public_url(f"{base_url}/slow", timeout=0.05)
        assert time.monotonic() - start < 1.0


async def test_environment_allow_private_and_proxy_ignored(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    def callback(path, headers):
        return 200, [], b"direct"

    with local_http_server(callback) as (base_url, server):
        result = await public_fetch.fetch_public_url(f"{base_url}/direct")

    assert result == b"direct"
    assert [r["path"] for r in server.requests] == ["/direct"]


async def test_private_fetch_blocked_by_default(monkeypatch):
    backend = RecordingBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    def callback(path, headers):  # pragma: no cover
        return 200, [], b"never"

    with local_http_server(callback) as (base_url, _):
        with pytest.raises(public_fetch.PublicFetchPolicyError):
            await public_fetch.fetch_public_url(f"{base_url}/blocked")

    assert backend.connect_calls == []


async def test_userinfo_opt_in_and_credentials_header(monkeypatch):
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_USERINFO", "1")

    def callback(path, headers):
        return 200, [], headers.get("Authorization", "")

    with local_http_server(callback) as (base_url, _):
        port = base_url.rsplit(":", 1)[1]
        result = await public_fetch.fetch_public_url(
            f"http://user:pass@127.0.0.1:{port}/"
        )

    assert result == b"Basic dXNlcjpwYXNz"


def _write_self_signed_cert(tmp_path: Path, hostname: str) -> Tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _write_hashed_cert_dir(tmp_path: Path, cert_path: Path) -> Path:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl is required for SSL_CERT_DIR test")
    cert_dir = tmp_path / "ca-cert-dir"
    cert_dir.mkdir()
    subject_hash = subprocess.check_output(
        [openssl, "x509", "-in", str(cert_path), "-noout", "-subject_hash"],
        text=True,
    ).strip()
    (cert_dir / f"{subject_hash}.0").write_bytes(cert_path.read_bytes())
    return cert_dir


async def test_public_fetch_preserves_host_and_tls_sni_while_pinning_ip(
    monkeypatch, tmp_path
):
    pytest.importorskip("cryptography")
    hostname = "public.test"
    cert_path, key_path = _write_self_signed_cert(tmp_path, hostname)

    install_dns(monkeypatch, {hostname: ["93.184.216.34"]})

    connect_calls = []

    class RedirectBackend(RecordingBackend):
        async def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            connect_calls.append((host, port))
            return await self._inner.connect_tcp(
                "127.0.0.1",
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    monkeypatch.setattr(public_fetch, "_new_network_backend", RedirectBackend)

    real_create_ssl_context = httpx.create_ssl_context

    def create_ssl_context(*args, **kwargs):
        context = real_create_ssl_context(*args, **kwargs)
        context.load_verify_locations(cafile=str(cert_path))
        return context

    monkeypatch.setattr(httpx, "create_ssl_context", create_ssl_context)

    seen_sni: List[Optional[str]] = []
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ssl.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    def record_sni(_ssl_object, server_name, _context):
        seen_sni.append(server_name)

    server_ssl.sni_callback = record_sni

    def callback(path, headers):
        return 200, [], b"tls-ok"

    with local_http_server(callback, ssl_context=server_ssl) as (_base_url, server):
        port = server.server_address[1]
        result = await public_fetch.fetch_public_url(f"https://{hostname}:{port}/tls")

    assert result == b"tls-ok"
    assert connect_calls == [("93.184.216.34", port)]
    assert seen_sni == [hostname]
    assert server.requests[0]["headers"]["host"] == f"{hostname}:{port}"


async def test_public_fetch_honors_ssl_cert_file_while_ignoring_proxies(
    monkeypatch, tmp_path
):
    pytest.importorskip("cryptography")
    hostname = "public.test"
    cert_path, key_path = _write_self_signed_cert(tmp_path, hostname)

    install_dns(monkeypatch, {hostname: ["93.184.216.34"]})
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    connect_calls = []

    class RedirectBackend(RecordingBackend):
        async def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            connect_calls.append((host, port))
            return await self._inner.connect_tcp(
                "127.0.0.1",
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    monkeypatch.setattr(public_fetch, "_new_network_backend", RedirectBackend)

    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ssl.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    def callback(path, headers):
        return 200, [], b"ca-ok"

    with local_http_server(callback, ssl_context=server_ssl) as (_base_url, server):
        port = server.server_address[1]
        result = await public_fetch.fetch_public_url(f"https://{hostname}:{port}/ca")

    assert result == b"ca-ok"
    assert connect_calls == [("93.184.216.34", port)]


async def test_public_fetch_honors_ssl_cert_dir_while_ignoring_proxies(
    monkeypatch, tmp_path
):
    pytest.importorskip("cryptography")
    hostname = "public.test"
    cert_path, key_path = _write_self_signed_cert(tmp_path, hostname)
    cert_dir = _write_hashed_cert_dir(tmp_path, cert_path)

    install_dns(monkeypatch, {hostname: ["93.184.216.34"]})
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setenv("SSL_CERT_DIR", str(cert_dir))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    connect_calls = []

    class RedirectBackend(RecordingBackend):
        async def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            connect_calls.append((host, port))
            return await self._inner.connect_tcp(
                "127.0.0.1",
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    monkeypatch.setattr(public_fetch, "_new_network_backend", RedirectBackend)

    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    server_ssl.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    def callback(path, headers):
        return 200, [], b"cert-dir-ok"

    with local_http_server(callback, ssl_context=server_ssl) as (_base_url, server):
        port = server.server_address[1]
        result = await public_fetch.fetch_public_url(
            f"https://{hostname}:{port}/ca-dir"
        )

    assert result == b"cert-dir-ok"
    assert connect_calls == [("93.184.216.34", port)]


async def test_all_validated_addresses_hanging_times_out_and_cancels_attempts(
    monkeypatch,
):
    install_dns(
        monkeypatch,
        {"hang.test": ["93.184.216.34", "127.0.0.1"]},
    )
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")
    monkeypatch.setattr(public_fetch, "_CONNECT_STAGGER_SECONDS", 0.05)

    class HangingBackend(RecordingBackend):
        def __init__(self):
            super().__init__()
            self.cancelled = 0

        async def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            self.connect_calls.append((host, port))
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise

    backend = HangingBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    start = time.monotonic()
    with pytest.raises(public_fetch.PublicFetchTimeoutError):
        await public_fetch.fetch_public_url("http://hang.test:43123/file", timeout=0.2)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0
    assert backend.connect_calls == [
        ("93.184.216.34", 43123),
        ("127.0.0.1", 43123),
    ]
    assert backend.cancelled == 2


async def test_connect_timeout_on_first_address_falls_back_to_next(monkeypatch):
    install_dns(
        monkeypatch,
        {"fallback.test": ["93.184.216.34", "127.0.0.1"]},
    )
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")

    class TimeoutFirstBackend(RecordingBackend):
        async def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            self.connect_calls.append((host, port))
            if host == "93.184.216.34":
                raise httpcore.ConnectTimeout("first address timed out")
            return await self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    backend = TimeoutFirstBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    def callback(path, headers):
        return 200, [], b"fallback-ok"

    with local_http_server(callback) as (_base_url, server):
        port = server.server_address[1]
        result = await public_fetch.fetch_public_url(
            f"http://fallback.test:{port}/file"
        )

    assert result == b"fallback-ok"
    assert backend.connect_calls == [
        ("93.184.216.34", port),
        ("127.0.0.1", port),
    ]


async def test_hanging_first_address_does_not_exhaust_timeout(monkeypatch):
    install_dns(
        monkeypatch,
        {"happy.test": ["93.184.216.34", "127.0.0.1"]},
    )
    monkeypatch.setenv("CHAINLIT_URL_FETCH_ALLOW_PRIVATE", "1")
    monkeypatch.setattr(public_fetch, "_CONNECT_STAGGER_SECONDS", 0.05)

    class HangingFirstBackend(RecordingBackend):
        async def connect_tcp(
            self,
            host,
            port,
            timeout=None,
            local_address=None,
            socket_options=None,
        ):
            self.connect_calls.append((host, port))
            if host == "93.184.216.34":
                await asyncio.sleep(30)
            return await self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

    backend = HangingFirstBackend()
    monkeypatch.setattr(public_fetch, "_new_network_backend", lambda: backend)

    def callback(path, headers):
        return 200, [], b"happy-ok"

    with local_http_server(callback) as (_base_url, server):
        port = server.server_address[1]
        start = time.monotonic()
        result = await public_fetch.fetch_public_url(
            f"http://happy.test:{port}/file", timeout=2.0
        )
        elapsed = time.monotonic() - start

    assert result == b"happy-ok"
    assert elapsed < 1.0
    assert backend.connect_calls == [
        ("93.184.216.34", port),
        ("127.0.0.1", port),
    ]

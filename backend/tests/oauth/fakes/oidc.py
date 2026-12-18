"""Key generation, JWKS and id_token minting for the fake OIDC providers.

Keys are generated at test time (never committed), per RFC 7517 / OIDC Core.
"""

from __future__ import annotations

import base64
import hashlib
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa


def _b64url_uint(value: int) -> str:
    length = (value.bit_length() + 7) // 8
    return (
        base64.urlsafe_b64encode(value.to_bytes(length, "big"))
        .decode("ascii")
        .rstrip("=")
    )


@dataclass
class SigningKey:
    """An RSA keypair plus the `kid` it is published under."""

    private_key: rsa.RSAPrivateKey
    kid: str

    @property
    def public_numbers(self):
        return self.private_key.public_key().public_numbers()

    def as_jwk(self) -> Dict[str, Any]:
        numbers = self.public_numbers
        return {
            "kty": "RSA",
            "use": "sig",
            "alg": "RS256",
            "kid": self.kid,
            "n": _b64url_uint(numbers.n),
            "e": _b64url_uint(numbers.e),
        }


def generate_signing_key() -> SigningKey:
    """Generate a fresh RSA keypair for signing fake id_tokens.

    Called once per test session (see the `oidc_signing_key` fixture); never
    reads or writes a PEM file on disk.
    """

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return SigningKey(private_key=private_key, kid=f"fake-kid-{uuid.uuid4().hex[:8]}")


def jwks_document(*keys: SigningKey) -> Dict[str, Any]:
    return {"keys": [key.as_jwk() for key in keys]}


def _hash_claim(value: str) -> str:
    """OIDC `at_hash`/`c_hash`: left-most half of the SHA-256 digest, base64url."""

    digest = hashlib.sha256(value.encode("utf-8")).digest()
    left_half = digest[: len(digest) // 2]
    return base64.urlsafe_b64encode(left_half).decode("ascii").rstrip("=")


def at_hash(access_token: str) -> str:
    return _hash_claim(access_token)


def c_hash(code: str) -> str:
    return _hash_claim(code)


def mint_id_token(
    key: SigningKey,
    *,
    issuer: str,
    audience: str,
    subject: str,
    nonce: Optional[str] = None,
    access_token: Optional[str] = None,
    code: Optional[str] = None,
    extra_claims: Optional[Dict[str, Any]] = None,
    issued_at: Optional[int] = None,
    lifetime_seconds: int = 600,
    tamper: Optional[str] = None,
) -> str:
    """Mint an RS256 id_token per OIDC Core 1.0 section 2.

    `tamper` injects one of these back-channel id_token defects: "bad_sig",
    "wrong_aud", "wrong_iss", "wrong_nonce" or "expired". Never applied when
    minting a hybrid front-channel id_token.
    """

    now = issued_at if issued_at is not None else int(time.time())
    claims: Dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": subject,
        "iat": now,
        "exp": now + lifetime_seconds,
    }
    if nonce is not None:
        claims["nonce"] = nonce
    if access_token is not None:
        claims["at_hash"] = at_hash(access_token)
    if code is not None:
        claims["c_hash"] = c_hash(code)
    if extra_claims:
        claims.update(extra_claims)

    if tamper == "wrong_aud":
        claims["aud"] = "unexpected-audience"
    elif tamper == "wrong_iss":
        claims["iss"] = issuer.rstrip("/") + "-wrong/"
    elif tamper == "wrong_nonce" and nonce is not None:
        claims["nonce"] = nonce + "-tampered"
    elif tamper == "expired":
        claims["iat"] = now - lifetime_seconds * 10
        claims["exp"] = now - 1

    token = jwt.encode(
        claims,
        key.private_key,
        algorithm="RS256",
        headers={"kid": key.kid},
    )

    if tamper == "bad_sig":
        # Flip the last byte of the raw signature (decode -> mutate bytes ->
        # re-encode) so the signature no longer verifies against the
        # published JWKS, while the segment stays validly base64url-encoded
        # and the header/payload (and therefore `kid`) are untouched.
        header_b64, payload_b64, sig_b64 = token.split(".")
        padding = "=" * (-len(sig_b64) % 4)
        raw_sig = bytearray(base64.urlsafe_b64decode(sig_b64 + padding))
        raw_sig[-1] ^= 0xFF
        sig_b64 = base64.urlsafe_b64encode(bytes(raw_sig)).decode("ascii").rstrip("=")
        token = f"{header_b64}.{payload_b64}.{sig_b64}"

    return token

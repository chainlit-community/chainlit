"""`FakeAuthorizationServer`: an RFC 6749 / OIDC Core token + userinfo server.

One instance backs one test's provider. It is wired into `respx_mock` by
`conftest.py`'s `oauth_harness` fixture, which registers its `handle_*`
methods as respx `side_effect`s for that test's token/userinfo/discovery/
jwks URLs.

Fidelity rules it enforces (RFC 6749 and OpenID Connect Core 1.0):
  - authorization codes are single-use, bound to the `client_id` and
    `redirect_uri` they were issued for (section 4.1.3), and to the PKCE
    challenge (RFC 7636) if one was sent;
  - `grant_type` must be `authorization_code` (GitHub's token endpoint
    never checks it -- today's code never sends it there either);
  - `redirect_uri` must match the authorize request's exactly -- except for
    GitHub, which documents it as optional on the token request;
  - client authentication accepts `client_secret_post` (body) and
    `client_secret_basic` (the `Authorization: Basic` header) everywhere,
    matching `token_endpoint_auth_methods_supported` in the fixtures;
  - errors follow RFC 6749 section 5.2 (400 invalid_grant, 401 invalid_client)
    -- except GitHub, which always answers 200 and signals failure with an
    `error` form field (see `_handle_github_token`);
  - userinfo (and GitHub's `/user/emails`, and Azure's Graph photo) require
    the bearer token issued at the token endpoint, with GitHub's documented
    `token` auth scheme and every other provider's `Bearer` (RFC 6750
    section 2.1).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import httpx2

from .oidc import SigningKey, mint_id_token


@dataclass
class IssuedCode:
    client_id: str
    redirect_uri: str
    nonce: Optional[str]
    code_challenge: Optional[str]
    code_challenge_method: Optional[str]
    scope: str = ""
    response_type: str = "code"
    used: bool = False

    def wants_id_token(self) -> bool:
        """Whether the authorization request this code was issued for asked
        for an id_token: a literal `openid` scope, a Microsoft
        resource-qualified one (e.g. `https://graph.microsoft.com/openid`),
        or `id_token` in `response_type` (OIDC Core 1.0 section 3.1.3.3;
        Microsoft's hybrid flow also returns one at the token endpoint, on
        top of the one its form POST already carries)."""

        scopes = self.scope.split()
        if "openid" in scopes:
            return True
        if any(s.rsplit("/", 1)[-1] == "openid" for s in scopes):
            return True
        return "id_token" in self.response_type.split()


@dataclass
class CallRecord:
    method: str
    url: str
    headers: Dict[str, str]
    body: Optional[str]
    role: str = "unknown"


def _allowed_pkce_methods(spec) -> frozenset:
    """GitHub and AWS Cognito document supporting only S256, not `plain`
    (RFC 7636 section 4.2's "SHOULD... S256" is a MUST for them) -- kept as
    an explicit policy, since their discovery fixtures don't carry
    `code_challenge_methods_supported` (GitHub has no discovery document at
    all; Cognito's doesn't declare the field). For every other provider,
    the discovery fixture's own `code_challenge_methods_supported` is the
    source of truth where it declares one (e.g. Okta's fixture lists only
    `["S256"]`); providers whose fixture leaves it unset, or that have no
    discovery fixture, fall back to accepting both.
    """

    if spec.id in ("github", "aws-cognito"):
        return frozenset({"S256"})

    if spec.discovery_fixture is not None:
        document = json.loads(spec.discovery_fixture.read_text())
        methods = document.get("code_challenge_methods_supported")
        if methods:
            return frozenset(methods)

    return frozenset({"S256", "plain"})


@dataclass
class IssuedTokenInfo:
    access_token: str
    refresh_token: Optional[str]
    code: str


class FakeAuthorizationServer:
    """A fake OAuth2/OIDC authorization server for one provider spec."""

    def __init__(
        self,
        spec,
        *,
        client_id: str,
        client_secret: str,
        userinfo: dict,
        signing_key: Optional[SigningKey] = None,
        issuer: str = "https://fake-issuer.example.com",
    ):
        self.spec = spec
        self.client_id = client_id
        self.client_secret = client_secret
        self.userinfo = userinfo
        self.signing_key = signing_key
        self.issuer = issuer

        self.codes: Dict[str, IssuedCode] = {}
        self.issued_tokens: Dict[str, IssuedTokenInfo] = {}
        self.call_log: List[CallRecord] = []

        # Error-injection switches (set by a test before the login runs).
        self.token_error: Optional[str] = None  # "4xx" | "5xx" | "timeout"
        # A 200 response that omits `access_token` entirely -- distinct
        # from `token_error`, which models a transport-level failure
        # instead.
        self.token_omit_access_token: bool = False
        self.userinfo_error: Optional[str] = None  # "401" | "5xx"
        self.issue_refresh_token: bool = True
        # Azure Graph photo: a minimal (SOI+EOI only) placeholder JPEG by
        # default. `photo_bytes = None` models a real "no photo" response
        # (404 with a Graph error body); `photo_unreachable = True` models
        # a transport failure (the GET never gets a response at all).
        self.photo_bytes: Optional[bytes] = b"\xff\xd8\xff\xd9"
        self.photo_unreachable: bool = False
        # Claims merged into every back-channel id_token this issues (e.g.
        # Microsoft's `tid`); set once at construction from the spec's env.
        self.id_token_extra_claims: Dict[str, Any] = {}
        # Back-channel id_token defect switches, independent of the
        # front-channel one a test mints directly via
        # `mint_front_channel_id_token`: "bad_sig" | "wrong_aud" |
        # "wrong_iss" | "wrong_nonce" | "expired".
        self.id_token_tamper: Optional[str] = None

        self._counter = 0

    # -- setup ---------------------------------------------------------

    @property
    def subject(self) -> str:
        """The one `sub` this login uses everywhere an id_token or the
        userinfo response names the subject (OIDC Core 1.0 sections
        3.1.3.7, 3.3.2.11 and 5.3.2): the fixture's own `sub` claim.

        Microsoft is the exception: its id-token claims reference documents
        `sub` as a distinct, app-specific pairwise identifier, not the same
        value as Graph's `id` (that one is carried as the `oid` claim
        instead -- see `id_token_extra_claims` on the azure-ad/azure-ad-
        hybrid specs), so it never reaches the `self.userinfo.get("id")`
        fallback below.
        """

        if self.spec.id in ("azure-ad", "azure-ad-hybrid"):
            return "fake-microsoft-pairwise-sub"

        return str(
            self.userinfo.get("sub") or self.userinfo.get("id") or "fake-subject"
        )

    def issue_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        nonce: Optional[str] = None,
        code_challenge: Optional[str] = None,
        code_challenge_method: Optional[str] = None,
        scope: str = "",
        response_type: str = "code",
    ) -> str:
        self._counter += 1
        code = f"fake-code-{self._counter}-{secrets.token_urlsafe(8)}"
        self.codes[code] = IssuedCode(
            client_id=client_id,
            redirect_uri=redirect_uri,
            nonce=nonce,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            scope=scope,
            response_type=response_type,
        )
        return code

    def mint_front_channel_id_token(
        self, *, nonce: Optional[str], client_id: str, code: str
    ) -> str:
        """Mint the id_token Microsoft sends in the hybrid flow's form POST.

        Includes `c_hash` over `code`, which OIDC Core 1.0 section 3.3.2.11
        requires for the `code id_token` response type.
        """

        assert self.signing_key is not None
        return mint_id_token(
            self.signing_key,
            issuer=self.issuer,
            audience=client_id,
            subject=self.subject,
            nonce=nonce,
            code=code,
            extra_claims=self.id_token_extra_claims or None,
        )

    def _mint_backchannel_id_token(self, issued: IssuedCode, access_token: str) -> str:
        assert self.signing_key is not None
        return mint_id_token(
            self.signing_key,
            issuer=self.issuer,
            audience=self.client_id,
            subject=self.subject,
            nonce=issued.nonce,
            access_token=access_token,
            extra_claims=self.id_token_extra_claims or None,
            tamper=self.id_token_tamper,
        )

    # -- call log --------------------------------------------------------

    def _record(self, request: httpx2.Request, role: str) -> None:
        try:
            body = request.content.decode("utf-8") if request.content else None
        except UnicodeDecodeError:
            body = None
        self.call_log.append(
            CallRecord(
                method=request.method,
                url=str(request.url),
                headers=dict(request.headers),
                body=body,
                role=role,
            )
        )

    @property
    def token_requests(self) -> List[CallRecord]:
        return [c for c in self.call_log if c.role == "token"]

    @property
    def userinfo_requests(self) -> List[CallRecord]:
        # GitHub's /user and /user/emails both count as userinfo calls.
        return [c for c in self.call_log if c.role == "userinfo"]

    # -- client auth -----------------------------------------------------

    def _extract_client_auth(
        self, request: httpx2.Request, form: Dict[str, str]
    ) -> Tuple[Optional[str], Optional[str], str]:
        """Accept `client_secret_basic` (the header) or `client_secret_post`
        (the body); the header wins if a request sends both. Neither this
        nor any caller rejects duplicate credentials or pins a specific
        provider to one method -- Authlib may pick differently.
        """

        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("basic "):
            decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
            client_id, _, client_secret = decoded.partition(":")
            return (
                urllib.parse.unquote(client_id),
                urllib.parse.unquote(client_secret),
                "client_secret_basic",
            )
        return form.get("client_id"), form.get("client_secret"), "client_secret_post"

    @staticmethod
    def _parse_token_request_body(request: httpx2.Request) -> Dict[str, str]:
        content_type = request.headers.get("content-type", "")
        body = request.content.decode("utf-8") if request.content else ""
        if "application/json" in content_type:
            return json.loads(body) if body else {}
        return dict(urllib.parse.parse_qsl(body))

    # -- shared code-binding + PKCE checks (RFC 6749 section 4.1.3) --------

    def _redeem_code(
        self,
        form: Dict[str, str],
        client_id: Optional[str],
        *,
        require_redirect_uri: bool,
    ) -> Tuple[Optional[IssuedCode], Optional[str]]:
        """Look up and validate the code in `form`. Returns `(issued, None)`
        on success or `(None, error)` on failure, `error` being an RFC 6749
        section 5.2 value, except `"redirect_uri_mismatch"`, which is
        GitHub's own vocabulary for a `redirect_uri` that was supplied but
        doesn't match -- the caller maps it to each provider's own wire
        format. Shared by the generic and GitHub token handlers; GitHub
        documents `redirect_uri` as optional on the token request (so only
        the generic handler passes `require_redirect_uri=True`), but still
        compares it whenever one is supplied.
        """

        code = form.get("code")
        issued = self.codes.get(code) if code else None
        if issued is None or issued.used:
            return None, "invalid_grant"
        if issued.client_id != client_id:
            return None, "invalid_grant"

        redirect_uri = form.get("redirect_uri")
        if redirect_uri is not None:
            if redirect_uri != issued.redirect_uri:
                return None, "redirect_uri_mismatch"
        elif require_redirect_uri:
            return None, "invalid_grant"

        if issued.code_challenge:
            method = issued.code_challenge_method or "plain"
            if method not in ("S256", "plain"):
                return None, "invalid_grant"  # unknown method (RFC 7636)
            if method not in _allowed_pkce_methods(self.spec):
                return None, "invalid_grant"  # e.g. "plain" for github/cognito
            verifier = form.get("code_verifier")
            if not verifier or not self._pkce_matches(issued, verifier):
                return None, "invalid_grant"
        return issued, None

    @staticmethod
    def _pkce_matches(issued: IssuedCode, verifier: str) -> bool:
        if (
            issued.code_challenge_method == "plain"
            or issued.code_challenge_method is None
        ):
            return verifier == issued.code_challenge
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        computed = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return computed == issued.code_challenge

    # -- token endpoint ----------------------------------------------------

    def handle_token_request(self, request: httpx2.Request) -> httpx2.Response:
        self._record(request, "token")

        if self.spec.id == "github":
            return self._handle_github_token(request)

        if self.token_error == "timeout":
            raise httpx2.TimeoutException(
                "fake token endpoint timeout", request=request
            )
        if self.token_error == "5xx":
            return httpx2.Response(500, json={"error": "server_error"})
        if self.token_error == "4xx":
            return httpx2.Response(
                400,
                json={
                    "error": "invalid_grant",
                    "error_description": "fake invalid_grant",
                },
            )

        form = self._parse_token_request_body(request)
        if "grant_type" not in form:
            # RFC 6749 section 5.2: a required parameter is missing.
            return httpx2.Response(400, json={"error": "invalid_request"})
        if form["grant_type"] != "authorization_code":
            return httpx2.Response(400, json={"error": "unsupported_grant_type"})

        client_id, client_secret, _method = self._extract_client_auth(request, form)
        if client_id != self.client_id or client_secret != self.client_secret:
            return httpx2.Response(401, json={"error": "invalid_client"})

        issued, error = self._redeem_code(form, client_id, require_redirect_uri=True)
        if error is not None:
            # RFC 6749 section 5.2 doesn't define "redirect_uri_mismatch"
            # (that's GitHub's own vocabulary); every generic error maps to
            # invalid_grant.
            return httpx2.Response(400, json={"error": "invalid_grant"})
        assert issued is not None
        issued.used = True
        code = form["code"]

        self._counter += 1
        access_token = f"fake-access-token-{self._counter}-{secrets.token_urlsafe(8)}"
        refresh_token = (
            f"fake-refresh-token-{self._counter}-{secrets.token_urlsafe(8)}"
            if self.issue_refresh_token
            else None
        )
        self.issued_tokens[access_token] = IssuedTokenInfo(
            access_token=access_token, refresh_token=refresh_token, code=code
        )

        body: Dict[str, Any] = {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": 3600,
        }
        if self.token_omit_access_token:
            del body["access_token"]
        if refresh_token:
            body["refresh_token"] = refresh_token
        if issued.wants_id_token():
            body["id_token"] = self._mint_backchannel_id_token(issued, access_token)
        return httpx2.Response(200, json=body)

    def _handle_github_token(self, request: httpx2.Request) -> httpx2.Response:
        """GitHub's documented quirks: `redirect_uri` is optional on the
        token request, `grant_type` is never checked, and the endpoint
        answers form-encoded unless the request sends `Accept:
        application/json`. A bad grant is still a 200 with an `error`
        field; a transport failure (`token_error`) is a real 4xx/5xx/
        timeout, same as any other provider's.
        Source: https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps
        """

        if self.token_error == "timeout":
            raise httpx2.TimeoutException(
                "fake token endpoint timeout", request=request
            )
        if self.token_error == "5xx":
            return httpx2.Response(500, json={"error": "server_error"})
        if self.token_error == "4xx":
            return httpx2.Response(400, json={"error": "fake bad request"})

        wants_json = "application/json" in request.headers.get("accept", "")

        def respond(payload: Dict[str, Any], status_code: int = 200) -> httpx2.Response:
            if wants_json:
                return httpx2.Response(status_code, json=payload)
            return httpx2.Response(
                status_code,
                content=urllib.parse.urlencode(payload),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )

        form = self._parse_token_request_body(request)
        client_id, client_secret, _method = self._extract_client_auth(request, form)
        if client_id != self.client_id or client_secret != self.client_secret:
            return respond({"error": "incorrect_client_credentials"})

        issued, error = self._redeem_code(form, client_id, require_redirect_uri=False)
        if error == "redirect_uri_mismatch":
            return respond({"error": "redirect_uri_mismatch"})
        if error is not None:
            return respond({"error": "bad_verification_code"})
        assert issued is not None
        issued.used = True
        code = form["code"]

        self._counter += 1
        access_token = f"fake-access-token-{self._counter}-{secrets.token_urlsafe(8)}"
        self.issued_tokens[access_token] = IssuedTokenInfo(
            access_token=access_token, refresh_token=None, code=code
        )
        github_body: Dict[str, Any] = {
            "access_token": access_token,
            "token_type": "bearer",
            "scope": "user:email",
        }
        if self.token_omit_access_token:
            del github_body["access_token"]
        if issued.wants_id_token():
            github_body["id_token"] = self._mint_backchannel_id_token(
                issued, access_token
            )
        return respond(github_body)

    # -- userinfo endpoint -------------------------------------------------

    def _bearer_token_from(self, request: httpx2.Request) -> Optional[str]:
        """The bearer token on `request`. GitHub's REST API documents
        accepting both its own `token` scheme and `Bearer`
        (https://docs.github.com/en/rest/authentication/authenticating-to-the-rest-api);
        every other provider accepts only `Bearer` (RFC 6750 section 2.1)."""

        auth_header = request.headers.get("authorization", "")
        scheme, _, token = auth_header.partition(" ")
        allowed_schemes = (
            {"token", "bearer"} if self.spec.id == "github" else {"bearer"}
        )
        if scheme.lower() not in allowed_schemes or token not in self.issued_tokens:
            return None
        return token

    def handle_userinfo_request(self, request: httpx2.Request) -> httpx2.Response:
        self._record(request, "userinfo")

        if self.userinfo_error == "5xx":
            return httpx2.Response(500, json={"error": "server_error"})
        if self.userinfo_error == "401":
            return httpx2.Response(401, json={"error": "invalid_token"})

        if self._bearer_token_from(request) is None:
            return httpx2.Response(401, json={"error": "invalid_token"})

        return httpx2.Response(200, json=self.userinfo)

    # -- GitHub's second userinfo call: GET /user/emails --------------------

    def handle_github_emails_request(
        self, request: httpx2.Request, emails: list
    ) -> httpx2.Response:
        self._record(request, "userinfo")
        if self._bearer_token_from(request) is None:
            return httpx2.Response(401, json={"message": "Bad credentials"})
        return httpx2.Response(200, json=emails)

    # -- Azure Graph photo endpoint ------------------------------------------

    def handle_azure_photo_request(self, request: httpx2.Request) -> httpx2.Response:
        self._record(request, "photo")
        if self._bearer_token_from(request) is None:
            return httpx2.Response(
                401, json={"error": {"code": "InvalidAuthenticationToken"}}
            )
        if self.photo_unreachable:
            # Models a real network failure reaching Graph, distinct from a
            # documented "no photo" response (see `photo_bytes = None`).
            raise httpx2.ConnectError(
                "fake: photo endpoint unreachable", request=request
            )
        if self.photo_bytes is None:
            # A real "no photo" response: 404 with a Graph error body, the
            # same shape Graph gives any missing resource.
            return httpx2.Response(
                404,
                json={
                    "error": {
                        "code": "ImageNotFound",
                        "message": "The photo wasn't found.",
                    }
                },
            )
        return httpx2.Response(
            200, content=self.photo_bytes, headers={"content-type": "image/jpeg"}
        )

    # -- discovery / jwks: optional, never asserted as called ---------------

    def handle_discovery_request(
        self, request: httpx2.Request, document: dict
    ) -> httpx2.Response:
        self._record(request, "discovery")
        return httpx2.Response(200, json=document)

    def handle_jwks_request(
        self, request: httpx2.Request, document: dict
    ) -> httpx2.Response:
        self._record(request, "jwks")
        return httpx2.Response(200, json=document)

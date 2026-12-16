"""One `ProviderSpec` per Chainlit OAuth provider id.

A `ProviderSpec` is plain data describing one provider's contract: the env
vars, the default scope set, the allowed response_type/response_mode/
authorize-path values, and the expected `User`/`raw_user_data` shape. It
also carries the handful of callables needed only to wire up the HTTP mocks
(`token_url`, `userinfo_url`, `discovery_url`, ...), which mirror
`chainlit/oauth_providers.py`'s current URL assembly - those, unlike the
rest of the spec, are expected to need updating whenever the OAuth client
implementation changes (e.g. a future move to Authlib).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Optional

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"

# Zero placeholders, never real tenant/account values.
ZERO_GUID = "00000000-0000-0000-0000-000000000000"


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    required_env: Dict[str, str]
    optional_env: Dict[str, str] = field(default_factory=dict)
    scopes: FrozenSet[str] = frozenset()
    # The values today's code actually sends/accepts for each; a dedicated
    # test and the shared `test_start_redirect_shape` both read these,
    # instead of either hardcoding the set or asserting one exact value.
    allowed_response_types: FrozenSet[Optional[str]] = frozenset({"code"})
    allowed_response_modes: FrozenSet[Optional[str]] = frozenset()
    authorize_host: str = ""
    # The exact set of acceptable authorize paths (checked with no
    # substring matching). Every provider but Cognito has exactly one;
    # Cognito's authorize path has two acceptable values (today's /login,
    # or its discovery document's standard /oauth2/authorize).
    authorize_paths: FrozenSet[str] = frozenset()
    is_hybrid: bool = False
    # The userinfo/Graph field a login's `User.identifier` comes from, and
    # the `metadata["provider"]` tag it reports (defaults to `id` itself;
    # only azure-ad-hybrid and keycloak's custom-name case differ).
    identifier_field: str = "email"
    provider_tag: Optional[str] = None

    # --- implementation-coupled: mirrors today's oauth_providers.py --------
    token_url: Callable[[Dict[str, str]], str] = field(
        repr=False, default=lambda env: ""
    )
    userinfo_url: Callable[[Dict[str, str]], str] = field(
        repr=False, default=lambda env: ""
    )
    userinfo_fixture: Path = field(default=None)  # type: ignore[assignment]
    # The provider's discovery document, where one was fetched/authored
    # (see fixtures/SOURCES.md); None for github and generic, which have no
    # discovery endpoint in reality.
    discovery_fixture: Optional[Path] = None
    # Where that document is served, per the provider's own documented
    # well-known URL convention (not derived from authorize_host).
    discovery_url: Callable[[Dict[str, str]], str] = field(
        repr=False, default=lambda env: ""
    )
    # True only for azure-ad/azure-ad-hybrid: Microsoft's discovery document
    # keeps the generic `{tenantid}` issuer template even for a
    # tenant-specific request, so the served document's "issuer" field is
    # left as the fixture's own template rather than rewritten.
    discovery_issuer_is_template: bool = False
    # The concrete issuer identity: used for the fake's id_tokens always,
    # and for the discovery document's own "issuer" field except where
    # `discovery_issuer_is_template` keeps the fixture's template instead.
    id_token_issuer: Callable[[Dict[str, str]], str] = field(
        repr=False, default=lambda env: ""
    )
    id_token_extra_claims: Callable[[Dict[str, str]], Dict[str, Any]] = field(
        repr=False, default=lambda env: {}
    )

    def env(self, **overrides: str) -> Dict[str, str]:
        """Required + optional env for this provider, with overrides applied."""

        merged = dict(self.required_env)
        merged.update(overrides)
        return merged

    @property
    def env_prefix(self) -> str:
        return self.id.replace("-", "_").upper()

    def prompt_env_var(self) -> str:
        return f"OAUTH_{self.env_prefix}_PROMPT"

    @property
    def client_id_env_key(self) -> str:
        """The env var carrying the client id. Not simply `OAUTH_{env_prefix}
        _CLIENT_ID`: AWS Cognito's id is "aws-cognito" but its env vars use
        the "COGNITO" prefix instead, so this is found by suffix rather than
        assuming the id's own prefix.
        """

        return next(k for k in self.required_env if k.endswith("_CLIENT_ID"))

    @property
    def client_secret_env_key(self) -> str:
        return next(k for k in self.required_env if k.endswith("_CLIENT_SECRET"))


def _domain_host(env: Dict[str, str], key: str) -> str:
    return env[key].rstrip("/")


GITHUB = ProviderSpec(
    id="github",
    required_env={
        "OAUTH_GITHUB_CLIENT_ID": "test-client-id",
        "OAUTH_GITHUB_CLIENT_SECRET": "test-client-secret",
    },
    optional_env={
        "OAUTH_GITHUB_AUTH_URL": "https://github.example.com/login/oauth/authorize",
        "OAUTH_GITHUB_TOKEN_URL": "https://github.example.com/login/oauth/access_token",
        "OAUTH_GITHUB_USER_INFO_URL": "https://github.example.com/api/v3/user",
    },
    scopes=frozenset({"user:email"}),
    # GitHub's authorize_params never sets response_type/response_mode.
    allowed_response_types=frozenset({None, "code"}),
    allowed_response_modes=frozenset({None, "query"}),
    authorize_host="github.com",
    authorize_paths=frozenset({"/login/oauth/authorize"}),
    identifier_field="login",
    token_url=lambda env: env.get(
        "OAUTH_GITHUB_TOKEN_URL", "https://github.com/login/oauth/access_token"
    ),
    userinfo_url=lambda env: env.get(
        "OAUTH_GITHUB_USER_INFO_URL", "https://api.github.com/user"
    ),
    userinfo_fixture=FIXTURES_DIR / "github" / "user.json",
)

GOOGLE = ProviderSpec(
    id="google",
    required_env={
        "OAUTH_GOOGLE_CLIENT_ID": "test-client-id",
        "OAUTH_GOOGLE_CLIENT_SECRET": "test-client-secret",
    },
    scopes=frozenset(
        {
            "https://www.googleapis.com/auth/userinfo.profile",
            "https://www.googleapis.com/auth/userinfo.email",
        }
    ),
    allowed_response_types=frozenset({"code"}),
    authorize_host="accounts.google.com",
    authorize_paths=frozenset({"/o/oauth2/v2/auth"}),
    identifier_field="email",
    token_url=lambda env: "https://oauth2.googleapis.com/token",
    userinfo_url=lambda env: "https://www.googleapis.com/userinfo/v2/me",
    userinfo_fixture=FIXTURES_DIR / "google" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "google" / "discovery.json",
    discovery_url=lambda env: "https://accounts.google.com/.well-known/openid-configuration",
    # Exactly this, with no trailing slash ("accounts.google.com" is also a
    # documented-valid issuer, but the discovery document's own value is
    # this one).
    id_token_issuer=lambda env: "https://accounts.google.com",
)


def _azure_tenant_or_common(env: Dict[str, str], tenant_key: str) -> str:
    prefix = tenant_key.rsplit("_TENANT_ID", 1)[0]
    if env.get(f"{prefix}_ENABLE_SINGLE_TENANT"):
        return env[tenant_key]
    return "common"


def _azure_token_url(env: Dict[str, str], tenant_key: str) -> str:
    tenant = _azure_tenant_or_common(env, tenant_key)
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"


def _azure_discovery_url(env: Dict[str, str], tenant_key: str) -> str:
    tenant = _azure_tenant_or_common(env, tenant_key)
    return f"https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration"


AZURE_AD = ProviderSpec(
    id="azure-ad",
    required_env={
        "OAUTH_AZURE_AD_CLIENT_ID": "test-client-id",
        "OAUTH_AZURE_AD_CLIENT_SECRET": "test-client-secret",
        "OAUTH_AZURE_AD_TENANT_ID": ZERO_GUID,
    },
    optional_env={
        "OAUTH_AZURE_AD_ENABLE_SINGLE_TENANT": "true",
        # Deliberately not equal to `scopes` below, so a test can prove the
        # override is honoured rather than just matching the default.
        "OAUTH_AZURE_AD_SCOPES": "https://graph.microsoft.com/User.Read offline_access https://graph.microsoft.com/Mail.Read",
    },
    scopes=frozenset({"https://graph.microsoft.com/User.Read", "offline_access"}),
    allowed_response_types=frozenset({"code"}),
    allowed_response_modes=frozenset({None, "query"}),
    authorize_host="login.microsoftonline.com",
    authorize_paths=frozenset({"/common/oauth2/v2.0/authorize"}),
    identifier_field="userPrincipalName",
    token_url=lambda env: _azure_token_url(env, "OAUTH_AZURE_AD_TENANT_ID"),
    userinfo_url=lambda env: "https://graph.microsoft.com/v1.0/me",
    userinfo_fixture=FIXTURES_DIR / "microsoft" / "graph_me.json",
    discovery_fixture=FIXTURES_DIR / "microsoft" / "discovery.json",
    discovery_url=lambda env: _azure_discovery_url(env, "OAUTH_AZURE_AD_TENANT_ID"),
    discovery_issuer_is_template=True,
    # Microsoft's v2 multi-tenant issuer template, filled with the actual
    # tenant, plus the matching `tid` claim.
    id_token_issuer=lambda env: (
        f"https://login.microsoftonline.com/{env['OAUTH_AZURE_AD_TENANT_ID']}/v2.0"
    ),
    id_token_extra_claims=lambda env: {
        "tid": env["OAUTH_AZURE_AD_TENANT_ID"],
        # Graph's own object id (its "id" field, matching the fixture) is
        # carried as "oid", not "sub" -- see FakeAuthorizationServer.subject.
        "oid": ZERO_GUID,
    },
)

AZURE_AD_HYBRID = ProviderSpec(
    id="azure-ad-hybrid",
    required_env={
        "OAUTH_AZURE_AD_HYBRID_CLIENT_ID": "test-client-id",
        "OAUTH_AZURE_AD_HYBRID_CLIENT_SECRET": "test-client-secret",
        "OAUTH_AZURE_AD_HYBRID_TENANT_ID": ZERO_GUID,
    },
    optional_env={
        "OAUTH_AZURE_AD_HYBRID_ENABLE_SINGLE_TENANT": "true",
        # Deliberately not equal to `scopes` below (an extra scope), same
        # reason as azure-ad's override above.
        "OAUTH_AZURE_AD_HYBRID_SCOPES": (
            "https://graph.microsoft.com/User.Read "
            "https://graph.microsoft.com/openid offline_access "
            "https://graph.microsoft.com/Mail.Read"
        ),
    },
    scopes=frozenset(
        {
            "https://graph.microsoft.com/User.Read",
            "https://graph.microsoft.com/openid",
            "offline_access",
        }
    ),
    allowed_response_types=frozenset({"code id_token"}),
    allowed_response_modes=frozenset({"form_post"}),
    authorize_host="login.microsoftonline.com",
    authorize_paths=frozenset({"/common/oauth2/v2.0/authorize"}),
    is_hybrid=True,
    identifier_field="userPrincipalName",
    provider_tag="azure-ad",  # metadata["provider"] == "azure-ad", not "azure-ad-hybrid".
    token_url=lambda env: _azure_token_url(env, "OAUTH_AZURE_AD_HYBRID_TENANT_ID"),
    userinfo_url=lambda env: "https://graph.microsoft.com/v1.0/me",
    userinfo_fixture=FIXTURES_DIR / "microsoft" / "graph_me.json",
    discovery_fixture=FIXTURES_DIR / "microsoft" / "discovery.json",
    discovery_url=lambda env: _azure_discovery_url(
        env, "OAUTH_AZURE_AD_HYBRID_TENANT_ID"
    ),
    discovery_issuer_is_template=True,
    id_token_issuer=lambda env: (
        f"https://login.microsoftonline.com/{env['OAUTH_AZURE_AD_HYBRID_TENANT_ID']}/v2.0"
    ),
    id_token_extra_claims=lambda env: {
        "tid": env["OAUTH_AZURE_AD_HYBRID_TENANT_ID"],
        "oid": ZERO_GUID,
    },
)


def _okta_auth_server_path(env: Dict[str, str]) -> str:
    server_id = env.get("OAUTH_OKTA_AUTHORIZATION_SERVER_ID", "")
    if not server_id:
        return "/default"
    if server_id == "false":
        return ""
    return f"/{server_id}"


OKTA = ProviderSpec(
    id="okta",
    required_env={
        "OAUTH_OKTA_CLIENT_ID": "test-client-id",
        "OAUTH_OKTA_CLIENT_SECRET": "test-client-secret",
        "OAUTH_OKTA_DOMAIN": "example.okta.com",
    },
    optional_env={"OAUTH_OKTA_AUTHORIZATION_SERVER_ID": "default"},
    scopes=frozenset({"openid", "profile", "email"}),
    allowed_response_types=frozenset({"code"}),
    allowed_response_modes=frozenset({"query"}),
    authorize_host="example.okta.com",
    authorize_paths=frozenset({"/oauth2/default/v1/authorize"}),
    identifier_field="email",
    token_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_OKTA_DOMAIN')}/oauth2"
        f"{_okta_auth_server_path(env)}/v1/token"
    ),
    userinfo_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_OKTA_DOMAIN')}/oauth2"
        f"{_okta_auth_server_path(env)}/v1/userinfo"
    ),
    userinfo_fixture=FIXTURES_DIR / "okta" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "okta" / "discovery.json",
    discovery_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_OKTA_DOMAIN')}/oauth2"
        f"{_okta_auth_server_path(env)}/.well-known/openid-configuration"
    ),
    id_token_issuer=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_OKTA_DOMAIN')}/oauth2"
        f"{_okta_auth_server_path(env)}"
    ),
)


def _auth0_userinfo_host(env: Dict[str, str]) -> str:
    key = (
        "OAUTH_AUTH0_ORIGINAL_DOMAIN"
        if env.get("OAUTH_AUTH0_ORIGINAL_DOMAIN")
        else "OAUTH_AUTH0_DOMAIN"
    )
    return _domain_host(env, key)


AUTH0 = ProviderSpec(
    id="auth0",
    required_env={
        "OAUTH_AUTH0_CLIENT_ID": "test-client-id",
        "OAUTH_AUTH0_CLIENT_SECRET": "test-client-secret",
        "OAUTH_AUTH0_DOMAIN": "example.auth0.com",
    },
    optional_env={"OAUTH_AUTH0_ORIGINAL_DOMAIN": "example.auth0.com"},
    scopes=frozenset({"openid", "profile", "email"}),
    allowed_response_types=frozenset({"code"}),
    authorize_host="example.auth0.com",
    authorize_paths=frozenset({"/authorize"}),
    identifier_field="email",
    token_url=lambda env: f"https://{_domain_host(env, 'OAUTH_AUTH0_DOMAIN')}/oauth/token",
    userinfo_url=lambda env: f"https://{_auth0_userinfo_host(env)}/userinfo",
    userinfo_fixture=FIXTURES_DIR / "auth0" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "auth0" / "discovery.json",
    discovery_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_AUTH0_DOMAIN')}/.well-known/openid-configuration"
    ),
    id_token_issuer=lambda env: f"https://{_domain_host(env, 'OAUTH_AUTH0_DOMAIN')}/",
)

DESCOPE = ProviderSpec(
    id="descope",
    required_env={
        "OAUTH_DESCOPE_CLIENT_ID": "test-client-id",
        "OAUTH_DESCOPE_CLIENT_SECRET": "test-client-secret",
    },
    scopes=frozenset({"openid", "profile", "email"}),
    allowed_response_types=frozenset({"code"}),
    authorize_host="api.descope.com",
    authorize_paths=frozenset({"/oauth2/v1/authorize"}),
    identifier_field="email",
    token_url=lambda env: "https://api.descope.com/oauth2/v1/token",
    userinfo_url=lambda env: "https://api.descope.com/oauth2/v1/userinfo",
    userinfo_fixture=FIXTURES_DIR / "descope" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "descope" / "discovery.json",
    # No domain env var to substitute: Descope's fixed URLs (matching
    # chainlit/oauth_providers.py's own hardcoded ones) are not configurable.
    discovery_url=lambda env: "https://api.descope.com/oauth2/v1/.well-known/openid-configuration",
    id_token_issuer=lambda env: "https://api.descope.com/oauth2/v1",
)

AWS_COGNITO = ProviderSpec(
    id="aws-cognito",
    required_env={
        "OAUTH_COGNITO_CLIENT_ID": "test-client-id",
        "OAUTH_COGNITO_CLIENT_SECRET": "test-client-secret",
        "OAUTH_COGNITO_DOMAIN": "example.auth.us-east-1.amazoncognito.com",
    },
    # Deliberately not equal to `scopes` below (matches a scope Cognito's
    # own discovery document lists), so a test can prove the override is
    # honoured rather than just matching the default.
    optional_env={
        "OAUTH_COGNITO_SCOPE": "openid profile email aws.cognito.signin.user.admin"
    },
    scopes=frozenset({"openid", "profile", "email"}),
    allowed_response_types=frozenset({"code"}),
    authorize_host="example.auth.us-east-1.amazoncognito.com",
    authorize_paths=frozenset({"/login", "/oauth2/authorize"}),
    identifier_field="email",
    token_url=lambda env: f"https://{_domain_host(env, 'OAUTH_COGNITO_DOMAIN')}/oauth2/token",
    userinfo_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_COGNITO_DOMAIN')}/oauth2/userInfo"
    ),
    userinfo_fixture=FIXTURES_DIR / "cognito" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "cognito" / "discovery.json",
    # Cognito's issuer/discovery is on a completely different host than its
    # (customizable) authorize/token domain: cognito-idp.<region>.
    # amazonaws.com/<user pool id>, neither of which today's code has an
    # env var for -- this is fixed, matching the fixture, not substituted.
    discovery_url=lambda env: (
        "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_EXAMPLE/"
        ".well-known/openid-configuration"
    ),
    id_token_issuer=lambda env: "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_EXAMPLE",
)

GITLAB = ProviderSpec(
    id="gitlab",
    required_env={
        "OAUTH_GITLAB_CLIENT_ID": "test-client-id",
        "OAUTH_GITLAB_CLIENT_SECRET": "test-client-secret",
        "OAUTH_GITLAB_DOMAIN": "gitlab.example.com",
    },
    scopes=frozenset({"openid", "profile", "email"}),
    allowed_response_types=frozenset({"code"}),
    authorize_host="gitlab.example.com",
    authorize_paths=frozenset({"/oauth/authorize"}),
    identifier_field="email",
    token_url=lambda env: f"https://{_domain_host(env, 'OAUTH_GITLAB_DOMAIN')}/oauth/token",
    userinfo_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_GITLAB_DOMAIN')}/oauth/userinfo"
    ),
    userinfo_fixture=FIXTURES_DIR / "gitlab" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "gitlab" / "discovery.json",
    discovery_url=lambda env: (
        f"https://{_domain_host(env, 'OAUTH_GITLAB_DOMAIN')}/.well-known/openid-configuration"
    ),
    id_token_issuer=lambda env: f"https://{_domain_host(env, 'OAUTH_GITLAB_DOMAIN')}",
)

KEYCLOAK = ProviderSpec(
    id="keycloak",
    required_env={
        "OAUTH_KEYCLOAK_CLIENT_ID": "test-client-id",
        "OAUTH_KEYCLOAK_CLIENT_SECRET": "test-client-secret",
        "OAUTH_KEYCLOAK_REALM": "chainlit",
        "OAUTH_KEYCLOAK_BASE_URL": "https://example.com",
    },
    optional_env={"OAUTH_KEYCLOAK_NAME": "keycloak"},
    scopes=frozenset({"profile", "email", "openid"}),
    allowed_response_types=frozenset({"code"}),
    authorize_host="example.com",
    authorize_paths=frozenset({"/realms/chainlit/protocol/openid-connect/auth"}),
    identifier_field="email",
    provider_tag="keycloak",  # always the literal "keycloak", whatever OAUTH_KEYCLOAK_NAME is.
    token_url=lambda env: (
        f"{env['OAUTH_KEYCLOAK_BASE_URL'].rstrip('/')}/realms/"
        f"{env['OAUTH_KEYCLOAK_REALM']}/protocol/openid-connect/token"
    ),
    userinfo_url=lambda env: (
        f"{env['OAUTH_KEYCLOAK_BASE_URL'].rstrip('/')}/realms/"
        f"{env['OAUTH_KEYCLOAK_REALM']}/protocol/openid-connect/userinfo"
    ),
    userinfo_fixture=FIXTURES_DIR / "keycloak" / "userinfo.json",
    discovery_fixture=FIXTURES_DIR / "keycloak" / "discovery.json",
    discovery_url=lambda env: (
        f"{env['OAUTH_KEYCLOAK_BASE_URL'].rstrip('/')}/realms/"
        f"{env['OAUTH_KEYCLOAK_REALM']}/.well-known/openid-configuration"
    ),
    id_token_issuer=lambda env: (
        f"{env['OAUTH_KEYCLOAK_BASE_URL'].rstrip('/')}/realms/{env['OAUTH_KEYCLOAK_REALM']}"
    ),
)

GENERIC = ProviderSpec(
    id="generic",
    required_env={
        "OAUTH_GENERIC_CLIENT_ID": "test-client-id",
        "OAUTH_GENERIC_CLIENT_SECRET": "test-client-secret",
        "OAUTH_GENERIC_AUTH_URL": "https://example.com/oauth/authorize",
        "OAUTH_GENERIC_TOKEN_URL": "https://example.com/oauth/token",
        "OAUTH_GENERIC_USER_INFO_URL": "https://example.com/oauth/userinfo",
        "OAUTH_GENERIC_SCOPES": "openid profile email",
    },
    optional_env={
        "OAUTH_GENERIC_NAME": "generic",
        "OAUTH_GENERIC_USER_IDENTIFIER": "email",
    },
    scopes=frozenset({"openid", "profile", "email"}),
    allowed_response_types=frozenset({"code"}),
    authorize_host="example.com",
    authorize_paths=frozenset({"/oauth/authorize"}),
    identifier_field="email",  # overridable via OAUTH_GENERIC_USER_IDENTIFIER
    token_url=lambda env: env["OAUTH_GENERIC_TOKEN_URL"],
    userinfo_url=lambda env: env["OAUTH_GENERIC_USER_INFO_URL"],
    userinfo_fixture=FIXTURES_DIR / "generic" / "userinfo.json",
    # No discovery endpoint in reality (same as github), but its default
    # scope does include "openid", so the fake still mints an id_token --
    # give it a placeholder issuer consistent with its own configured
    # (example.com) URLs, rather than the empty string the default
    # `id_token_issuer` lambda would leave it with.
    id_token_issuer=lambda env: "https://example.com",
)

ALL_SPECS = [
    GITHUB,
    GOOGLE,
    AZURE_AD,
    AZURE_AD_HYBRID,
    OKTA,
    AUTH0,
    DESCOPE,
    AWS_COGNITO,
    GITLAB,
    KEYCLOAK,
    GENERIC,
]

# Fixture sources

All retrieval below happened on 2026-12-16, with plain `curl`/a web fetch and
no credentials. Every fixture replaces real people with a placeholder person
(`alice@example.com` / "Alice Example") and real tenants/orgs with the zero
GUID (`00000000-0000-0000-0000-000000000000`) or an `example.*` domain.

## Discovery documents (`<provider>/discovery.json`)

- `google/discovery.json`: fetched live from
  `https://accounts.google.com/.well-known/openid-configuration`. Trimmed to
  the fields this harness uses (endpoints, `token_endpoint_auth_methods_supported`,
  `response_types_supported`, `response_modes_supported`, `scopes_supported`,
  plus `claims_supported` and `code_challenge_methods_supported`).
- `microsoft/discovery.json`: fetched live from
  `https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration`.
  Same trim. The `issuer` keeps Microsoft's own `{tenantid}` template, which is
  already a documented placeholder, not a real tenant.
- `gitlab/discovery.json`: fetched live from
  `https://gitlab.com/.well-known/openid-configuration` (gitlab.com is public).
  Same trim; `scopes_supported` is cut down to the OIDC-relevant scopes
  (`openid`, `profile`, `email`, `read_user`, `api`) — the live document also
  lists many GitLab-internal scopes (CI, registry, AI features, ...) that are
  irrelevant here. On disk this keeps gitlab.com's own host, since that's
  what was actually fetched; the `GITLAB` spec itself authorizes against a
  self-hosted placeholder domain (`gitlab.example.com`), matching a
  self-managed GitLab instance's `OAUTH_GITLAB_DOMAIN`. The harness rewrites
  `issuer`/`token_endpoint`/`userinfo_endpoint`/`jwks_uri`/
  `authorization_endpoint` onto that placeholder host at test time
  (`conftest.py`'s `_rewritten_discovery_document`) before serving the
  document, so the two stay consistent for whichever test configured the
  domain.
- `auth0/discovery.json`: fetched live from `https://auth0.auth0.com/.well-known/openid-configuration`
  (Auth0's own tenant, publicly reachable). Same trim; every occurrence of the
  real host `auth0.auth0.com` was replaced with the placeholder
  `example.auth0.com`.
- `okta/discovery.json`, `cognito/discovery.json`, `keycloak/discovery.json`,
  `descope/discovery.json`: **not** fetched from a live tenant — Okta/Cognito/
  Keycloak/Descope discovery documents all require a real org, user pool,
  realm or project, which this harness has none of. Each is instead
  constructed by hand from that provider's own documented discovery shape and
  endpoint-path convention, on an `example.*` / zero-GUID placeholder:
  - Okta: path convention (`/oauth2/default/v1/...`) per
    https://developer.okta.com/docs/reference/api/oidc/.
  - AWS Cognito: path convention and claim/scope list per
    https://docs.aws.amazon.com/cognito/latest/developerguide/federation-endpoints.html.
  - Keycloak: `{base}/realms/{realm}/protocol/openid-connect/...` per the
    Keycloak Server Administration Guide ("OIDC discovery").
  - Descope: `https://api.descope.com/oauth2/v1/...`, matching the fixed URLs
    `chainlit/oauth_providers.py` already hardcodes for Descope (its real
    `/.well-known/openid-configuration` 404s without a project context).

## Userinfo / user bodies

- `github/user.json`, `github/emails.json`: GitHub's REST API docs
  (https://docs.github.com/en/rest/users/users and .../rest/users/emails,
  2022-11-28) no longer inline a full example body, only a schema. Built from
  that schema plus GitHub's long-standing documented example user shape
  (login/id/avatar_url/node_id/html_url/...), with the person replaced by the
  placeholder `alice`.
- `microsoft/graph_me.json`: Microsoft Graph docs, `GET /me` example
  (https://learn.microsoft.com/en-us/graph/api/user-get), with "Adele Vance"
  replaced by the placeholder person and `id` replaced by the zero GUID.
- `google/userinfo.json`: Google's documented `userinfo/v2/me` response shape
  (id/email/verified_email/name/given_name/family_name/picture/locale);
  live fetch without credentials only returns a 401, so this is the
  documented shape with placeholder values. Google's token endpoint returns
  an id_token only for a request that included the `openid` scope value
  (OpenID Connect Core 1.0 section 3.1.3.3: an id_token is an OIDC
  construct, not a plain OAuth 2.0 one). Google's own docs agree: its
  OpenID Connect page
  (https://developers.google.com/identity/openid-connect/openid-connect)
  says the scope parameter "must begin with the openid value" for its
  OpenID Connect requests, and its plain OAuth 2.0 web-server-flow page
  (https://developers.google.com/identity/protocols/oauth2/web-server)
  lists the token response's fields as access_token/expires_in/
  refresh_token/refresh_token_expires_in/scope/token_type -- no id_token at
  all -- for a request outside that rule. Today's `GoogleOAuthProvider`
  requests only `userinfo.profile`/`userinfo.email` -- no `openid` -- so the
  fake mints none for it, matching `FakeAuthorizationServer.IssuedCode.
wants_id_token()`.
- `okta/userinfo.json`, `auth0/userinfo.json`, `cognito/userinfo.json`,
  `keycloak/userinfo.json`, `descope/userinfo.json`, `gitlab/userinfo.json`,
  `generic/userinfo.json`: each provider's documented OIDC
  `/userinfo` claim shape for a standard `openid profile email` scope grant,
  with placeholder claim values. None of these require a bearer token to
  _read the documentation_; actually calling them needs a signed-in user, so
  none are a live capture.

No fixture was built from a real login, a real account, or any private
project/tenant/org.

# Changelog

All notable changes to Chainlit will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased]

### Security

- **Breaking:** when a data layer persists an element by URL (SQLAlchemy and DynamoDB data layers), and when Langflow loads a schema by URL, the URL is now fetched under an SSRF policy: only http(s) URLs resolving to public addresses are fetched, redirects are re-validated (at most 3), and fetches time out after 30 seconds and 50 MiB by default. Apps that fetch element URLs on private networks must set `CHAINLIT_URL_FETCH_ALLOW_PRIVATE=true`; the limits can be tuned with `CHAINLIT_URL_FETCH_TIMEOUT` and `CHAINLIT_URL_FETCH_MAX_BYTES`.
- **Breaking:** state-changing HTTP requests that carry a cross-origin `Origin` header are now rejected with 403, including file upload and element/thread mutations. Requests without an `Origin` header (API clients) are unaffected, webhook and OAuth-callback endpoints are exempt, and explicit `allow_origins` entries remain trusted (a `*` wildcard no longer bypasses the check). Cross-origin frontends should configure the expected origin (`CHAINLIT_URL` or `allow_origins`).
- **Breaking:** startup now fails closed when an OAuth callback is registered with no configured OAuth provider and no other login method, unless `CHAINLIT_ALLOW_ANONYMOUS=1` is set. A JWT secret shorter than 32 characters with login enabled now logs a startup warning urging a stronger secret (run `chainlit create-secret`); a missing secret remains a startup error.
- **Breaking:** thread pagination now bounds `first` to between 1 and 1000.
- The auth cookie `Secure` flag can now be forced with `CHAINLIT_COOKIE_SECURE=true`, and is set automatically when the app is served over HTTPS or `CHAINLIT_URL` is an HTTPS URL. `POST /set-session-cookie` now rejects invalid session ids with 400.
- Connecting an MCP server now bounds tool listing (30 second budget, at most 100 pages and 1000 tools); a server that times out connects with an empty tool list instead of hanging the request.
- **Breaking:** file and PDF elements whose URL uses a non-http(s)/blob scheme (such as `javascript:` or `data:`) are no longer rendered as links, and raw HTML allowed in Markdown is now sanitized: script/style content, executable URLs in `href`/`src`/`xlink:href`, and positioning-overlay style declarations are removed. Apps that relied on raw HTML of those kinds in messages must use inert markup instead.

## [3.1.0] - 2026-12-09

3.1.0 is a security release: everyone running Chainlit should upgrade. Changes that may need action are marked **Breaking:**; the upgrade guide (https://github.com/chainlit-community/chainlit/blob/3.1.0/docs/releases/3.1.0.md) explains what to do for each. Some advisories are still waiting for a CVE ID. Rather than hold back the fixes, we are releasing now, and we will add the IDs here once they are assigned.

### Security

- **CVE-2026-110699**: file upload restrictions were not enforced by the backend, and uploaded files were served inline (https://github.com/chainlit-community/chainlit/security/advisories/GHSA-9hg4-x5q7-f3hj, https://cert.pl/en/posts/2026/11/CVE-2026-110699/, reported by Marcin Ochab). Fixed by these changes:
  - **Breaking:** spontaneous file uploads are now rejected when `config.toml` has no `[features.spontaneous_file_upload]` section. The web app and the copilot already treated a missing section as disabled and hid the upload button, but `POST /project/file` accepted any file type and size. Apps that upload through the API or a custom client without that section must add it with `enabled = true`. The default `config.toml` that Chainlit generates already has it. Uploads requested with `AskFileMessage` are not affected.
  - **Breaking:** an exception raised by the `@cl.set_chat_profiles` callback is no longer swallowed. A client could trigger one, for example through its `Accept-Language` header, and its session then ran on the global config, escaping the chat profile's restrictions. The websocket connection is now refused instead; `/project/settings` still answers with no chat profiles. Apps whose callback can raise should handle the error in the callback and return the profiles to offer. Code that calls the registered `config.code.set_chat_profiles` itself now gets the callback's exception instead of `None` and must handle it.
  - **Breaking:** SVG images that a data layer persists through a custom storage client whose `upload_file` doesn't declare a `content_disposition` parameter (including one that only takes `**kwargs`), or through a `GCSStorageClient` subclass whose `sync_upload_file` doesn't declare one, are now stored as `application/octet-stream`, so they no longer display in the app. Such a client can't be relied on to store the `Content-Disposition: attachment` that keeps an SVG from running script when its storage URL is opened. If your app uses such a client, declare `content_disposition: str | None = None` in its `upload_file` (or `sync_upload_file`) and store the value as the object's `Content-Disposition`.
  - A chat profile's `config_overrides` for `features.spontaneous_file_upload` (`enabled`, `accept`, `max_size_mb`) only hid the upload button: the upload endpoint still accepted files under the global settings. They are now enforced on the backend. When the global `accept` and the override are both tables of MIME types to extensions, they are merged per MIME type: a type the override omits keeps its global extension list, and a type it names gets the override's list instead (https://github.com/chainlit-community/chainlit/issues/41). A client that names no chat profile, or one that the app does not offer, gets the overrides of the `default` profile, else the first one, which is what the web app selects. Only the config follows that fallback: `cl.user_session.get("chat_profile")` still returns what the client sent (nothing, or the unknown name), and the fallback profile's name is not written to the thread's metadata. `/project/settings` now reports that same profile's config, so clients that never pick a profile, such as the copilot, are shown what the backend enforces. The other overrides the backend ignored (MCP, audio and more) are listed under Fixed.
  - Files that Chainlit serves from a session (`/project/file/...`: user uploads and elements sent during the session) are no longer served inline when their type could run script in the browser. They used to be served with whatever `Content-Type` the uploader claimed, so a link to an uploaded HTML or SVG file showed attacker-controlled content, such as a fake login page, on the app's own domain. APNG, AVIF, BMP, GIF, JPEG, PNG and WebP images, audio, video, PDF and plain text are still served inline; other image types, such as SVG, are not. Everything else is now a download (`Content-Disposition: attachment`), and all files are sent with `X-Content-Type-Options: nosniff`. Elements render in the app as before; only opening such a file's URL directly now downloads it.
  - Elements that the SQLAlchemy, DynamoDB and Chainlit data layers persist to a storage provider (S3, GCS, Azure) can no longer run script from their storage URL. They used to be stored with the uploader's claimed `Content-Type`, and the SQLAlchemy and DynamoDB data layers set no `Content-Disposition`, so an uploaded SVG or HTML file opened from its storage URL rendered and ran script. Deployments that serve their bucket from the app's own domain were exposed to the same attack as `/project/file`. Now:
    - The type is normalized as for `/project/file`. A claimed type that isn't a single well-formed MIME type, or is a placeholder such as `unknown/unknown` or `application/unknown`, which browsers may sniff as HTML, is stored as `application/octet-stream`. So are HTML, XHTML, XML and `multipart/*`, so they can't render even where a CDN or proxy drops the disposition.
    - Every type outside the inline list of the previous entry, for example JSON, CSV and Markdown, is stored as `attachment`. Image, PDF, audio and video elements within that list are stored as `inline` (see Fixed). Other types within it, such as plain text, keep their previous disposition: `attachment` in the Chainlit data layer, none in the SQLAlchemy and DynamoDB data layers. On GCS, files stored by the Chainlit data layer now get `attachment` too; they used to get no disposition.
    - The SQLAlchemy and DynamoDB data layers pass `content_disposition` only to a storage client whose `upload_file` declares that parameter, as all built-in clients do, so custom clients keep working. See the breaking entry above for SVG files stored through a client that doesn't declare it.
    - The file name in `Content-Disposition` is now encoded, so it can't break the header, and shortened when needed to fit the storage provider's metadata limit (S3 allows 2 KB in total).
    - Files already stored keep their old metadata until they are uploaded again.
- **GHSA-w7w2-j8v2-346m** (CVE ID pending): missing authorization on the element update and delete endpoints (https://github.com/chainlit-community/chainlit/security/advisories/GHSA-w7w2-j8v2-346m, reported by MohamedAtefMohamed). An authenticated user could delete or modify elements in another user's thread through `PUT` and `DELETE /project/element`, given the element's id, which anyone who can open a shared thread can see. Deleting an element also deleted its stored file. Both endpoints now act only on elements of a thread the caller owns, and the SQLAlchemy and Chainlit data layers no longer update, move or delete an element of another thread. `GET /project/thread/{thread_id}/element/{element_id}` no longer returns an element that the data layer reports in another thread.
  - Custom data layers must do the same: `delete_element(element_id, thread_id)` must only delete within `thread_id`, and `create_element` must not overwrite an element stored in another thread. A custom data layer whose `delete_element` or `create_element` acts on the element id alone stays vulnerable, unless its `get_element` also looks elements up by id alone: the endpoints now call `get_element` first and refuse an element it reports in another thread than the one asked for.
- **CVE-2026-120492**: MCP allowlist bypass (https://github.com/chainlit-community/chainlit/security/advisories/GHSA-jrpc-c8ch-347x, reported by airdropgodx24).
  - **Breaking:** a path-scoped `features.mcp.user_servers.allowed_urls` entry (one with a path, e.g. `https://mcp.example.com/api`) could be bypassed with a `..;` path segment, its percent-encoded form `..%3b`, or by percent-encoding a character so the decoded path matched the grant while the raw, still-encoded path a byte-routing proxy sees did not. Deployments with such an entry, where users connect to URLs under it whose path contains `;`, whitespace, another character outside letters, digits and `-._~!$&'()*+,=:@/`, or a segment with at least one dot made only of dots and `+` (e.g. `.+`, `..+`; `a+b` is fine), are affected: those URLs are now refused unless another `allowed_urls` entry allows them. For a fixed endpoint, configure it as a named server in `config.toml` instead, so users can only connect to the URL you set (its transport may still reach other paths on the same origin); an origin-only entry (drop the path, e.g. `https://mcp.example.com`) works too, but gives up the path restriction and lets users reach every path on that host. An entry whose own path contains `;` no longer authorizes the shorter path before it. Origin-only entries and named servers accept the same URLs as before.
- **Dependency advisories:**
  - The web app now uses zod 4, which fixes https://github.com/advisories/GHSA-mrhx-c7xc-m3w5: a `.max()`, `.length()` or `.size()` bound on an array, set or map was checked only after every element had been validated, so an oversized input could exhaust memory. Custom elements that `import … from 'zod'` keep the zod 3 API they had before, which does not have this fix. To get it, import from `'zod/v4'` instead and update the element to the zod 4 API (https://zod.dev/v4/changelog). `'zod/v3'` is also available, to name the zod 3 API explicitly. The `react-hook-form` that custom elements import moves from 7.54 to 7.92, within the same major version.
  - The web app's router (react-router) is upgraded from 6.30 to 7.18, which fixes a regular expression denial of service and other advisories in its route matching (https://github.com/advisories/GHSA-x8j4-g9rr-8j87, https://github.com/advisories/GHSA-7m2v-44vx-v55w, https://github.com/advisories/GHSA-337j-9hxr-rhxg, https://github.com/advisories/GHSA-wrjc-x8rr-h8h6). The app's URLs, including those under a `--root-path`, behave as before.
  - The web app and the copilot now use i18next 26 (from 23) and react-i18next 17 (from 14), which fixes https://github.com/advisories/GHSA-6jcc-5g8w-32mx. Bundled and custom translations in `.chainlit/translations` render as before: interpolation, escaping, plurals, context, nesting and formatting give the same output.
  - Chainlit's build and test tooling now uses `cross-spawn` 7.1 (https://github.com/advisories/GHSA-ghv9-86vm-4v8m, command injection on Windows) and `ws` 8.23 (https://github.com/advisories/GHSA-37g9-w4hg-h9qr). The UI that ships in the wheel is not affected: in the browser, socket.io uses the browser's own `WebSocket`, not `ws`. Apps that run `@chainlit/react-client` under Node get `ws` through `socket.io-client`, whose `engine.io-client` still pins `ws ~8.21.0`; add a `ws` override (`>=8.23.0 <9.0.0`) to your own package manager config to pick up the fix.

### Changed

- **Breaking:** the built-in Postgres data layer (`ChainlitDataLayer`, used when `DATABASE_URL` is set) now limits each SQL query, and each wait for a connection from its pool, to 60 seconds by default, and raises `TimeoutError` past that. It used to wait forever, so a query stuck on a dead connection could hold that connection indefinitely. This affects apps that use `DATABASE_URL` or construct `ChainlitDataLayer` themselves, and whose queries, or waits for a pooled connection, can take longer than 60 seconds. To keep them working, set `DATABASE_COMMAND_TIMEOUT` to a larger number of seconds (`0` or `none` disables the limit; any other invalid value raises `ValueError` when the data layer is first used), or pass `command_timeout=` (`None` disables it) when you construct `ChainlitDataLayer` yourself, for example in `@cl.data_layer`. Subclasses that run longer queries should raise or disable it. On an unresponsive connection, a query can take up to about twice the limit to fail, because the connection is given that long again to cancel the query before it is closed. A query that waits for another one to open the connection pool is limited the same way. Pool size and other connection settings are unchanged.
- **Breaking:** the `tests` extra no longer installs `transformers` and no longer lists `tenacity` itself (it is still installed through other dependencies). Packages that only `transformers` required are no longer installed either: `huggingface-hub`, `tokenizers`, `safetensors`, `hf-xet`, `filelock`, `typer`, `rich`, `shellingham`, `markdown-it-py` and `mdurl`. The `mypy` extra no longer installs `types-requests`. Chainlit never imported any of them; if your own tests or type checks relied on getting them through these extras, add them to your own dependencies.
- **Breaking:** `@chainlit/react-client` no longer depends on `jwt-decode`, which it did not use. If your app imports `jwt-decode` without declaring it, add it to your own `package.json`.
- The `custom-data` extra now requires asyncpg 0.32.0 or later (it allowed 0.30.0), for the pool fix under Fixed. asyncpg 0.32 keeps a connection pool's `min_size` connections open: `ChainlitDataLayer` uses asyncpg's default of 10, so an idle instance now keeps 10 connections to the database open and replaces dropped ones in the background, where it used to close idle connections after 5 minutes. If your database limits connections, allow for that, or subclass `ChainlitDataLayer` and pass your own pool size to `asyncpg.create_pool` in `connect()`.
- `@chainlit/react-client` is now version `0.7.0` (3.0.0 shipped `0.6.0`), because it dropped `jwt-decode`. Its tarball is attached to the GitHub release; it is not published to npm.
- `@chainlit/react-client` now depends on `uuid` ^11 instead of ^9 (https://github.com/advisories/GHSA-w5hq-g745-h8pq). Chainlit only calls `v4()`, which the advisory does not affect, so nothing changes in behaviour; apps that share a single `uuid` with `@chainlit/react-client` get version 11. The web app and the copilot move to `uuid` 11 too.
- The ES module build of `@chainlit/react-client` (`dist/index.mjs`) is now compiled to ES5, like its CommonJS build already was, because its bundler moved from tsup 7 to tsup 9. Its exports and dependencies are unchanged; the file is about 20 KB larger before compression.
- A `WebsocketSession` that is constructed without a `config` argument now runs on the global config. It used to try to apply its chat profile's `config_overrides` itself, which only worked outside a running event loop. Chainlit's own websocket handler is not affected: it resolves the config with `chainlit.session.resolve_session_config` and passes it in. Integrations that construct sessions themselves should do the same.
- A file upload is turned into an image, audio or video element only when its MIME type is `image/...`, `audio/...` or `video/...`. It used to be enough for the type to contain "image", "audio" or "video" anywhere, so `text/html; x=image` became an image element. Other types become file elements.

### Added

- `chainlit.config.get_session_config(session=None)` returns the config in effect for a session: the global config with the overrides of the session's chat profile. Without an argument it uses the session of the current Chainlit context, and outside one it returns the global config. Use it instead of `chainlit.config.config` to read `features`, `ui` or `project` settings in callbacks and custom routes, so that chat profile `config_overrides` are honoured. `ChainlitConfig.for_profile(profile)` returns the config for a given `cl.ChatProfile`.

### Fixed

- Chat profile `config_overrides` now apply at runtime, not only in the UI. Since they were introduced in 2.7.0, the backend ignored them for file uploads, MCP (`features.mcp`, including `servers` and `user_servers.allowed_urls`) and audio (`features.audio`), and used the global config instead. Apps whose chat profiles override these settings will now see them enforced. A profile whose `config_overrides` fail validation now refuses the websocket connection; `/project/settings` already returned an error for it. This also covers the backend side of https://github.com/Chainlit/chainlit/issues/2908.
- Chat profile `config_overrides` for `ui.cot`, `features.favorites`, `features.auto_tag_thread` and `project.persist_user_env` are now honoured by the backend for the sessions of that profile; it used the global setting (https://github.com/chainlit-community/chainlit/issues/38, https://github.com/chainlit-community/chainlit/issues/37, https://github.com/Chainlit/chainlit/issues/2606). In particular, a profile that sets `persist_user_env = true` now stores its users' environment variables in the thread metadata even when the global setting is `false`, and a profile that sets it to `false` no longer stores them. Still read from the global config: `ui.name` as the default message author, `project.user_env` when a client connects and `project.session_timeout`.
- The built-in Postgres data layer (`ChainlitDataLayer`) no longer loses a connection from its pool when a query runs into a connection that the database server has just closed, for example during a restart or failover. Such a query failed with `InternalClientError: cannot switch to state …; another operation (2) is in progress`, and asyncpg never returned that connection to the pool, so after about ten of these the instance could no longer get a database connection and shutting down hung. asyncpg 0.32.0 fixes this (https://github.com/MagicStack/asyncpg/issues/1307).
- After a database connection dropped, `ChainlitDataLayer` closed its whole connection pool. If another query was stuck on an unresponsive connection, the pool stayed in the closing state indefinitely, and every later data-layer call on that instance (loading threads, actions, websocket events) failed with `pool is closing` errors or hung until the app was restarted. A connection error now fails only the query that hit it: the broken connection is discarded and the next query opens a new one. A pool that was closed elsewhere is replaced on the next query, and concurrent queries share a single new pool. At shutdown, closing the connection pool now finishes within 10 seconds (past that, its connections are terminated), and the pool is closed even when closing the storage client fails.
- Image, PDF, audio and video elements that the SQLAlchemy, DynamoDB and Chainlit data layers persist to a storage provider are now stored with `Content-Disposition: inline` (the Chainlit data layer used `attachment` for them; the SQLAlchemy and DynamoDB data layers set no disposition), so opening their storage URL (S3, GCS, Azure) in a browser displays them instead of forcing a download. This only grants `inline` within the script-free allowlist of CVE-2026-110699 under Security: an "image" element whose actual content is not one of those types (for example an uploaded SVG) still gets `attachment`. The PDF viewer's download button still saves the file when it is served from a storage URL on another origin; if it can't fetch the bytes itself (for example the storage origin denies the cross-origin request), it falls back to opening the file in a new tab, or reports the failure if that is blocked too.
- `GCSStorageClient` now stores the `content_disposition` it is given (https://github.com/chainlit-community/chainlit/issues/30). It used to ignore it, so files on Google Cloud Storage never got a `Content-Disposition`.
- `GET /project/thread/{thread_id}/element/{element_id}` no longer fails with an error for some elements. With the SQLAlchemy data layer, it failed for elements that aren't custom elements, such as images and files, and on PostgreSQL also for custom elements. With the built-in Postgres data layer (`ChainlitDataLayer`), it failed for elements stored without `props`.
- With a data layer, clicking New chat or switching chat profile on a thread page could reopen the thread you just left instead of starting an empty chat. This was a regression in 3.1.0rc1; 3.0.0 is not affected (https://github.com/chainlit-community/chainlit/issues/72).

## [3.0.0] - 2026-11-24

### Added

- Preview builds. Every commit on `main` that passes CI is published as a pre-release on [GitHub Releases](https://github.com/chainlit-community/chainlit/releases), versioned `<next version>.dev<N>` (e.g. `3.0.0.dev1234`), with the wheel, the sdist, the `@chainlit/react-client` tarball, `SHA256SUMS` and build provenance attestations. The wheel includes the built frontend, so it installs by URL without Node or pnpm; see [Installation](README.md#installation). Preview builds are not published to PyPI or npm.
- Every pull request gets a downloadable build of the same files as a workflow artifact, with a comment on the pull request explaining how to install it.
- Official versions are published to PyPI as `chainlit-community` and as GitHub releases, with checksums and build provenance attestations. Alphas, betas and release candidates are marked as pre-releases.
- Final releases come with a hand-checked upgrade guide in [`docs/releases/`](https://github.com/chainlit-community/chainlit/tree/main/docs/releases), which is also the first part of the release notes.

### Changed

- **Breaking:** the distribution is renamed to `chainlit-community` on PyPI. The import package and the command are unchanged: you still `import chainlit` and run `chainlit`. To migrate:
  - Uninstall the original distribution first: `pip uninstall chainlit`. Both distributions provide the `chainlit` import package, so when both are installed they overwrite each other's files.
  - Install the new one: `pip install chainlit-community` (`uv add chainlit-community`, `poetry add chainlit-community`).
  - Replace `chainlit` by `chainlit-community` in `requirements.txt`, `pyproject.toml` and lock files, including extras: `chainlit[custom-data]` becomes `chainlit-community[custom-data]`.
  - Third-party packages that depend on `chainlit` still pull in the unmaintained original alongside `chainlit-community`; `pip show chainlit` shows whether it is installed and what requires it.
  - The files are now named `chainlit_community-<version>-py3-none-any.whl` and `chainlit_community-<version>.tar.gz`, for preview builds too. Update any URL or script that refers to `chainlit-<version>...`.
- `@chainlit/react-client` is now version `0.6.0`, the next release of the package, so that its preview builds (`0.6.0-dev.<N>`) sort above the `0.5.0` already on npm.
- **Breaking:** the generation and step types (`cl.ChatGeneration`, `cl.CompletionGeneration`, `cl.GenerationMessage`, ...) and the OpenAI / Mistral AI instrumentation behind `cl.instrument_openai()` / `cl.instrument_mistralai()` now live in Chainlit itself. The `literalai` package is no longer a dependency, and neither are its transitive dependencies (`traceloop-sdk`, `chevron`, the `opentelemetry-instrumentation-*` and OTLP exporter packages, `anthropic`, `grpcio`, `cuid`, `inflection`, `docstring-parser`). Apps that `import literalai` (or any of those packages) themselves must add it to their own dependencies.
- `cl.ChatGeneration` / `cl.CompletionGeneration` are now Chainlit's own classes rather than aliases of the `literalai` ones, so `isinstance()` checks no longer match `literalai` generation objects. Their fields and serialised form are unchanged.
- `literalai_*` keyword arguments (`literalai_tags`, `literalai_metadata`, ...) passed to instrumented OpenAI / Mistral AI calls are still accepted for backward compatibility. This might be removed in a future release, so stop passing them.
- `cl.instrument_mistralai()` now raises `ModuleNotFoundError` instead of a generic `Exception` when `mistralai` is not installed.
- **Breaking:** Chainlit now requires Python `>=3.11.5,<3.14.0` (was `>=3.10,<3.14.0`). Python 3.10 and 3.11.0 to 3.11.4 are no longer supported: `chainlit-community` does not install on those interpreters. Move to Python 3.11.5 or later before upgrading, including in base images and CI matrices.
- `chainlit lint-translations` now exits with status 1 when a translation file in `.chainlit/translations` differs from the packaged `en-US.json` (a missing key, an extra key or a structure mismatch), and prints the number of differences. It used to print them and exit 0. Locale files copied into `.chainlit/translations` by earlier versions lack the new `chat.messages.actions.debug` key, so a CI step that runs the command reports them: add the missing keys to the files you customised, and delete the ones you did not, which are recreated from the packaged files on the next start.
- The debug button's tooltip reads "Debug" instead of "Debug in Literal AI". Its text is the new translation key `chat.messages.actions.debug`, added to every packaged locale.
- Building Chainlit from source requires Node.js 24 or later. Installing the wheel does not need Node.js.
- The package summary shown on PyPI now says that this is the community maintenance fork of Chainlit.

### Fixed

- `cl.instrument_mistralai()` no longer makes streaming calls (`chat.stream`, `fim.stream` and their `_async` variants) fail with `AttributeError` on mistralai 1.x releases that return `EventStream` objects.
- `cl.instrument_openai()` no longer fails on responses without `usage` (some OpenAI-compatible servers omit it).
- Resuming a thread no longer crashes on elements with Base64 (`bytes`) content: `Element.from_dict` keeps `bytes` content as bytes instead of its string representation.
- With the built-in data layer, an element stored without a `url`, `mime` or `objectKey` comes back with `None` in that field instead of the string `"None"`.
- A storage provider that fails to return a read URL for one element no longer aborts the whole thread resume, with the built-in and the DynamoDB data layers; a warning is logged instead. A message step that cannot be restored is skipped with a warning, and if the resume still fails the user sees "Failed to load conversation history."
- `@chainlit/react-client`: on thread resume, elements with a `chainlitKey` but no `url` get their URL resolved, as elements received during a session already did, and `null` entries in the thread's elements are ignored.
- The per-session chat context is removed with the session after a disconnect instead of staying in memory for the lifetime of the server. A failing `@cl.on_chat_end` callback, or a failure persisting the session, no longer skips the rest of the disconnect cleanup.
- The chat profile selector and the message feedback buttons no longer crash with "Rendered fewer hooks than expected" when the number of chat profiles or the feedback setting changes between renders.
- A `config.toml` whose `[meta]` section has no `generated_by` key now gives the intended "config file is outdated" error instead of a `TypeError`.
- When `CHAINLIT_ROOT_PATH` is set, the auth cookies are set and cleared with that path. Its value used to be looked up as the name of another environment variable, so the path was always `/` and stale cookie chunks were not removed on logout or token refresh. `CHAINLIT_AUTH_COOKIE_PATH` now applies when the auth cookie is set, not only when it is cleared. Where this moves the cookie away from `/`, auth cookies that an earlier version set at `/` are removed when the user logs in or out, so logging out also ends a session started before the upgrade.
- Resuming a conversation with many messages no longer freezes the server: rebuilding the history blocked every other request and websocket for 1–2 ms per stored message. Creating a message no longer blocks the server briefly either. Messages sent back to back can now share the same millisecond, so a custom data layer that stores timestamps at millisecond precision should add a tiebreaker when it orders steps.

### Removed

- **Breaking:** removed the LiteralAI data layer (`chainlit.data.literalai`, `LITERAL_API_KEY` / `LITERAL_API_URL` / `LITERAL_SERVER`). The service shut down on 2025-10-31. Migrate to the built-in data layer via `DATABASE_URL` or a custom `@cl.data_layer`.

### Security

- **Breaking:** fix a path traversal through the Socket.IO session id (CVE-2026-86099, GHSA-5q2m-cqhf-xw26). Connections whose `sessionId` is missing or does not match `[A-Za-z0-9_-]{1,128}` are now refused with `invalid session id`. The id was used unvalidated as a directory name under the session files directory, so a client could make the server write uploaded files into, or recursively delete, a directory outside it, or share another session's files directory. `@chainlit/react-client`, used by the bundled frontend and the copilot, sends UUIDs and is not affected; custom clients must send ids that match the pattern, for example a UUID.
- **Breaking:** raised the minimum versions of runtime dependencies to releases that clear the known advisories against the previous minimums: `fastapi>=0.133.0` (was `>=0.116.1`), `starlette>=1.3.1` (was `>=0.47.2`), `python-socketio>=5.16.2` (was `>=5.11.0`), `mcp>=1.30.0` (was `>=1.28.1`), `python-dotenv>=1.2.2` (was `>=1.0.0`), `python-multipart>=0.0.31` (was `>=0.0.30`) and `pyjwt>=2.15.0` (was `>=2.13.0`). Upper bounds are unchanged. Environments that pin one of these below the new minimum can no longer install Chainlit; `starlette` moves from 0.x to 1.x, so apps that use FastAPI or Starlette directly should read their release notes. Python 3.11.0 to 3.11.4 are dropped for the same reason: the patched `soupsieve` requires 3.11.5.
- The OAuth state is compared with the state cookie in constant time, and a callback without a state cookie is rejected.

## [2.12.0] - 2026-08-25

### Security Advisory

**IMPORTANT — this release contains breaking changes. Action is required if you
use MCP.**

- This release fixes a **critical command injection** (CVE-2026-45018,
  SPL-2026-001, CVSS v3.1 9.8) and a **high-severity SSRF** (CVE-2026-45019,
  SPL-2026-002, CVSS v3.1 7.2) in the `/mcp` endpoint. Both are exploitable by an
  unauthenticated attacker whenever `features.mcp.enabled = true`. All versions
  from v2.4.0rc0 through v2.11.x are affected; MCP has been disabled by default
  since v2.7.0.
- **The fix cannot be applied without config changes.** Legacy MCP config keys now
  abort startup instead of being ignored, and the `@chainlit/react-client`
  connection API changed. Before upgrading, follow the
  [MCP config migration guide](#migration-guide-mcp-config) and the
  [`@chainlit/react-client` migration guide](#migration-guide-chainlitreact-client)
  at the end of this section.
- **If you cannot upgrade immediately**, set `features.mcp.enabled = false` (the
  default). This fully prevents exploitation of both vulnerabilities.
- Full technical detail, impact analysis and additional mitigations:
  [`docs/security-advisory-2026-mcp.md`](docs/security-advisory-2026-mcp.md).

Both vulnerabilities were reported by **Vipin** and **Stephen** at **SPL Security**
(security@spl.team) under coordinated disclosure, with working proof-of-concept
exploits for each. We thank them for a thorough and responsibly disclosed report.

### Security

- Fix critical command injection (CVE-2026-45018, SPL-2026-001) and SSRF
  (CVE-2026-45019, SPL-2026-002) in the `/mcp` endpoint — stdio MCP servers are now
  defined server-side and the client supplies only a name; see the migration guides
  below and [`docs/security-advisory-2026-mcp.md`](docs/security-advisory-2026-mcp.md)
- Filter `Cookie`, `Host`, `Forwarded`, `X-Forwarded-*`, `X-Real-IP`, `Via`,
  `Proxy-Authorization` and the method/URL override headers from user-provided
  MCP connections
- Stop disclosing the `user_servers` allowlist and server details through
  `/project/settings`
- Reject MCP URLs containing `.`/`..` segments, encoded separators,
  double-encoded sequences, backslashes or non-ASCII characters
- Raise backend minimum versions for `mcp`, `pydantic`, `pydantic-settings`,
  `pyjwt` and `python-multipart`, and pin more than thirty vulnerable JS
  dependencies — including `lodash`, `postcss`, `micromatch`, `form-data`,
  `undici`, `ws` and `rollup` — to patched ranges across all four workspaces
- Upgrade `react-router-dom` to 6.30.6, clearing an open-redirect to XSS
  advisory that covered every previously shipped 6.30.x
- Upgrade `socket.io-client` to 4.8.3 in the published `@chainlit/react-client`,
  moving its `engine.io-client`/`ws` chain onto patched versions — the one
  dependency change here that reaches downstream npm consumers

### Added

- Add a localized tooltip to the settings icon
- Add `SECURITY.md` with a responsible disclosure policy
- Support single-tenant Azure Bot registrations for Teams via `TEAMS_APP_TENANT_ID`

### Fixed

- Bound the MCP connect handshake so a blocked destination fails fast instead of
  hanging and leaking its connection task
- Keep the existing MCP session until a reconnect has succeeded, so a failed
  reconnect no longer drops a working connection
- Serialise concurrent reconnects to the same MCP server name to avoid leaking a
  live connection
- Report the underlying cause of an MCP connect failure instead of an empty error
- Drop malformed stored MCP entries instead of letting them break the chat page
- Resolve MCP servers declared in a chat profile's `config_overrides` instead of
  returning a 500 from `/project/settings`
- Redirect OAuth login failures to the login page with a friendly error instead
  of raw JSON or a bare 500
- Render file elements with a `null` mime instead of crashing the thread view
- Reconstruct uploaded PDFs as `Pdf` elements in `Element.from_dict`
- Handle a missing `userEnv` payload on WebSocket connect
- Validate `DatePicker` mode and `min_date`/`max_date` bounds
- Scope cache entries by function identity so same-named callables no longer
  return each other's values
- Degrade emoji markers in `lint-translations` instead of raising
  `UnicodeEncodeError` on legacy consoles
- Expose the OAuth2 model on `OAuth2PasswordBearerWithCookie` so OpenAPI
  generation no longer raises
- Resolve the transparent Copilot UI in light mode

### Changed

- **[breaking]**: Legacy MCP config keys (`[features.mcp.sse]`,
  `[features.mcp.stdio]`, `[features.mcp.streamable-http]`,
  `allowed_executables`) abort startup when MCP is enabled instead of being
  silently ignored; they are replaced by a unified `[[features.mcp.servers]]`
  array and an optional `[features.mcp.user_servers]` section
- **[breaking]**: stdio MCP servers must be declared in
  `[[features.mcp.servers]]` with `type = "stdio"` and a `command` — a
  client-supplied `fullCommand` is rejected, and inline `KEY=value` assignments
  must move to an `env` mapping on the server entry
- **[breaking]**: `type` is now required on every `[[features.mcp.servers]]`
  entry — `StdioMcpServer`, `SseMcpServer` and `StreamableHttpMcpServer` no
  longer default it, so servers constructed in Python must pass it explicitly
- **[breaking]**: User-provided SSE/HTTP connections require an explicit
  `[features.mcp.user_servers] enabled = true` and a non-empty `allowed_urls`,
  where they were previously enabled by default
- **[breaking]**: MCP connections no longer follow HTTP redirects, for
  developer-configured servers as well as user-provided ones — configure the
  final `https://` URL directly
- **[breaking]**: User-provided MCP connections are re-checked against their
  allowlist entry on every request rather than only the first
- **[breaking]**: Duplicate, empty and colliding MCP server names are rejected
  instead of loading silently
- **[breaking]**: `/mcp` returns `isUserProvided` instead of `url`/`headers` for
  developer-configured (named) servers
- **[breaking]**: `@chainlit/react-client` 0.5.0 removes `connectStdioMCP()`,
  `connectSseMCP()` and `connectStreamableHttpMCP()` — use `connectMcp()` for
  named servers and `connectUserMcp()` for user-provided ones
- Declare `pydantic>=2.11.0` explicitly, narrowing the installable range from
  `>=2.7.2`; this was already required transitively by `mcp>=1.28.1`, so no
  install that resolves today stops resolving
- Drop the unused `audioop-lts` core dependency

### Migration guide (MCP config)

Required to upgrade: the legacy keys below now abort startup. Background and
rationale for each change are in
[`docs/security-advisory-2026-mcp.md`](docs/security-advisory-2026-mcp.md)
(CVE-2026-45018 / SPL-2026-001, CVE-2026-45019 / SPL-2026-002).

**Before (v2.11.x):**

```toml
[features.mcp]
enabled = true

[features.mcp.stdio]
enabled = true
allowed_executables = ["npx", "uvx"]

[features.mcp.sse]
enabled = true
allowed_urls = ["https://mcp.example.com"]
```

**After (v2.12.0):**

```toml
[features.mcp]
enabled = true

# Developer-configured servers (replaces allowed_executables / allowed_urls)
[[features.mcp.servers]]
name = "github"
type = "stdio"
command = "npx -y @modelcontextprotocol/server-github"

[[features.mcp.servers]]
name = "my-sse"
type = "sse"
url = "https://mcp.example.com/sse"

# Optional: allow end-users to connect their own SSE/HTTP servers
[features.mcp.user_servers]
enabled = true
allowed_urls = ["https://mcp.example.com"]
```

**Additional notes:**

- If your config still has a `[features.mcp.sse]`, `[features.mcp.stdio]`, or
  `[features.mcp.streamable-http]` table, or an `allowed_executables` key, the
  app will refuse to start. Migrate to `[[features.mcp.servers]]` /
  `[features.mcp.user_servers]` as shown above before upgrading.
- MCP connections no longer follow HTTP redirects. If an `allowed_urls` entry
  (or a `[[features.mcp.servers]]` `url`) relies on an `http` → `https` upgrade
  redirect, update it to the final `https://` URL directly.
- URLs must not contain `.`/`..` path segments, encoded separators (`%2e`,
  `%2f`, `%5c`), double-encoded sequences (`%25`), backslashes, or non-ASCII
  characters — these are rejected during validation.
- A `[features.mcp.user_servers]` connection's `name` cannot match (case-
  insensitively, ignoring surrounding whitespace) the `name` of any server
  defined in `[[features.mcp.servers]]`.

### Migration guide (`@chainlit/react-client`)

The client-side MCP connection API changed to match the config split above:
named (developer-configured) servers are connected by name, and only
user-provided SSE/HTTP servers still take a URL from the browser. The reason a
client-supplied command can no longer exist is set out in
[`docs/security-advisory-2026-mcp.md`](docs/security-advisory-2026-mcp.md).

**API changes:**

| Before (v2.11.x)                                           | After (v2.12.0)                                                            |
| ---------------------------------------------------------- | -------------------------------------------------------------------------- |
| `connectStdioMCP(sessionId, name, fullCommand)`            | Removed, no replacement — see below                                        |
| `connectSseMCP(sessionId, name, url, headers?)`            | `connectUserMcp(sessionId, name, 'sse', url, headers?)`                    |
| `connectStreamableHttpMCP(sessionId, name, url, headers?)` | `connectUserMcp(sessionId, name, 'streamable-http', url, headers?)`        |
| _(n/a)_                                                    | `connectMcp(sessionId, name)` — connects any named server (stdio/sse/http) |

`connectStdioMCP` is removed with no replacement: accepting a client-supplied
command was SPL-2026-001. Declare stdio servers in
`[[features.mcp.servers]]` on the server and connect to them by name with
`connectMcp(sessionId, name)` — the same call now used for any named server,
regardless of its transport.

**`IMcp` type changes** (`libs/react-client/src/types/mcp.ts`):

- `clientType` is now optional and narrowed to `'sse' | 'streamable-http'`
  (previously required and included `'stdio'`).
- `type?: 'stdio' | 'sse' | 'streamable-http'` was added — set on named
  (developer-configured) servers.
- `command` was removed — the client never sees a command string anymore.
- `isUserProvided?: boolean` was added to explicitly mark a server connected
  via the user-provided flow. Do not infer this from the presence of `url`
  or `clientType`; check `isUserProvided` directly.

**`IChainlitConfig.features.mcp` shape changes**
(`libs/react-client/src/types/config.ts`): the per-transport
`sse` / `streamable_http` / `stdio` feature-flag objects are replaced by
`servers?: Array<{ name: string; type: 'stdio' | 'sse' | 'streamable-http' }>`
(the list of named servers the client may `connectMcp` by name) and
`user_servers?: { enabled?: boolean }` (whether the user-provided SSE/HTTP
flow is available at all). This mirrors the `McpFeature` change in
`backend/chainlit/config.py`.

---

## [2.11.1] - 2026-04-22

### Added

- Pass `chat_profile` to `set_starter_categories` callback so starters can vary by profile

### Fixed

- Guard `on_chat_start` against duplicate dispatch on WebSocket reconnect
- Check `langchain-core` version instead of `langchain` for callback compatibility
- Resolve base locale codes to regional translation files (e.g. `da` → `da-DK`)

### Changed

- Refactor dev scripts for streamlined local development
- Upgrade Prettier and Ruff and auto-format missed files

## [2.11.0] - 2026-04-07

### Added

- Add copilot sidebar mode with drag-to-resize and persisted display preferences
- Add `polars.DataFrame` support for `Dataframe` elements
- Replace the iframe PDF preview with an improved built-in PDF viewer
- Allow `Step` messages to use Lucide icons instead of the default avatar
- Make the stop icon and loading cursor customizable via CSS variables
- Add Portuguese (`pt-PT`) translations
- Make Azure AD OAuth scopes configurable via environment variables
- Add `ChatSettings.refresh()` so `on_settings_edit` can refresh widgets without committing session settings

### Fixed

- Sort thread history month categories by actual date and locale
- Clear pending attachments when switching chat profiles
- Handle Slack workflow and bot `app_mention` events correctly
- Show error toasts when Streamable HTTP MCP connections fail
- Harden MCP cleanup to avoid cross-task cancel-scope errors during connect, disconnect, and reconnect
- Respect disabled state for date picker, multiselect, tags, and radio chat settings widgets
- Restore chat settings values and schema correctly after live edits, reset, or cancel
- Send slash-command input on Enter when no registered command matches
- Preserve live favorite message state and fix accordion closing behavior
- Respect explicit Plotly figure heights in rendered elements
- Make `send_toast()` asynchronous and improve LangChain 1.x cache compatibility
- Prevent thread metadata `NULL` violations while preserving metadata merges in built-in data layers
- Treat an empty `custom_fonts` array as removing default fonts
- Use the correct logging format specifier during OAuth state validation

### Changed

- Widen dependency compatibility for OpenAI 2.x, LangChain 1.x, Transformers 5.x, Plotly 6.x, and related packages
- Upgrade repo linting to ESLint 10 and make `pdfjs-dist` an explicit frontend dependency

## [2.10.1] - 2026-03-27

### Fixed

- Security vulnerability in Chainlit: validate WebSocket session restore against the authenticated user

### Changed

- Move npm library publishing to OIDC Trusted Publishing

## [2.10.0] - 2026-03-05

### Added

- Add starter categories for grouped starters
- Always show the favorite messages button with an empty state
- Add option to disable rendering markdown in user messages
- Allow easy deletion of favorites
- Make state cookie lifetime configurable via env var
- Add Arabic translation
- Add Danish translation
- Add settings change listener
- Add image preview
- Add selected option for command pre-selection
- Add `auto_collapse` parameter to `Step`
- Add `/health` endpoint for container orchestration
- Add `hidden` option for `default_sidebar_state`
- Make avatar size configurable via `config.toml`

### Fixed

- Reorder chat history sidebar after messages in existing chats
- Use login error detail for credential failures
- Convert UUID fields to strings in feedback extraction
- Preserve thread metadata when updated without metadata
- Reset audio UI when microphone permission is denied
- Fix sidebar inset overflow causing horizontal scroll
- Prevent empty strings from overwriting step content on upsert
- Use correct URL scheme when SSL is configured

## [2.9.6] - 2026-01-20

### Added

- Allow skip new chat creation
- Add data picker input widget
- Toggle chat settings in sidebar instead of composer

### Fixed

- Fix: Starters now correctly use the selected/default mode if configured

## [2.9.5] - 2026-01-08

### Added

- Add favorite messages (prompt templates)

### Fixed

- Fix: Starters now correctly use the selected/default mode if configured

## [2.9.4] - 2025-12-24

### Added

- Add an icon for shared thread
- New option to allow disabling auto scroll of assistant messages
- Add modes: you may allow users to select an LLM model, a mode (for example, planning), allow to enable reasoning etc.
  - Breaking change: you need to run `ALTER TABLE steps ADD COLUMN IF NOT EXISTS modes JSONB;` for migration

### Fixed

- Fix tiny avatar for long messages
- Security vulnerability in Chainlit: added missed sanitization to custom elements update endpoint

### Changed

- Bumped watchfiles version

## [2.9.3] - 2025-12-04

### Added

- Add tests for oauth providers and messages
- Merge metadata in chainlit data layer
- Add native video support in markdown rendering
- Optimize chat message rendering
- Add language configuration option to config.toml
- Upgrade langchain imports for v1 compatibility
- Improve icon name formatting issues

### Fixed

- Fixed page blinking issue with header_auth
- Set environ when restoring websocket session
- Move hello.py to avoid import issues
- Fix issue showing thread sharing when disabled
- Disable Chainlit from setting logging globally

## [2.9.2] - 2025-11-22

### Added

- Add tests for socket, chat context, cache, translations & oauth providers

### Fixed

- Fix copilot breaking change introduced in 2.8.5

## [2.9.1] - 2025-11-20

### Added

- Add support for tabs in chat settings
- Support markdown in watermark
- Add italian translation to translations folder
- Add query param prefill for chat
- Add tests for utils, markdown, sidebar, chat settings, mcp, input widget, langchain, elements, steps, and actions

## [2.9.0] - 2025-11-06

### Added

- Add better support for Multi-Agent implementations
  - Nested steps are now step.input -> child step -> step.output
  - Improved formatting and styling of Tasklist

## [2.8.5] - 2025-11-07

### Added

- Add display_name to ChatProfile
- Add slack reaction event callback
- Add raw response from OAuth providers

### Fixed

- Security vulnerability in Chainlint: added missed ACL check for session initialization

### Changed

- Remove FastAPI version restrictions

## [2.8.4] - 2025-10-29

### Added

- Add support for GitHub Enterprise OAuth provider
- Explicit disable on input widgets

### Fixed

- Tasklist tasks are now properly reconnected to their steps/messages
- ci: fix pnpm publish checks
- fix: missing / in url with base path when connecting Streamable HTTP MCP
- fix - persist custom_elements to data layer without cloud storage
- fix: propagate IME composition events in AutoResizeTextarea
- fix: confirm when enter
- Fix(translation): correct French translation of chat watermark
- fix(ui): add fallback logo if custom logo is missing

## [2.8.3] - 2025-10-06

### Added

- Support for the `target` attribute in header links, which can be configured through the configuration options

### Changed

- `@chainlit/react-client` automatic publishing

## [2.8.2] - 2025-10-01

### Changed

- Remove autofocus in mobile message composer
- Improve error handling in sqlalchemy data layer `get_read_url()`

### Fixed

- Fix voice hotkey (P) triggering when typing in chat input
- Properly finalize data layers
- Fix `on_chat_start` not always firing

## [2.8.1] - 2025-09-24

### Added

- Add German and Korean translations
- Add support for custom_meta_url in config.toml

### Changed

- `cl.on_thread_share_view` will allow shared thread viewing if it returns `True` to enable custom/admin viewing.

### Fixed

- Removed redundant message sending in Slack when images are present.
- Generate signed url when loading elements using SQLAlchemy data layer.

## [2.8.0] - 2025-09-12

### Added

- Add ability to share threads. See documentation for how to enable it.
  - https://docs.chainlit.io/api-reference/lifecycle-hooks/on-shared-thread-view
- Add new chat settings: multi-select, radio-group, and checkbox
- Add optional language parameter to set_starters
- Add neutral Spanish translation
- Allow sending commands from custom elements

### Changed

- Reordered message composer elements

### Fixed

- Default to plaintext code blocks for unsupported languages like CSV
- Sort threads by updated_at field
- Replace hardcoded strings with translation keys
- GCP storage provider dependency is now optional
- CI/CD fixes
- Fixed issues with hot-reloading in dev mode (`-w` flag)
- Take overridden config into account in audio handlers

## [2.7.2] - 2025-08-26

### Added

- Added LiteralAI data layer deprecation warning
- Added context to `@cl.on_feedback` callback
- Added Traditional Chinese (Taiwan) translations
- Added configurable user_env persistence to database
  - New `persist_user_env` and `mask_user_env` field in `config.toml`
- Added new command translations to all languages
- Added CODEOWNERS

### Fixed

- Improved dynamic config overrides for chat profiles
- Import GCSStorageClient only when needed to avoid requiring optional dependencies
- Updated CONTRIBUTING.md for `uv` usage

## [2.7.1.1] - 2025-08-21

- Fix publishing to include frontend and copilot folders

## [2.7.1] - 2025-08-20

- Fix publishing to work with uv

## [2.7.0] - 2025-08-20

### Added

- New ChatGPT-style command selection and improve message input handling
- Added the ability to override certain config.toml settings for Chat Profiles, so some profiles can have MCP and some can't for example. [Documentation Updated](https://docs.chainlit.io/api-reference/chat-profiles#dynamic-configuration).
  - You must now explicity enable audio and MCP as these are no longer inferred by the presence of `on_audio_start` or `on_mcp_connect` callbacks
  - Delete your `config.toml`, run `chainlit init`, and update your settings
- Added copilot setup instructions for GitHub Copilot SWE Agent
- Added Slack socket mode support
- AskFileButton can now upload file with proper checking and it's own limits
- Added content-disposition metadata to azure blob uploads to persist download file name
- Migrated from poetry to uv

### Fixed

- Changed thread sorting to use updated time instead of creation time
- Add missing headers when connecting Streamable HTTP MCP
- Remove undocumented `CHAINLIT_CUSTOM_AUTH` environment variable used in Copilot

## [2.6.9] - 2025-08-14

### Added

- Add GitHub Copilot instructions for automated PRs
- (Slack) Add threadId for user feedback
- (Copilot) Add new optional opened property has been added to the widget config

### Fixed

- Fix blinking cursor indicator
- (Copilot) Rename copilot inner div id `chainlit-copilot` to `chainlit-copilot-chat` due to naming conflict with the outer div
- Disable gzip for websocket-relaed http endpoint (Safari compatibility)
- Prevent constant refresh on the login screen when using custom authenication
- Fix MCP type hints

## [2.6.8] - 2025-08-08

### Other

- Reverted PR with newline preservation in messages due to incorrect rendering in child components like lists

## [2.6.7] - 2025-08-07

### Fixed

- Formatting when pasting HTML code and newlines in received messages

## [2.6.6] - 2025-08-05

### Added

- Add support for emoji reaction on message received in Slack
- Add Greek translation
- Copy both plain text and rich text to clipboard, if available (rich text pasting to editors like Word)
- Rename `CHAINLIT_COOKIE_PATH` to `CHAINLIT_AUTH_COOKIE_PATH` and now espect CHAINLIT_ROOT_PATH
- Add language parameter to Copilot widget configuration

### Fixed

- Prevent HTML code in user message to be rendered as HTML instead of displaying as code
- Properly parse `user_env` when `config.project.user_env` is empty

## [2.6.5] - 2025-08-02

### Fixed

- Properly escape HTML on paste
- Enable gzip compression for frontend
- Address security vulnerabilities in dependencies by upgrading them to the closest safe versions
- CI e2e tests and pnpm cache issues

## [2.6.4] - 2025-08-01

### Added

- Add streamable HTTP MCP support
- Improve e2e test stability and performance
- Add configuration for expanded copilot mode
- Add French translation

### Fixed

- Fix inputs/outputs for langchain callbacks
- Fix blinking indicator for in-progress steps
- Avoid unnecessary logo fetching when supplied in config.toml

### Other

- Bump dependencies

## [2.6.3] - 2025-07-25

### Added

- Ability to send empty commands
- Wider element view in copilot and improved styling
- Support signed urls for elements using dynamoDB persistence
- Support additional connection arguments in SQLAlchemy data layer
- Added `CHAINLIT_COOKIE_PATH` environment variable to set the cookie path

### Fixed

- Message inputs formatting
- Language pattern to allow `tzm-Latn-DZ`
- Properly encode parentheses in markdown links
- Fix chainlit data layer metadata upserts
- Improve database connection handling
- Fixed cookie path
- Improve lanchain callbacks

### Other

- Improve robustness of E2E tests
- Removed watermark "Built with Chainlit"

## [2.6.2] - 2025-07-16

Technical release due to missed `frontend` and `copilot` folders in previous one.

## [2.6.1] - 2025-07-15

### Added

- New `on_feedback` callback
- Relaxed restriction on number of starters (now more than 4 can be displayed)

### Fixed

- Command persistence when `"button": True` is missing from command definition
- `openai` and `mistralai` sub-modules fail due to incorrect `timestamp_utc` import
- Temporarily reverted fix caused the following issues with Chainlit data layer:
  - `null value in column "metadata" of relation "Thread"`
  - `syntax error at or near ";"`
- Google Cloud Storage private bucket support in Chainlit data layer
- Portals (popups, dialogs, etc.) now render correctly inside Copilot's shadow DOM

### Other

- Removed telemetry
- Updated versions for Node.js, Poetry, and pnpm; added Corepack support

## [2.6.0] - 2025-07-01

### Added

- Add commands to starters
- Collapse command buttons to icons for small screens
- Add timegated custom elements
- Added ADC support for google cloud storage adapter
- Added scope as env variable (`OAUTH_COGNITO_SCOPE`) to Cognito auth provider
- Add MarkdownAlert Style Switcher. Control via `alert_style` in `config.toml`.
- Allow custom s3 endpoint for the official data layer
- Added container prop to dialog portal in Copilot shadow DOM
- Bump dependencies
- Add python 3.13 support

### Fixed

- Fix chat input double-spacing issue
- Resolve python deprecation warning for utc_now() and logger.warn
- Fixed an issue where the portal for the ChatProfiles selector was being rendered outside the Copilot shadow DOM
- Add mime type to element emitter
- Handle float/Decimal conversion for DynamoDB persistence
- Fix cancel button in Chat settings
- Only update thread metadata when not empty

### Breaking

- **LiteralAI** is being sunset and will be removed in one of the next releases. Please migrate to the official data layer instead.
- Telemetry is now opt-in by default and will be removed in the next release.

## [2.5.5] - 2025-04-14

### Added

- Avatars now support `.` in their name (will be replaced with `_`).
- Typed session accessors for user session
- Allow set attributes for the tags of the custom_js or custom_css
- Hovering a past chat in the sidebar will display the full title of the chat in a tooltip
- The `X-Chainlit-Session-id` header is now automatically set to facilitate sticky sessions with websockets
- `cl.ErrorMessage` now have a different avatar
- The copy button is now only displayed on the final message of a run, like feedback buttons
- CopilotFunction is now usable in custom JS
- Header link now have an optional `display_name` to display text next to the icon
- The default .env file loaded by chainlit is now configurable with `CHAINLIT_ENV_FILE`

### Changed

- **[breaking]**: `http_referer`, `http_cookie` and `languages` are no longer directly available in the session object. Instead, `environ` is available containing all of those plus other HTTP headers
- The scroll to the bottom animation is now smooth

## [2.4.400] - 2025-03-29

### Added

- `@cl.on_app_startup` and `@cl.on_app_shutdown`
- Configuration option for chat history default open state
- Configuration option for login page background image and filter
- Most commonly customized ui elements now have specific IDs

### Fixed

- App should no longer flicker on load
- Attachments icons for microsoft files should now correctly display
- Pasting should no longer be duplicated

## [2.4.302] - 2025-03-26

### Added

- Add thinking token support to langchain callback handler

### Fixed

- Pasting issues in the chat input
- Rename nl-NL.json to nl.json

## [2.4.301] - 2025-03-24

### Fixed

- Mcp button should not be displayed if `@on_mcp_connect` is not defined

## [2.4.3] - 2025-03-23

### Added

- Canvas mode for the element side bar if title == `canvas`
- Allow list for MCP stdio commands
- `key` parameter to `ElementSidebar.set_elements` method

### Fixed

- Literal AI should now correctly store custom elements props
- Element should correctly load from azure storage
- Plotly elements should now take full width

## [2.4.2] - 2025-03-19

### Added

- Hide commands button if all commands are specified as button.

### Fixed

- Chat profiles tooltip should no longer freeze is hover rapidly

## [2.4.1] - 2025-03-13

### Added

- The user message auto scroll behavior is now a feature `config.features.user_message_autoscroll`
- Stdio MCP commands now support environment variables

### Fixed

- Submounting a Chainlit app to a FastAPI app with a root path should now work

## [2.4.0] - 2025-03-11

### Changed

- Chainlit now requires python `>=3.10`

### Added

- MCP support through `@cl.on_mcp_connect` and `@cl.on_mcp_disconnect`

### Fixed

- Pasting text/images into Chainlit Copilot should now work
- OAuth redirection should work when submounting Chainlit with root path `/`
- Successive AskUser messages should no longer collide

### Removed

- Outdated Haystack integration

## [2.3.0] - 2025-03-09

### Added

- New user messages are now placed/scrolled to the top of the chat to enhance readability
- Commands have a new optional boolean field `button` to turn them into buttons
- Custom elements have access to a new API `sendUserMessage`

### Fixed

- Chainlit app using a custom root path should now work correctly when running in docker containers
- Chat history time groups should now be sorted properly

## [2.2.1] - 2025-02-14

### Added

- `default_open` parameter to the step decorator/class

### Fixed

- Input should not replace <,>,&
- Starters should be disabled if no ws connection
- Prevent orphaned thread record when deleting active conversation

## [2.2.0] - 2025-02-08

### Added

- You can now add custom buttons in the header

### Fixed

- Step open/close is now animated
- prevent unstyled flash when streaming code blocks
- Docking/undocking scroll while streaming show now work better

## [2.1.2] - 2025-02-05

### Fixed

- The default loader should now be displayed if the chat is running and no response is yet sent
- Pasting HTML in the chat input show now work
- React warnings and accessibility issues
- Command filtering now works with `includes` instead of `startWith`
- The submit button should be disabled in the chat input is empty

## [2.1.1] - 2025-02-03

### Fixed

- Reintroduce including URL location after UI refactor
- Ensure SAS token start time is set to UTC
- Prevent showing 0's on resumed thread if AskAction/File was used
- Remove 22px element ref height
- Update Microsoft OAuth offline_access scope to be fully qualified with the prefix

## [2.1.0] - 2025-01-30

### Added

- You can now send toasts with `cl.context.emitter.send_toast`
- Markdown now supports alerts
- Theme options are now translatable
- Copilot can now load custom css

### Fixed

- Mounting Chainlit as a sub app should no longer break the parent's app endpoints
- Pasting text in the chat input should now remove extra formatting and preserve new lines

## [2.0.603] - 2025-01-28

### Added

- Data layer initialization to the telemetry

### Fixed

- Gap between the word `Used` and tool name in step name

## [2.0.602] - 2025-01-27

### Fixed

- Chat input should now auto focus
- When unfolding a step, the `Output` title should only show if there is an input to display

## [2.0.601] - 2025-01-25

### Fixed

- Element sidebar should take full height

## [2.0.6] - 2025-01-24

### Added

- The element sidebar is now controllable from the python code

### Fixed

- The auth cookie no longer has a maximal size
- Pasting text in the chat input should now work
- Long text in AskAction buttons are now gracefully displayed
- Server connection error translation path

## [2.0.5] - 2025-01-21

### Added

- Chat GPT like commands
- Translation options. The translation schema has been simplified

### Fixed

- Warnings around file upload mime types
- `uvicorn` and `packaging` version requirement have been relaxed

## [2.0.4] - 2025-01-17

### Added

- Overhaul element reference link styling
- Japanese translations
- Improved Chinese translations
- Translations for feedback buttons

### Fixed

- Cookie max age should now correctly use the config `user_session_timeout` field
- Thread grouping in the chat history should now correctly handle timezones
- File from `AskFileMessage` should now share ID with the data layer
- Data layer boolean casting issues
- Chat settings modal scrolling issue

## [2.0.3] - 2025-01-14

### Added

- `CustomElement.update()` to update a custom element props server side
- Translation for the copy button

### Fixed

- The official data layer should not overwrite elements anymore
- A bug where resuming a thread would not load the thread
- Prevent authentication before the app is fully loaded
- Installing Chainlit from github should work again
- `tool` steps should count as a thread start

## [2.0.2] - 2025-01-10

### Added

- `http_cookie` is now available in the user session and websocket session

### Fixed

- Chat profile description on the welcome screen now supports custom html and latex
- Thread history batch size has been increased to 35 to ensure scroll on a taller screens
- Chat settings modal should now scroll if too tall
- Errors in thread resume (like thread not found) now properly redirects to the the home page
- Elements like Dataframe, Plotly or text should now load correctly from cloud storages
- AskFileMessage is now usable even if spontaneous uploads are disabled
- Remove element objects from cloud storage on thread removal (Official & SQLAlchemy data layers)
- Fix custom element `props` storage for SQL Alchemy data layer

## [2.0.1] - 2025-01-09

### Added

- `window.toggleChainlitCopilot()` to toggle the copilot

### Fixed

- Chat profiles icon and description should now be displayed on the welcome screen
- Action should be able to trigger the first interaction
- Raw code blocks should now be displayed correctly
- TextInput for chat settings should now work
- Upload attachement button should not be displayed when upload is disabled
- Removed unused numpy dependency

## [2.0.0] - 2025-01-06

The Chainlit UI (including the copilot) has been completely re-written with Shadcn/Tailwind. This brings several advantages:

1. The codebase is simpler and more contribution friendly.
2. It enabled the new custom element feature.
3. The theme customisation is more powerful.

### Added

- Custom Elements (code your own elements)
- `Cmd+k` thread search
- Thread rename
- Official PostGres open source data layer
- New `@data_layer` decorator for configuring custom data layers declaratively

### Changed

- Authentication is now based on cookies. Cross Origins are disallowed unless added in `allow_origins` in the `config.toml` file
- No longer need to click on `resume` to resume a thread
- **[breaking]**: Theme customisation is now handled in `public/theme.json` instead of `config.toml`.
- **[breaking]**: Changed fields on the `Action` class:
  - The `value` field has replaced with `payload` which accepts a Python dict
  - The `description` field has been renamed `tooltip`
  - The field `icon` has been added
  - The `collapsed` field has been removed.
- **[breaking]**: Completely revamped audio implementation (#1401, #1410):
  - Replaced `AudioChunk` with `InputAudioChunk` and `OutputAudioChunk`
  - Changed default audio sampling rate from 44100 to 24000
  - Removed several audio configuration options (`min_decibels`, `initial_silence_timeout`, `silence_timeout`, `chunk_duration`, `max_duration`)

### Fixed

- Autoscaling of Chainlit app behind a load balancer should now work. Don't forget to enable sticky sessions

## [2.1.dev0] - 2024-11-14

Pre-release: developer preview.

### Added

- New `@data_layer` decorator for configuring custom data layers declaratively
- Unit tests for `get_data_layer()` and `@data_layer` functionality

### Changed

- Data layer configuration system now prioritizes `@data_layer` decorator over environment variables
- Data layer initialization is now more explicit and testable through the decorator pattern
- Updated example code in `/cypress/e2e/custom_data_layer` and `/cypress/e2e/data_layer` to use the new decorator

### Developer Experience

- Improved test infrastructure with new fixtures for data layer mocking
- Added comprehensive tests for data layer configuration scenarios

## [1.3.2] - 2024-11-08

### Security Advisory

**IMPORTANT**:

- This release drops support for FastAPI versions before 0.115.3 and Starlette versions before 0.41.2 due to a severe security vulnerability (CVE-2024-47874). We strongly encourage all downstream dependencies to upgrade as well.
- This release still contains a known security vulnerability in the element feature that could allow unauthorized file access. We strongly recommend against using elements in production environments until a comprehensive fix is implemented in an upcoming release.

### Security

- **[breaking]** Updated dependencies to address critical issues (#1493):
  - Upgraded fastapi to 0.115.3 to address CVE-2024-47874 in Starlette
  - Upgraded starlette to 0.41.2 (required for security fix)
  - Upgraded werkzeug to 3.0.6

Note: This is a breaking change as older FastAPI versions are no longer supported.
To prioritize security, we opted to break with semver on this particular occasion.

### Fixed

- Resolved incorrect message ordering in UI (#1501)

## [2.0rc0] - 2024-11-08

### Security Advisory

**IMPORTANT**:

- The element feature currently contains a known security vulnerability that could allow unauthorized file access. We strongly recommend against using elements in production environments until a comprehensive fix is implemented in an upcoming release.

### Changed

- **[breaking]**: Completely revamped audio implementation (#1401, #1410):
  - Replaced `AudioChunk` with `InputAudioChunk` and `OutputAudioChunk`
  - Changed default audio sampling rate from 44100 to 24000
  - Removed several audio configuration options (`min_decibels`, `initial_silence_timeout`, `silence_timeout`, `chunk_duration`, `max_duration`)
  - Removed `RecordScreen` component
- Factored storage clients into separate modules (#1363)

### Added

- Realtime audio streaming and processing (#1401, #1406, #1410):
  - New `AudioPresence` component for visual representation
  - Implemented `WavRecorder` and `WavStreamPlayer` classes
  - Introduced new `on_audio_start` callback
  - Added audio interruption functionality
  - New audio connection signaling with `on` and `off` states
- Interactive DataFrame display with auto-fit content using MUI Data Grid (#1373, #1467)
- Optional websocket connection in react-client (#1379)
- Enhanced image interaction with popup view and download option (#1402)
- Current URL included in message payload (#1403)
- Allow empty chat input when submitting attachments (#1261)

### Fixes

- Various backend fixes and cleanup (#1432):
  - Use importlib.util.find_spec to check if a package is installed
  - Use `raise... from` to wrap exceptions
  - Fix error message in Discord integration
  - Several minor fixups/cleanup

### Development

- Implemented ruff for linting and formatting (#1495)
- Added mypy daemon for faster type-checking (#1495)
- Added GitHub Actions linting (#1445)
- Enabled direct installation from GitHub (#1423)
- Various build script improvements (#1462)

## [1.3.1] - 2024-10-25

### Security Advisory

- **IMPORTANT**: This release temporarily reverts the file access security improvements from 1.3.0 to restore element functionality. The element feature currently has a known security vulnerability that could allow unauthorized access to files. We strongly recommend against using elements in production environments until the next release.
- A comprehensive security fix will be implemented in an upcoming release.

### Changed

- Reverted authentication requirements for file access endpoints to restore element functionality (#1474)

### Development

- Work in progress on implementing HTTP-only cookie authentication for proper security (#1472)

## [1.3.0] - 2024-10-22

### Security

- Fixed critical endpoint security vulnerabilities (#1441)
- Enhanced authentication for file-related endpoints (#1431)
- Upgraded frontend and backend dependencies to address security issues (#1431)

### Added

- SQLite support in SQLAlchemy integration (#1319)
- Support for IETF BCP 47 language tags, enabling localized languages like es-419 (#1399)
- Environment variables `OAUTH_<PROVIDER>_PROMPT` and `OAUTH_PROMPT` to
  override oauth prompt parameter. Enabling users to explicitly enable login/consent prompts for oauth, e.g. `OAUTH_PROMPT=consent` to prevent automatic re-login. (#1362, #1456).
- Added `get_element()` method to SQLAlchemyDataLayer (#1346)

### Changed

- Bumped LiteralAI dependency to version 0.0.625 (#1376)
- Optimized LiteralDataLayer for improved performance and consistency (#1376)
- Refactored context handling in SQLAlchemy data layer (#1319)
- Updated package metadata with correct authors, license, and documentation links (#1413)
- Enhanced GitHub Actions workflow with restricted permissions (#1349)

### Fixed

- Resolved dialog boxes extending beyond window bounds (#1446)
- Fixed tasklist functionality when Chainlit is submounted (#1433)
- Corrected handling of `display_name` in PersistentUser during authentication (#1425)
- Fixed SQLAlchemy identifier quoting (#1395)
- Improved spaces handling in avatar filenames (#1418)

### Development

- Implemented extensive test coverage for LiteralDataLayer and SQLAlchemyDataLayer
- Added comprehensive unit tests for file-related endpoints
- Enhanced code organization and import structure
- Improved Python code style and linting (#1353)
- Resolved various small text and documentation issues (#1347, #1348)

## [1.2.0] - 2024-09-16

### Security

- Fixed critical vulnerabilities allowing arbitrary file read access (#1326)
- Improved path traversal protection in various endpoints (#1326)

### Added

- Hebrew translation JSON (#1322)
- Translation files for Indian languages (#1321)
- Support for displaying function calls as tools in Chain of Thought for LlamaIndexCallbackHandler (#1285)
- Improved feedback UI with refined type handling (#1325)

### Changed

- Upgraded cryptography from 43.0.0 to 43.0.1 in backend dependencies (#1298)
- Improved GitHub Actions workflow (#1301)
- Enhanced data layer cleanup for better performance (#1288)
- Factored out callbacks with extensive test coverage (#1292)
- Adopted strict adherence to Semantic Versioning (SemVer)

### Fixed

- Websocket connection issues when submounting Chainlit (#1337)
- Show_input functionality on chat resume for SQLAlchemy (#1221)
- Negative feedback class incorrectness (#1332)
- Interaction issues with Chat Profile Description Popover (#1276)
- Centered steps within assistant messages (#1324)
- Minor spelling errors (#1341)

### Development

- Added documentation for release engineering process (#1293)
- Implemented testing for FastAPI version matrix (#1306)
- Removed wait statements from E2E tests for improved performance (#1270)
- Bumped dataclasses to latest version (#1291)
- Ensured environment loading before other imports (#1328)

## [1.1.404] - 2024-09-04

### Security

- **[breaking]**: Listen to 127.0.0.1 (localhost) instead on 0.0.0.0 (public) (#861).
- **[breaking]**: Dropped support for Python 3.8, solving dependency resolution, addressing vulnerable dependencies (#1192, #1236, #1250).

### Fixed

- Frontend connection resuming after connection loss (#828).
- Gracefully handle HTTP errors in data layers (#1232).
- AttributeError: 'ChatCompletionChunk' object has no attribute 'get' in llama_index (#1229).
- `edit_message` in correct place in default config, allowing users to edit messages (#1218).

### Added

- `CHAINLIT_APP_ROOT` environment variable to modify `APP_ROOT`, enabling the ability to set the location of `config.toml` and other setting files (#1259).
- Poetry lockfile in GIT repository for reproducible builds (#1191).
- pytest-based testing infrastructure, first unit tests of backend and testing on all supported Python versions (#1245 and #1271).
- Black and isort added to dev dependencies group (#1217).

## [1.1.403rc0] - 2024-08-13

### Fixed

- Langchain Callback handler IndexError
- Attempt to fix websocket issues

## [1.1.402] - 2024-08-07

### Added

- The `User` class now has a `display_name` field. It will not be persisted by the data layer.
- The logout button will now reload the page (needed for custom auth providers)

## [1.1.401] - 2024-08-02

### Changed

- Directly log step input args by name instead of wrapping them in "args" for readability.

### Fixed

- Langchain Callback handler ValueError('not enough values to unpack (expected 2, got 0)')

## [1.1.400] - 2024-07-29

### Changed

- hide_cot becomes cot and has three possible values: hidden, tool_call, full
- User feedback are now scoring an entire run instead of a specific message
- Slack/Teams/Discord DM threads are now split by day
- Slack DM now also use threads
- Avatars are always displayed at the root level of the conversation

### Removed

- disable_feedback has been removed
- root_message has been removed

## [1.1.306] - 2024-07-03

### Added

- Messages are now editable. You can disable this feature with `config.features.edit_message = false`
- `cl.chat_context` to help keeping track of the messages of the current thread
- You can now enable debug_mode when mounting Chainlit as a sub app by setting the `CHAINLIT_DEBUG` to `true`.

### Fixed

- Message are now collapsible if too long
- Only first level tool calls are displayed
- OAuth redirection when mounting Chainlit on a FastAPI app should now work
- The Langchain callback handler should better capture chain runs
- The Llama Index callback handler should now work with other decorators

## [1.1.305] - 2024-06-26

### Added

- Mistral AI instrumentation

## [1.1.304] - 2024-06-21

### Fixed

- OAuth final redirection should account for root path if provided

## [1.1.303] - 2024-06-20

### Fixed

- OAuth URL redirection should be correctly formed when using CHAINLIT_URL + submounted chainlit app

## [1.1.302] - 2024-06-16

### Added

- Width and height option for the copilot bubble

### Fixed

- Chat profile icon in copilot should load
- Theme should work with Copilot

### Removed

- Running toast when an action is running

## [1.1.301] - 2024-06-14

### Fixed

- Azure AD oauth get_user_info not implemented error

## [1.1.300] - 2024-06-13

### Added

- `@cl.set_starters` and `cl.Starter` to suggest conversation starters to the user
- Teams integration
- Expand copilot button
- Debug mode when starting with `-d`. Only available if the data layer supports it. This replaces the Prompt Playground.
- `default` theme config in `config.toml`
- If only one OAuth provider is set, automatically redirect the user to it
- Input streaming for tool calls

### Changed

- **[BREAKING]** Custom endpoints have been reworked. You should now mount your Chainlit app as a FastAPI subapp.
- **[BREAKING]** Avatars have been reworked. `cl.Avatar` has been removed, instead place your avatars by name in `/public/avatars/*`
- **[BREAKING]** The `running`, `took_one` and `took_other` translations have been replaced by `used`.
- **[BREAKING]** `root` attribute of `cl.Step` has been removed. Use `cl.Message` to send root level messages.
- Chain of Thought has been reworked. Only steps of type `tool` will be displayed if `hide_cot` is false
- The `show_readme_as_default` config has been removed
- No longer collapse root level messages
- The blue alert "Continuing chat" has been removed.

### Fix

- The Chat Profile description should now disappear when not hovered.
- Error handling of steps has been improved
- No longer stream the first token twice
- Copilot should now work as expected even if the user is closing/reopening it
- Copilot CSS should no longer leak/be impacted by the host website CSS
- Fix various `cl.Context` errors
- Reworked message padding and spacing
- Chat profile should now support non-ASCII characters (like chinese)

## [1.1.202] - 2024-05-22

### Added

- Support for video players like youtube or vimeo

### Fixed

- Fix audio capture on windows browsers

## [1.1.201] - 2024-05-21

### Fixed

- Intermediary steps button placement

## [1.1.200] - 2024-05-21

### Changed

- User message UI has been updated
- Loading indicator has been improved and visually updated
- Icons have been updated
- Dark theme is now the default

### Fixed

- Scroll issues on mobile browsers
- Github button now showing

## [1.1.101] - 2024-05-14

### Added

- The discord bot now shows "typing" while responding

### Fixed

- Discord and Slack bots should no longer fail to respond if the data layer fails

## [1.1.0] - 2024-05-13

### Added

- You can know serve your Chainlit app as a Slack bot
- You can know serve your Chainlit app as a Discord bot
- `cl.on_audio_chunk` decorator to process incoming the user incoming audio stream
- `cl.on_audio_end` decorator to react to the end of the user audio stream
- The `cl.Audio` element now has an `auto_play` property
- `layout` theme config, wide or default
- `http_referer` is now available in `cl.user_session`

### Changed

- The UI has been revamped, especially the navigation
- The arrow up button has been removed from the input bar, however pressing the arrow up key still opens the last inputs menu
- The user session will no longer be persisted as metadata if > 1mb
- **[breaking]** the `send()` method on `cl.Message` now returns the message instead of the message id
- **[breaking]** The `multi_modal` feature has been renamed `spontaneous_file_upload` in the config
- Element display property now defaults to `inline` instead of `side`
- The SQL Alchemy data layer logging has been improved

### Fixed

- Fixed a bug disconnecting the user when loading the chat history
- Elements based on an URL should now have a mime type
- Stopping a task should now work better (using asyncio task.cancel)

## [1.0.506] - 2024-04-30

### Added

- add support for multiline option in TextInput chat settings field - @kevinwmerritt

### Changed

- disable gzip middleware to prevent a compression issue on safari

### Fixed

- pasting from microsoft products generates text instead of an image
- do not prevent thread history revalidation - @kevinwmerritt
- display the label instead of the value for menu item - @kevinwmerritt

### Added

## [1.0.505] - 2024-04-23

### Added

- The user's browser language configuration is available in `cl.user_session.get("languages")`
- Allow html in text elements - @jdb78
- Allow for setting a ChatProfile default - @kevinwmerritt

### Changed

- The thread history refreshes right after a new thread is created.
- The thread auto-tagging feature is now opt-in using `auto_tag_thread` in the config.toml file

### Fixed

- Fixed incorrect step ancestor in the OpenAI instrumentation
- Enabled having a `storage_provider` set to `None` in SQLAlchemyDataLayer - @mohamedalani
- Correctly serialize `generation` in SQLAlchemyDataLayer - @mohamedalani

## [1.0.504] - 2024-04-16

### Changed

- Chainlit apps should function correctly even if the data layer is down

## [1.0.503] - 2024-04-15

### Added

- Enable persisting threads using a Custom Data Layer (through SQLAlchemy) - @hayescode

### Changed

- React-client: Expose `sessionId` in `useChatSession`
- Add chat profile as thread tag metadata

### Fixed

- Add quotes around the chainlit create-secret CLI output to avoid any issues with special characters

## [1.0.502] - 2024-04-08

### Added

- Actions now trigger conversation persistence

## [1.0.501] - 2024-04-08

### Added

- Messages and steps now accept tags and metadata (useful for the data layer)

### Changed

- The LLama Index callback handler should now show retrieved chunks in the intermadiary steps
- Renamed the Literal environment variable to `LITERAL_API_URL` (it used to be `LITERAL_SERVER`)

### Fixed

- Starting a new conversation should close the element side bar
- Resolved security issues by upgrading starlette dependency

## [1.0.500] - 2024-04-02

### Added

- Added a new command `chainlit lint-translations` to check that translations file are OK
- Added new sections to the translations, like signin page
- chainlit.md now supports translations based on the browser's language. Like chainlit_pt-BR.md
- A health check endpoint is now available through a HEAD http call at root
- You can now specify a custom frontend build path

### Fixed

- Translated will no longer flash at app load
- Llama Index callback handler has been updated
- File watcher should now properly refresh the app when the code changes
- Markdown titles should now have the correct line height

### Changed

- `multi_modal` is now under feature in the config.toml and has more granularity
- Feedback no longer has a -1 value. Instead a delete_feedback method has been added to the data layer
- ThreadDict no longer has the full User object. Instead it has user_id and user_identifier fields

## [1.0.400] - 2024-03-06

### Added

- OpenAI integration

### Fixed

- Langchain final answer streaming should work again
- Elements with public URLs should be correctly persisted by the data layer

### Changed

- Enforce UTC DateTimes

## [1.0.300] - 2024-02-19

### Added

- Custom js script injection
- First token and token throughput per second metrics

### Changed

- The `ChatGeneration` and `CompletionGeneration` has been reworked to better match the OpenAI semantics

## [1.0.200] - 2024-01-22

### Added

- Chainlit Copilot
- Translations
- Custom font

### Fixed

- Tasklist flickering

## [1.0.101] - 2024-01-12

### Fixed

- Llama index callback handler should now correctly nest the intermediary steps
- Toggling hide_cot parameter in the UI should correctly hide the `took n steps` buttons
- `running` loading button should only be displayed once when `hide_cot` is true and a message is being streamed

## [1.0.100] - 2024-01-10

### Added

- `on_logout` hook allowing to clear cookies when a user logs out

### Changed

- Chainlit apps won't crash anymore if the data layer is not reachable

### Fixed

- File upload now works when switching chat profiles
- Avatar with an image no longer have a background color
- If `hide_cot` is set to `true`, the UI will never get the intermediary steps (but they will still be persisted)
- Fixed a bug preventing to open past chats

## [1.0.0] - 2024-01-08

### Added

- Scroll down button
- If `hide_cot` is set to `true`, a `running` loader is displayed by default under the last message when a task is running.

### Changed

- Avatars are now always displayed
- Chat history sidebar has been revamped
- Stop task button has been moved to the input bar

### Fixed

- If `hide_cot` is set to `true`, the UI will never get the intermediary steps (but they will still be persisted)

## [1.0.0rc3] - 2023-12-21

### Fixed

- Elements are now working when authenticated
- First interaction is correctly set when resuming a chat

### Changed

- The copy button is hidden if `disable_feedback` is `true`

## [1.0.0rc2] - 2023-12-18

### Added

- Copy button under messages
- OAuth samesite cookie policy is now configurable through the `CHAINLIT_COOKIE_SAMESITE` env var

### Changed

- Relax Python version requirements
- If `hide_cot` is configured to `true`, steps will never be sent to the UI, but still persisted.
- Message buttons are now positioned below

## [1.0.0rc0] - 2023-12-12

### Added

- cl.Step

### Changed

- File upload uses HTTP instead of WS and no longer has size limitation
- `cl.AppUser` becomes `cl.User`
- `Prompt` has been split in `ChatGeneration` and `CompletionGeneration`
- `Action` now display a toaster in the UI while running

## [0.7.700] - 2023-11-28

### Added

- Support for custom HTML in message content is now an opt in feature in the config
- Uvicorn `ws_per_message_deflate` config param is now configurable like `UVICORN_WS_PER_MESSAGE_DEFLATE=false`

### Changed

- Latex support is no longer enabled by default and is now a feature in the config

### Fixed

- Fixed LCEL memory message order in the prompt playground
- Fixed a key error when using the file watcher (-w)
- Fixed several user experience issues with `on_chat_resume`
- `on_chat_end` is now always called when a chat ends
- Switching chat profiles correctly clears previous AskMessages

## [0.7.604] - 2023-11-15

### Fixed

- `on_chat_resume` now works properly with non json serializable objects
- `LangchainCallbackHandler` no longer send tokens to the wrong user under high concurrency
- Langchain cache should work when `cache` is to `true` in `config.toml`

## [0.7.603] - 2023-11-15

### Fixed

- Markdown links special characters are no longer encoded
- Collapsed messages no longer make the chat scroll
- Stringified Python objects are now displayed in a Python code block

## [0.7.602] - 2023-11-14

### Added

- Latex support (only supporting $$ notation)
- Go back button on element page

### Fixed

- Code blocks should no longer flicker or display `[object object]`.
- Now properly displaying empty messages with inlined elements
- Fixed `Too many values to unpack error` in langchain callback
- Langchain final streamed answer is now annotable with human feedback
- AzureOpenAI should now work properly in the Prompt Playground

### Changed

- Code blocks display has been enhanced
- Replaced aiohttp with httpx
- Prompt Playground has been updated to work with the new openai release (v1). Including tools
- Auth0 oauth provider has a new configurable env variable `OAUTH_AUTH0_ORIGINAL_DOMAIN`

## [0.7.500] - 2023-11-07

### Added

- `cl.on_chat_resume` decorator to enable users to continue a conversation.
- Support for OpenAI functions in the Prompt Playground
- Ability to add/remove messages in the Prompt Playground
- Plotly element to display interactive charts

### Fixed

- Langchain intermediate steps display are now much more readable
- Chat history loading latency has been enhanced
- UTF-8 characters are now correctly displayed in json code blocks
- Select widget `items` attribute is now working properly
- Chat profiles widget is no longer scrolling horizontally

## [0.7.400] - 2023-10-27

### Added

- Support for Langchain Expression Language. https://docs.chainlit.io/integrations/langchain
- UI rendering optimization to guarantee high framerate
- Chainlit Cloud latency optimization
- Speech recognition to type messages. https://docs.chainlit.io/backend/config/features
- Descope OAuth provider

### Changed

- `LangchainCallbackHandler` is now displaying inputs and outputs of intermediate steps.

### Fixed

- AskUserMessage now work properly with data persistence
- You can now use a custom okta authorization server for authentication

## [0.7.3] - 2023-10-17

### Added

- `ChatProfile` allows to configure different agents that the user can freely chose
- Multi modal support at the input bar level. Enabled by `features.multi_modal` in the config
- `cl.AskUserAction` allows to block code execution until the user clicked an action.
- Displaying readme when chat is empty is now configurable through `ui.show_readme_as_default` in the config

### Changed

- `cl.on_message` is no longer taking a string as parameter but rather a `cl.Message`

### Fixed

- Chat history is now correctly displayed on mobile
- Azure AD OAuth authentication should now correctly display the user profile picture

### Removed

- `@cl.on_file_upload` is replaced by true multi modal support at the input bar level

## [0.7.2] - 2023-10-10

### Added

- Logo is displayed in the UI header (works with custom logo)
- Azure AD single tenant is now supported
- `collapsed` attribute on the `Action` class
- Latency improvements when data persistence is enabled

### Changed

- Chat history has been entirely reworked
- Chat messages redesign
- `config.ui.base_url` becomes `CHAINLIT_URL` env variable

### Fixed

- File watcher (-w) is now working with nested module imports
- Unsupported character during OAuth authentication

## [0.7.1] - 2023-09-29

### Added

- Pydantic v2 support
- Okta auth provider
- Auth0 auth provider
- Prompt playground support for mix of template/formatted prompts
- `@cl.on_chat_end` decorator
- Textual comments to user feedback

### Fixed

- Langchain errors are now correctly indented
- Langchain nested chains prompts are now correctly displayed
- Langchain error TypeError: 'NoneType' object is not a mapping.
- Actions are now displayed on mobile
- Custom logo is now working as intended

## [0.7.0] - 2023-09-13

### Changed

- Authentication is now unopinionated:
  1. `@cl.password_auth_callback` for login/password auth
  2. `@cl.oauth_callback` for oAuth auth
  3. `@cl.header_auth_callback` for header auth
- Data persistence is now enabled through `CHAINLIT_API_KEY` env variable

### Removed

- `@cl.auth_client_factory` (see new authentication)
- `@cl.db_client_factory` (see new data persistence)

### Added

- `disable_human_feedback` parameter on `cl.Message`
- Configurable logo
- Configurable favicon
- Custom CSS injection
- GCP Vertex AI LLM provider
- Long message collpasing feature flag
- Enable Prompt Playground feature flag

### Fixed

- History page filters now work properly
- History page does not show empty conversations anymore
- Langchain callback handler Message errors

## [0.6.4] - 2023-08-30

### Added

- `@cl.on_file_upload` to enable spontaneous file uploads
- `LangchainGenericProvider` to add any Langchain LLM in the Prompt Playground
- `cl.Message` content now support dict (previously only supported string)
- Long messages are now collapsed by default

### Fixed

- Deadlock in the Llama Index callback handler
- Langchain MessagesPlaceholder and FunctionMessage are now correctly supported

## [0.6.3] - 2023-08-22

### Added

- Complete rework of the Prompt playground. Now supports custom LLMs, templates, variables and more
- Enhanced Langchain final answer streaming
- `remove_actions` method on the `Message` class
- Button to clear message history

### Fixed

- Chainlit CLI performance issue
- Llama Index v0.8+ callback handler. Now supports messages prompts
- Tasklist display, persistence and `.remove()`
- Custom headers growing infinitely large
- Action callback can now handle multiple actions
- Langflow integration load_flow_from_json
- Video and audio elements on Safari

## [0.6.2] - 2023-08-06

### Added

- Make the chat experience configurable with Chat Settings
- Authenticate users based on custom headers with the Custom Auth client

### Fixed

- Author rename now works with all kinds of messages
- Create message error with chainlit cloud (chenjuneking)

## [0.6.1] - 2023-07-24

### Added

- Security improvements
- Haystack callback handler
- Theme customizability

### Fixed

- Allow multiple browser tabs to connect to one Chainlit app
- Sidebar blocking the send button on mobile

## [0.6.0] - 2023-07-20

### Breaking changes

- Factories, run and post process decorators are removed.
- langchain_rename becomes author_rename and works globally
- Message.update signature changed

Migration guide available [here](https://docs.chainlit.io/guides/migration/0.6.0).

### Added

- Langchain final answer streaming
- Redesign of chainlit input elements
- Possibility to add custom endpoints to the fast api server
- New File Element
- Copy button in code blocks

### Fixed

- Persist session between websocket reconnection
- The UI is now more mobile friendly
- Avatar element Path parameter
- Increased web socket message max size to 100 mb
- Duplicated conversations in the history tab

## [0.5.2] - 2023-07-10

### Added

- Add the video element

### Fixed

- Fix the inline element flashing when scrolling the page, due to un-needed re-rendering
- Fix the orange flash effect on messages

## [0.5.1] - 2023-07-06

### Added

- Task list element
- Audio element
- All elements can use the `.remove()` method to remove themselves from the UI
- Can now use cloud auth with any data persistence mode (like local)
- Microsoft auth

### Fixed

- Files in app dir are now properly served (typical use case is displaying an image in the readme)
- Add missing attribute `size` to Pyplot element

## [0.5.0] - 2023-06-28

### Added

- Llama Index integration. Learn more [here](https://docs.chainlit.io/integrations/llama-index).
- Langflow integration. Learn more [here](https://docs.chainlit.io/integrations/langflow).

### Fixed

- AskUserMessage.remove() now works properly
- Avatar element cannot be referenced in messages anymore

## [0.4.2] - 2023-06-26

### Added

- New data persistence mode `local` and `custom` are available on top of the pre-existing `cloud` one. Learn more [here](https://docs.chainlit.io/data).

## [0.4.101] - 2023-06-24

### Fixed

- Performance improvements and bug fixes on run_sync and asyncify

## [0.4.1] - 2023-06-20

### Added

- File watcher now reloads the app when the config is updated
- cl.cache to avoid wasting time reloading expensive resources every time the app reloads

### Fixed

- Bug introduced by 0.4.0 preventing to run private apps
- Long line content breaking the sidebar with Text elements
- File watcher preventing to keyboard interrupt the chainlit process
- Updated socket io to fix a security issue
- Bug preventing config settings to be the default values for the settings in the UI

## [0.4.0] - 2023-06-16

### Added

- Pyplot chart element
- Config option `default_expand_messages` to enable the default expand message settings by default in the UI (breaking change)

### Fixed

- Scoped elements sharing names are now correctly displayed
- Clickable Element refs are now correctly displayed, even if another ref being a substring of it exists

## [0.3.0] - 2023-06-13

### Added

- Moving from sync to async runtime (breaking change):
  - Support async implementation (eg openai, langchain)
  - Performance improvements
  - Removed patching of different libraries
- Elements:
  - Merged LocalImage and RemoteImage to Image (breaking change)
  - New Avatar element to display avatars in messages
- AskFileMessage now supports multi file uploads (small breaking change)
- New settings interface including a new "Expand all" messages setting
- The element sidebar is resizable

### Fixed

- Secure origin issues when running on HTTP
- Updated the callback handler to langchain 0.0.198 latest changes
- Filewatcher issues
- Blank screen issues
- Port option in the CLI does not fail anymore because of os import

## [0.2.111] - 2023-06-09

### Fixed

- Pdf element reloading issue
- CI is more stable

## [0.2.110] - 2023-06-08

### Added

- `AskFileMessage`'s accept parameter can now can take a Dict to allow more fine grained rules. More infos here https://react-dropzone.org/#!/Accepting%20specific%20file%20types.
- The PDF viewer element helps you display local or remote PDF files ([documentation](https://docs.chainlit.io/api-reference/elements/pdf-viewer)).

### Fixed

- When running the tests, the chainlit cli is installed is installed in editable mode to run faster.

## [0.2.109] - 2023-05-31

### Added

- URL preview for social media share

### Fixed

- `max_http_buffer_size` is now set to 100mb, fixing the `max_size_mb` parameter of `AskFileMessage`

## [0.2.108] - 2023-05-30

### Fixed

- Enhanced security
- Global element display
- Display elements with display `page` based on their ids instead of their names

## [0.2.107] - 2023-05-28

### Added

- Rework of the Message, AskUserMessage and AskFileMessage APIs:
- `cl.send_message(...)` becomes `cl.Message(...).send()`
- `cl.send_ask_user(...)` becomes `cl.AskUserMessage(...).send()`
- `cl.send_ask_file(...)` becomes `cl.AskFileMessage(...).send()`
- `update` and `remove` methods to the `cl.Message` class

### Fixed

- Blank screen for windows users (https://github.com/Chainlit/chainlit/issues/3)
- Header navigation for mobile (https://github.com/Chainlit/chainlit/issues/12)

## [0.2.106] - 2023-05-26

### Added

- Starting to log changes in CHANGELOG.md
- Port and hostname are now configurable through the `CHAINLIT_HOST` and `CHAINLIT_PORT` env variables. You can also use `--host` and `--port` when running `chainlit run ...`.
- A label attribute to Actions to facilitate localization.

### Fixed

- Clicks on inlined `RemoteImage` now opens the image in a NEW tab.

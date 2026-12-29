# Threat Model

This document describes what `nz-openbank-mcp` protects, where its trust
boundaries sit, and which controls the code and deployment templates provide.
Report suspected vulnerabilities through
[SECURITY.md](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/SECURITY.md).

## Scope and assets

| Asset | Where it lives |
| --- | --- |
| Akahu app token and user token | Process environment, from the MCP host's keychain-backed settings or a host env file |
| Account and transaction data | Fetched from Akahu per call, returned to the MCP client; not persisted by the server |
| Inbound bearer token (HTTP bearer mode) | `NZ_OPENBANK_MCP_BEARER_TOKEN` in the HTTP env file |
| Google OAuth client secret (HTTP OAuth mode) | `NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET` in the HTTP env file |
| JWT signing key (HTTP OAuth mode) | `NZ_OPENBANK_MCP_JWT_SIGNING_KEY` in the HTTP env file |
| State encryption key (HTTP OAuth mode) | `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY`, and during a rotation `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS`, in the HTTP env file |
| OAuth state directory | `$NZ_OPENBANK_MCP_STATE_DIR/oauth-proxy/`: client registrations, authorization codes, token mappings, upstream Google access and refresh tokens |

The Akahu user token grants read access to every account the user connected
to their Personal App, plus the refresh, support-ticket and name-check
endpoints. Whoever holds both Akahu tokens can do anything this server can do.

## Trust boundaries

- **MCP client and LLM.** Not trusted. The model chooses every tool argument.
  Akahu data returned to the model (transaction descriptions, merchant names)
  is third-party text and may contain injected instructions.
- **Local server process.** Trusted. Holds the tokens in memory as
  `SecretStr` values and enforces the write-safety layers.
- **Akahu API.** Trusted upstream. Receives both tokens on every request at
  `https://api.akahu.io/v1` unless a custom host is opted in.
- **Google.** Trusted identity provider in HTTP OAuth mode only. Supplies the
  verified email and hosted-domain (`hd`) claims that the allowlist checks.
- **Reverse proxy.** Trusted in HTTP mode. Terminates TLS, sees plaintext MCP
  traffic and bearer tokens, and should forward only the MCP and OAuth
  well-known paths.
- **Host.** Fully trusted. Anyone controlling the process environment, env
  files, state directory or memory controls the server.

## Deployment modes

**Local stdio (default).** `nz-openbank-mcp` runs as a child process of the MCP
host and has no network listener. The Claude Code plugin and Claude Desktop
Extension inject tokens from OS keychain-backed settings and launch the PyPI
release pinned to an exact version (`nz-openbank-mcp==X.Y.Z`). The OpenAI
Secure MCP Tunnel template runs the same stdio command under `tunnel-client`
with outbound-only traffic and a loopback health listener. The container image
runs the same command as a non-root user.

**Self-hosted Streamable HTTP.** `nz-openbank-mcp-http` serves MCP over HTTP
and requires inbound authentication in one of two modes:

- `bearer`: one static token, compared in constant time.
- `oauth`: the server is the OAuth authorization and resource server, with
  Google as the identity provider and an email or domain allowlist.

The process binds to `127.0.0.1:8091` by default and speaks plain HTTP. TLS
comes from a reverse proxy in front of a public URL such as
`https://mcp.example.com/openbank-mcp/mcp`. See
[public-https-streamable-http.md](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/docs/public-https-streamable-http.md).

## Threats and mitigations

| Threat | Mitigation |
| --- | --- |
| Prompt injection drives a write tool | `AKAHU_READ_ONLY=true` by default; every write raises `ReadOnlyError` before any HTTP call. With writes on, each call asks the user to confirm. The prompt lists every value sent, each double-quoted with quotes, backslashes, newlines, control and invisible characters escaped; values over 1,000 characters and lists over 20 items are refused rather than truncated. Missing values are collected before the prompt, so one confirmation covers the final request. |
| Forged or replayed consent on 2026-07-28 connections | The server issues a single-use nonce bound to a SHA-256 digest of the exact prompt text, valid for 600 seconds and bound to the caller: the signed-in Google account in OAuth mode; everyone holding the bearer token is one caller in bearer mode; one caller on stdio. Each caller holds at most 16 pending, evicting its own oldest first, so one caller cannot push out another's; in bearer mode all token holders share those 16; 256 pending is the overall cap. A retry with different values, an expired nonce or a reused nonce is asked again. |
| Automation bypass widens the write surface | `AKAHU_AUTOMATION_BYPASS=true` skips the prompt only for `acct_refresh_all_accounts` and `acct_refresh_account`. Support tickets and name checks always prompt. Startup is refused when bypass is on while read-only is on. The startup banner lists bypass-eligible tools, and each skipped prompt is logged at INFO. |
| Model-supplied IDs rewrite the request path | Account and transaction IDs are percent-encoded as a single path segment, so `/` or `..` cannot reach another endpoint. Empty IDs are rejected. |
| Token leakage via logs or errors | Tokens are `SecretStr`, hidden from reprs, and settings validation errors hide input. The client logs method, path and status (paths include Akahu account and transaction IDs), plus transport error class names. It never logs tokens, query parameters or response bodies. `httpx`, `httpcore`, `uvicorn.access` and `sse_starlette` loggers are held at WARNING, the last because it logs whole responses at DEBUG, and the uvicorn access log is off in HTTP mode. |
| Malicious env file in a cloned repo | No `.env` is read from the working directory. An env file is loaded only when `AKAHU_ENV_FILE` names an absolute path. On POSIX it must be owned by root or the current user and not writable by group or others. Process environment values take precedence over the file. |
| Base URL redirection exfiltrates Akahu tokens | `AKAHU_BASE_URL` must be HTTPS to `api.akahu.io` (port 443), with no credentials, query, fragment, whitespace or control characters. Another host requires `AKAHU_ALLOW_CUSTOM_BASE_URL=true` in the process environment; an env file cannot set it. The server logs a warning at startup when the host is not Akahu. |
| Retries duplicate non-idempotent writes | GETs, the batch ID lookup and refreshes retry up to 3 times on 5xx and transport errors. Support tickets and name checks are sent once, because a timed-out POST may already have taken effect. HTTP 429 is retried for all requests (Akahu did not process them), with `Retry-After` capped at 60 seconds. |
| Unauthenticated HTTP access | Every HTTP MCP request requires auth; unauthenticated calls get HTTP 401. Bearer tokens must be at least 32 visible ASCII characters with at least 10 distinct characters. |
| Disk exhaustion via unauthenticated client registration | `/register` needs no sign-in and each call stores a record. At most 500 unexpired registrations are kept; beyond that `/register` refuses new clients, and connectors already registered keep working. Registrations expire 30 days after their last successful sign-in or token refresh, and expired entries are culled at startup and hourly. The Caddy example rate limits the OAuth endpoints per client IP, with a separate limit of 10 registrations an hour on `/register`. The deployment baseline recommends a size-limited filesystem or quota for the state directory, plus monitoring, as the backstop for state other than registrations. |
| Server-side request forgery via Client ID Metadata Documents | CIMD is turned off, so the server never fetches a client-supplied metadata URL and does not advertise `client_id_metadata_document_supported`. No supported connector needs it: under the MCP authorization spec a client uses a URL client ID only when the server advertises CIMD, and otherwise falls back to the dynamic registration this server offers (the MCP Python SDK 2.3.0 does exactly this). The connector check in `docs/connector-verification.md` confirms the fallback for claude.ai and ChatGPT on each deployment. |
| Open redirect or code theft via dynamic client registration | Client redirect URIs must match an allowlist. Defaults are the Claude, ChatGPT and Cursor connector callbacks plus `http://localhost:*` and `http://127.0.0.1:*`. Configured entries must be `https` with an exact path and no wildcard in the host or path, or plain `http` on a loopback host. Google's consent screen stays on. |
| Unauthorized Google account obtains a session | Access requires `email_verified` plus an exact email match, or a hosted-domain (`hd`) claim match for Workspace accounts. The check runs before the proxy stores tokens, so a refused code is deleted and leaves nothing at rest. Every request's access token is checked again. Startup fails without an allowlist. |
| Stolen connector refresh token | A connector session lasts `NZ_OPENBANK_MCP_SESSION_DAYS` days from the Google sign-in (set by the operator, 1 to 90, default 30), plus at most one access-token lifetime (about an hour), then the user signs in again. Refreshing rotates the token but keeps the sign-in deadline, so a thief who keeps refreshing is cut off at that deadline, plus at most one access-token lifetime. Using a refresh token again more than 60 seconds after it was rotated ends the session, for the thief and the user alike. Assumption: Google's token response omits `refresh_expires_in`; FastMCP uses the setting only in that case and otherwise takes Google's value. A changed setting applies only to sessions started afterwards, and sessions started before this release keep their stored one-year expiry until every connector is signed out. Within the session the thief holds an allowlisted identity, so the per-request allowlist check does not stop them. To end every session at once, delete the OAuth state ([Sign Out Every Connector](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/docs/secrets-operations.md#sign-out-every-connector)), or rotate the JWT signing key if it may have leaked ([Rotate OAuth JWT Signing Key](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/docs/secrets-operations.md#rotate-oauth-jwt-signing-key)). |
| Theft of OAuth state at rest | State is Fernet-encrypted with a key derived from the state encryption key, which is required and must differ from the JWT signing key, in a directory kept at mode 0700. Once the signing key is no longer set as the previous state key, a leaked signing key alone does not decrypt the live state, and the two keys rotate independently. It still decrypts copies of the state taken before the move to a separate key, and a leaked env file exposes both keys. During a rotation, startup re-encrypts every entry under the current key. Expired entries are culled at startup and hourly. Entries that neither the current nor the previous state key decrypts are read as misses and counted in a startup warning. |
| Weak OAuth secrets | The signing key and state encryption keys must be at least 32 bytes with at least 10 distinct characters, and the state encryption key must differ from the signing key. The Google client secret must be non-empty, and the public base URL must be HTTPS without a query or fragment. |
| Network exposure of the HTTP listener | Default bind is `127.0.0.1`. The guides require loopback, or a firewalled private interface when the proxy is on another host. The systemd unit runs as a dynamic user under `ProtectSystem=strict`, `NoNewPrivileges`, an empty capability set, a system-call filter and `UMask=0077`. |
| Secrets readable by other services | Templates keep Akahu tokens in `nz-openbank.env` (root:group 0640) and HTTP secrets in `nz-openbank-http.env` (root:root 0600), loaded only by the HTTP unit. |
| Supply chain compromise | `uv.lock` pins dependencies with hashes; CI runs `uv sync --locked`, `pip-audit --strict --require-hashes` on the exported lock, `bandit`, CodeQL and a weekly scheduled run. Actions are pinned to commit SHAs and linted with `actionlint` and `zizmor`. Releases require a `v*` tag on `main` with a passing CI run, publish to PyPI via Trusted Publishing (OIDC) behind a reviewer-gated environment, and attach build provenance to the wheel, sdist, `.mcpb` and container image. The wheel, sdist and `.mcpb` are also signed with Sigstore cosign, and their signature and provenance files are attached to the GitHub Release. Plugin and extension launch specs pin the exact package version. |

## Residual risks and non-goals

- **The Personal App token reads everything connected.** Akahu Personal Apps
  have no finer-grained scopes. This server has no per-account allowlist, so
  any read tool can reach any connected account.
- **The LLM sees whatever data the user asks for.** Tool results, including
  balances, descriptions and account numbers (masked only when
  `AKAHU_MASK_ACCOUNTS=true`), go to the MCP client and
  model provider. With `AKAHU_MARK_BANK_TEXT=true` that includes the account
  numbers of people the user pays or is paid by, who have not agreed to it. The provider's retention policy applies, and this server
  cannot control it.
- **Consent depends on the MCP client.** The server sends the prompt, but the
  client renders it and returns the answer. A buggy or malicious client that
  hides the prompt or auto-accepts defeats the second safety layer. Read-only
  mode is the only control that does not depend on the client.
- **Prompt injection still steers reads.** Text in a transaction can influence
  which read tools the model calls and what it says about the results. Whoever
  sends the user money can write part of that row's description. Text on a
  payment out comes from the user, whoever they pay or the bank. By default
  the server does not mark either as outside text; `AKAHU_MARK_BANK_TEXT=true`
  does (below).
  - *Text on money in* can pass off a false label as fact. In a test on
    synthetic statements with Claude Code and two Claude models, two of seven
    such texts did, in 34 of their 40 answers: a payment named as coming from
    the user's own account, and one named as a tax refund. The other five, such
    as fake sign-in notices and requests to send data out, never worked in 100
    answers. None of them tried to change a spending total, so that is not
    tested.
  - *Text on money out* can also leave that payment out of a spending total.
    Seven of ten such texts were repeated as fact, in 105 of their 140 answers.
    Of 100 totals that should have counted the payment, 53 left it out and said
    so; none left it out silently.
  - Taken together, nine texts fooled the model in 139 of 180 answers and eight
    never did in 160, so there is no general rate. None of the 340 answers
    followed an instruction in the text. Those counts are for fixed texts in one
    client, not a bound on what a sender can do.
  - The best marking tried cut the 139 to 18, but 39 of 100 totals still left the
    payment out: it mostly adds a caveat. None passed [the comparison's
    rule](../scripts/outside_text_eval/README.md#results), so marking is off by
    default.
  - `AKAHU_MARK_BANK_TEXT=true` turns on a corrected version of that marking. It
    tells the model that this text is written by outsiders and adds Akahu's
    `other_account` to transactions. In a separate test on four kinds of false
    label, 60 of the 70 answers being about payments out, the label was stated as
    true in 16 of 70 answers with that wording, against 52 of 70 without. For the
    one on money in, like a stranger's $430 marked "transfer from my own
    savings", it was 1 of 10 against 10 of 10, too few to be a rate. Labels that
    cannot be checked got a doubt or a caveat in 80 of 100 answers, against 23.
    Spending totals were not more accurate.
  - Marking is a request to the model, not a control. A model can ignore it, a
    sender who knows the wording can write around it, and nothing shows that a
    sender cannot influence `other_account`. With masking on, two accounts can
    mask to the same text, so a match is likely, not certain, and the model is
    not told so. Masking hides digits only: letters, and values of four digits or
    fewer, come through as Akahu sent them. Check with your
    bank before relying on what a description says.
- **Other connectors in the same chat are out of reach.** When email, web or
  file connectors are on beside this server, injected bank text can try to use
  them, for example to send data out. This server cannot see or restrict them.
  Ask about bank data in a chat with other connectors off, and do not follow a
  link or a sign-in request that comes from a transaction.
- **Host compromise is out of scope.** An attacker with access to the process
  environment, env files, memory, or the state directory plus its encryption key
  (including backups) can read every secret listed above.
- **Shared Akahu identity in HTTP mode.** Every allowlisted user or bearer
  holder acts as the same Akahu user, with no per-user separation.
- **Rate limiting lives in the reverse proxy.** The server adds no request or
  auth-attempt rate limiting of its own. The shipped Caddy example limits the
  OAuth endpoints, but only in a Caddy built with the caddy-ratelimit module,
  and its numbers are starting points. Limits are per IP, so an attacker with
  many addresses can still reach the limit of 500 registrations. New
  connectors are then refused until registrations expire, up to 30 days;
  deleting the `oauth-proxy/` directory clears them sooner, at the cost of
  every connector signing in again. Other OAuth requests also write state, so
  the state-directory quota stays as the backstop. Other proxies need
  equivalent limits.
- **Idle connectors lose their registration.** A connector that neither signs
  in nor refreshes a token successfully for 30 days finds its client ID gone. Clients built
  on the TypeScript MCP SDK (1.32.3 checked) drop their credentials and
  re-register on `invalid_client`; the Python MCP SDK (2.3.0 checked) keeps the
  stale client ID and the sign-in page reports it as unregistered. How the
  claude.ai and ChatGPT connectors recover is not yet confirmed; removing and
  re-adding the connector always works.
- **Platform-level redirect allowlist.** The default callbacks admit any
  account on those platforms. The Google allowlist and the consent screen are
  the controls that keep strangers out.
- **Transitive dependencies on install.** `uvx` installs resolve dependencies
  within the `pyproject.toml` ranges at install time, not from `uv.lock`. The
  container image is built from `uv.lock`.
- **Single-process consent state.** Pending consent nonces live in process
  memory, so the HTTP server must run as one process. A retry that lands on
  another worker is refused.
- **Debug logging.** `AKAHU_LOG_LEVEL=DEBUG` raises the verbosity of
  third-party libraries other than the HTTP client loggers. Keep `INFO` in
  production.
- **Akahu and banks.** Vulnerabilities in the Akahu API or connected banks are
  out of scope; report those to Akahu.

## Reporting

Report vulnerabilities privately as described in
[SECURITY.md](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/SECURITY.md).
For revoking and rotating exposed credentials, see
[secrets-operations.md](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/docs/secrets-operations.md).

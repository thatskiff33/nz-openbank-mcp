# Changelog

Notable changes per release. Full notes and downloads are on the
[Releases page](https://github.com/thatskiff33/nz-openbank-mcp/releases).
Versions follow [Semantic Versioning](https://semver.org/).

## 0.3.0 - 2026-12-30

No install needs to act before upgrading. If you have run HTTP mode with
`AKAHU_LOG_LEVEL=DEBUG`, read the entry under Fixed.

### Added

- `AKAHU_MARK_BANK_TEXT`, off by default. A stranger can pay you $430 and label
  it "transfer from my own savings", and the assistant often says it was your
  own money. Turned on, the setting tells the assistant that bank labels are not
  proof and adds the other party's account number to transactions. In tests on
  four kinds of false label, most of them on payments out, that cut labels stated
  as true from 52 to 16 of 70 answers. But 80 of 100 answers about labels nobody
  can check then carried a doubt or a caveat, against 23, and spending totals
  were not more accurate. It sends other people's account numbers to your AI
  provider, and it is a request to the model, not a control. Every install route has the setting; see
  [Labels are not proof](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/README.md#labels-are-not-proof).

### Changed

- The README and threat model now say what hostile text in a transaction can
  still do, with measured rates, and advise asking about bank data in a chat
  with other connectors off. `scripts/outside_text_eval/` holds the comparison
  behind those rates. Tool output is unchanged unless you turn on the setting
  above.

### Fixed

- In HTTP mode with `AKAHU_LOG_LEVEL=DEBUG`, a library logged each streamed
  response in full, balances and transactions included. It no longer does. If
  you ran HTTP mode at `DEBUG`, treat those logs as holding bank data.

## 0.2.0 - 2026-12-29

### Upgrading

Only HTTP deployments in OAuth mode need to act before upgrading. stdio
installs (the plugins, the Desktop Extension and the npm launcher) and HTTP
bearer mode need no change.

- **Breaking: HTTP OAuth mode needs `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY`.** It encrypts the OAuth state directory, which the JWT signing key used to do. Once the upgrade below is finished, a leaked signing key alone no longer decrypts the live state, and the two keys rotate independently. Backups of the state taken before the upgrade stay decryptable with the signing key. OAuth mode refuses to start without it. To upgrade and keep existing sessions:
  1. Generate a key with `openssl rand -base64 48`; it must differ from the signing key.
  2. Set `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` to it, and set `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` to the current `NZ_OPENBANK_MCP_JWT_SIGNING_KEY`.
  3. Restart. The startup log reports how many stored entries were re-encrypted with the new key.
  4. After that one restart, remove `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` and restart again.

  [Secrets operations](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/docs/secrets-operations.md) has the same steps. Bearer mode and stdio need no change.

- **HTTP OAuth mode: refresh tokens are stricter.** This release needs FastMCP 4.2.11 or later, which brings upstream security fixes, including GHSA-78c8-3jhx-5mg7. A refresh token reused more than 60 seconds after it was rotated now ends the grant, so the client must sign in with Google again. Two refreshes at once from one client can now fail. Bearer mode and stdio are unaffected.

### Other changes

- New install route: the npm package `nz-openbank-mcp`
  (`npx -y nz-openbank-mcp@0.2.0`), a launcher with no dependencies that runs
  the PyPI release of the same version with `uvx`, so it still needs `uv`. It
  is published from the release workflow by trusted publishing, with
  provenance, and listed in the MCP Registry entry. Version 0.1.8 was prepared
  for this but never published, so 0.2.0 follows 0.1.7.
- The minimum `fastmcp` is now 4.2.11 and the minimum `authlib` is now 1.10.0,
  so plugin, Desktop Extension and `uvx` launches cannot use older releases
  with known vulnerabilities.
- Dependencies are updated, including FastMCP 4.2.11, authlib 1.10.0, httpx
  0.29.0 and cryptography 51.0.1.
- The server no longer serves FastMCP's `subscriptions/listen` method or
  advertises `listChanged` and `resources.subscribe` on the 2026-07-28
  protocol, so clients do not hold an idle stream open per connection. The
  tool list never changes. An operator can turn it back on by setting
  `FASTMCP_ENABLE_SUBSCRIPTIONS_LISTEN=true` as an environment variable; a
  `FASTMCP_ENV_FILE` entry is ignored.
- `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` rotates the state encryption key without signing anyone out: at startup the server re-encrypts every stored entry that key decrypts with the current key. Each OAuth startup also warns with the number of stored entries that no configured key decrypts.
- HTTP OAuth mode: connector sessions (Claude, ChatGPT and other connectors
  signed in with Google) now last 30 days from sign-in by default, plus at
  most one access-token lifetime (about an hour), instead of one year; then
  the user signs in with Google again. Refreshing does not extend the limit.
  The operator can set the length with the new `NZ_OPENBANK_MCP_SESSION_DAYS`
  (a whole number from 1 to 90; any other value stops the server at startup).
  It is a fallback, used while Google's token response omits
  `refresh_expires_in`. A changed value applies only to sessions started
  afterwards. Sessions started before this release keep their stored
  one-year expiry until they are ended. To apply the new limit to them,
  follow "Sign Out Every Connector" in `docs/secrets-operations.md`, or
  rotate the JWT signing key if it may have leaked; every connector then
  needs to sign in again.
- Date filters of `0001-01-01` as a start or `9999-12-31` as an end are now
  refused with a clear "out of range" error instead of an internal overflow.
  So is a `txn_search_transactions` `end_date`, given without `start_date`,
  whose default 90-day window would begin before 0001-01-02 or that is a
  timestamp whose NZ day falls outside the years 1 to 9999.
- GitHub Releases now attach a Sigstore signature (`<file>.sigstore.json`) for
  the wheel, the sdist and the `.mcpb`, and one SLSA build provenance file
  (`nz-openbank-mcp-X.Y.Z.intoto.jsonl`) covering them. SECURITY.md has the
  commands to check them.
- OAuth mode: client registrations made through the public `/register`
  endpoint now expire 30 days after their last successful sign-in or token
  refresh, and the hourly cleanup deletes expired ones. Registrations stored
  by earlier versions are given the same 30 days when the server starts. A
  connector left unused for longer may need to be removed and added again.
- OAuth mode: at most 500 unexpired client registrations are kept. Once there
  are 500, `/register` refuses new clients until older registrations expire;
  connectors already registered keep working.
- OAuth mode: Client ID Metadata Documents (CIMD) are turned off, so the
  server no longer fetches client metadata URLs supplied by unauthenticated
  callers. Connectors register through `/register` as before.
- The Caddy example now rate limits the OAuth endpoints by default, with a
  tighter limit on `/register`. It needs a Caddy built with the
  caddy-ratelimit module; stock Caddy rejects the file.
- The startup log warns when `AKAHU_APP_TOKEN` or `AKAHU_USER_TOKEN` is
  missing and names the one that is not set. The server still starts, so a
  host can list its tools, and the error from a tool call names the missing
  variable and says where tokens go for each kind of install.
- An invalid setting, or an `AKAHU_ENV_FILE` that cannot be used or is not
  valid UTF-8, now stops both entrypoints with exit status 2 and one line on
  stderr per problem found (fixing them may reveal the next), instead of a
  Python traceback. Tokens and secrets are never shown; a rejected path, host
  or redirect URI entry is quoted so it can be found.
- Settings errors name the environment variable to fix, for example
  `NZ_OPENBANK_MCP_BEARER_TOKEN` or `AKAHU_BASE_URL`, instead of an internal
  field name.
- Consent prompts refuse a list argument with more than 20 items (name-check
  `initials`, support-ticket `fields`) before asking, so every item can be
  read before approving.
- On 2026-07-28 connections, pending confirmations are held per caller, at
  most 16 each. The caller is the signed-in Google account in OAuth mode;
  everyone holding the bearer token is one caller in bearer mode; one caller
  on stdio. One caller asking repeatedly no longer evicts another caller's
  pending confirmation, and a confirmation issued to one caller cannot be
  answered by another.
- `txn_get_transactions` matches `category` ignoring case. The category name
  must still match in full.
- Tool descriptions name the tools as hosts expose them (for example
  `txn_get_transactions`). They also say what `txn_get_transactions` returns
  without dates: all available history, in an order Akahu does not document.
  They say that a `txn_search_transactions` timestamp `start_date` is an
  exclusive lower bound, and they state Akahu's refresh rest period and
  name-check charges, replacing wording that blamed the bank.
- The minimum `dnspython` is now 2.9.2, which keeps a release with a known
  vulnerability out of plugin, Desktop Extension and `uvx` launches.

## 0.1.7 - 2026-11-07

### Upgrading from 0.1.6

- **Breaking: HTTP deployments reached by a non-loopback host name.** The HTTP entrypoint now checks the `Host` and `Origin` headers of every request before authentication. It accepts `localhost`, `127.0.0.1` and `::1`, the local IP address the request arrived on, the names in the new `NZ_OPENBANK_MCP_ALLOWED_HOSTS`, and, in OAuth mode, the host of `NZ_OPENBANK_MCP_PUBLIC_BASE_URL`. Before upgrading, if clients reach the server by any other name (through a reverse proxy in bearer mode, a proxy that rewrites `Host`, a LAN host name or a Docker network name), add that name to `NZ_OPENBANK_MCP_ALLOWED_HOSTS`, or every request gets HTTP 421. stdio, local HTTP and OAuth deployments reached at their public base URL need no change.
- **Browser-based clients on a public deployment are refused.** A request to a non-loopback host whose `Origin` is neither `https://` plus an accepted host nor the request's own scheme and host gets HTTP 403, so a browser page from another site cannot connect to a public deployment. Server-side connectors, which send no `Origin`, are unaffected.
- **Account numbers are now shown in full by default.** To keep the old masking (bank code, last four digits and suffix), set `AKAHU_MASK_ACCOUNTS=true`. It is a new setting in the Claude Code, Cursor and Desktop Extension install settings; Codex and Grok Build read it from the environment. An empty or unfilled value means the default, so existing installs keep starting. The startup log now says whether account numbers are masked. Transaction descriptions and merchant names were never masked.
- **systemd deployments.** The templates keep the OpenAI tunnel values in a new `/etc/nz-openbank-mcp/nz-openbank-tunnel.env` (root:root 0600), loaded only by the tunnel unit, so the HTTP server no longer receives the OpenAI key. Before installing the new tunnel unit, move `CONTROL_PLANE_TUNNEL_ID`, `CONTROL_PLANE_API_KEY`, `LOG_LEVEL` and `LOG_FORMAT` out of `nz-openbank.env` into that file; the new unit fails to start until it exists. The tunnel unit also gains the HTTP unit's sandbox settings, including its system-call filter and `ProcSubset=pid`, and the Caddy example now forwards only the routes the server serves, with a 1MB request body limit.
- **Building the container image from a checkout** now needs the wheel first: `uv build --wheel --build-constraints .github/build-constraints/requirements.txt --require-hashes`, then `docker build .`. Published images are unaffected.

### Other changes

- `NZ_OPENBANK_MCP_ALLOWED_HOSTS` entries and the host in `NZ_OPENBANK_MCP_PUBLIC_BASE_URL` must be a plain `host` or `host:port`, with a port from 1 to 65535 (punycode for international names); anything else stops the server at startup. The HTTP startup log lists the accepted hosts and warns when only loopback is accepted.
- `examples/claude_desktop_config.json` now pins the release (`uvx --from nz-openbank-mcp==X.Y.Z`) and is generated with the manifests.
- Releases check the CHANGELOG section and build the `.mcpb` before anything is published to PyPI, build the package with a hash-pinned build backend, and verify every file in the `.mcpb` against `mcpb/`. The container image installs that same wheel, checked against PyPI, instead of building the package during the image build.
- Tool annotations now set every hint explicitly. Reads and the two refreshes declare `openWorldHint: false`; `txn_report_transaction_issue` and `id_verify_name`, which reach a person at Akahu or your bank, declare `openWorldHint: true`. The startup banner and bypass log now name tools as hosts call them, for example `acct_refresh_account`. The support-ticket tool's description asks for `fields` and `other_transaction_id` as arguments instead of promising a prompt.
- Display name is now "NZ Open Banking MCP (Akahu)" in the Codex plugin and marketplace, the Claude Desktop Extension and the MCP Registry entry.
- `txn_get_transactions` and `txn_search_transactions` return `limit_reached: true` whenever the result holds `limit` items, since more may exist. Before, a range with more transactions than `limit` came back looking complete.
- An account with no reported currency now has `currency: null`, and its balances and transactions are shown as bare numbers without a currency symbol, instead of being assumed to be NZD.
- `txn_get_transactions` and `txn_search_transactions` look up account currencies while the first page loads, saving one round trip.
- Akahu ids are validated before any request that uses them is sent and before any confirmation is asked; a value that is not a plain Akahu id is refused.
- Akahu error responses now say what to do: a 401 points at the two tokens, a 403 on a name check points at the Personal App scope, and rate-limit and server errors say to wait. Response bodies are never included.
- A malformed Akahu response is reported by field name and error type only. Response values, such as balances, no longer appear in tool errors or logs.
- The test suite runs from the sdist; tests of repository-only packaging files are skipped there.

## 0.1.6 - 2026-11-02

- GitHub Releases are created by the release workflow with the wheel, sdist and `.mcpb` attached before publishing, since releases are immutable once published.
- Same package contents as 0.1.5.

## 0.1.5 - 2026-11-02

The 0.1.5 GitHub Release has no files attached. Its package is on PyPI and GHCR; for the `.mcpb`, use 0.1.6.

- The FastMCP startup banner is no longer printed by either entrypoint.
- The Cursor agents OAuth callback is in the default HTTP redirect allowlist.
- Container image on GHCR (`ghcr.io/thatskiff33/nz-openbank-mcp`) for amd64 and arm64, read-only by default, with build provenance.
- Release files carry GitHub build provenance; verify with `gh attestation verify`.
- CI runs on Linux, macOS and Windows, plus OpenSSF Scorecard and CodeQL.
- Added a threat model, privacy policy, code of conduct and support guide.
- Plugin and extension manifests gain icons, a tool list, privacy and support links, and the Finance category.

## 0.1.4 - 2026-11-01

- New README with install buttons, example prompts and a safety summary; also the PyPI description.
- Listed on the official MCP Registry as `io.github.thatskiff33/nz-openbank-mcp`, published from each release.

## 0.1.3 - 2026-11-01

- OAuth: refused Google accounts are rejected before any upstream tokens are stored; expired OAuth state is culled hourly; low-diversity bearer tokens and signing keys are rejected.
- Deployment: HTTP-only secrets moved to `nz-openbank-http.env`, and `nz-openbank-http.service` runs under its own dynamic user with state in `/var/lib/nz-openbank-http`. To upgrade from 0.1.2 or earlier, move the `NZ_OPENBANK_MCP_*` values into `nz-openbank-http.env`, install the new unit, then delete the old OAuth state (`sudo rm -rf /var/lib/nz-openbank-mcp/oauth-proxy /var/lib/nz-openbank-mcp/fastmcp /var/lib/nz-openbank-mcp/.local/share/fastmcp`); connectors sign in again afterwards.
- Akahu client: only idempotent requests are retried, malformed responses raise clear errors, and transaction paging is capped with a `truncated` flag.
- Write consent prompts quote and escape every value and are bound to the exact prompt text.
- Money values are exact decimals end to end.
- Plugins for Claude Code, Codex, Cursor and Grok.

## 0.1.2 - 2026-11-01

- Pending transactions no longer crash, and are returned marked `"pending": true`.
- Dates are New Zealand calendar days, and date-only filters cover the whole NZ day.
- Amounts use each account's currency; unknown currency gives `currency: null`.
- Account masking fails closed for non-NZ formats.
- `limit` is 1 to 500, `issue_type` is an enum, and `txn_search_transactions` takes `start_date` and `end_date`.

## 0.1.1 - 2026-11-01

- The Claude Code plugin and Desktop Extension launch the PyPI release instead of `main`.
- `SECURITY.md`, issue and PR templates, and the Trusted Publishing release workflow.

## 0.1.0 - 2026-11-01

- First release on PyPI: 14 tools over the Akahu Personal App API, read-only by default, with consent-gated writes.
- HTTP mode with bearer or Google OAuth, a redirect allowlist, an explicit signing key and encrypted durable storage.

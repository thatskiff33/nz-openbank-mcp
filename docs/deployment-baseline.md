# Deployment Baseline

This runbook defines the source, safety posture, and validation gate for a
hardened Akahu MCP deployment.

## Source Of Truth

Use a reviewed source tree that contains the security hardening and OAuth
HTTP-mode changes before deploying this server for real banking data.

Deploy from a tagged release or a reviewed commit of this repository. Verify
that the release contains the commits you intend to run and that a local smoke
test passes before changing a live deployment source.

Useful evidence commands:

```bash
git fetch origin --tags --prune
gh release view --repo thatskiff33/nz-openbank-mcp --json tagName,publishedAt,targetCommitish,url
git branch --contains <required-commit>
```

## Safety Posture

Production defaults must preserve read-only behavior:

```bash
AKAHU_READ_ONLY=true
AKAHU_AUTOMATION_BYPASS=false
```

With this posture, read tools may return account and transaction data,
but write tools refuse before calling Akahu. Do not set
`AKAHU_READ_ONLY=false` for routine ChatGPT or Claude use. Do not set
`AKAHU_AUTOMATION_BYPASS=true` unless an operator has explicitly approved an
unattended automation use case and read-only mode has already been disabled.

Run the HTTP server as a single process. On 2026-07-28 MCP connections, write
consent spans two requests and its state is held in process memory, so a
retry that lands on another worker is refused.

In OAuth mode, anyone who can reach `/register` can add a client
registration to `NZ_OPENBANK_MCP_STATE_DIR` without signing in. The server
keeps at most 500 unexpired registrations and refuses new ones beyond that
until older ones expire, 30 days after their last successful sign-in or token
refresh. Connectors already registered keep working, but a flood can block
new connectors until then, and other requests to the OAuth endpoints also
write state. The Caddy example rate limits those endpoints per client IP.
Bound the damage so a full disk cannot take down other services on the host:

- Put the state directory on its own small filesystem (a dedicated volume or
  a loop-mounted image of a few hundred MB is ample), or apply a filesystem
  project quota to it. For the container, back the state volume with a
  size-limited filesystem.
- Monitor its size and file count, and alert on sudden growth. Normal use is
  a few files per connected client and session.

If it fills anyway, sign-in fails until space is freed; deleting the
`oauth-proxy/` directory clears it at the cost of every connector signing in
again (see `docs/secrets-operations.md`).

Apart from the public HTTPS deployment below, do not expose this banking MCP
surface through Caddy, nginx, ngrok, or another internet-reachable reverse
proxy. A public endpoint turns a local personal-banking tool into a remote
attack surface.

The public HTTPS deployment in `docs/public-https-streamable-http.md` is the
documented way to expose the server to web connectors. It requires OAuth mode
for ChatGPT and Claude web connectors, public HTTPS, a backend listener bound
only to loopback or a private interface, and the same read-only defaults
above. Bearer mode remains
available for approved clients that cannot use OAuth.

## Client Paths

Documented client paths:

- Local stdio for Claude Code, Claude Desktop, and local MCP hosts.
- OpenAI Secure MCP Tunnel for ChatGPT Business, when the workspace and
  Platform org can be associated. It needs no public listener.
- Public HTTPS with OAuth for web connectors (claude.ai, ChatGPT, grok.com)
  that must reach the server from the vendor cloud.

Example public HTTPS OAuth connector URL:

```text
https://mcp.example.com/openbank-mcp/mcp
```

## Operator-Owned Values

The operator provides these values on the host, at the point of live
configuration:

- Akahu app token
- Akahu user token
- OpenAI tunnel ID
- OpenAI runtime API key
- HTTP MCP bearer token for approved legacy bearer-mode clients
- Google OAuth client ID and client secret for public web connector OAuth mode
- Google account allowlist values for public web connector OAuth mode

They never go into the repository, issues or pull requests. OpenAI admin keys
are for operator setup tasks only and must not be stored in a long-running
service environment.

## Validation Gate

Run the standard local gate before merging deployment-related changes:

```bash
uv run ruff check .
uv run mypy src
uv run pytest
uv run bandit -r src
uv export --frozen --no-emit-project --all-extras --format requirements-txt \
  | uv run pip-audit --strict --disable-pip --require-hashes -r /dev/stdin
```

`uv run pytest` enforces 100% line and branch coverage for the Python package.
Documentation-only changes should still run the same gate before merge so the
deployment branch proves it is based on a healthy source tree.

For a bearer-mode public HTTPS deployment, also verify:

```bash
curl -i -X POST https://mcp.example.com/openbank-mcp/mcp \
  -H 'Content-Type: application/json' \
  -d '{}'
/opt/nz-openbank-mcp/.venv/bin/fastmcp list \
  --server-spec https://mcp.example.com/openbank-mcp/mcp \
  --transport http \
  --auth "$NZ_OPENBANK_MCP_BEARER_TOKEN" \
  --json
```

The first command must return HTTP 401. The second must list 14 tools. For
OAuth mode, verify the well-known metadata and connector flow in
`docs/public-https-streamable-http.md` and `docs/connector-verification.md`.

## Changing A Live Deployment

Repository changes do not change a running host. The operator updates the
deployed source, installs secrets and enables writes on the host.

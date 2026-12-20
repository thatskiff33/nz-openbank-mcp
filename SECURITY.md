# Security Policy

## Reporting a vulnerability

Report vulnerabilities privately through GitHub:
[Report a vulnerability](https://github.com/thatskiff33/nz-openbank-mcp/security/advisories/new).

Please do not open a public issue, pull request or discussion for a suspected
vulnerability. Include the affected version, how the server was launched (stdio
plugin, Desktop Extension, or HTTP mode), and steps to reproduce.

Never include real Akahu tokens, bearer tokens, OAuth secrets, account numbers,
or transaction data in a report. Use synthetic values; if a real credential was
exposed, revoke it first (see [docs/secrets-operations.md](docs/secrets-operations.md)).

Expect an acknowledgement within 7 days. Fixes are released as a new patch
version and described in a GitHub Security Advisory once users can upgrade.

## Supported versions

Only the latest release on PyPI and GitHub Releases receives security fixes.
Upgrade before reporting if you are on an older version.

## Security model

The [threat model](https://github.com/thatskiff33/nz-openbank-mcp/blob/main/docs/threat-model.md) covers assets, trust
boundaries, mitigations and residual risks in detail.

- **Read-only by default.** `AKAHU_READ_ONLY=true` makes every write tool refuse
  before any network call.
- **Consent-gated writes.** With writes enabled, each write asks the user to
  confirm through the MCP host. `AKAHU_AUTOMATION_BYPASS=true` skips the prompt
  only for the account-refresh tools, and is rejected while read-only is on.
- **Pinned upstream.** Akahu tokens are only sent to `https://api.akahu.io`
  unless `AKAHU_ALLOW_CUSTOM_BASE_URL=true` is set in the process environment.
  The server never reads a `.env` file from the working directory.
- **Local by default.** The stdio server (plugin and Desktop Extension) has no
  network listener. In Claude Code and the Desktop Extension, tokens come from
  the host's keychain-backed settings, and Cursor keeps them in its plugin
  settings. Codex, Grok Build and a plain `uvx` or `npx` run read them from
  the environment the server starts in.
- **HTTP mode** is opt-in and requires authentication:
  - `bearer`: a static token of at least 32 characters, compared in constant time.
  - `oauth`: the server is the OAuth authorization server with Google as the
    identity provider. Access is limited to allowlisted verified emails or
    Google Workspace domains (hosted-domain claim); client redirect URIs are
    limited to an allowlist (the Claude, ChatGPT and Cursor connector callbacks
    and loopback by default); tokens are signed with an explicit key and OAuth
    state is stored encrypted.
- **No logging of secrets or financial data.** Tokens are held as secret types,
  hidden from reprs and validation errors. Balances and transaction contents
  are not logged; request paths, which can include Akahu account and
  transaction IDs, are.

## Verifying releases

From the first release after 0.1.7, every file attached to a GitHub Release
(the wheel, the sdist and the `.mcpb`) comes with:

- `<file>.sigstore.json`, a Sigstore signature bundle for that file;
- `nz-openbank-mcp-X.Y.Z.intoto.jsonl`, one SLSA build provenance attestation
  covering all of them.

Releases up to 0.1.7 have neither file. Where they have build provenance, it
is in GitHub's attestation store only, so check it with step 3 without
`--bundle`.

Both are made keyless by `.github/workflows/release.yml` run from the release
tag, so the signing identity is
`https://github.com/thatskiff33/nz-openbank-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z`
and the issuer is `https://token.actions.githubusercontent.com`. Replace
`X.Y.Z` with the version below.

1. Download the release files:

   ```bash
   gh release download vX.Y.Z -R thatskiff33/nz-openbank-mcp
   ```

   Or download them from the
   [Releases page](https://github.com/thatskiff33/nz-openbank-mcp/releases).

2. Check a file's signature with [cosign](https://github.com/sigstore/cosign)
   3.1.6 or later:

   ```bash
   cosign verify-blob nz-openbank-mcp-X.Y.Z.mcpb \
     --bundle nz-openbank-mcp-X.Y.Z.mcpb.sigstore.json \
     --certificate-oidc-issuer https://token.actions.githubusercontent.com \
     --certificate-identity https://github.com/thatskiff33/nz-openbank-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z
   ```

   It prints `Verified OK`. Check the wheel
   (`nz_openbank_mcp-X.Y.Z-py3-none-any.whl`) and the sdist
   (`nz_openbank_mcp-X.Y.Z.tar.gz`) the same way, each with its own
   `.sigstore.json`. Do not loosen the identity (for example with
   `--certificate-identity-regexp`); if it fails on the identity, cosign's
   error names the identity it found.

3. Check the build provenance with the GitHub CLI (signed in):

   ```bash
   gh attestation verify nz-openbank-mcp-X.Y.Z.mcpb \
     --repo thatskiff33/nz-openbank-mcp \
     --bundle nz-openbank-mcp-X.Y.Z.intoto.jsonl \
     --signer-workflow thatskiff33/nz-openbank-mcp/.github/workflows/release.yml \
     --source-ref refs/tags/vX.Y.Z
   ```

   The same file checks the wheel and the sdist. Without `--bundle`, the
   command fetches the attestation from GitHub's attestation store instead.

4. Releases are immutable once published. To check that the release and a
   file you hold are the ones GitHub recorded:

   ```bash
   gh release verify vX.Y.Z -R thatskiff33/nz-openbank-mcp
   gh release verify-asset vX.Y.Z nz-openbank-mcp-X.Y.Z.mcpb -R thatskiff33/nz-openbank-mcp
   ```

## Out of scope

- Vulnerabilities in the Akahu API or the banks behind it; report those to
  Akahu.
- Issues that require an attacker who already controls the server's process
  environment, env file, or host.

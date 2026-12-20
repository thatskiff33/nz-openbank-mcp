# Secrets, Rotation, And Incident Runbook

This runbook covers operator-managed deployment secrets for `nz-openbank-mcp`. It
preserves the read-only default and avoids public MCP exposure.

## References

- Akahu Personal Apps: https://developers.akahu.nz/docs/personal-apps
- Akahu Personal Apps advanced security: https://developers.akahu.nz/docs/personal-apps-advanced
- Akahu revoke token endpoint: https://developers.akahu.nz/reference/delete_token
- Google OAuth token revocation: https://developers.google.com/identity/protocols/oauth2/web-server#tokenrevoke
- OpenAI Runtime API keys: https://platform.openai.com/settings/organization/api-keys
- OpenAI Tunnels management: https://platform.openai.com/settings/organization/tunnels

## Secret Locations

The live secret files are:

```text
/etc/nz-openbank-mcp/nz-openbank.env
/etc/nz-openbank-mcp/nz-openbank-tunnel.env
/etc/nz-openbank-mcp/nz-openbank-http.env
```

`nz-openbank.env` is shared by both units and contains only Akahu values:

- `AKAHU_APP_TOKEN`
- `AKAHU_USER_TOKEN`
- safety and logging settings

`nz-openbank-tunnel.env` is loaded only by `nz-openbank-tunnel.service`, so
the HTTP process never receives the OpenAI runtime key:

- `CONTROL_PLANE_TUNNEL_ID`
- `CONTROL_PLANE_API_KEY`
- `tunnel-client` logging settings

The tunnel launches the stdio server as a child process that takes its Akahu
values from the tunnel's environment, so treat that child as able to see
`CONTROL_PLANE_API_KEY` too.

`nz-openbank-http.env` is loaded only by `nz-openbank-http.service`, which runs
under its own dynamic user, so the tunnel process cannot read
`NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET`, `NZ_OPENBANK_MCP_JWT_SIGNING_KEY`,
`NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` or `NZ_OPENBANK_MCP_BEARER_TOKEN`.

The systemd unit is:

```text
/etc/systemd/system/nz-openbank-tunnel.service
```

The unit must reference the env files. It must not contain token values.

The server does not read this file by itself. systemd loads it through
`EnvironmentFile=`; for manual runs, either source it into the shell or set
`AKAHU_ENV_FILE=/etc/nz-openbank-mcp/nz-openbank.env`. It never reads a `.env`
from the working directory.

## Permissions

Set root ownership and service-group read access:

```bash
sudo install -d -o root -g nz-openbank-mcp -m 0750 /etc/nz-openbank-mcp
sudo chown root:nz-openbank-mcp /etc/nz-openbank-mcp/nz-openbank.env
sudo chmod 0640 /etc/nz-openbank-mcp/nz-openbank.env
sudo chown root:root /etc/nz-openbank-mcp/nz-openbank-tunnel.env
sudo chmod 0600 /etc/nz-openbank-mcp/nz-openbank-tunnel.env
sudo chown root:root /etc/nz-openbank-mcp/nz-openbank-http.env
sudo chmod 0600 /etc/nz-openbank-mcp/nz-openbank-http.env
```

Verify permissions without printing secret values:

```bash
sudo stat -c '%U:%G %a %n' /etc/nz-openbank-mcp /etc/nz-openbank-mcp/*.env
sudo namei -l /etc/nz-openbank-mcp/nz-openbank.env
```

Expected pass:

```text
root:nz-openbank-mcp 750 /etc/nz-openbank-mcp
root:root 600 /etc/nz-openbank-mcp/nz-openbank-http.env
root:root 600 /etc/nz-openbank-mcp/nz-openbank-tunnel.env
root:nz-openbank-mcp 640 /etc/nz-openbank-mcp/nz-openbank.env
```

Confirm the shared file holds no OpenAI tunnel values. Hosts set up before the
split kept `CONTROL_PLANE_TUNNEL_ID`, `CONTROL_PLANE_API_KEY`, `LOG_LEVEL` and
`LOG_FORMAT` in `nz-openbank.env`; move them to `nz-openbank-tunnel.env`.

```bash
sudo grep -cE '^(CONTROL_PLANE_|LOG_LEVEL=|LOG_FORMAT=)' /etc/nz-openbank-mcp/nz-openbank.env || true
```

Expected pass:

```text
0
```

Verify the read-only safety defaults:

```bash
sudo grep -E '^(AKAHU_READ_ONLY|AKAHU_AUTOMATION_BYPASS)=' /etc/nz-openbank-mcp/nz-openbank.env
```

Expected pass:

```text
AKAHU_READ_ONLY=true
AKAHU_AUTOMATION_BYPASS=false
```

## Stop And Restart The Service

Temporarily stop the tunnel before rotating a secret:

```bash
sudo systemctl stop nz-openbank-tunnel.service
systemctl is-active nz-openbank-tunnel.service || true
```

Expected stopped state:

```text
inactive
```

Restart after updating the env file:

```bash
sudo systemctl restart nz-openbank-tunnel.service
sudo systemctl status nz-openbank-tunnel.service --no-pager
```

Confirm readiness:

```bash
sudo cat /run/nz-openbank-mcp/tunnel-health.url
curl -fsS "$(sudo cat /run/nz-openbank-mcp/tunnel-health.url)/readyz"
```

## Rotate Akahu User Access Token

Use this when `AKAHU_USER_TOKEN` is exposed, suspected stale, or intentionally
rotated.

1. Stop the service.
2. Sign in to https://my.akahu.nz/developers.
3. In the Personal App settings, use the Danger Zone option to regenerate the
   User Access Token.
4. Open the host env file with `sudoedit`:

   ```bash
   sudoedit /etc/nz-openbank-mcp/nz-openbank.env
   ```

5. Replace only `AKAHU_USER_TOKEN`.
6. Confirm the safety defaults are still set to read-only:

   ```bash
   sudo grep -E '^(AKAHU_READ_ONLY|AKAHU_AUTOMATION_BYPASS)=' /etc/nz-openbank-mcp/nz-openbank.env
   ```

7. Restart the service.
8. Run:

   ```bash
   set -a
   . /etc/nz-openbank-mcp/nz-openbank.env
   . /etc/nz-openbank-mcp/nz-openbank-tunnel.env
   set +a
   tunnel-client doctor --profile nz-openbank --profile-dir /etc/tunnel-client/profiles --explain
   ```

Akahu states regenerated User Access Tokens take effect immediately. Old token
use should return `401 Unauthorized`.

## Rotate Akahu App Token

Use this when `AKAHU_APP_TOKEN` is exposed or the Personal App itself may be
compromised.

1. Stop the service.
2. Sign in to https://my.akahu.nz/developers.
3. If the Developers page offers an App ID Token regeneration action, use it
   and update `AKAHU_APP_TOKEN` in `/etc/nz-openbank-mcp/nz-openbank.env`.
4. If no App ID Token regeneration action is available, delete the Personal App
   from the Danger Zone and create a new Personal App. This revokes the old app
   credentials.
5. Update both `AKAHU_APP_TOKEN` and `AKAHU_USER_TOKEN` if the new app flow
   shows both values.
6. Preserve:

   ```text
   AKAHU_READ_ONLY=true
   AKAHU_AUTOMATION_BYPASS=false
   ```

7. Restart and verify readiness.

Deleting a Personal App revokes its credentials immediately. Treat this as a
breaking change until the new values are installed and the connector is
verified.

## Rotate OAuth JWT Signing Key

Use this when `NZ_OPENBANK_MCP_JWT_SIGNING_KEY` is exposed or intentionally
rotated. Every token the server has issued stops working, so each connector
signs in again. Stored state stays readable, because
`NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` encrypts it.

If the signing key was exposed while it still encrypted the state (before the
move to a separate state key, or while it was set as
`NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS`), treat the state as exposed
too and also follow "Rotate OAuth state encryption key after exposure" below.

1. Generate a new key:

   ```bash
   openssl rand -base64 48
   ```

2. Stop `nz-openbank-http.service`.
3. Replace only `NZ_OPENBANK_MCP_JWT_SIGNING_KEY` with `sudoedit
   /etc/nz-openbank-mcp/nz-openbank-http.env`.
4. If the env file itself was exposed, the state encryption key in it was
   exposed too. Also follow "Rotate OAuth state encryption key after
   exposure" below, and rotate the Google client secret.
5. Start the service and reconnect each connector.

## Move To A Separate State Encryption Key

Releases before `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` existed encrypted
`/var/lib/nz-openbank-http/oauth-proxy` with a key derived from the signing
key. OAuth mode now refuses to start until the state encryption key is set.
To upgrade and keep existing sessions:

1. Generate a new key with `openssl rand -base64 48`.
2. With `sudoedit /etc/nz-openbank-mcp/nz-openbank-http.env`, set
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` to the new key and
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` to the current value of
   `NZ_OPENBANK_MCP_JWT_SIGNING_KEY`. Leave the signing key unchanged.
3. Restart `nz-openbank-http.service`. The startup log reports how many
   entries it re-encrypted with the new key. Confirm a connector still works.
4. After that one restart, remove
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` and restart again.

If step 3 instead warns that entries could not be decrypted and reports none
re-encrypted, check the value of `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS`
before removing it.

Copies of the state directory taken before this change, including backups,
stay decryptable with the signing key. Rotate the signing key (above) once the
move is finished if such copies could have left your control.

If the signing key has been exposed, do not carry it over as the previous key.
Set only `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY`, follow "Rotate OAuth state
encryption key after exposure" below from step 4, then rotate the signing key
(above).

## Rotate OAuth State Encryption Key

`/var/lib/nz-openbank-http/oauth-proxy` holds client registrations, pending
authorization codes, token mappings and the upstream Google access and refresh
tokens, all encrypted with a key derived from
`NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY`. Anyone holding that key and a copy of
the directory (including backups) can decrypt them. The server also decrypts
with `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` when it is set, and at
startup re-encrypts every entry that key decrypts with the current key. Entries
neither key decrypts are read as misses, so the affected connector registers
and signs in again; each startup logs a warning with their number.

Routine rotation, which keeps sessions:

1. Generate a new key with `openssl rand -base64 48`.
2. With `sudoedit /etc/nz-openbank-mcp/nz-openbank-http.env`, move the current
   value of `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` to
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` and set
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` to the new key.
3. Restart `nz-openbank-http.service`. The startup log reports how many
   entries it re-encrypted with the new key. Confirm a connector still works.
   If it also warns that entries could not be decrypted, check the value of
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS`.
4. After one restart that logs the rotation, remove
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` and restart.

Rotate OAuth state encryption key after exposure:

1. Generate a new key with `openssl rand -base64 48`.
2. Stop `nz-openbank-http.service`.
3. Replace `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` and make sure
   `NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS` is not set.
4. Remove the old encrypted state, as in
   [Sign Out Every Connector](#sign-out-every-connector):

   ```bash
   sudo rm -rf /var/lib/nz-openbank-http/oauth-proxy
   ```

5. Rotate the Google client secret (below) and ask each allowed user to
   remove the app's access at https://myaccount.google.com/permissions, which
   revokes the stored Google refresh tokens. The server requests only
   `openid email profile`.
6. Start the service and reconnect each connector.

## Rotate Google OAuth Client Secret

The signing key is independent of the Google client secret, so rotating the
secret does not sign connectors out.

1. In Google Cloud Console, open the OAuth client and add a new secret.
2. Replace `NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET` with `sudoedit
   /etc/nz-openbank-mcp/nz-openbank-http.env`.
3. Restart `nz-openbank-http.service` and confirm a connector still works.
4. Disable and delete the old secret in Google Cloud Console.

## Rotate HTTP Bearer Token

Use this when `NZ_OPENBANK_MCP_BEARER_TOKEN` is exposed, a bearer-mode client
is retired, or on a schedule. The token never expires, so rotation is the only
way to end access for anyone who holds it. The server reads it once at startup
and accepts exactly one value, so there is no overlap: each client fails from
the restart until it is updated.

1. Generate a new token:

   ```bash
   openssl rand -base64 48
   ```

2. Keep the old token in a shell variable for the check in step 7, without
   printing it:

   ```bash
   OLD_TOKEN=$(sudo sed -n 's/^NZ_OPENBANK_MCP_BEARER_TOKEN=//p' /etc/nz-openbank-mcp/nz-openbank-http.env)
   case $OLD_TOKEN in
     *[!!-~]*|*[\"\']*) echo "not captured: stop and check the env file" ;;
     *) [ "${#OLD_TOKEN}" -ge 32 ] && echo captured || echo "not captured: stop and check the env file" ;;
   esac
   ```

   This works only if the value is set once, unquoted, under
   `NZ_OPENBANK_MCP_BEARER_TOKEN`, with no spaces or Windows line endings. If
   it prints `not captured`, the check in step 7 would pass for the wrong
   reason.

3. Replace only `NZ_OPENBANK_MCP_BEARER_TOKEN` with `sudoedit
   /etc/nz-openbank-mcp/nz-openbank-http.env`. Remove any
   `OPENBANK_MCP_BEARER_TOKEN` line: the server reads that older name when the
   `NZ_OPENBANK_MCP_` one is absent.
4. Restart the service:

   ```bash
   sudo systemctl restart nz-openbank-http.service
   sudo systemctl status nz-openbank-http.service --no-pager
   ```

5. Update the `Authorization: Bearer` value in each client's configuration.
6. Confirm each client connects and lists its tools.
7. Confirm the old token is refused and the new one is accepted. Adjust
   host, port and path if `NZ_OPENBANK_MCP_HTTP_HOST`, `_PORT` or `_PATH`
   differ from the defaults.

   ```bash
   NEW_TOKEN=$(sudo sed -n 's/^NZ_OPENBANK_MCP_BEARER_TOKEN=//p' /etc/nz-openbank-mcp/nz-openbank-http.env)
   case $NEW_TOKEN in
     *[!!-~]*|*[\"\']*) echo "not captured: stop and check the env file" ;;
     *) [ "${#NEW_TOKEN}" -ge 32 ] && echo captured || echo "not captured: stop and check the env file" ;;
   esac
   for TOKEN in "$OLD_TOKEN" "$NEW_TOKEN"; do
     curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8091/mcp \
       -H "Authorization: Bearer $TOKEN" \
       -H 'Content-Type: application/json' \
       -H 'Accept: application/json, text/event-stream' \
       -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"rotation-check","version":"1"}}}'
   done
   unset OLD_TOKEN NEW_TOKEN TOKEN
   ```

   Expected result: `401` for the old token, then `200` for the new one.

## Sign Out Every Connector

Use this to end every OAuth connector session when the signing key has not
leaked: a lost or compromised device, a removed user, or a suspected session
theft. It deletes the encrypted client registrations, issued token mappings
and stored Google tokens. Every connector's access and refresh tokens stop
working at once, because the server checks each request against that state.
Connectors then re-register and their users sign in again.

1. Stop the service:

   ```bash
   sudo systemctl stop nz-openbank-http.service
   ```

2. Delete the OAuth state. The path is `oauth-proxy/` under
   `NZ_OPENBANK_MCP_STATE_DIR`, which the systemd unit sets to
   `/var/lib/nz-openbank-http`:

   ```bash
   sudo rm -rf /var/lib/nz-openbank-http/oauth-proxy
   ```

3. Start the service. It recreates the directory at mode 0700:

   ```bash
   sudo systemctl start nz-openbank-http.service
   ```

4. Reconnect each connector you still want.

There is no per-user or per-connector sign-out; this removes every session.
If the signing key may have leaked, use
[Rotate OAuth JWT Signing Key](#rotate-oauth-jwt-signing-key) instead. If the
whole env file may have leaked, the state encryption key in it leaked too:
also follow "Rotate OAuth state encryption key after exposure" in
[Rotate OAuth State Encryption Key](#rotate-oauth-state-encryption-key).

## Remove An Allowlisted User

The allowlist is read once, when the process starts, so editing it has no
effect until a restart. After the restart, every request checks the Google
account behind the connector's token against the new allowlist, and the
removed user's requests get `401`.

1. Remove the address from `NZ_OPENBANK_MCP_ALLOWED_USERS` with `sudoedit
   /etc/nz-openbank-mcp/nz-openbank-http.env`. If the user is admitted through
   `NZ_OPENBANK_MCP_ALLOWED_DOMAINS`, either remove the whole domain or remove
   their account from that Google Workspace.
2. Restart the service:

   ```bash
   sudo systemctl restart nz-openbank-http.service
   ```

3. Ask the removed user to remove the app at
   https://myaccount.google.com/permissions.

The removed user's Google tokens stay encrypted in `oauth-proxy/` until they
expire, although the server no longer accepts them. To delete them now, follow
[Sign Out Every Connector](#sign-out-every-connector) instead of a plain
restart; the remaining users sign in again.

## If A Connector Account Or Device Is Compromised

Use this when a Claude or ChatGPT account connected to this server, or a
device signed in to one, may be in someone else's hands. The connector holds
tokens issued by this server; it never receives the Akahu tokens.

1. Stop the service:

   ```bash
   sudo systemctl stop nz-openbank-http.service
   ```

2. Revoke the app's access in the Google account the connector signed in
   with, at https://myaccount.google.com/permissions. Google invalidates the
   access and refresh tokens it issued to the app for that account, including
   the ones the server stores.
3. Delete the OAuth state, as in
   [Sign Out Every Connector](#sign-out-every-connector), but leave the
   service stopped:

   ```bash
   sudo rm -rf /var/lib/nz-openbank-http/oauth-proxy
   ```

   Do this even after step 2. The server checks the Google access token with
   Google on every request, without caching, but Google states that
   revocation "might take some time" to take full effect and gives no upper
   bound. Until Google rejects it, an access token already issued can keep
   working for up to the `expires_in` in Google's token response (3920
   seconds, about an hour, in Google's examples). Deleting the server-side
   state ends access at once.
4. Secure the connector account itself (password, sessions, second factor).
   Sign the compromised device out of the Google account at
   https://myaccount.google.com/device-activity and change the Google
   password. A device still signed in to Google could otherwise register a
   new connector as soon as the service is back.
5. Only then start the service and reconnect each connector you still want:

   ```bash
   sudo systemctl start nz-openbank-http.service
   ```

6. Rotate the Akahu user token as a precaution, as in
   [Rotate Akahu User Access Token](#rotate-akahu-user-access-token).
   `nz-openbank.env` is shared, so restart both services afterwards:

   ```bash
   sudo systemctl restart nz-openbank-tunnel.service nz-openbank-http.service
   ```

7. Review recent Akahu activity. The server logs each Akahu call's method,
   path and status at the default `INFO` level. Writes are `POST` lines for
   `/refresh`, `/support/...` and `/verify/name`; `POST /transactions/ids` is
   a read. The command also reads the tunnel unit's journal (to confirm that
   `tunnel-client` forwards the server's log lines):

   ```bash
   sudo journalctl -u nz-openbank-http.service -u nz-openbank-tunnel.service \
     --since '-7 days' --no-pager | grep -E ' (GET|POST) /' || true
   ```

   Look for calls outside the times you used the connector. Also confirm
   `AKAHU_READ_ONLY=true` and `AKAHU_AUTOMATION_BYPASS=false` are still set,
   as in [Permissions](#permissions), and check the accounts for
   transactions you do not recognise.

## Back Up The State Directory

Exclude `oauth-proxy/` from every backup of the state directory. It holds
connector sessions and Google tokens, encrypted with a key derived from
`NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY` (from `NZ_OPENBANK_MCP_JWT_SIGNING_KEY`
in releases before the state key existed), so a backup of it plus that key
decrypts all of them, and a backup outlives a sign-out or key rotation done on
the host. Losing it only means connectors re-register and users sign in again.

With `DynamicUser=yes`, systemd keeps the directory at
`/var/lib/private/nz-openbank-http` and links `/var/lib/nz-openbank-http` to
it. Exclude both paths:

```text
/var/lib/nz-openbank-http/oauth-proxy
/var/lib/private/nz-openbank-http/oauth-proxy
```

If `oauth-proxy/` is already in a backup, delete those copies. If the env file
could also be in a backup (for example, a backup of `/etc/nz-openbank-mcp`),
follow "Rotate OAuth state encryption key after exposure" in
[Rotate OAuth State Encryption Key](#rotate-oauth-state-encryption-key) and
[Rotate OAuth JWT Signing Key](#rotate-oauth-jwt-signing-key) as well. A copy
of `oauth-proxy/` made before the move to a separate state key decrypts with
the signing key, so if the signing key alone could be in a backup alongside
such a copy, follow the state exposure steps too.

## Rotate OpenAI Runtime API Key

Use this when `CONTROL_PLANE_API_KEY` is exposed, intentionally rotated, or the
runtime principal changes.

1. Open https://platform.openai.com/settings/organization/api-keys.
2. Create a new Runtime API key for the tunnel daemon principal.
3. Confirm the principal has Tunnels Read + Use for the target tunnel.
4. Stop the service.
5. Edit the tunnel env file:

   ```bash
   sudoedit /etc/nz-openbank-mcp/nz-openbank-tunnel.env
   ```

6. Replace only `CONTROL_PLANE_API_KEY`.
7. Restart the service.
8. Run:

   ```bash
   set -a
   . /etc/nz-openbank-mcp/nz-openbank.env
   . /etc/nz-openbank-mcp/nz-openbank-tunnel.env
   set +a
   tunnel-client doctor --profile nz-openbank --profile-dir /etc/tunnel-client/profiles --explain
   ```

9. Revoke the old Runtime API key in the OpenAI dashboard after the new key is
   verified.

If the old runtime key is known to be exposed, revoke it first and accept the
temporary outage.

## Admin API Key Rule

OpenAI Admin API keys are for short-lived tunnel management commands only. They
must not be stored in systemd or in any env file under `/etc/nz-openbank-mcp`.

Safe check for accidental admin-key variable names:

```bash
sudo grep -RIn 'OPENAI_ADMIN_KEY' /etc/systemd/system/nz-openbank-tunnel.service /etc/nz-openbank-mcp || true
```

Expected pass: no output.

If an Admin API key was pasted into the host, revoke it from the OpenAI dashboard
and remove it from shell history or logs as described below.

## If A Token Is Pasted Into Shell History Or Logs

Do not rely on deleting history as the only fix. Rotate or revoke the exposed
secret first.

Stop the service if the exposed value is currently active:

```bash
sudo systemctl stop nz-openbank-tunnel.service
```

Inspect shell history with variable values redacted:

```bash
history | sed -E 's/((AKAHU_(APP|USER)_TOKEN|CONTROL_PLANE_API_KEY|OPENAI_ADMIN_KEY)=)[^[:space:]]+/\1REDACTED/g' \
  | grep -E 'AKAHU_(APP|USER)_TOKEN|CONTROL_PLANE_API_KEY|OPENAI_ADMIN_KEY' || true
```

Delete matching shell history entries by number, newest first, then write the
updated history file:

```bash
history -d LINE_NUMBER
history -w
```

Inspect recent service logs with variable assignments redacted:

```bash
sudo journalctl -u nz-openbank-tunnel.service --since today --no-pager \
  | sed -E 's/((AKAHU_(APP|USER)_TOKEN|CONTROL_PLANE_API_KEY|OPENAI_ADMIN_KEY)=)[^[:space:]]+/\1REDACTED/g' \
  | grep -E 'AKAHU_(APP|USER)_TOKEN|CONTROL_PLANE_API_KEY|OPENAI_ADMIN_KEY' || true
```

Expected pass: no output.

If logs contain secret material, rotate or revoke the affected secret. Do not
paste the log line into an issue or PR.

## Confirm No Public MCP Endpoint Exists

The expected deployment has only outbound tunnel traffic plus loopback health
and admin surfaces.

List listening sockets:

```bash
sudo ss -ltnp
```

Check tunnel-client listeners:

```bash
sudo ss -ltnp | grep tunnel-client || true
```

Expected pass: any `tunnel-client` listener is bound to `127.0.0.1` or `::1`.

Check common public reverse-proxy configs for accidental MCP routing:

```bash
sudo grep -RInE 'nz-openbank|tunnel-client|mcp|127\.0\.0\.1:8080|8080' /etc/caddy /etc/nginx 2>/dev/null || true
docker ps --format '{{.Names}} {{.Ports}}' | grep -Ei 'akahu|mcp|8080' || true
```

Expected pass: no unplanned Caddy, nginx, Docker, or ngrok-style route
forwards public traffic to this MCP service. The only planned public route is
the authenticated public HTTPS deployment in `docs/public-https-streamable-http.md`.

## Do Not Do This

- Do not expose `nz-openbank-mcp` through public Caddy or nginx routing except
  for the authenticated public HTTPS deployment documented in
  `docs/public-https-streamable-http.md`.
- Do not use ngrok or another public tunnel for this banking MCP surface.
- Do not put OpenAI Admin API keys in systemd, env files, wrapper scripts, or
  shell profiles.
- Do not set `AKAHU_READ_ONLY=false` as part of secret rotation.
- Do not paste token values into GitHub issues, PRs, ChatGPT, Claude, or logs.
- Do not fix a connector problem by publishing an ad hoc public MCP endpoint.

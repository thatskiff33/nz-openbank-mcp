"""Inbound authentication for Streamable HTTP MCP deployments."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import json
import logging
import os
import stat
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, SupportsFloat, cast, override
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from fastmcp.server.auth import AccessToken as FastMCPAccessToken
from fastmcp.server.auth import AuthProvider
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.oauth_proxy.models import ProxyDCRClient
from fastmcp.server.auth.providers.google import GoogleProvider
from key_value.aio.protocols import AsyncKeyValue
from key_value.aio.stores.filetree import (
    FileTreeStore,
    FileTreeV1CollectionSanitizationStrategy,
    FileTreeV1KeySanitizationStrategy,
)
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from mcp.server.auth.provider import AccessToken as McpAccessToken
from mcp.server.auth.provider import (
    AuthorizationCode,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import SecretStr
from starlette.routing import Route

from nz_openbank_mcp.config import DEFAULT_SESSION_DAYS

logger = logging.getLogger(__name__)

GOOGLE_OAUTH_SCOPES = ["openid", "email", "profile"]
SECONDS_PER_DAY = 24 * 60 * 60
# Unchanged from when the signing key encrypted the state directory, so that key
# still works as a previous key while migrating to a separate one.
STATE_STORAGE_SALT = "nz-openbank-mcp-oauth-storage"

# FastMCP's OAuth proxy keeps dynamic client registrations in this collection
# with no expiry of its own.
CLIENT_REGISTRATION_COLLECTION = "mcp-oauth-proxy-clients"
CLIENT_REGISTRATION_TTL_SECONDS = 30 * 24 * 60 * 60
# `/register` refuses new clients while this many unexpired registrations are stored.
MAX_CLIENT_REGISTRATIONS = 500


class StaticBearerAuthProvider(AuthProvider):
    """Authenticate HTTP MCP requests against one configured bearer token."""

    def __init__(self, bearer_token: SecretStr) -> None:
        super().__init__()
        self._expected = bearer_token.get_secret_value().encode("utf-8")

    async def verify_token(self, token: str) -> FastMCPAccessToken | None:
        """Return access metadata only when the supplied bearer token matches.

        Compares UTF-8 bytes: hmac.compare_digest raises on non-ASCII str.
        """
        supplied = token.encode("utf-8", errors="surrogatepass")
        if hmac.compare_digest(supplied, self._expected):
            return FastMCPAccessToken(
                token=token,
                client_id="nz-openbank-mcp-http",
                scopes=[],
            )
        return None


@dataclass(frozen=True)
class StateRotation:
    """Counts from one pass over the stored entries."""

    rotated: int
    current: int
    undecryptable: int
    unencrypted: int


class DurableOAuthStorage(FernetEncryptionWrapper):
    """Encrypted file store whose `cull()` deletes expired entries from disk.

    The file store drops an expired entry only when that key is read again, so
    write-once entries (codes, transactions, rotated tokens) need a sweep.

    `/register` is unauthenticated and FastMCP stores each registration with no
    expiry, so registrations get `CLIENT_REGISTRATION_TTL_SECONDS` here and
    abandoned ones are culled. The provider renews a registration after each
    successful sign-in or token refresh.
    """

    def __init__(
        self, files: FileTreeStore, directory: Path, fernets: Sequence[Fernet], registrations: Path
    ) -> None:
        super().__init__(
            key_value=files, fernet=MultiFernet(fernets), raise_on_decryption_error=False
        )
        self._files = files
        self._directory = directory
        self._fernets = list(fernets)
        self._registrations = registrations

    @override
    async def put(
        self,
        key: str,
        value: Mapping[str, Any],
        *,
        collection: str | None = None,
        ttl: SupportsFloat | None = None,
    ) -> None:
        await super().put(
            key=key, value=value, collection=collection, ttl=_registration_ttl(collection, ttl)
        )

    @override
    async def put_many(
        self,
        keys: Sequence[str],
        values: Sequence[Mapping[str, Any]],
        *,
        collection: str | None = None,
        ttl: SupportsFloat | None = None,
    ) -> None:
        await super().put_many(
            keys=keys, values=values, collection=collection, ttl=_registration_ttl(collection, ttl)
        )

    async def cull(self) -> None:
        await self._files.cull()

    async def live_registration_count(self) -> int:
        """Number of stored client registrations that have not expired."""
        return await asyncio.to_thread(_count_live_entries, self._registrations)

    async def expire_legacy_registrations(self) -> int:
        """Give each stored registration that has no expiry the registration TTL.

        Registrations stored before the TTL existed never expire otherwise.
        Only the plain expiry field is rewritten; the encrypted value is kept.
        Returns the number of registrations changed.
        """
        return await asyncio.to_thread(
            _add_missing_expiry, self._registrations, CLIENT_REGISTRATION_TTL_SECONDS
        )

    def rotate_entries(self) -> StateRotation:
        """Re-encrypt every stored entry under the newest key.

        FileTreeStore cannot list its keys, so this walks the entry files the
        store reads: regular `*.json` files directly inside each collection
        directory (collection `-info.json` files sit one level up). Entries the
        newest key decrypts are left alone, entries only an older key decrypts
        are re-encrypted in place, and entries no key decrypts are counted and
        left alone. Only the encrypted payload changes; expiry and the other
        fields are kept.
        """
        newest = self._fernets[0]
        every_key = MultiFernet(self._fernets)
        counts = dict.fromkeys(("rotated", "current", "undecryptable", "unencrypted"), 0)
        changed: set[Path] = set()
        for path in _entry_files(self._directory):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                value = entry["value"]
                if isinstance(value, dict) and "__encrypted_data__" not in value:
                    # The encryption wrapper passes such a value through as it is.
                    counts["unencrypted"] += 1
                    continue
                token = base64.b64decode(value["__encrypted_data__"], validate=True)
            except OSError, ValueError, KeyError, TypeError:
                counts["undecryptable"] += 1
                continue
            try:
                newest.decrypt(token)
            except InvalidToken:
                pass
            else:
                counts["current"] += 1
                continue
            try:
                rotated = every_key.rotate(token)
            except InvalidToken:
                counts["undecryptable"] += 1
                continue
            value["__encrypted_data__"] = base64.b64encode(rotated).decode("ascii")
            _replace_file(path, json.dumps(entry))
            changed.add(path.parent)
            counts["rotated"] += 1
        for directory in sorted(changed):
            _fsync_directory(directory)
        return StateRotation(**counts)


def _registration_ttl(collection: str | None, ttl: SupportsFloat | None) -> SupportsFloat | None:
    if ttl is None and collection == CLIENT_REGISTRATION_COLLECTION:
        return CLIENT_REGISTRATION_TTL_SECONDS
    return ttl


# What reading or rewriting a stray, corrupt or vanished registration file raises.
_UNREADABLE = (OSError, ValueError, AttributeError, TypeError)


def _count_live_entries(directory: Path) -> int:
    now = datetime.now(UTC)
    live = 0
    for path in directory.glob("*.json"):
        try:
            expires_at = json.loads(path.read_text(encoding="utf-8")).get("expires_at")
            if expires_at is None or datetime.fromisoformat(expires_at) > now:
                live += 1
        except FileNotFoundError:
            continue  # culled after the listing
        except _UNREADABLE:
            # Counted, so a stray or corrupt file cannot fail every registration.
            live += 1
    return live


def _add_missing_expiry(directory: Path, ttl_seconds: float) -> int:
    expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_seconds)).isoformat()
    changed = 0
    for path in directory.glob("*.json"):
        try:
            if path.is_symlink():
                continue
            entry = json.loads(path.read_text(encoding="utf-8"))
            if entry.get("expires_at") is not None:
                continue
            entry["expires_at"] = expires_at
            _replace_file(path, json.dumps(entry))
        except _UNREADABLE:
            logger.warning("Left OAuth client registration file %s unchanged", path.name)
            continue
        changed += 1
    return changed


def _entry_files(root: Path) -> list[Path]:
    # Symlinks are skipped: the store refuses any that lead outside its root,
    # and replacing one would turn its target into a readable entry.
    return [
        path
        for collection in sorted(root.iterdir())
        if collection.is_dir() and not collection.is_symlink()
        for path in sorted(collection.iterdir())
        if path.suffix == ".json" and stat.S_ISREG(path.lstat().st_mode)
    ]


def _replace_file(path: Path, text: str) -> None:
    """Write text over path atomically, keeping its permission bits."""
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _fsync_directory(directory: Path) -> None:
    # Makes the renames durable on POSIX. Windows cannot open a directory, and
    # a failure here leaves the renames done, only not yet flushed.
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def durable_client_storage(state_dir: Path, keys: Sequence[str]) -> DurableOAuthStorage:
    """Encrypted on-disk store for OAuth client registrations and upstream tokens.

    keys are newest first: writes use the first, reads accept any of them, so a
    previous key keeps existing entries readable during a rotation. Entries no
    key decrypts are read as misses, so clients re-register instead of the
    server failing.
    """
    # A str is a Sequence[str] too, and would make one key per character.
    if isinstance(keys, str):
        raise TypeError("keys must be a list of keys, not a single str")
    directory = state_dir / "oauth-proxy"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        collections = FileTreeV1CollectionSanitizationStrategy(directory)
        store = FileTreeStore(
            data_directory=directory,
            key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(directory),
            collection_sanitization_strategy=collections,
        )
    except OSError as exc:
        raise ValueError(
            f"NZ_OPENBANK_MCP_STATE_DIR is not writable: {state_dir} ({exc.strerror})"
        ) from exc
    fernets = [
        Fernet(key=derive_jwt_key(low_entropy_material=key, salt=STATE_STORAGE_SALT))
        for key in keys
    ]
    registrations = directory / collections.sanitize(value=CLIENT_REGISTRATION_COLLECTION)
    return DurableOAuthStorage(store, directory, fernets, registrations)


class AllowlistedGoogleOAuthProvider(GoogleProvider):
    """Google OAuth proxy that only accepts verified allowlisted accounts.

    Email entries match the verified email exactly. Domain entries match only
    Google's hosted-domain (hd) claim, so a consumer account registered on an
    address at an allowed domain is refused. The consent screen stays on: the
    redirect allowlist admits any Claude or ChatGPT account, not just the owner's.

    Client ID Metadata Documents (CIMD) are off: they would let an
    unauthenticated caller make the server fetch a URL of their choosing, and
    clients use dynamic registration when the metadata does not advertise CIMD.

    With durable storage, `/register` refuses new clients while
    `MAX_CLIENT_REGISTRATIONS` unexpired registrations are stored. Clients
    already registered keep working.
    """

    def __init__(  # noqa: PLR0913 - keyword-only settings passed straight through
        self,
        *,
        client_id: str,
        client_secret: str,
        base_url: str,
        allowed_users: Iterable[str],
        allowed_domains: Iterable[str],
        jwt_signing_key: str,
        allowed_redirect_uris: list[str],
        client_storage: AsyncKeyValue,
        session_days: int = DEFAULT_SESSION_DAYS,
    ) -> None:
        self._allowed_users = frozenset(_normalise_email(value) for value in allowed_users)
        self._allowed_domains = frozenset(_normalise_domain(value) for value in allowed_domains)
        self._registration_lock = asyncio.Lock()
        super().__init__(
            client_id=client_id,
            client_secret=client_secret,
            base_url=base_url,
            resource_base_url=base_url,
            issuer_url=base_url,
            required_scopes=GOOGLE_OAUTH_SCOPES,
            valid_scopes=GOOGLE_OAUTH_SCOPES,
            allowed_client_redirect_uris=allowed_redirect_uris,
            client_storage=client_storage,
            jwt_signing_key=jwt_signing_key,
            require_authorization_consent=True,
            enable_cimd=False,
            # FastMCP uses this as the session lifetime only while Google's token
            # response omits `refresh_expires_in`; a value there replaces it. The
            # deadline is set at sign-in and refreshes keep it.
            fallback_refresh_token_expiry_seconds=session_days * SECONDS_PER_DAY,
        )

    @override
    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Register a client unless the registration limit is reached.

        The lock makes the count and the write one step, so concurrent
        registrations cannot overshoot the limit.
        """
        storage = self._client_storage
        if not isinstance(storage, DurableOAuthStorage):
            await super().register_client(client_info)
            return
        async with self._registration_lock:
            stored = await storage.live_registration_count()
            if stored >= MAX_CLIENT_REGISTRATIONS:
                logger.warning(
                    "Refused an OAuth client registration: %d unexpired registrations "
                    "stored, limit %d. Registrations expire %d days after their last "
                    "sign-in or token refresh; deleting oauth-proxy/ in the state "
                    "directory clears them sooner and signs every connector out.",
                    stored,
                    MAX_CLIENT_REGISTRATIONS,
                    CLIENT_REGISTRATION_TTL_SECONDS // 86400,
                )
                raise RegistrationError(
                    "invalid_client_metadata",
                    "This server has too many client registrations. Try again later.",
                )
            await super().register_client(client_info)

    async def _renew_registration(self, client: OAuthClientInformationFull) -> None:
        """Restart a registration's expiry after a successful token exchange.

        Connectors refresh with their registered client ID and do not all
        register again on `invalid_client`, so a registration in use must not
        expire.
        """
        if isinstance(client, ProxyDCRClient) and client.client_id != self._upstream_client_id:
            await self._client_store.put(key=client.client_id, value=client)

    async def load_access_token(self, token: str) -> FastMCPAccessToken | None:
        """Return FastMCP-issued access only for an allowlisted Google email."""
        access = cast(
            FastMCPAccessToken | None,
            await super().load_access_token(token),
        )
        if access is None:
            return None
        if self._is_access_allowed(access):
            return access
        return None

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        """Issue connector tokens only when the Google account is allowlisted.

        The account is checked before the proxy stores anything, so a refused
        account leaves no upstream tokens, mappings or refresh entries at rest.
        The check after issuing stays as a second line of defence.
        """
        await self._refuse_unless_allowed(authorization_code)
        oauth_token = await super().exchange_authorization_code(client, authorization_code)
        if await self.load_access_token(oauth_token.access_token) is None:
            raise TokenError("invalid_grant", "Google account is not allowed")
        await self._renew_registration(client)
        return oauth_token

    @override
    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """Refresh tokens, then restart the client registration's expiry."""
        oauth_token = await super().exchange_refresh_token(client, refresh_token, scopes)
        await self._renew_registration(client)
        return oauth_token

    async def _refuse_unless_allowed(self, authorization_code: AuthorizationCode) -> None:
        code_model = await self._code_store.get(key=authorization_code.code)
        if code_model is None:
            return
        upstream_access = code_model.idp_tokens.get("access_token")
        validated = (
            await self._token_validator.verify_token(upstream_access)
            if isinstance(upstream_access, str) and upstream_access
            else None
        )
        if validated is None or not self._is_access_allowed(validated):
            await self._code_store.delete(key=authorization_code.code)
            raise TokenError("invalid_grant", "Google account is not allowed")

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        """Expose the path-aware authorization-server metadata alias."""
        routes = super().get_routes(mcp_path)
        issuer_path = urlparse(str(self.issuer_url)).path.rstrip("/")
        alias_path = f"/.well-known/oauth-authorization-server{issuer_path}"
        if issuer_path and not any(route.path == alias_path for route in routes):
            for route in routes:
                if route.path == "/.well-known/oauth-authorization-server":
                    routes.append(
                        Route(
                            path=alias_path,
                            endpoint=route.endpoint,
                            methods=route.methods,
                            name=route.name,
                            include_in_schema=route.include_in_schema,
                        )
                    )
                    break
        return routes

    def _is_access_allowed(self, access: McpAccessToken) -> bool:
        claims = _access_claims(access)
        email_claim = claims.get("email")
        if not isinstance(email_claim, str):
            return False
        if not _claim_is_true(claims.get("email_verified")):
            return False

        if _normalise_email(email_claim) in self._allowed_users:
            return True
        hosted_domain = _hosted_domain(claims)
        return hosted_domain is not None and hosted_domain in self._allowed_domains


def _normalise_email(value: str) -> str:
    """Normalize Google email claims for allowlist comparison."""
    return value.strip().lower()


def _normalise_domain(value: str) -> str:
    """Normalize Google hosted-domain allowlist entries."""
    return value.strip().lower().removeprefix("@")


def _hosted_domain(claims: Mapping[str, object]) -> str | None:
    """Google Workspace domain from the userinfo response, if the account has one."""
    user_data = claims.get("google_user_data")
    if not isinstance(user_data, Mapping):
        return None
    hd = user_data.get("hd")
    if not isinstance(hd, str) or not hd.strip():
        return None
    return _normalise_domain(hd)


def _claim_is_true(value: object) -> bool:
    """Google tokeninfo may return boolean-like values as strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() == "true"
    return False


def _access_claims(access: McpAccessToken) -> Mapping[str, object]:
    """Return FastMCP token claims when present on the SDK access token."""
    claims = getattr(access, "claims", {})
    if isinstance(claims, Mapping):
        return claims
    return {}

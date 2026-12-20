"""OAuth hardening: hosted-domain allowlist, redirect allowlist, keys, storage."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
from fastmcp.server.auth import AccessToken
from key_value.aio.stores.memory import MemoryStore
from pydantic import ValidationError
from starlette.testclient import TestClient

from nz_openbank_mcp.config import DEFAULT_ALLOWED_REDIRECT_URIS, McpHttpConfig, McpOAuthConfig
from nz_openbank_mcp.http_auth import (
    AllowlistedGoogleOAuthProvider,
    durable_client_storage,
)
from tests.conftest import STATE_DIR

SIGNING_KEY = "jwt_signing_key_test_0123456789abcdef"
STATE_KEY = "state_encryption_key_test_0123456789abcdef"
NEW_STATE_KEY = "rotated_state_key_test_0123456789abcdef"


def _oauth_config(**overrides: Any) -> McpOAuthConfig:
    values: dict[str, Any] = {
        "google_client_id": "google-client.apps.googleusercontent.com",
        "google_client_secret": "google-secret",
        "public_base_url": "https://mcp.example.com/openbank-mcp",
        "allowed_users": "owner@example.com",
        "jwt_signing_key": SIGNING_KEY,
        "state_encryption_key": STATE_KEY,
        "state_dir": STATE_DIR,
    }
    values.update(overrides)
    return McpOAuthConfig(**values)


def _provider(**overrides: Any) -> AllowlistedGoogleOAuthProvider:
    values: dict[str, Any] = {
        "client_id": "google-client",
        "client_secret": "google-secret",
        "base_url": "https://mcp.example.com/openbank-mcp",
        "allowed_users": ["owner@example.com"],
        "allowed_domains": ["example.org"],
        "jwt_signing_key": SIGNING_KEY,
        "allowed_redirect_uris": list(DEFAULT_ALLOWED_REDIRECT_URIS),
        "client_storage": MemoryStore(),
    }
    values.update(overrides)
    return AllowlistedGoogleOAuthProvider(**values)


def _access(email: str, user_data: object = None) -> AccessToken:
    claims: dict[str, object] = {"email": email, "email_verified": True}
    if user_data is not None:
        claims["google_user_data"] = user_data
    return AccessToken(token="t", client_id="google-user", scopes=[], claims=claims)


def test_consumer_account_on_allowed_domain_is_refused() -> None:
    provider = _provider()

    assert not provider._is_access_allowed(_access("former.staff@example.org"))
    assert not provider._is_access_allowed(
        _access("former.staff@example.org", {"email": "former.staff@example.org"})
    )


def test_hosted_domain_match_is_allowed() -> None:
    provider = _provider()

    assert provider._is_access_allowed(_access("staff@example.org", {"hd": "example.org"}))
    assert provider._is_access_allowed(_access("staff@alias.example", {"hd": " Example.ORG "}))


def test_exact_allowlisted_email_without_hd_is_allowed() -> None:
    provider = _provider()

    assert provider._is_access_allowed(_access("Owner@Example.com"))


@pytest.mark.parametrize(
    "user_data",
    [{"hd": "attacker.example"}, {"hd": ""}, {"hd": 123}, ["hd", "example.org"]],
)
def test_hosted_domain_mismatch_or_malformed_is_refused(user_data: object) -> None:
    provider = _provider()

    assert not provider._is_access_allowed(_access("staff@example.org", user_data))


def test_top_level_hd_claim_is_not_trusted() -> None:
    provider = _provider()
    token = AccessToken(
        token="t",
        client_id="google-user",
        scopes=[],
        claims={"email": "x@example.org", "email_verified": True, "hd": "example.org"},
    )

    assert not provider._is_access_allowed(token)


def _register(client: TestClient, redirect_uri: str) -> int:
    response = client.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri],
            "client_name": "test-client",
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    return response.status_code


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://attacker.example/callback",
        "https://claude.ai.attacker.example/api/mcp/auth_callback",
        "https://claude.ai/api/mcp/other",
        "http://claude.ai/api/mcp/auth_callback",
        "http://localhost@attacker.example/callback",
        "http://192.168.1.10:3000/callback",
        "https://chatgpt.com/connector/oauth/abc123",
    ],
)
def test_unlisted_redirect_uri_is_rejected_at_registration(
    fake_env: None, redirect_uri: str
) -> None:
    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    app = build_http_server(cfg, _oauth_config(), oauth_client_storage=MemoryStore()).http_app(
        path=cfg.path, transport="streamable-http"
    )

    with TestClient(app) as client:
        assert _register(client, redirect_uri) == 400


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://claude.ai/api/mcp/auth_callback",
        "https://chatgpt.com/connector_platform_oauth_redirect",
        "https://www.cursor.com/agents/mcp/oauth/callback",
        "http://localhost:3118/callback",
        "http://127.0.0.1:50123/callback",
    ],
)
def test_supported_connector_redirect_uris_register(fake_env: None, redirect_uri: str) -> None:
    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    app = build_http_server(cfg, _oauth_config(), oauth_client_storage=MemoryStore()).http_app(
        path=cfg.path, transport="streamable-http"
    )

    with TestClient(app) as client:
        assert _register(client, redirect_uri) == 201


def test_redirect_allowlist_is_configurable(fake_env: None) -> None:
    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    oauth = _oauth_config(allowed_redirect_uris="https://claude.ai/api/mcp/auth_callback")
    app = build_http_server(cfg, oauth, oauth_client_storage=MemoryStore()).http_app(
        path=cfg.path, transport="streamable-http"
    )

    with TestClient(app) as client:
        assert _register(client, "https://claude.ai/api/mcp/auth_callback") == 201
        assert _register(client, "http://localhost:3118/callback") == 400


@pytest.mark.parametrize("key", ["", "short", " " * 40, "k" * 31])
def test_oauth_requires_signing_key_of_32_bytes(key: str) -> None:
    with pytest.raises(ValidationError, match="NZ_OPENBANK_MCP_JWT_SIGNING_KEY"):
        _oauth_config(jwt_signing_key=key)


@pytest.mark.parametrize("key", ["k" * 48, "abcdefgh" * 6])
def test_oauth_rejects_low_entropy_signing_key(key: str) -> None:
    with pytest.raises(ValidationError, match="low-entropy"):
        _oauth_config(jwt_signing_key=key)


def test_signing_key_hidden_from_repr() -> None:
    assert SIGNING_KEY not in repr(_oauth_config())


@pytest.mark.parametrize("state_dir", ["", "var/lib/nz-openbank-mcp", "./state"])
def test_oauth_requires_absolute_state_dir(state_dir: str) -> None:
    with pytest.raises(ValidationError, match="NZ_OPENBANK_MCP_STATE_DIR"):
        _oauth_config(state_dir=state_dir)


@pytest.mark.parametrize(
    ("patterns", "message"),
    [
        ("", "must not be empty"),
        (" , ", "must not be empty"),
        ("http://example.com/callback", "https or http loopback"),
        ("ftp://claude.ai/cb", "https or http loopback"),
        ("https://*.example.com/cb", "wildcard the host"),
        ("https://user@claude.ai/cb", "plain URL"),
        ("https://claude.ai/cb?x=1", "plain URL"),
        ("https://claude.ai/cb#x", "plain URL"),
        ("https:///cb", "plain URL"),
        ("https://claude.ai", "must include a path"),
        ("https://claude.ai/", "must include a path"),
        ("https://claude.ai/*", "must not wildcard the path"),
        ("https://claude.ai/api/*/auth_callback", "must not wildcard the path"),
    ],
)
def test_redirect_patterns_validated(patterns: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _oauth_config(allowed_redirect_uris=patterns)


def test_redirect_patterns_accept_loopback_forms() -> None:
    cfg = _oauth_config(
        allowed_redirect_uris="http://[::1]:*, http://[::1], http://LOCALHOST:*/cb ,"
        "https://claude.ai/api/mcp/auth_callback"
    )

    assert cfg.allowed_redirect_uri_list == [
        "http://[::1]:*",
        "http://[::1]",
        "http://LOCALHOST:*/cb",
        "https://claude.ai/api/mcp/auth_callback",
    ]


def test_default_redirect_allowlist() -> None:
    assert _oauth_config().allowed_redirect_uri_list == list(DEFAULT_ALLOWED_REDIRECT_URIS)


def test_signing_key_does_not_depend_on_client_secret() -> None:
    first = _provider(client_secret="secret-one")
    rotated = _provider(client_secret="secret-two")

    assert first._jwt_signing_key == rotated._jwt_signing_key


async def test_durable_storage_persists_and_unknown_key_reads_as_miss(tmp_path: Path) -> None:
    store = durable_client_storage(tmp_path, [STATE_KEY])
    await store.put(key="client-1", value={"client_id": "client-1"}, collection="clients")

    reopened = durable_client_storage(tmp_path, [STATE_KEY])
    assert await reopened.get(key="client-1", collection="clients") == {"client_id": "client-1"}

    rotated = durable_client_storage(tmp_path, [NEW_STATE_KEY])
    assert await rotated.get(key="client-1", collection="clients") is None

    directory = tmp_path / "oauth-proxy"
    if os.name == "posix":
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    stored = b"".join(p.read_bytes() for p in directory.rglob("*") if p.is_file())
    assert b'client-1"}' not in stored


async def test_previous_state_key_reads_while_writes_use_current(tmp_path: Path) -> None:
    old = durable_client_storage(tmp_path, [STATE_KEY])
    await old.put(key="before", value={"v": 1}, collection="clients")

    overlap = durable_client_storage(tmp_path, [NEW_STATE_KEY, STATE_KEY])
    assert await overlap.get(key="before", collection="clients") == {"v": 1}
    await overlap.put(key="after", value={"v": 2}, collection="clients")

    current_only = durable_client_storage(tmp_path, [NEW_STATE_KEY])
    assert await current_only.get(key="after", collection="clients") == {"v": 2}
    assert await current_only.get(key="before", collection="clients") is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"state_encryption_key": "short"}, "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY of at least"),
        ({"state_encryption_key": "k" * 48}, "STATE_ENCRYPTION_KEY looks low-entropy"),
        ({"state_encryption_key": SIGNING_KEY}, "must differ from NZ_OPENBANK_MCP_JWT"),
        ({"state_encryption_key_previous": "short"}, "_PREVIOUS of at least"),
        ({"state_encryption_key_previous": "p" * 48}, "_PREVIOUS looks low-entropy"),
        ({"state_encryption_key_previous": f" {STATE_KEY}\n"}, "_PREVIOUS must differ"),
    ],
)
def test_state_encryption_keys_validated(overrides: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _oauth_config(**overrides)


def test_state_encryption_keys_hidden_from_repr() -> None:
    cfg = _oauth_config(state_encryption_key=NEW_STATE_KEY, state_encryption_key_previous=STATE_KEY)

    assert NEW_STATE_KEY not in repr(cfg)
    assert STATE_KEY not in repr(cfg)


@pytest.mark.parametrize("value", ["", "  \n"])
def test_oauth_refuses_to_start_without_a_state_key(value: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        _oauth_config(state_encryption_key=value, state_encryption_key_previous=SIGNING_KEY)

    message = str(excinfo.value)
    assert "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY is required for HTTP oauth mode" in message
    assert "set NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS to the current" in message
    assert "Upgrading in CHANGELOG.md" in message


def test_state_keys_are_stripped_and_newest_first() -> None:
    cfg = _oauth_config(
        state_encryption_key=f" {NEW_STATE_KEY}\n", state_encryption_key_previous=f"{STATE_KEY} "
    )

    assert cfg.state_encryption_keys == [NEW_STATE_KEY, STATE_KEY]
    assert _oauth_config().state_encryption_keys == [STATE_KEY]


def test_storage_rejects_a_bare_string_of_keys(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="not a single str"):
        durable_client_storage(tmp_path, STATE_KEY)


async def test_entries_written_with_the_signing_key_read_after_upgrade(tmp_path: Path) -> None:
    import base64
    import json

    from cryptography.fernet import Fernet
    from fastmcp.server.auth.jwt_issuer import derive_jwt_key
    from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

    # The store as released versions built it from the signing key, spelled out
    # here so a change to the salt or derivation cannot pass unnoticed.
    released = Fernet(
        derive_jwt_key(low_entropy_material=SIGNING_KEY, salt="nz-openbank-mcp-oauth-storage")
    )
    files = durable_client_storage(tmp_path, [SIGNING_KEY])._files
    old = FernetEncryptionWrapper(key_value=files, fernet=released)
    await old.put(key="client-1", value={"client_id": "client-1"}, collection="clients")

    upgraded = durable_client_storage(tmp_path, [STATE_KEY, SIGNING_KEY])
    assert await upgraded.get(key="client-1", collection="clients") == {"client_id": "client-1"}

    (entry,) = (tmp_path / "oauth-proxy").glob("*/*.json")
    token = base64.b64decode(json.loads(entry.read_text())["value"]["__encrypted_data__"])
    assert json.loads(released.decrypt(token)) == {"client_id": "client-1"}


def _rotate(state_dir: Path, keys: list[str]) -> Any:
    return durable_client_storage(state_dir, keys).rotate_entries()


def _put_signed_in_state(mcp: Any) -> str:
    """Register a client, then store a short-lived entry as a sign-in does."""
    import asyncio

    client_id = _register_client(mcp)
    storage = mcp.auth._client_storage
    asyncio.run(
        storage.put(key="txn-1", value={"v": 1}, collection="mcp-oauth-transactions", ttl=900)
    )
    return client_id


def _entry_files(state_dir: Path) -> dict[Path, dict[str, Any]]:
    import json

    return {
        path: json.loads(path.read_text())
        for path in sorted((state_dir / "oauth-proxy").rglob("*.json"))
        if not path.name.endswith("-info.json")
    }


def _register_client(mcp: Any) -> str:
    cfg = McpHttpConfig(auth_mode="oauth")
    app = mcp.http_app(path=cfg.path, transport="streamable-http")
    with TestClient(app) as client:
        response = client.post(
            "/register",
            json={
                "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
    return str(response.json()["client_id"])


def test_migration_from_signing_key_keeps_registrations(
    fake_env: None, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio
    import logging

    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    released = build_http_server(
        cfg,
        _oauth_config(state_dir=str(tmp_path)),
        oauth_client_storage=durable_client_storage(tmp_path, [SIGNING_KEY]),
    )
    before = _put_signed_in_state(released)
    stored = _entry_files(tmp_path)
    assert len(stored) == 2

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        migrated = build_http_server(
            cfg,
            _oauth_config(
                state_dir=str(tmp_path), state_encryption_key_previous=f" {SIGNING_KEY}\n"
            ),
        )
    assert "re-encrypted 2 entries in NZ_OPENBANK_MCP_STATE_DIR" in caplog.text
    assert "0 were already current" in caplog.text
    assert "STATE_ENCRYPTION_KEY_PREVIOUS can now be removed" in caplog.text
    assert "could not be decrypted" not in caplog.text
    assert asyncio.run(migrated.auth.get_client(before)) is not None  # type: ignore[union-attr]
    after = _register_client(migrated)

    # After the restart that logged the rotation, the new key alone reads everything.
    state_only = durable_client_storage(tmp_path, [STATE_KEY])
    for client_id in (before, after):
        found = asyncio.run(state_only.get(key=client_id, collection="mcp-oauth-proxy-clients"))
        assert found is not None
    assert asyncio.run(state_only.get(key="txn-1", collection="mcp-oauth-transactions")) == {"v": 1}
    signing_only = durable_client_storage(tmp_path, [SIGNING_KEY])
    assert asyncio.run(signing_only.get(key=before, collection="mcp-oauth-proxy-clients")) is None

    rotated = _entry_files(tmp_path)
    for path, entry in stored.items():
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        new = rotated[path]
        assert new["value"]["__encrypted_data__"] != entry["value"]["__encrypted_data__"]
        assert {k: v for k, v in new.items() if k != "value"} == {
            k: v for k, v in entry.items() if k != "value"
        }
    assert any("expires_at" in entry for entry in rotated.values())


async def test_rotation_leaves_current_and_undecryptable_entries_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await durable_client_storage(tmp_path, [STATE_KEY]).put(
        key="current", value={"v": 1}, collection="clients"
    )
    await durable_client_storage(tmp_path, ["unrelated_key_test_0123456789abcdefgh"]).put(
        key="lost", value={"v": 2}, collection="clients"
    )
    root = tmp_path / "oauth-proxy"
    collection = root / "S_clients"
    collection.mkdir()
    (collection / "broken.json").write_text("{not json")
    (collection / "plain.json").write_text('{"value": {"v": 3}}')
    (collection / "listed.json").write_text("[]")
    (collection / "unreadable.json").write_text("{}")
    (collection / "folder.json").mkdir()
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    read_text = Path.read_text

    def refuse_one(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "unreadable.json":
            raise PermissionError(13, "Permission denied")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refuse_one)
    rotation = _rotate(tmp_path, [NEW_STATE_KEY, STATE_KEY])

    assert (rotation.rotated, rotation.current) == (1, 0)
    assert (rotation.undecryptable, rotation.unencrypted) == (4, 1)
    changed = [path for path, data in before.items() if path.read_bytes() != data]
    assert len(changed) == 1

    again = _rotate(tmp_path, [NEW_STATE_KEY, STATE_KEY])
    assert (again.rotated, again.current, again.undecryptable) == (0, 1, 4)
    assert sorted(p.name for p in collection.iterdir()) == [
        "broken.json",
        "folder.json",
        "listed.json",
        "plain.json",
        "unreadable.json",
    ]


@pytest.mark.skipif(os.name != "posix", reason="symlinks need privileges on Windows")
async def test_rotation_reads_only_files_the_store_reads(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    await durable_client_storage(outside, [STATE_KEY]).put(
        key="k", value={"v": 1}, collection="clients"
    )
    (target,) = _entry_files(outside)
    original = target.read_bytes()
    root = tmp_path / "state" / "oauth-proxy"
    (root / "S_links").mkdir(parents=True)
    (root / "S_links" / "link.json").symlink_to(target)
    (root / "S_linked_dir").symlink_to(target.parent, target_is_directory=True)
    (root / "S_nested" / "deeper").mkdir(parents=True)
    (root / "S_nested" / "deeper" / "entry.json").write_bytes(original)
    (root / "stray.json").write_bytes(original)

    rotation = _rotate(tmp_path / "state", [NEW_STATE_KEY, STATE_KEY])

    assert (rotation.rotated, rotation.current, rotation.undecryptable) == (0, 0, 0)
    assert (root / "S_links" / "link.json").is_symlink()
    assert target.read_bytes() == original
    assert (root / "S_nested" / "deeper" / "entry.json").read_bytes() == original
    assert (root / "stray.json").read_bytes() == original


@pytest.mark.skipif(os.name != "posix", reason="directory fsync is POSIX-only")
async def test_rotation_flushes_the_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nz_openbank_mcp import http_auth

    await durable_client_storage(tmp_path, [STATE_KEY]).put(
        key="k", value={"v": 1}, collection="clients"
    )
    (path,) = _entry_files(tmp_path)
    flushed: list[int] = []
    real_fsync = os.fsync

    def recording_fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            flushed.append(os.fstat(fd).st_ino)
        real_fsync(fd)

    monkeypatch.setattr(http_auth.os, "fsync", recording_fsync)
    assert _rotate(tmp_path, [NEW_STATE_KEY, STATE_KEY]).rotated == 1

    assert flushed == [path.parent.stat().st_ino]


def test_wrong_previous_key_is_not_reported_as_done(
    fake_env: None, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio
    import logging

    from nz_openbank_mcp.server import build_http_server

    asyncio.run(
        durable_client_storage(tmp_path, [SIGNING_KEY]).put(
            key="old", value={"v": 1}, collection="clients"
        )
    )
    collection = tmp_path / "oauth-proxy" / "S_clients"
    collection.mkdir()
    (collection / "plain.json").write_text('{"value": {"v": 2}}')

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        build_http_server(
            McpHttpConfig(auth_mode="oauth"),
            _oauth_config(state_dir=str(tmp_path), state_encryption_key_previous=NEW_STATE_KEY),
        )

    assert "re-encrypted 0 entries" in caplog.text
    assert "can now be removed" not in caplog.text
    assert "1 entries in NZ_OPENBANK_MCP_STATE_DIR could not be decrypted" in caplog.text
    assert "check its value before removing it" in caplog.text
    assert "1 entries in NZ_OPENBANK_MCP_STATE_DIR are not encrypted" in caplog.text


def test_undecryptable_entries_warn_without_a_previous_key(
    fake_env: None, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio
    import logging

    from nz_openbank_mcp.server import build_http_server

    asyncio.run(
        durable_client_storage(tmp_path, [SIGNING_KEY]).put(
            key="old", value={"v": 1}, collection="clients"
        )
    )

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        build_http_server(McpHttpConfig(auth_mode="oauth"), _oauth_config(state_dir=str(tmp_path)))

    assert (
        "1 entries in NZ_OPENBANK_MCP_STATE_DIR could not be decrypted with the configured keys"
        in caplog.text
    )
    assert "re-encrypted" not in caplog.text
    assert "check its value" not in caplog.text


def test_single_state_key_startup_logs_nothing(
    fake_env: None, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio
    import logging

    from nz_openbank_mcp.server import build_http_server

    asyncio.run(
        durable_client_storage(tmp_path, [STATE_KEY]).put(
            key="ok", value={"v": 1}, collection="clients"
        )
    )
    before = {path: path.read_bytes() for path in _entry_files(tmp_path)}

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        build_http_server(McpHttpConfig(auth_mode="oauth"), _oauth_config(state_dir=str(tmp_path)))

    assert "STATE_DIR" not in caplog.text
    assert {path: path.read_bytes() for path in _entry_files(tmp_path)} == before


async def test_rotation_write_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nz_openbank_mcp import http_auth

    await durable_client_storage(tmp_path, [STATE_KEY]).put(
        key="k", value={"v": 1}, collection="clients"
    )
    (path,) = _entry_files(tmp_path)
    original = path.read_bytes()
    replaced: list[tuple[str, str]] = []

    def failing_replace(src: str, dst: object) -> None:
        replaced.append((src, str(dst)))
        raise OSError("disk full")

    monkeypatch.setattr(http_auth.os, "replace", failing_replace)
    with pytest.raises(OSError, match="disk full"):
        _rotate(tmp_path, [NEW_STATE_KEY, STATE_KEY])

    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]
    (src, dst) = replaced[0]
    assert Path(src).parent == path.parent
    assert dst == str(path)


def test_http_server_uses_durable_storage_by_default(fake_env: None, tmp_path: Path) -> None:
    from nz_openbank_mcp.server import build_http_server

    build_http_server(McpHttpConfig(auth_mode="oauth"), _oauth_config(state_dir=str(tmp_path)))

    assert (tmp_path / "oauth-proxy").is_dir()


def test_consent_screen_stays_on() -> None:
    assert _provider()._require_authorization_consent is True


def _google_transport(userinfo: dict[str, object]) -> Any:
    import httpx2

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx2.Response(
                200,
                json={
                    "aud": "google-client",
                    "sub": "1234",
                    "scope": "openid https://www.googleapis.com/auth/userinfo.email "
                    "https://www.googleapis.com/auth/userinfo.profile",
                    "expires_in": 3600,
                    "email": userinfo["email"],
                    "email_verified": "true",
                },
            )
        return httpx2.Response(200, json=userinfo)

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


@pytest.mark.parametrize(
    ("userinfo", "allowed"),
    [
        ({"email": "staff@example.org", "verified_email": True, "hd": "example.org"}, True),
        ({"email": "staff@example.org", "verified_email": True}, False),
        ({"email": "owner@example.com", "verified_email": True}, True),
    ],
)
async def test_google_verifier_claims_drive_allowlist(
    userinfo: dict[str, object], allowed: bool
) -> None:
    provider = _provider()
    client = _google_transport(userinfo)
    provider._token_validator._http_client = client  # type: ignore[attr-defined]
    try:
        access = await provider._token_validator.verify_token("upstream-token")
    finally:
        await client.aclose()

    assert access is not None
    assert provider._is_access_allowed(access) is allowed


def test_http_server_storage_is_encrypted_file_store(fake_env: None, tmp_path: Path) -> None:
    from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

    from nz_openbank_mcp.server import build_http_server

    mcp = build_http_server(
        McpHttpConfig(auth_mode="oauth"), _oauth_config(state_dir=str(tmp_path))
    )

    assert isinstance(mcp.auth._client_storage, FernetEncryptionWrapper)  # type: ignore[union-attr]


def test_registrations_survive_restart_encrypted(fake_env: None, tmp_path: Path) -> None:
    import asyncio
    import json

    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    oauth = _oauth_config(state_dir=str(tmp_path))
    app = build_http_server(cfg, oauth).http_app(path=cfg.path, transport="streamable-http")
    with TestClient(app) as client:
        response = client.post(
            "/register",
            json={
                "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
    client_id = response.json()["client_id"]

    restarted = build_http_server(cfg, oauth)
    found = asyncio.run(restarted.auth.get_client(client_id))  # type: ignore[union-attr]
    assert found is not None

    files = [p for p in (tmp_path / "oauth-proxy").rglob("*.json") if "info" not in p.name]
    assert files
    for path in files:
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert set(json.loads(path.read_text())["value"]) == {
            "__encrypted_data__",
            "__encryption_version__",
        }


def test_signing_key_whitespace_is_ignored(fake_env: None) -> None:
    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    plain = build_http_server(cfg, _oauth_config(), oauth_client_storage=MemoryStore())
    padded = build_http_server(
        cfg, _oauth_config(jwt_signing_key=f"  {SIGNING_KEY}\n"), oauth_client_storage=MemoryStore()
    )

    assert plain.auth._jwt_signing_key == padded.auth._jwt_signing_key  # type: ignore[union-attr]


def test_unwritable_state_dir_names_the_setting(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")

    with pytest.raises(ValueError, match="NZ_OPENBANK_MCP_STATE_DIR is not writable"):
        durable_client_storage(blocker, [SIGNING_KEY])


async def test_cull_removes_expired_state_files(tmp_path: Path) -> None:
    import asyncio

    store = durable_client_storage(tmp_path, [SIGNING_KEY])
    await store.put(key="gone", value={"v": 1}, collection="mcp-authorization-codes", ttl=0.05)
    await store.put(key="kept", value={"v": 2}, collection="mcp-authorization-codes", ttl=600)
    await asyncio.sleep(0.1)

    await store.cull()

    names = sorted(
        p.name for p in (tmp_path / "oauth-proxy").rglob("*.json") if "-info" not in p.name
    )
    assert len(names) == 1
    assert await store.get(key="kept", collection="mcp-authorization-codes") == {"v": 2}


class _Code:
    def __init__(self, code: str) -> None:
        self.code = code


async def _stub_code_store(provider: Any, idp_tokens: dict[str, Any] | None) -> Any:
    from unittest.mock import AsyncMock, MagicMock

    store = MagicMock()
    store.get = AsyncMock(
        return_value=None if idp_tokens is None else MagicMock(idp_tokens=idp_tokens)
    )
    store.delete = AsyncMock(return_value=True)
    provider._code_store = store
    return store


async def test_refused_account_is_rejected_before_anything_is_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from fastmcp.server.auth.providers.google import GoogleProvider
    from mcp.server.auth.provider import TokenError

    provider = _provider()
    codes = await _stub_code_store(provider, {"access_token": "upstream"})
    provider._token_validator.verify_token = AsyncMock(  # type: ignore[method-assign]
        return_value=_access("stranger@example.org")
    )
    upstream_exchange = AsyncMock()
    monkeypatch.setattr(GoogleProvider, "exchange_authorization_code", upstream_exchange)

    with pytest.raises(TokenError, match="not allowed"):
        await provider.exchange_authorization_code(object(), _Code("c1"))  # type: ignore[arg-type]

    upstream_exchange.assert_not_awaited()
    codes.delete.assert_awaited_once_with(key="c1")


@pytest.mark.parametrize("idp_tokens", [{}, {"access_token": ""}, {"access_token": 7}])
async def test_code_without_upstream_access_token_is_refused(
    monkeypatch: pytest.MonkeyPatch, idp_tokens: dict[str, Any]
) -> None:
    from unittest.mock import AsyncMock

    from fastmcp.server.auth.providers.google import GoogleProvider
    from mcp.server.auth.provider import TokenError

    provider = _provider()
    await _stub_code_store(provider, idp_tokens)
    upstream_exchange = AsyncMock()
    monkeypatch.setattr(GoogleProvider, "exchange_authorization_code", upstream_exchange)

    with pytest.raises(TokenError, match="not allowed"):
        await provider.exchange_authorization_code(object(), _Code("c1"))  # type: ignore[arg-type]
    upstream_exchange.assert_not_awaited()


async def test_allowed_account_proceeds_to_the_exchange(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from fastmcp.server.auth.providers.google import GoogleProvider
    from mcp.shared.auth import OAuthToken

    provider = _provider()
    codes = await _stub_code_store(provider, {"access_token": "upstream"})
    provider._token_validator.verify_token = AsyncMock(  # type: ignore[method-assign]
        return_value=_access("owner@example.com")
    )
    monkeypatch.setattr(
        GoogleProvider,
        "exchange_authorization_code",
        AsyncMock(return_value=OAuthToken(access_token="issued")),
    )
    monkeypatch.setattr(
        AllowlistedGoogleOAuthProvider,
        "load_access_token",
        AsyncMock(return_value=_access("owner@example.com")),
    )

    token = await provider.exchange_authorization_code(object(), _Code("c1"))  # type: ignore[arg-type]

    assert token.access_token == "issued"
    codes.delete.assert_not_awaited()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
async def test_rotation_keeps_the_file_mode(tmp_path: Path) -> None:
    await durable_client_storage(tmp_path, [STATE_KEY]).put(
        key="k", value={"v": 1}, collection="clients"
    )
    (path,) = _entry_files(tmp_path)
    path.chmod(0o640)

    assert _rotate(tmp_path, [NEW_STATE_KEY, STATE_KEY]).rotated == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o640

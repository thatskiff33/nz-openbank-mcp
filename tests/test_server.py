"""Tests for the root server: composition, namespaces, startup banner."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp.server.auth import AccessToken
from key_value.aio.stores.memory import MemoryStore
from pydantic import SecretStr
from starlette.testclient import TestClient

from tests.conftest import (
    PRESENT_TOKEN_SENTINEL,
    STATE_DIR,
    assert_no_secret_slice,
)

BEARER = "http_token_test_0123456789abcdef0123"
SIGNING_KEY = "jwt_signing_key_test_0123456789abcdef"


def _oauth_config() -> Any:
    from nz_openbank_mcp.config import McpOAuthConfig

    return McpOAuthConfig(
        google_client_id="google-client.apps.googleusercontent.com",
        google_client_secret="google-secret",
        public_base_url="https://mcp.example.com/openbank-mcp",
        allowed_users="owner@example.com",
        jwt_signing_key=SIGNING_KEY,
        state_encryption_key="state_encryption_key_test_0123456789abcdef",
        state_dir=STATE_DIR,
    )


async def test_root_server_exposes_all_14_tools(fake_env: None) -> None:
    from nz_openbank_mcp.server import build_server

    mcp = build_server()
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    expected = {
        # accounts (6)
        "acct_list_accounts",
        "acct_get_account",
        "acct_get_account_balance",
        "acct_get_pending_transactions",
        "acct_refresh_all_accounts",
        "acct_refresh_account",
        # transactions (6)
        "txn_get_transactions",
        "txn_get_transaction",
        "txn_get_transactions_by_ids",
        "txn_get_pending_transactions",
        "txn_search_transactions",
        "txn_report_transaction_issue",
        # identity (2) -- /categories, /parties, /identity/{id}/verify-name are app-scoped
        "id_get_me",
        "id_verify_name",
    }
    assert names == expected


async def test_root_server_sets_chatgpt_instructions(fake_env: None) -> None:
    from nz_openbank_mcp.server import SERVER_INSTRUCTIONS, build_server

    mcp = build_server()
    assert "last-month transactions" in SERVER_INSTRUCTIONS
    assert len(SERVER_INSTRUCTIONS[:512]) == len(SERVER_INSTRUCTIONS)
    assert mcp._mcp_server.instructions == SERVER_INSTRUCTIONS


_READ = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_REFRESH = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_OUTSIDE_WRITE = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": True,
}
EXPECTED_ANNOTATIONS = {
    "acct_list_accounts": _READ,
    "acct_get_account": _READ,
    "acct_get_account_balance": _READ,
    "acct_get_pending_transactions": _READ,
    "acct_refresh_all_accounts": _REFRESH,
    "acct_refresh_account": _REFRESH,
    "txn_get_transactions": _READ,
    "txn_get_transaction": _READ,
    "txn_get_transactions_by_ids": _READ,
    "txn_get_pending_transactions": _READ,
    "txn_search_transactions": _READ,
    # Sends a ticket to a person at Akahu.
    "txn_report_transaction_issue": _OUTSIDE_WRITE,
    # Sends the name to Akahu's identity check, which Akahu may charge for.
    "id_verify_name": _OUTSIDE_WRITE,
    "id_get_me": _READ,
}


async def test_all_tools_have_apps_sdk_titles_and_annotations(fake_env: None) -> None:
    """Every hint is set explicitly; only tools reaching outside the user's data are open-world."""
    from nz_openbank_mcp.server import build_server

    mcp = build_server()
    tools = await mcp.list_tools()

    assert {t.name for t in tools} == set(EXPECTED_ANNOTATIONS)
    for tool in tools:
        assert tool.title, f"{tool.name} is missing a human-readable title"
        assert tool.annotations is not None, f"{tool.name} is missing annotations"
        wire = tool.annotations.model_dump(by_alias=True, exclude_none=True)
        wire.pop("title", None)
        assert wire == EXPECTED_ANNOTATIONS[tool.name], tool.name


def _schema_text(node: object) -> list[str]:
    """Every string under a "description" key of a JSON schema."""
    if isinstance(node, dict):
        found = [v for k, v in node.items() if k == "description" and isinstance(v, str)]
        return found + [t for v in node.values() for t in _schema_text(v)]
    if isinstance(node, list):
        return [t for v in node for t in _schema_text(v)]
    return []


async def test_descriptions_name_only_exposed_tools(fake_env: None) -> None:
    """A model calls the names it reads, so a bare `get_transactions` must say `txn_...`."""
    from nz_openbank_mcp.server import build_server
    from nz_openbank_mcp.tools import accounts, identity, transactions

    mcp = build_server()
    tools = await mcp.list_tools()
    exposed = {t.name for t in tools}
    prefixes = tuple(f"{m.NAMESPACE}_" for m in (accounts, identity, transactions))
    unprefixed = {name.removeprefix(p) for name in exposed for p in prefixes if name.startswith(p)}

    texts = [("instructions", mcp.instructions or "")]
    texts += [(t.name, " ".join([t.description or "", *_schema_text(t.parameters)])) for t in tools]
    wrong = set()
    for source, text in texts:
        for word in re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", text):
            if word not in exposed and (word.startswith(prefixes) or word in unprefixed):
                wrong.add((source, word))
    assert not wrong


async def test_transaction_descriptions_state_date_behaviour(fake_env: None) -> None:
    """Without dates Akahu returns all history in no set order, so the model must hear it."""
    from nz_openbank_mcp.server import build_server

    tools = {t.name: t for t in await build_server().list_tools()}
    get_text = tools["txn_get_transactions"].description or ""
    assert "all available history" in get_text
    assert "start_date" in get_text
    search_start = tools["txn_search_transactions"].parameters["properties"]["start_date"]
    assert "exclusive lower bound" in " ".join(_schema_text(search_start))


async def test_http_server_exposes_all_14_tools_with_auth(fake_env: None) -> None:
    from nz_openbank_mcp.config import McpHttpConfig
    from nz_openbank_mcp.http_auth import StaticBearerAuthProvider
    from nz_openbank_mcp.server import build_http_server

    mcp = build_http_server(McpHttpConfig(bearer_token=SecretStr(BEARER)))
    tools = await mcp.list_tools()
    assert len(tools) == 14
    assert isinstance(mcp.auth, StaticBearerAuthProvider)


async def test_http_server_exposes_all_14_tools_with_oauth(fake_env: None) -> None:
    from nz_openbank_mcp.config import McpHttpConfig
    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider
    from nz_openbank_mcp.server import build_http_server

    mcp = build_http_server(
        McpHttpConfig(auth_mode="oauth"),
        _oauth_config(),
        oauth_client_storage=MemoryStore(),
    )

    tools = await mcp.list_tools()
    assert len(tools) == 14
    assert isinstance(mcp.auth, AllowlistedGoogleOAuthProvider)


def test_http_server_oauth_mode_loads_oauth_env(
    fake_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nz_openbank_mcp.config import McpHttpConfig
    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider
    from nz_openbank_mcp.server import build_http_server

    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_ID", "google-client")
    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET", "google-secret")
    monkeypatch.setenv(
        "NZ_OPENBANK_MCP_PUBLIC_BASE_URL",
        "https://mcp.example.com/openbank-mcp",
    )
    monkeypatch.setenv("NZ_OPENBANK_MCP_ALLOWED_USERS", "owner@example.com")
    monkeypatch.setenv("NZ_OPENBANK_MCP_JWT_SIGNING_KEY", SIGNING_KEY)
    monkeypatch.setenv(
        "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY", "state_encryption_key_test_0123456789abcdef"
    )
    monkeypatch.setenv("NZ_OPENBANK_MCP_STATE_DIR", STATE_DIR)

    mcp = build_http_server(
        McpHttpConfig(auth_mode="oauth"),
        oauth_client_storage=MemoryStore(),
    )

    assert isinstance(mcp.auth, AllowlistedGoogleOAuthProvider)


async def test_http_bearer_auth_provider_accepts_only_expected_token() -> None:
    from nz_openbank_mcp.http_auth import StaticBearerAuthProvider

    provider = StaticBearerAuthProvider(SecretStr(BEARER))
    assert await provider.verify_token("wrong_token") is None

    access = await provider.verify_token(BEARER)
    assert access is not None
    assert access.client_id == "nz-openbank-mcp-http"
    assert access.scopes == []


def test_oauth_provider_allowlist_accepts_users_and_domains() -> None:
    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

    provider = AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://mcp.example.com/openbank-mcp",
        allowed_users=["Owner@Example.com"],
        allowed_domains=["Example.org"],
        jwt_signing_key=SIGNING_KEY,
        allowed_redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_storage=MemoryStore(),
    )

    assert provider._is_access_allowed(
        AccessToken(
            token="token",
            client_id="google-user",
            scopes=[],
            claims={"email": "owner@example.com", "email_verified": True},
        )
    )
    assert provider._is_access_allowed(
        AccessToken(
            token="token",
            client_id="google-user",
            scopes=[],
            claims={
                "email": "person@example.org",
                "email_verified": "true",
                "google_user_data": {"hd": "Example.org"},
            },
        )
    )


def test_oauth_provider_allowlist_rejects_unverified_or_unknown_email() -> None:
    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

    provider = AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://mcp.example.com/openbank-mcp",
        allowed_users=["owner@example.com"],
        allowed_domains=["example.org"],
        jwt_signing_key=SIGNING_KEY,
        allowed_redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_storage=MemoryStore(),
    )

    assert not provider._is_access_allowed(
        AccessToken(
            token="token",
            client_id="google-user",
            scopes=[],
            claims={"email": "owner@example.com", "email_verified": False},
        )
    )
    assert not provider._is_access_allowed(
        AccessToken(
            token="token",
            client_id="google-user",
            scopes=[],
            claims={"email": "owner@example.com", "email_verified": "false"},
        )
    )
    assert not provider._is_access_allowed(
        AccessToken(
            token="token",
            client_id="google-user",
            scopes=[],
            claims={"email": 123, "email_verified": True},
        )
    )
    assert not provider._is_access_allowed(
        AccessToken(
            token="token",
            client_id="google-user",
            scopes=[],
            claims={"email": "stranger@example.net", "email_verified": object()},
        )
    )


async def test_oauth_provider_load_access_token_filters_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.server.auth.providers.google import GoogleProvider

    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

    provider = AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://mcp.example.com/openbank-mcp",
        allowed_users=["owner@example.com"],
        allowed_domains=[],
        jwt_signing_key=SIGNING_KEY,
        allowed_redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_storage=MemoryStore(),
    )
    allowed = AccessToken(
        token="token",
        client_id="google-user",
        scopes=[],
        claims={"email": "owner@example.com", "email_verified": True},
    )
    denied = AccessToken(
        token="token",
        client_id="google-user",
        scopes=[],
        claims={"email": "stranger@example.com", "email_verified": True},
    )

    async def fake_allowed(self: object, token: str) -> AccessToken | None:
        return allowed

    async def fake_denied(self: object, token: str) -> AccessToken | None:
        return denied

    async def fake_missing(self: object, token: str) -> AccessToken | None:
        return None

    monkeypatch.setattr(GoogleProvider, "load_access_token", fake_allowed)
    assert await provider.load_access_token("allowed-token") == allowed

    monkeypatch.setattr(GoogleProvider, "load_access_token", fake_denied)
    assert await provider.load_access_token("denied-token") is None

    monkeypatch.setattr(GoogleProvider, "load_access_token", fake_missing)
    assert await provider.load_access_token("missing-token") is None


async def test_oauth_provider_exchange_authorization_code_enforces_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.server.auth.providers.google import GoogleProvider
    from mcp.server.auth.provider import TokenError
    from mcp.shared.auth import OAuthToken

    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

    provider = AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://mcp.example.com/openbank-mcp",
        allowed_users=["owner@example.com"],
        allowed_domains=[],
        jwt_signing_key=SIGNING_KEY,
        allowed_redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_storage=MemoryStore(),
    )
    access = AccessToken(
        token="issued-token",
        client_id="google-user",
        scopes=[],
        claims={"email": "owner@example.com", "email_verified": True},
    )

    async def fake_exchange(
        self: object,
        client: object,
        authorization_code: object,
    ) -> OAuthToken:
        return OAuthToken(access_token="issued-token")

    async def fake_allowed(self: object, token: str) -> AccessToken | None:
        return access

    async def fake_denied(self: object, token: str) -> AccessToken | None:
        return None

    monkeypatch.setattr(GoogleProvider, "exchange_authorization_code", fake_exchange)
    monkeypatch.setattr(AllowlistedGoogleOAuthProvider, "load_access_token", fake_allowed)
    unknown_code: Any = SimpleNamespace(code="not-stored")
    oauth_token = await provider.exchange_authorization_code(object(), unknown_code)  # type: ignore[arg-type]
    assert oauth_token.access_token == "issued-token"

    monkeypatch.setattr(AllowlistedGoogleOAuthProvider, "load_access_token", fake_denied)
    with pytest.raises(TokenError, match="not allowed"):
        await provider.exchange_authorization_code(object(), unknown_code)  # type: ignore[arg-type]


def test_http_app_rejects_missing_bearer(fake_env: None) -> None:
    from nz_openbank_mcp.config import McpHttpConfig
    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(bearer_token=SecretStr(BEARER))
    app = build_http_server(cfg).http_app(
        path=cfg.path,
        transport="streamable-http",
    )

    with TestClient(app) as client:
        response = client.post(cfg.path, json={})

    assert response.status_code == 401


def test_oauth_http_app_exposes_metadata_and_rejects_missing_token(fake_env: None) -> None:
    from nz_openbank_mcp.config import McpHttpConfig
    from nz_openbank_mcp.server import build_http_server

    cfg = McpHttpConfig(auth_mode="oauth")
    app = build_http_server(
        cfg,
        _oauth_config(),
        oauth_client_storage=MemoryStore(),
    ).http_app(
        path=cfg.path,
        transport="streamable-http",
    )

    with TestClient(app) as client:
        protected = client.get("/.well-known/oauth-protected-resource/openbank-mcp/mcp")
        authorization = client.get("/.well-known/oauth-authorization-server/openbank-mcp")
        unauthenticated = client.post(cfg.path, json={})

    protected_metadata = protected.json()
    authorization_metadata = authorization.json()

    assert protected.status_code == 200
    assert protected_metadata["resource"] == "https://mcp.example.com/openbank-mcp/mcp"
    assert protected_metadata["authorization_servers"] == ["https://mcp.example.com/openbank-mcp"]
    assert authorization.status_code == 200
    assert authorization_metadata["issuer"] == "https://mcp.example.com/openbank-mcp"
    assert authorization_metadata["authorization_endpoint"] == (
        "https://mcp.example.com/openbank-mcp/authorize"
    )
    assert authorization_metadata["token_endpoint"] == (
        "https://mcp.example.com/openbank-mcp/token"
    )
    assert authorization_metadata["registration_endpoint"] == (
        "https://mcp.example.com/openbank-mcp/register"
    )
    assert unauthenticated.status_code == 401


def test_oauth_provider_without_path_does_not_add_path_aware_alias() -> None:
    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

    provider = AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://example.com",
        allowed_users=["owner@example.com"],
        allowed_domains=[],
        jwt_signing_key=SIGNING_KEY,
        allowed_redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_storage=MemoryStore(),
    )

    route_paths = {route.path for route in provider.get_routes("/mcp")}
    assert "/.well-known/oauth-authorization-server" in route_paths
    assert "/.well-known/oauth-authorization-server/" not in route_paths


def test_oauth_provider_keeps_routes_when_base_metadata_route_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.server.auth.providers.google import GoogleProvider
    from starlette.responses import Response
    from starlette.routing import Route

    from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

    async def endpoint(request: object) -> Response:
        return Response()

    def fake_routes(self: object, mcp_path: str | None = None) -> list[Route]:
        return [Route("/other", endpoint=endpoint)]

    monkeypatch.setattr(GoogleProvider, "get_routes", fake_routes)
    provider = AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://mcp.example.com/openbank-mcp",
        allowed_users=["owner@example.com"],
        allowed_domains=[],
        jwt_signing_key=SIGNING_KEY,
        allowed_redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_storage=MemoryStore(),
    )

    route_paths = [route.path for route in provider.get_routes("/mcp")]
    assert route_paths == ["/other"]


def test_access_claims_rejects_non_mapping_claims() -> None:
    from nz_openbank_mcp.http_auth import _access_claims

    token = type("Token", (), {"claims": ["not", "a", "mapping"]})()

    assert _access_claims(token) == {}


async def test_composed_plugin_names_fit_kiro_limit(fake_env: None) -> None:
    """Guard: marketplace-plugin-composed names must stay within Kiro's 64-char cap."""
    from nz_openbank_mcp.server import build_server

    mcp = build_server()
    tools = await mcp.list_tools()
    prefix = "mcp__plugin_nz-openbank-mcp_akahu__"
    for t in tools:
        composed = prefix + t.name
        assert len(composed) <= 64, f"{composed} is {len(composed)} chars"


def test_startup_banner_when_bypass_off(
    writable_env: None, caplog: pytest.LogCaptureFixture
) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    blob = "\n".join(r.message for r in caplog.records)
    assert "all writes require confirmation" in blob.lower()


def test_startup_banner_when_bypass_on(bypass_env: None, caplog: pytest.LogCaptureFixture) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    with caplog.at_level(logging.WARNING, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    blob = "\n".join(r.message for r in caplog.records)
    assert "automation bypass enabled" in blob.lower()
    listed = blob.split("confirmation prompt: ", 1)[1].split(". ", 1)[0]
    assert listed == "acct_refresh_account, acct_refresh_all_accounts"


async def test_bypass_eligible_tools_are_exposed_names(fake_env: None) -> None:
    """The banner and bypass log use the names hosts call, not function names."""
    from nz_openbank_mcp.safety import bypass_eligible_tools
    from nz_openbank_mcp.server import build_server

    exposed = {t.name for t in await build_server().list_tools()}
    assert bypass_eligible_tools() == ["acct_refresh_account", "acct_refresh_all_accounts"]
    assert set(bypass_eligible_tools()) <= exposed


def test_startup_banner_when_readonly(fake_env: None, caplog: pytest.LogCaptureFixture) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    blob = "\n".join(r.message for r in caplog.records)
    assert "read-only" in blob.lower()
    assert "Account numbers are shown in full" in blob
    assert "AKAHU_MARK_BANK_TEXT" not in blob


def test_startup_banner_says_when_bank_text_is_marked(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    monkeypatch.setenv("AKAHU_MARK_BANK_TEXT", "true")
    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    blob = "\n".join(r.message for r in caplog.records)
    assert "show the other party's account number" in blob


def test_startup_banner_says_when_accounts_are_masked(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    monkeypatch.setenv("AKAHU_MASK_ACCOUNTS", "true")
    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    blob = "\n".join(r.message for r in caplog.records)
    assert "Account numbers are masked" in blob
    assert "shown in full" not in blob


@pytest.mark.parametrize(
    ("missing", "present"),
    [("AKAHU_APP_TOKEN", "AKAHU_USER_TOKEN"), ("AKAHU_USER_TOKEN", "AKAHU_APP_TOKEN")],
)
def test_startup_banner_warns_when_tokens_are_missing(
    fake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    missing: str,
    present: str,
) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    monkeypatch.delenv(missing)
    monkeypatch.setenv(present, PRESENT_TOKEN_SENTINEL)
    with caplog.at_level(logging.DEBUG):
        log_startup_banner()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].startswith(f"{missing} is not set, so every tool call will fail.")
    assert present not in warnings[0].split(".", maxsplit=1)[0]
    assert "plugin settings" in warnings[0]
    assert "environment" in warnings[0]
    # The token that is set must not reach any log record.
    for record in caplog.records:
        assert_no_secret_slice(PRESENT_TOKEN_SENTINEL, record.getMessage())
    assert_no_secret_slice(PRESENT_TOKEN_SENTINEL, caplog.text)


def test_startup_banner_names_both_tokens_when_both_are_missing(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    monkeypatch.delenv("AKAHU_APP_TOKEN")
    monkeypatch.setenv("AKAHU_USER_TOKEN", "")
    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].startswith("AKAHU_APP_TOKEN and AKAHU_USER_TOKEN are not set, so ")


def test_startup_banner_does_not_warn_when_tokens_are_set(
    fake_env: None, caplog: pytest.LogCaptureFixture
) -> None:
    from nz_openbank_mcp.server import log_startup_banner

    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.server"):
        log_startup_banner()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_main_starts_without_tokens(fake_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing tokens must not stop startup, so a host can still list the tools."""
    from nz_openbank_mcp import server

    monkeypatch.delenv("AKAHU_APP_TOKEN")
    monkeypatch.delenv("AKAHU_USER_TOKEN")
    ran: list[bool] = []
    monkeypatch.setattr(server.FastMCP, "run", lambda self, **_: ran.append(True))
    server.main()
    assert ran == [True]


def _exit_with_settings_error(entrypoint: str, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Run an entrypoint that must refuse its settings; return its stderr lines."""
    from nz_openbank_mcp import server

    with pytest.raises(SystemExit) as excinfo:
        getattr(server, entrypoint)()
    assert excinfo.value.code == 2
    # `from None` keeps a ValidationError traceback out of any crash report.
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__
    out, err = capsys.readouterr()
    assert out == ""
    assert "Traceback" not in err
    assert "errors.pydantic.dev" not in err
    return err.splitlines()


@pytest.mark.parametrize("entrypoint", ["main", "http_main"])
def test_entrypoints_reject_bypass_while_read_only_in_one_line(
    fake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entrypoint: str,
) -> None:
    monkeypatch.setenv("AKAHU_AUTOMATION_BYPASS", "true")
    monkeypatch.setenv("NZ_OPENBANK_MCP_BEARER_TOKEN", BEARER)

    lines = _exit_with_settings_error(entrypoint, capsys)

    program = "nz-openbank-mcp" if entrypoint == "main" else "nz-openbank-mcp-http"
    assert lines == [
        f"{program}: invalid setting: AKAHU_AUTOMATION_BYPASS=true requires "
        "AKAHU_READ_ONLY=false. Either set AKAHU_READ_ONLY=false to enable writes, or "
        "AKAHU_AUTOMATION_BYPASS=false to silence this error."
    ]
    assert "app_token_test" not in "\n".join(lines)


def test_main_reports_each_bad_setting_by_variable_without_its_value(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AKAHU_READ_ONLY", "secret-looking-value")
    monkeypatch.setenv("AKAHU_REQUEST_TIMEOUT", "999")
    monkeypatch.setenv("AKAHU_BASE_URL", "http://api.akahu.io/v1")

    lines = _exit_with_settings_error("main", capsys)

    prefix = "nz-openbank-mcp: invalid setting: "
    assert len(lines) == 3
    # A message that already names its variable is not prefixed with it again.
    assert lines[0] == f"{prefix}AKAHU_BASE_URL must use https"
    assert lines[1].startswith(f"{prefix}AKAHU_READ_ONLY: ")
    assert lines[2].startswith(f"{prefix}AKAHU_REQUEST_TIMEOUT: ")
    blob = "\n".join(lines)
    for value in ("secret-looking-value", "999", "app_token_test", "user_token_test"):
        assert value not in blob


def test_main_reports_a_bad_env_file_in_one_line(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AKAHU_ENV_FILE", "relative.env")

    lines = _exit_with_settings_error("main", capsys)

    assert lines == ["nz-openbank-mcp: invalid setting: AKAHU_ENV_FILE must be an absolute path"]


def test_main_reports_a_non_utf8_env_file_without_its_contents(
    fake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "server.env"
    env_file.write_bytes(b"AKAHU_USER_TOKEN=Zq7Sentinel\xff\xfe\n")
    env_file.chmod(0o600)
    monkeypatch.setenv("AKAHU_ENV_FILE", str(env_file))

    lines = _exit_with_settings_error("main", capsys)

    assert lines == [
        f"nz-openbank-mcp: invalid setting: AKAHU_ENV_FILE is not valid UTF-8: {env_file}"
    ]
    assert "Zq7Sentinel" not in lines[0]


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="mode 000 does not stop root, and Windows ignores POSIX modes",
)
def test_main_reports_an_unreadable_env_file_in_one_line(
    fake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "server.env"
    env_file.write_text("AKAHU_READ_ONLY=true\n")
    env_file.chmod(0o000)
    monkeypatch.setenv("AKAHU_ENV_FILE", str(env_file))

    try:
        lines = _exit_with_settings_error("main", capsys)
    finally:
        env_file.chmod(0o600)

    assert lines == [f"nz-openbank-mcp: invalid setting: AKAHU_ENV_FILE cannot be read: {env_file}"]


def test_main_keeps_a_quoted_value_on_one_line(
    fake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Built from tmp_path so the path is absolute on Windows too, and the
    # message reaches the "does not name a file" check that quotes it.
    missing = tmp_path / "no\n\x1b[2Jfile.env"
    monkeypatch.setenv("AKAHU_ENV_FILE", str(missing))

    lines = _exit_with_settings_error("main", capsys)

    assert len(lines) == 1
    assert lines[0].startswith(
        "nz-openbank-mcp: invalid setting: AKAHU_ENV_FILE does not name a file: "
    )
    assert lines[0].endswith("no ?[2Jfile.env")
    assert "\x1b" not in lines[0]


def test_http_main_reports_a_weak_bearer_token_without_its_value(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NZ_OPENBANK_MCP_BEARER_TOKEN", "short-bearer-secret")
    monkeypatch.setenv("NZ_OPENBANK_MCP_HTTP_PORT", "0")

    lines = _exit_with_settings_error("http_main", capsys)

    assert lines == [
        "nz-openbank-mcp-http: invalid setting: NZ_OPENBANK_MCP_HTTP_PORT: "
        "Input should be greater than or equal to 1"
    ]
    monkeypatch.setenv("NZ_OPENBANK_MCP_HTTP_PORT", "8091")

    lines = _exit_with_settings_error("http_main", capsys)

    assert lines == [
        "nz-openbank-mcp-http: invalid setting: NZ_OPENBANK_MCP_BEARER_TOKEN must be at "
        "least 32 characters"
    ]


# 40 characters with 9 distinct ones and no repeated 4-character run: long
# enough and visible ASCII, but low diversity.
LOW_DIVERSITY_SENTINEL = "KZYVWYVJYVWQKQPJYZKXQXQXWVKZXPZQZXVXQPZY"
BEARER_WITH_SPACE = "EMZn9WtpwdQCHmhN k4NNYj4rNwWWqWnTzvuB"
BEARER_NON_ASCII = "hzdwJTXTRaDhPJW2Cj\u00e95bk5ZDP8SXKfBxRBaf"
GOOGLE_SECRET_SENTINEL = "wN4Eg4ZpckMefA9H2Tm6BCqd"


def _bearer_low_entropy(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("NZ_OPENBANK_MCP_BEARER_TOKEN", LOW_DIVERSITY_SENTINEL)
    return LOW_DIVERSITY_SENTINEL


def _bearer_with_space(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("NZ_OPENBANK_MCP_BEARER_TOKEN", BEARER_WITH_SPACE)
    return BEARER_WITH_SPACE


def _bearer_non_ascii(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("NZ_OPENBANK_MCP_BEARER_TOKEN", BEARER_NON_ASCII)
    return BEARER_NON_ASCII


def _oauth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NZ_OPENBANK_MCP_AUTH_MODE", "oauth")
    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_ID", "google-client")
    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET", "google-secret-value")
    monkeypatch.setenv("NZ_OPENBANK_MCP_PUBLIC_BASE_URL", "https://mcp.example.com/mcp")
    monkeypatch.setenv("NZ_OPENBANK_MCP_ALLOWED_USERS", "owner@example.com")
    monkeypatch.setenv("NZ_OPENBANK_MCP_JWT_SIGNING_KEY", SIGNING_KEY)
    monkeypatch.setenv("NZ_OPENBANK_MCP_STATE_DIR", STATE_DIR)


def _jwt_low_diversity(monkeypatch: pytest.MonkeyPatch) -> str:
    _oauth(monkeypatch)
    monkeypatch.setenv("NZ_OPENBANK_MCP_JWT_SIGNING_KEY", LOW_DIVERSITY_SENTINEL)
    return LOW_DIVERSITY_SENTINEL


def _oauth_missing_base_url(monkeypatch: pytest.MonkeyPatch) -> str:
    _oauth(monkeypatch)
    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET", GOOGLE_SECRET_SENTINEL)
    monkeypatch.delenv("NZ_OPENBANK_MCP_PUBLIC_BASE_URL")
    return GOOGLE_SECRET_SENTINEL


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (_bearer_low_entropy, "NZ_OPENBANK_MCP_BEARER_TOKEN looks low-entropy"),
        (_bearer_with_space, "NZ_OPENBANK_MCP_BEARER_TOKEN must be visible ASCII"),
        (_bearer_non_ascii, "NZ_OPENBANK_MCP_BEARER_TOKEN must be visible ASCII"),
        (_jwt_low_diversity, "NZ_OPENBANK_MCP_JWT_SIGNING_KEY looks low-entropy"),
        (_oauth_missing_base_url, "NZ_OPENBANK_MCP_PUBLIC_BASE_URL is required"),
    ],
    ids=["bearer-low-entropy", "bearer-space", "bearer-non-ascii", "jwt-low-diversity", "oauth"],
)
def test_http_main_settings_errors_never_print_the_secret(
    fake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: Any,
    expected: str,
) -> None:
    secret = setup(monkeypatch)

    lines = _exit_with_settings_error("http_main", capsys)

    assert len(lines) == 1
    assert expected in lines[0]
    assert_no_secret_slice(secret, lines[0])


def test_http_main_reports_bad_oauth_settings_without_secrets(
    fake_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NZ_OPENBANK_MCP_AUTH_MODE", "oauth")
    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_ID", "google-client")
    monkeypatch.setenv("NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET", "google-secret-value")
    monkeypatch.setenv("NZ_OPENBANK_MCP_PUBLIC_BASE_URL", "https://mcp.example.com/mcp")
    monkeypatch.setenv("NZ_OPENBANK_MCP_ALLOWED_USERS", "owner@example.com")
    monkeypatch.setenv("NZ_OPENBANK_MCP_JWT_SIGNING_KEY", "too-short-signing-secret")
    monkeypatch.setenv("NZ_OPENBANK_MCP_STATE_DIR", STATE_DIR)

    lines = _exit_with_settings_error("http_main", capsys)

    assert len(lines) == 1
    assert "NZ_OPENBANK_MCP_JWT_SIGNING_KEY of at least 32 bytes" in lines[0]
    assert "google-secret-value" not in lines[0]
    assert "too-short-signing-secret" not in lines[0]


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
def test_configure_logging_suppresses_sensitive_http_logs(level: str) -> None:
    from nz_openbank_mcp.server import configure_logging

    old_levels = {
        logger_name: logging.getLogger(logger_name).level
        for logger_name in (
            "httpx",
            "httpcore",
            "httpx2",
            "httpcore2",
            "uvicorn.access",
            "sse_starlette",
        )
    }
    try:
        for logger_name in old_levels:
            logging.getLogger(logger_name).setLevel(logging.NOTSET)

        configure_logging(level)

        for logger_name in old_levels:
            assert logging.getLogger(logger_name).level == logging.WARNING
        assert not logging.getLogger("sse_starlette.sse").isEnabledFor(logging.DEBUG)
    finally:
        for logger_name, previous in old_levels.items():
            logging.getLogger(logger_name).setLevel(previous)


def test_main_constructs_and_runs(fake_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """main() must build the server and call .run(); we verify the call site."""
    from nz_openbank_mcp import server

    called: dict[str, object] = {}

    def fake_run(self: object, show_banner: bool | None = None) -> None:
        called["show_banner"] = show_banner

    monkeypatch.setattr(server.FastMCP, "run", fake_run)
    server.main()
    assert called == {"show_banner": False}


def test_http_main_constructs_and_runs(fake_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """http_main() must build the auth server and use Streamable HTTP."""
    from nz_openbank_mcp import server

    monkeypatch.setenv("NZ_OPENBANK_MCP_BEARER_TOKEN", BEARER)
    monkeypatch.setenv("NZ_OPENBANK_MCP_HTTP_HOST", "127.0.0.1")
    monkeypatch.setenv("NZ_OPENBANK_MCP_HTTP_PORT", "8091")
    monkeypatch.setenv("NZ_OPENBANK_MCP_HTTP_PATH", "/mcp")

    called: dict[str, object] = {}

    def fake_run(
        self: object,
        transport: str | None = None,
        show_banner: bool | None = None,
        **transport_kwargs: object,
    ) -> None:
        called["transport"] = transport
        called["show_banner"] = show_banner
        called["transport_kwargs"] = transport_kwargs

    monkeypatch.setattr(server.FastMCP, "run", fake_run)
    server.http_main()

    assert called == {
        "transport": "streamable-http",
        "show_banner": False,
        "transport_kwargs": {
            "host": "127.0.0.1",
            "port": 8091,
            "path": "/mcp",
            "uvicorn_config": {"access_log": False},
            "host_origin_protection": True,
            "allowed_hosts": [],
            "allowed_origins": [],
        },
    }


async def test_server_shutdown_closes_shared_client(fake_env: None) -> None:
    from fastmcp import Client

    from nz_openbank_mcp import deps
    from nz_openbank_mcp.server import build_server

    deps._client = None
    async with Client(build_server()) as client:
        await client.list_tools()
        shared = deps.get_client()
        assert not shared._client.is_closed
    assert shared._client.is_closed
    assert deps._client is None


def test_config_is_read_once_per_process(fake_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from nz_openbank_mcp.config import get_config

    first = get_config()
    monkeypatch.setenv("AKAHU_READ_ONLY", "false")
    assert get_config() is first
    assert first.read_only is True


async def test_oauth_state_is_culled_while_the_server_runs(
    fake_env: None, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from fastmcp import Client

    from nz_openbank_mcp.http_auth import DurableOAuthStorage
    from nz_openbank_mcp.server import build_server

    state = MagicMock(spec=DurableOAuthStorage)
    state.expire_legacy_registrations = AsyncMock(side_effect=RuntimeError("disk"))
    state.cull = AsyncMock(side_effect=[RuntimeError("disk"), None])
    with caplog.at_level(logging.WARNING):
        async with Client(build_server(oauth_state=state)) as client:
            await client.list_tools()
            await asyncio.sleep(0)
    state.expire_legacy_registrations.assert_awaited_once()
    state.cull.assert_awaited_once()
    assert "Setting an expiry on older OAuth client registrations failed" in caplog.text
    assert "OAuth state cull failed" in caplog.text


async def test_cull_loop_repeats_on_its_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    import nz_openbank_mcp.server as server_mod

    monkeypatch.setattr(server_mod, "STATE_CULL_INTERVAL_SECONDS", 0)
    state = MagicMock()
    state.expire_legacy_registrations = AsyncMock(return_value=0)
    state.cull = AsyncMock()
    task = asyncio.create_task(server_mod._cull_periodically(state))
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    state.expire_legacy_registrations.assert_awaited_once()
    assert state.cull.await_count >= 2


def test_http_server_culls_only_durable_storage(
    fake_env: None, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from key_value.aio.stores.memory import MemoryStore

    import nz_openbank_mcp.server as server_mod
    from nz_openbank_mcp.config import McpHttpConfig, McpOAuthConfig
    from nz_openbank_mcp.http_auth import durable_client_storage

    seen: list[object] = []
    real = server_mod.build_server

    def spy(**kwargs: Any) -> Any:
        seen.append(kwargs.get("oauth_state"))
        return real(**kwargs)

    monkeypatch.setattr(server_mod, "build_server", spy)
    oauth = McpOAuthConfig(
        google_client_id="google-client.apps.googleusercontent.com",
        google_client_secret="google-secret",
        public_base_url="https://mcp.example.com/openbank-mcp",
        allowed_users="owner@example.com",
        jwt_signing_key="jwt_signing_key_test_0123456789abcdef",
        state_encryption_key="state_encryption_key_test_0123456789abcdef",
        state_dir=str(tmp_path),
    )
    cfg = McpHttpConfig(auth_mode="oauth")
    durable = durable_client_storage(tmp_path, ["state_encryption_key_test_0123456789abcdef"])
    server_mod.build_http_server(cfg, oauth, oauth_client_storage=durable)
    server_mod.build_http_server(cfg, oauth, oauth_client_storage=MemoryStore())
    assert seen == [durable, None]

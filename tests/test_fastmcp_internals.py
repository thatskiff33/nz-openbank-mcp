"""FastMCP private attributes the OAuth allowlist relies on (CQ-01).

`AllowlistedGoogleOAuthProvider._refuse_unless_allowed` reads the pending
authorization code and validates the upstream Google token, and its
registration limit and renewal read the client store and storage, through
private attributes of FastMCP's OAuth proxy. If a FastMCP release renames
them, sign-in fails or the registration limit stops applying; these tests
name the cause instead.
"""

from __future__ import annotations

from key_value.aio.stores.memory import MemoryStore

from nz_openbank_mcp import http_auth
from nz_openbank_mcp.config import DEFAULT_ALLOWED_REDIRECT_URIS
from nz_openbank_mcp.http_auth import AllowlistedGoogleOAuthProvider

REQUIRED = {
    "_code_store": ("get", "delete"),
    "_token_validator": ("verify_token",),
    "_client_store": ("put",),
    "_client_storage": (),
    "_upstream_client_id": (),
}


def _provider() -> AllowlistedGoogleOAuthProvider:
    return AllowlistedGoogleOAuthProvider(
        client_id="google-client",
        client_secret="google-secret",
        base_url="https://mcp.example.com/openbank-mcp",
        allowed_users=["owner@example.com"],
        allowed_domains=[],
        jwt_signing_key="jwt-signing-key-0123456789abcdef0123456789",
        allowed_redirect_uris=list(DEFAULT_ALLOWED_REDIRECT_URIS),
        client_storage=MemoryStore(),
    )


def _missing(provider: object) -> list[str]:
    """The required attributes or methods `provider` lacks."""
    missing = []
    for attribute, methods in REQUIRED.items():
        if not hasattr(provider, attribute):
            missing.append(attribute)
            continue
        missing += [
            f"{attribute}.{method}"
            for method in methods
            if not callable(getattr(getattr(provider, attribute), method, None))
        ]
    return missing


def test_oauth_proxy_still_has_the_private_attributes_we_use() -> None:
    assert _missing(_provider()) == [], (
        "FastMCP's OAuth proxy changed; update "
        "AllowlistedGoogleOAuthProvider._refuse_unless_allowed, register_client and "
        "_renew_registration in http_auth.py"
    )


def test_cimd_is_off() -> None:
    assert _provider()._cimd_manager is None


def test_client_registrations_use_the_collection_we_expire() -> None:
    provider = _provider()
    assert provider._client_store._default_collection == http_auth.CLIENT_REGISTRATION_COLLECTION, (
        "FastMCP's OAuth proxy stores client registrations in a different collection; "
        "update CLIENT_REGISTRATION_COLLECTION in http_auth.py, or registrations get no TTL "
        "and the registration limit counts the wrong directory"
    )


def test_the_guard_fails_on_a_provider_without_them() -> None:
    class Stub:
        _code_store = object()

    assert _missing(Stub()) == [
        "_code_store.get",
        "_code_store.delete",
        "_token_validator",
        "_client_store",
        "_client_storage",
        "_upstream_client_id",
    ]

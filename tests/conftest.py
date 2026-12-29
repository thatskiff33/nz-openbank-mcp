"""Shared fixtures: env, respx router, Akahu client, Context mock."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
import respx

from nz_openbank_mcp.config import get_config

FIXTURES = Path(__file__).parent / "fixtures"

# The sdist ships the tests but not the repository's packaging files and
# scripts, so the tests that check those are skipped in an unpacked sdist.
if not (Path(__file__).resolve().parent.parent / "scripts").is_dir():
    collect_ignore = [
        "test_commit_emails.py",
        "test_mcpb_bundle_check.py",
        "test_npm_tarball_check.py",
        "test_outside_text_eval.py",
        "test_packaging_faults.py",
        "test_plugin_manifests.py",
    ]
# A rooted path with no drive is not absolute on Windows.
STATE_DIR = str(Path("/var/lib/nz-openbank-mcp").absolute())


# Leak-test sentinels. No 4-character run repeats within one, so a 4-character
# slice found in output can only come from that secret.
PRESENT_TOKEN_SENTINEL = "x2yPu9nRAwFxVMPEJMdJyNXJ"


def assert_no_secret_slice(secret: str, text: str) -> None:
    """Fail if the secret, or any 4-character slice of it, appears in text."""
    slices = {secret[i : i + 4] for i in range(len(secret) - 3)}
    assert len(slices) == len(secret) - 3, "sentinel repeats a 4-character run"
    leaked = sorted(piece for piece in slices if piece in text)
    assert not leaked, f"part of a secret reached the output: {leaked}"


@pytest.fixture(autouse=True)
def _fresh_config() -> Iterator[None]:
    """Each test sets its own AKAHU_* env, so the process-wide config cache must not leak."""
    get_config.cache_clear()
    yield
    get_config.cache_clear()


def load_fixture(name: str) -> dict[str, Any]:
    """Load a JSON fixture by stem (without .json)."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


@pytest.fixture
def fake_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set known-good Akahu env vars for the duration of a test."""
    monkeypatch.delenv("AKAHU_ENV_FILE", raising=False)
    monkeypatch.delenv("AKAHU_ALLOW_CUSTOM_BASE_URL", raising=False)
    monkeypatch.setenv("AKAHU_APP_TOKEN", "app_token_test")
    monkeypatch.setenv("AKAHU_USER_TOKEN", "user_token_test")
    monkeypatch.setenv("AKAHU_BASE_URL", "https://api.akahu.io/v1")
    monkeypatch.setenv("AKAHU_READ_ONLY", "true")
    monkeypatch.setenv("AKAHU_AUTOMATION_BYPASS", "false")
    monkeypatch.setenv("AKAHU_MASK_ACCOUNTS", "false")
    monkeypatch.setenv("AKAHU_MARK_BANK_TEXT", "false")
    monkeypatch.setenv("AKAHU_REQUEST_TIMEOUT", "5")
    monkeypatch.setenv("AKAHU_LOG_LEVEL", "INFO")


@pytest.fixture
def writable_env(monkeypatch: pytest.MonkeyPatch, fake_env: None) -> None:
    """fake_env plus writes enabled, bypass off (every write elicits)."""
    monkeypatch.setenv("AKAHU_READ_ONLY", "false")
    monkeypatch.setenv("AKAHU_AUTOMATION_BYPASS", "false")


@pytest.fixture
def bypass_env(monkeypatch: pytest.MonkeyPatch, fake_env: None) -> None:
    """fake_env plus writes enabled, bypass on (automatable writes skip elicit)."""
    monkeypatch.setenv("AKAHU_READ_ONLY", "false")
    monkeypatch.setenv("AKAHU_AUTOMATION_BYPASS", "true")


@pytest.fixture
def respx_mock() -> Iterator[respx.MockRouter]:
    """Intercept all httpx traffic for the Akahu base URL."""
    with respx.mock(base_url="https://api.akahu.io/v1", assert_all_called=False) as router:
        yield router


@pytest_asyncio.fixture
async def akahu_client(fake_env: None) -> AsyncIterator[Any]:
    """Construct a fresh AkahuClient and close it after the test."""
    from nz_openbank_mcp.client import AkahuClient
    from nz_openbank_mcp.config import AkahuConfig

    client = AkahuClient(AkahuConfig())
    try:
        yield client
    finally:
        await client.aclose()


def make_ctx(
    *,
    elicit_action: str = "accept",
    elicit_data: Any | None = None,
) -> MagicMock:
    """Build a fake FastMCP Context whose elicit() resolves to a chosen outcome.

    elicit_action: "accept" | "decline" | "cancel".
    elicit_data: payload returned with AcceptedElicitation; ignored otherwise.
    """
    from fastmcp.server.elicitation import (
        AcceptedElicitation,
        CancelledElicitation,
        DeclinedElicitation,
    )

    ctx = MagicMock()
    ctx.info = MagicMock()
    ctx.warning = MagicMock()
    ctx.error = MagicMock()

    if elicit_action == "accept":
        result: Any = AcceptedElicitation(data=elicit_data if elicit_data is not None else {})
    elif elicit_action == "decline":
        result = DeclinedElicitation()
    elif elicit_action == "cancel":
        result = CancelledElicitation()
    else:  # pragma: no cover  # why: defensive against test author typos
        raise ValueError(f"unknown elicit_action: {elicit_action}")

    ctx.elicit = AsyncMock(return_value=result)
    return ctx


@pytest.fixture
def ctx_factory() -> Callable[..., MagicMock]:
    """Expose make_ctx through the pytest fixture system."""
    return make_ctx

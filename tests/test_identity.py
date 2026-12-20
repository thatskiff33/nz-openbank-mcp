"""Tests for the identity sub-server."""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from nz_openbank_mcp.models import Me, VerifyNameResult
from tests.conftest import load_fixture


@pytest.fixture
def patched_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    from nz_openbank_mcp import deps

    me = Me.model_validate(load_fixture("me")["item"])
    client = MagicMock()
    client.get_me = AsyncMock(return_value=me)
    client.verify_name = AsyncMock(
        return_value=VerifyNameResult(success=True, item={"matched": True})
    )
    monkeypatch.setattr(deps, "get_client", lambda: client)
    return client


# ---------- get_me ----------


async def test_get_me(fake_env: None, patched_client: MagicMock) -> None:
    from nz_openbank_mcp.tools.identity import get_me

    result = await get_me()
    assert result["id"] == "user_test_001"
    assert result["email"] == "fixture-user-email"
    assert result["name"] == "Fixture Person"


async def test_get_me_no_profile(fake_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from nz_openbank_mcp import deps
    from nz_openbank_mcp.tools.identity import get_me

    me = Me.model_validate({"_id": "u1", "email": "fixture-no-profile", "profile": None})
    client = MagicMock()
    client.get_me = AsyncMock(return_value=me)
    monkeypatch.setattr(deps, "get_client", lambda: client)
    result = await get_me()
    assert result["name"] is None


# ---------- verify_name (write, always elicits) ----------


async def test_verify_name_blocks_in_readonly(
    fake_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    from nz_openbank_mcp.safety import ReadOnlyError
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory()
    with pytest.raises(ReadOnlyError):
        await verify_name(ctx=ctx, family_name="Person")


async def test_verify_name_refuses_too_many_initials_before_asking(
    writable_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    from fastmcp.exceptions import ToolError

    from nz_openbank_mcp.safety import MAX_SHOWN_ITEMS
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory(elicit_action="accept")
    with pytest.raises(ToolError, match=f"initials has {MAX_SHOWN_ITEMS + 1} items"):
        await verify_name(ctx=ctx, family_name="Person", initials=["J"] * (MAX_SHOWN_ITEMS + 1))
    ctx.elicit.assert_not_awaited()
    patched_client.verify_name.assert_not_awaited()


async def test_check_name_args_refuses_too_many_initials() -> None:
    from fastmcp.exceptions import ToolError

    from nz_openbank_mcp.safety import MAX_SHOWN_ITEMS
    from nz_openbank_mcp.tools.identity import _check_name_args

    with pytest.raises(ToolError, match=f"initials has {MAX_SHOWN_ITEMS + 1} items"):
        await _check_name_args(
            None, {"family_name": "Person", "initials": ["J"] * (MAX_SHOWN_ITEMS + 1)}
        )


async def test_verify_name_global_accept(
    writable_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    """No account_id -> global verify path."""
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory(elicit_action="accept")
    result = await verify_name(ctx=ctx, family_name="Person", given_name="Fixture")
    assert result["success"] is True
    patched_client.verify_name.assert_awaited_once_with(
        family_name="Person",
        given_name="Fixture",
        middle_name=None,
        initials=None,
        account_id=None,
    )


async def test_verify_name_account_scoped_accept(
    writable_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    """With account_id -> account-scoped verify path; elicit prompt mentions account."""
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory(elicit_action="accept")
    await verify_name(
        ctx=ctx,
        family_name="Person",
        given_name="Fixture",
        middle_name="W",
        initials=["F", "W"],
        account_id="acc_chq_001",
    )
    assert ctx.elicit.await_args[0][0] == (
        "Confirm: Send this name to Akahu to check against the holder of one account. "
        "This sends an identity check to your bank and may incur a per-call charge.\n"
        '- family name: "Person"\n'
        '- given name: "Fixture"\n'
        '- middle name: "W"\n'
        '- initials: "F", "W"\n'
        '- account: "acc_chq_001"'
    )
    patched_client.verify_name.assert_awaited_once_with(
        family_name="Person",
        given_name="Fixture",
        middle_name="W",
        initials=["F", "W"],
        account_id="acc_chq_001",
    )


async def test_verify_name_decline(
    writable_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    from nz_openbank_mcp.safety import ElicitationDeclinedError
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory(elicit_action="decline")
    with pytest.raises(ElicitationDeclinedError):
        await verify_name(ctx=ctx, family_name="Person")


async def test_verify_name_cancel(
    writable_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    from nz_openbank_mcp.safety import ElicitationCancelledError
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory(elicit_action="cancel")
    with pytest.raises(ElicitationCancelledError):
        await verify_name(ctx=ctx, family_name="Person")


async def test_verify_name_still_elicits_under_bypass(
    bypass_env: None, ctx_factory: Callable[..., MagicMock], patched_client: MagicMock
) -> None:
    """Not marked automatable -> bypass must not skip elicit."""
    from nz_openbank_mcp.tools.identity import verify_name

    ctx = ctx_factory(elicit_action="accept")
    await verify_name(ctx=ctx, family_name="Person")
    ctx.elicit.assert_awaited_once()


async def test_server_registers_two_tools(fake_env: None) -> None:
    from nz_openbank_mcp.tools.identity import server

    tools = await server.list_tools()
    names = {t.name for t in tools}
    assert names == {"get_me", "verify_name"}

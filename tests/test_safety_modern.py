"""Write consent on 2026-07-28 connections: InputRequiredResult round trip."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken
from mcp.types import ElicitResult, InputRequiredResult

from nz_openbank_mcp import safety


def _ctx(state: str | None = None, responses: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(
        request_context=SimpleNamespace(protocol_version="2026-07-28"),
        request_state=state,
        input_responses=responses,
        elicit=AsyncMock(side_effect=AssertionError("must not push elicitation")),
    )


@pytest.fixture(autouse=True)
def _clear_pending() -> Iterator[None]:
    safety._PENDING.clear()
    yield
    safety._PENDING.clear()


async def _ask(message: str = "x") -> str:
    ask = await safety.confirm_write(_ctx(), message)
    assert isinstance(ask, InputRequiredResult)
    assert ask.request_state is not None
    return ask.request_state


async def test_first_round_returns_consent_request() -> None:
    ask = await safety.confirm_write(_ctx(), "Refresh account a1.")

    assert isinstance(ask, InputRequiredResult)
    assert ask.input_requests is not None
    request = ask.input_requests["consent"]
    assert request.method == "elicitation/create"
    assert request.params.message == "Confirm: Refresh account a1."
    assert ask.request_state is not None
    assert ask.request_state.startswith("consent:")


async def test_accept_with_issued_nonce_proceeds() -> None:
    state = await _ask()
    ctx = _ctx(state, {"consent": ElicitResult(action="accept", content={})})

    assert await safety.confirm_write(ctx, "x") is None


async def test_nonce_is_single_use() -> None:
    state = await _ask()
    accept = {"consent": ElicitResult(action="accept", content={})}
    assert await safety.confirm_write(_ctx(state, accept), "x") is None

    replay = await safety.confirm_write(_ctx(state, accept), "x")
    assert isinstance(replay, InputRequiredResult)


@pytest.mark.parametrize("state", [None, "consent:forged", "other:state"])
async def test_accept_without_issued_nonce_asks_again(state: str | None) -> None:
    accept = {"consent": ElicitResult(action="accept", content={})}

    ask = await safety.confirm_write(_ctx(state, accept), "x")

    assert isinstance(ask, InputRequiredResult)


async def test_expired_nonce_asks_again(monkeypatch: pytest.MonkeyPatch) -> None:
    state = await _ask()
    nonce = state.removeprefix("consent:")
    safety._PENDING[nonce] = safety._PENDING[nonce]._replace(expiry=0.0)
    accept = {"consent": ElicitResult(action="accept", content={})}

    ask = await safety.confirm_write(_ctx(state, accept), "x")

    assert isinstance(ask, InputRequiredResult)


async def test_decline_raises() -> None:
    state = await _ask()
    ctx = _ctx(state, {"consent": ElicitResult(action="decline")})

    with pytest.raises(safety.ElicitationDeclinedError, match="User declined: x") as exc:
        await safety.confirm_write(ctx, "x")
    assert not isinstance(exc.value, safety.ElicitationCancelledError)


@pytest.mark.parametrize(
    "responses",
    [None, {}, {"consent": ElicitResult(action="cancel")}, {"consent": "accept"}],
)
async def test_cancel_or_missing_answer_raises_cancelled(responses: Any) -> None:
    state = await _ask()

    with pytest.raises(safety.ElicitationCancelledError, match="User cancelled: x"):
        await safety.confirm_write(_ctx(state, responses), "x")


def _sign_in(monkeypatch: pytest.MonkeyPatch, client_id: str, **claims: Any) -> None:
    token = AccessToken(token="t", client_id=client_id, scopes=[], claims=claims)
    monkeypatch.setattr(safety, "get_access_token", lambda: token)


def test_issue_prunes_expired_and_caps_size(monkeypatch: pytest.MonkeyPatch) -> None:
    safety._PENDING["old"] = safety._Pending(0.0, "", "")
    safety._issue_nonce("x")
    assert "old" not in safety._PENDING

    monkeypatch.setattr(safety, "_PENDING_MAX", 3)
    safety._PENDING.clear()
    first = safety._issue_nonce("x")
    for _ in range(3):
        safety._issue_nonce("x")
    assert len(safety._PENDING) == 3
    assert first not in safety._PENDING


async def test_one_caller_cannot_evict_another_callers_pending_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sign_in(monkeypatch, "shared-client", sub="alice")
    alice_state = await _ask()

    _sign_in(monkeypatch, "shared-client", sub="mallory")
    for _ in range(safety._PENDING_MAX * 2):
        await _ask()

    _sign_in(monkeypatch, "shared-client", sub="alice")
    accept = {"consent": ElicitResult(action="accept", content={})}
    assert await safety.confirm_write(_ctx(alice_state, accept), "x") is None


async def test_caller_keeps_its_most_recent_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    _sign_in(monkeypatch, "client", email="a@example.test")
    states = [await _ask() for _ in range(safety._PENDING_PER_CALLER + 1)]

    accept = {"consent": ElicitResult(action="accept", content={})}
    assert states[0].removeprefix("consent:") not in safety._PENDING
    for state in states[1:]:
        assert await safety.confirm_write(_ctx(state, accept), "x") is None


async def test_nonce_is_bound_to_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    _sign_in(monkeypatch, "client", sub="alice")
    state = await _ask()
    accept = {"consent": ElicitResult(action="accept", content={})}

    _sign_in(monkeypatch, "client", sub="mallory")
    assert isinstance(await safety.confirm_write(_ctx(state, accept), "x"), InputRequiredResult)

    _sign_in(monkeypatch, "client", sub="alice")
    assert await safety.confirm_write(_ctx(state, accept), "x") is None


def _google_sign_in(monkeypatch: pytest.MonkeyPatch, sub: str, email: str) -> None:
    # Shaped like fastmcp's GoogleTokenVerifier result: client_id and subject
    # are both the account's sub, whatever OAuth client the host registered.
    token = AccessToken(
        token="t", client_id=sub, subject=sub, scopes=[], claims={"sub": sub, "email": email}
    )
    monkeypatch.setattr(safety, "get_access_token", lambda: token)


async def test_google_accounts_are_separate_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    accept = {"consent": ElicitResult(action="accept", content={})}
    _google_sign_in(monkeypatch, "100000000000000000001", "alice@example.test")
    alice_state = await _ask()
    assert safety._PENDING[alice_state.removeprefix("consent:")].caller == (
        "100000000000000000001\x00100000000000000000001"
    )

    _google_sign_in(monkeypatch, "100000000000000000002", "bob@example.test")
    for _ in range(safety._PENDING_PER_CALLER * 2):
        await _ask()
    assert isinstance(
        await safety.confirm_write(_ctx(alice_state, accept), "x"), InputRequiredResult
    )

    _google_sign_in(monkeypatch, "100000000000000000001", "alice@example.test")
    assert await safety.confirm_write(_ctx(alice_state, accept), "x") is None


async def test_elicit_value_refuses_on_modern_protocol() -> None:
    with pytest.raises(ToolError, match="pass it as a tool argument"):
        await safety.elicit_value(_ctx(), "Provide the id:", str)


async def test_write_tool_returns_ask_without_calling_body(writable_env: None) -> None:
    body = AsyncMock(return_value={"ok": True})

    @safety.require_write_consent(lambda kw: f"Do {kw['thing']}.", namespace="test")
    async def tool(*, ctx: Any, thing: str) -> dict[str, Any]:
        return await body(ctx=ctx, thing=thing)

    result = await tool(ctx=_ctx(), thing="it")

    assert isinstance(result, InputRequiredResult)
    body.assert_not_awaited()


async def test_nonce_is_bound_to_the_prompt_text() -> None:
    state = await _ask('Send ticket: comment "a"')
    accept = {"consent": ElicitResult(action="accept", content={})}

    ask = await safety.confirm_write(_ctx(state, accept), 'Send ticket: comment "b"')

    assert isinstance(ask, InputRequiredResult)
    assert ask.input_requests is not None
    assert ask.input_requests["consent"].params.message == 'Confirm: Send ticket: comment "b"'
    assert state.removeprefix("consent:") not in safety._PENDING

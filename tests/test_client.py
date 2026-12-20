"""Tests for the AkahuClient: auth headers, all endpoints, retries, pagination, no token leakage."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
import respx

from nz_openbank_mcp.client import AkahuHTTPError
from tests.conftest import PRESENT_TOKEN_SENTINEL, assert_no_secret_slice, load_fixture

# ----- auth + headers -----


async def test_includes_dual_auth_headers(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/me").mock(return_value=httpx.Response(200, json=load_fixture("me")))
    await akahu_client.get_me()
    call = respx_mock.calls.last
    assert call.request.headers["Authorization"] == "Bearer user_token_test"
    assert call.request.headers["X-Akahu-Id"] == "app_token_test"


@pytest.mark.parametrize(
    ("missing", "present"),
    [("AKAHU_APP_TOKEN", "AKAHU_USER_TOKEN"), ("AKAHU_USER_TOKEN", "AKAHU_APP_TOKEN")],
)
def test_missing_credentials_refuses_client_init(
    monkeypatch: pytest.MonkeyPatch, fake_env: None, missing: str, present: str
) -> None:
    from nz_openbank_mcp.client import AkahuClient
    from nz_openbank_mcp.config import AkahuConfig
    from nz_openbank_mcp.safety import MissingCredentialsError

    monkeypatch.setenv(missing, "")
    monkeypatch.setenv(present, PRESENT_TOKEN_SENTINEL)
    # The message must say where tokens go, since the user sees it in their host.
    with pytest.raises(
        MissingCredentialsError, match=r"plugin settings.*extension settings"
    ) as excinfo:
        AkahuClient(AkahuConfig())
    message = str(excinfo.value)
    assert message.startswith(f"{missing} is not set, so the Akahu API cannot be called.")
    assert present not in message.split(".", maxsplit=1)[0]
    assert_no_secret_slice(PRESENT_TOKEN_SENTINEL, message)


def test_path_segment_rejects_empty_value(fake_env: None) -> None:
    from fastmcp.exceptions import ToolError

    from nz_openbank_mcp.client import AkahuClient

    with pytest.raises(ToolError, match="account_id"):
        AkahuClient._path_segment("", name="account_id")


# ----- read endpoints -----


async def test_get_me(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/me").mock(return_value=httpx.Response(200, json=load_fixture("me")))
    me = await akahu_client.get_me()
    assert me.id == "user_test_001"
    assert me.email == "fixture-user-email"


async def test_list_accounts(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/accounts").mock(
        return_value=httpx.Response(200, json=load_fixture("accounts"))
    )
    accounts = await akahu_client.list_accounts()
    assert len(accounts) == 2
    assert accounts[0].id == "acc_chq_001"


async def test_get_account(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    data = load_fixture("accounts")
    single = {"success": True, "item": data["items"][0]}
    respx_mock.get("/accounts/acc_chq_001").mock(return_value=httpx.Response(200, json=single))
    acc = await akahu_client.get_account("acc_chq_001")
    assert acc.id == "acc_chq_001"


def test_path_segment_refuses_path_like_ids(fake_env: None) -> None:
    from fastmcp.exceptions import ToolError

    from nz_openbank_mcp.client import AkahuClient

    with pytest.raises(ToolError, match="account_id is not a valid Akahu id"):
        AkahuClient._path_segment("acc/../me?x=1#frag", name="account_id")


async def test_get_transactions(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/transactions").mock(
        return_value=httpx.Response(200, json=load_fixture("transactions"))
    )
    txns = await akahu_client.get_transactions()
    assert len(txns) == 3


async def test_get_transactions_with_query_params(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get("/transactions").mock(
        return_value=httpx.Response(200, json=load_fixture("transactions"))
    )
    await akahu_client.get_transactions(start="2026-05-01T00:00:00Z", end="2026-05-31T23:59:59Z")
    assert route.called
    query = dict(route.calls.last.request.url.params)
    assert query["start"] == "2026-05-01T00:00:00Z"
    assert query["end"] == "2026-05-31T23:59:59Z"


async def test_get_transaction(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    data = load_fixture("transactions")
    single = {"success": True, "item": data["items"][0]}
    respx_mock.get("/transactions/txn_001").mock(return_value=httpx.Response(200, json=single))
    txn = await akahu_client.get_transaction("txn_001")
    assert txn.id == "txn_001"


async def test_iter_transactions_paginates(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    base = load_fixture("transactions")
    page_one = {
        "success": True,
        "cursor": {"next": "CURSOR_PAGE_2"},
        "items": base["items"][:2],
    }
    page_two = {
        "success": True,
        "cursor": {"next": None},
        "items": base["items"][2:],
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") == "CURSOR_PAGE_2":
            return httpx.Response(200, json=page_two)
        return httpx.Response(200, json=page_one)

    respx_mock.get("/transactions").mock(side_effect=respond)
    collected = [t async for t in akahu_client.iter_transactions()]
    assert len(collected) == 3
    assert collected[0].id == "txn_001"
    assert collected[2].id == "txn_003"


async def test_iter_transactions_terminates_on_null_cursor(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("/transactions").mock(
        return_value=httpx.Response(200, json=load_fixture("transactions"))
    )
    collected = [t async for t in akahu_client.iter_transactions()]
    assert len(collected) == 3


# ----- write endpoints -----


async def test_refresh_all(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.post("/refresh").mock(return_value=httpx.Response(200, json={"success": True}))
    result = await akahu_client.refresh_all()
    assert result.success is True


async def test_refresh_one(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.post("/refresh/acc_chq_001").mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    result = await akahu_client.refresh_one("acc_chq_001")
    assert result.success is True


async def test_report_transaction_issue(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    """Wire shape must match Akahu's actual contract: /support/{txn_id} with type+other_id."""
    route = respx_mock.post("/support/txn_001").mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    result = await akahu_client.report_transaction_issue(
        "txn_001",
        issue_type="ENRICHMENT_ERROR",
        fields=["description"],
        comment="Mislabelled merchant",
    )
    assert result.success is True
    body = route.calls.last.request.content
    assert b"ENRICHMENT_ERROR" in body
    assert b'"type"' in body  # not "issue_type"
    assert b"description" in body
    assert b"Mislabelled merchant" in body


async def test_report_transaction_issue_duplicate_uses_other_id(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    """DUPLICATE issue must use the 'other_id' field name in the body."""
    route = respx_mock.post("/support/txn_001").mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    await akahu_client.report_transaction_issue(
        "txn_001", issue_type="DUPLICATE", other_transaction_id="txn_002"
    )
    body = route.calls.last.request.content
    assert b'"other_id"' in body  # not "other_transaction_id"
    assert b"txn_002" in body
    assert b'"other_transaction_id"' not in body


# ----- new user-scoped endpoints -----


async def test_get_pending_transactions(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/transactions/pending").mock(
        return_value=httpx.Response(200, json=load_fixture("pending_transactions"))
    )
    txns = await akahu_client.get_pending_transactions()
    assert [t.account for t in txns] == ["acc_chq_001", "acc_sav_002"]
    assert txns[0].meta.card_suffix == "0000"


async def test_get_account_pending_transactions(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("/accounts/acc_chq_001/transactions/pending").mock(
        return_value=httpx.Response(200, json=load_fixture("pending_transactions"))
    )
    txns = await akahu_client.get_account_pending_transactions("acc_chq_001")
    assert len(txns) == 2


async def test_get_account_pending_transactions_empty(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("/accounts/acc_chq_001/transactions/pending").mock(
        return_value=httpx.Response(200, json={"success": True, "items": []})
    )
    txns = await akahu_client.get_account_pending_transactions("acc_chq_001")
    assert txns == []


async def test_get_account_transactions(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/accounts/acc_chq_001/transactions").mock(
        return_value=httpx.Response(200, json=load_fixture("transactions"))
    )
    items, next_cursor = await akahu_client.get_account_transactions("acc_chq_001")
    assert len(items) == 3
    assert next_cursor is None


async def test_get_account_transactions_with_params(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    page = {"success": True, "items": [], "cursor": {"next": "CUR2"}}
    route = respx_mock.get("/accounts/acc_chq_001/transactions").mock(
        return_value=httpx.Response(200, json=page)
    )
    items, next_cursor = await akahu_client.get_account_transactions(
        "acc_chq_001", start="2026-01-01T00:00:00Z", end="2026-01-31T00:00:00Z", cursor="CUR1"
    )
    assert items == []
    assert next_cursor == "CUR2"
    qs = dict(route.calls.last.request.url.params)
    assert qs == {"start": "2026-01-01T00:00:00Z", "end": "2026-01-31T00:00:00Z", "cursor": "CUR1"}


async def test_iter_account_transactions_paginates(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    base = load_fixture("transactions")
    page1 = {"success": True, "items": base["items"][:2], "cursor": {"next": "CUR_P2"}}
    page2 = {"success": True, "items": base["items"][2:], "cursor": {"next": None}}

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") == "CUR_P2":
            return httpx.Response(200, json=page2)
        return httpx.Response(200, json=page1)

    respx_mock.get("/accounts/acc_chq_001/transactions").mock(side_effect=respond)
    collected = [t async for t in akahu_client.iter_account_transactions("acc_chq_001")]
    assert len(collected) == 3


async def test_get_transactions_by_ids(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    """Body must be a JSON array of strings, not an object."""
    route = respx_mock.post("/transactions/ids").mock(
        return_value=httpx.Response(200, json=load_fixture("transactions"))
    )
    txns = await akahu_client.get_transactions_by_ids(["txn_001", "txn_002"])
    assert len(txns) == 3
    body = route.calls.last.request.content
    # Body should be a JSON array (starts with [, not {)
    assert body.lstrip().startswith(b"[")
    assert b"txn_001" in body
    assert b"txn_002" in body


async def test_verify_name_global_path(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    """Without account_id, hits POST /verify/name (no id segment)."""
    route = respx_mock.post("/verify/name").mock(
        return_value=httpx.Response(200, json={"success": True, "item": {"matched": True}})
    )
    result = await akahu_client.verify_name(family_name="Person")
    assert result.success is True
    body = route.calls.last.request.content
    assert b"Person" in body
    assert b"family_name" in body


async def test_verify_name_account_path(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    """With account_id, hits POST /verify/name/{account_id}."""
    route = respx_mock.post("/verify/name/acc_chq_001").mock(
        return_value=httpx.Response(200, json={"success": True, "item": {"matched": False}})
    )
    result = await akahu_client.verify_name(
        family_name="Person",
        given_name="Fixture",
        middle_name="W",
        initials=["F", "W"],
        account_id="acc_chq_001",
    )
    assert result.success is True
    body = route.calls.last.request.content
    assert b"given_name" in body
    assert b"middle_name" in body
    assert b"initials" in body


# ----- retry / backoff -----


async def test_retries_on_500_then_succeeds(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """500 -> 500 -> 200 must surface the 200 without raising."""
    import nz_openbank_mcp.client as client_mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)

    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] < 3:
            return httpx.Response(500, json={"success": False, "message": "server error"})
        return httpx.Response(200, json=load_fixture("me"))

    respx_mock.get("/me").mock(side_effect=respond)
    me = await akahu_client.get_me()
    assert me.id == "user_test_001"
    assert call_count["n"] == 3


async def test_retries_exhausted_raises(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)
    respx_mock.get("/me").mock(return_value=httpx.Response(500, json={"success": False}))
    with pytest.raises(AkahuHTTPError):
        await akahu_client.get_me()


async def test_retries_on_transport_error(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)

    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] < 2:
            raise httpx.ConnectError("simulated drop")
        return httpx.Response(200, json=load_fixture("me"))

    respx_mock.get("/me").mock(side_effect=respond)
    await akahu_client.get_me()
    assert call_count["n"] == 2


async def test_honours_retry_after_on_429(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(client_mod.asyncio, "sleep", fake_sleep)

    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json=load_fixture("me"))

    respx_mock.get("/me").mock(side_effect=respond)
    await akahu_client.get_me()
    assert 7.0 in sleeps


def test_negative_retry_after_falls_back(fake_env: None) -> None:
    from nz_openbank_mcp.client import AkahuClient

    response = httpx.Response(429, headers={"Retry-After": "-1"})
    assert AkahuClient._retry_after_seconds(response, default=2.0) == 2.0


def test_large_retry_after_is_capped(fake_env: None) -> None:
    from nz_openbank_mcp.client import AkahuClient

    response = httpx.Response(429, headers={"Retry-After": "999"})
    assert AkahuClient._retry_after_seconds(response, default=2.0) == 60.0


async def test_handles_missing_retry_after_header(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)

    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(429)  # no header
        return httpx.Response(200, json=load_fixture("me"))

    respx_mock.get("/me").mock(side_effect=respond)
    await akahu_client.get_me()


async def test_handles_invalid_retry_after_header(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-numeric Retry-After must not crash; we fall back to the default backoff."""
    import nz_openbank_mcp.client as client_mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)

    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "later"})
        return httpx.Response(200, json=load_fixture("me"))

    respx_mock.get("/me").mock(side_effect=respond)
    await akahu_client.get_me()


async def test_exhausted_429_raises_http_status(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_mod.asyncio, "sleep", no_sleep)
    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        return httpx.Response(429)

    respx_mock.get("/me").mock(side_effect=respond)
    with pytest.raises(AkahuHTTPError):
        await akahu_client.get_me()
    assert call_count["n"] == 3


async def test_4xx_other_than_429_does_not_retry(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    """A 400/404 is a deterministic error - no point retrying."""
    call_count = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        return httpx.Response(404, json={"success": False, "message": "not found"})

    respx_mock.get("/me").mock(side_effect=respond)
    with pytest.raises(AkahuHTTPError):
        await akahu_client.get_me()
    assert call_count["n"] == 1


# ----- logging hygiene -----


async def test_tokens_never_appear_in_logs(
    akahu_client: Any,
    respx_mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx_mock.get("/me").mock(return_value=httpx.Response(200, json=load_fixture("me")))
    with caplog.at_level(logging.DEBUG, logger="nz_openbank_mcp.client"):
        await akahu_client.get_me()
    blob = "\n".join(r.message for r in caplog.records)
    assert "user_token_test" not in blob
    assert "app_token_test" not in blob


async def test_response_bodies_never_appear_in_logs(
    akahu_client: Any,
    respx_mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx_mock.get("/me").mock(return_value=httpx.Response(200, json=load_fixture("me")))
    with caplog.at_level(logging.DEBUG, logger="nz_openbank_mcp.client"):
        await akahu_client.get_me()
    blob = "\n".join(r.message for r in caplog.records)
    assert "fixture-user-email" not in blob
    assert "user_test_001" not in blob


async def test_logs_method_path_and_status(
    akahu_client: Any,
    respx_mock: respx.MockRouter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx_mock.get("/me").mock(return_value=httpx.Response(200, json=load_fixture("me")))
    with caplog.at_level(logging.INFO, logger="nz_openbank_mcp.client"):
        await akahu_client.get_me()
    blob = "\n".join(r.message for r in caplog.records)
    assert "GET" in blob
    assert "/me" in blob
    assert "200" in blob


# ----- aclose lifecycle -----


async def test_aclose_is_idempotent(akahu_client: Any) -> None:
    await akahu_client.aclose()
    await akahu_client.aclose()


# ----- idempotency, backoff schedule, malformed bodies -----


def _record_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    import nz_openbank_mcp.client as client_mod

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(client_mod.asyncio, "sleep", fake_sleep)
    return sleeps


async def test_support_post_transport_error_is_sent_once(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = _record_sleeps(monkeypatch)
    route = respx_mock.post("/support/txn_1").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(httpx.ReadTimeout):
        await akahu_client.report_transaction_issue("txn_1", issue_type="ENRICHMENT_ERROR")
    assert route.call_count == 1
    assert sleeps == []


async def test_support_post_5xx_is_not_retried(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_sleeps(monkeypatch)
    route = respx_mock.post("/support/txn_1").mock(return_value=httpx.Response(502))
    with pytest.raises(AkahuHTTPError):
        await akahu_client.report_transaction_issue("txn_1", issue_type="ENRICHMENT_ERROR")
    assert route.call_count == 1


async def test_support_post_429_is_retried(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_sleeps(monkeypatch)
    route = respx_mock.post("/support/txn_1").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json={"success": True})]
    )
    await akahu_client.report_transaction_issue("txn_1", issue_type="ENRICHMENT_ERROR")
    assert route.call_count == 2


async def test_get_transport_failure_tries_three_times_sleeping_one_then_two(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = _record_sleeps(monkeypatch)
    route = respx_mock.get("/me").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(httpx.ConnectError):
        await akahu_client.get_me()
    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]


async def test_get_5xx_failure_sleeps_one_then_two(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = _record_sleeps(monkeypatch)
    route = respx_mock.get("/me").mock(return_value=httpx.Response(503))
    with pytest.raises(AkahuHTTPError):
        await akahu_client.get_me()
    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]


@pytest.mark.parametrize(
    ("method", "path", "call"),
    [
        ("POST", "/refresh", lambda c: c.refresh_all()),
        ("POST", "/refresh/acc_1", lambda c: c.refresh_one("acc_1")),
        ("POST", "/transactions/ids", lambda c: c.get_transactions_by_ids(["txn_1"])),
    ],
)
async def test_idempotent_posts_retry_transport_errors(
    akahu_client: Any,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    call: Any,
) -> None:
    _record_sleeps(monkeypatch)
    body = {"success": True, "items": []}
    route = respx_mock.route(method=method, path=path).mock(
        side_effect=[httpx.ConnectError("drop"), httpx.Response(200, json=body)]
    )
    await call(akahu_client)
    assert route.call_count == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>gateway</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
    ],
)
async def test_non_object_body_raises_tool_error(
    akahu_client: Any, respx_mock: respx.MockRouter, response: httpx.Response
) -> None:
    from fastmcp.exceptions import ToolError

    respx_mock.get("/me").mock(return_value=response)
    with pytest.raises(ToolError, match=r"GET /me \(HTTP 200\): expected a JSON object"):
        await akahu_client.get_me()


async def test_missing_items_raises_tool_error(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    from fastmcp.exceptions import ToolError

    respx_mock.get("/accounts").mock(return_value=httpx.Response(200, json={"success": True}))
    with pytest.raises(ToolError, match="/accounts: no items list"):
        await akahu_client.list_accounts()


async def test_missing_item_raises_tool_error(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    from fastmcp.exceptions import ToolError

    respx_mock.get("/me").mock(return_value=httpx.Response(200, json={"success": True}))
    with pytest.raises(ToolError, match="/me: no item"):
        await akahu_client.get_me()


async def test_non_object_cursor_ends_paging(
    akahu_client: Any, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("/accounts/acc_1/transactions").mock(
        return_value=httpx.Response(200, json={"items": [], "cursor": "bogus"})
    )
    assert await akahu_client.get_account_transactions("acc_1") == ([], None)


# ----- page cap -----


async def test_page_cap_stops_and_reports_truncation(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    monkeypatch.setattr(client_mod, "MAX_PAGES", 3)
    item = load_fixture("transactions")["items"][0]
    route = respx_mock.get("/transactions").mock(
        return_value=httpx.Response(200, json={"items": [item], "cursor": {"next": "more"}})
    )
    pages = akahu_client.iter_transactions()
    collected = [t async for t in pages]
    assert route.call_count == 3
    assert len(collected) == 3
    assert pages.truncated is True


async def test_last_page_is_not_truncated(akahu_client: Any, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("/accounts/acc_1/transactions").mock(
        return_value=httpx.Response(200, json={"items": [], "cursor": {"next": None}})
    )
    pages = akahu_client.iter_account_transactions("acc_1")
    assert [t async for t in pages] == []
    assert pages.truncated is False


@pytest.mark.parametrize(
    "failure", [httpx.Response(503), httpx.ReadTimeout("slow")], ids=["5xx", "transport"]
)
async def test_verify_name_is_sent_once(
    akahu_client: Any,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    failure: Any,
) -> None:
    _record_sleeps(monkeypatch)
    route = respx_mock.post("/verify/name").mock(side_effect=[failure])
    with pytest.raises((AkahuHTTPError, httpx.ReadTimeout)):
        await akahu_client.verify_name(family_name="Person")
    assert route.call_count == 1


async def test_exhausted_429_sleeps_only_between_attempts(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = _record_sleeps(monkeypatch)
    respx_mock.get("/me").mock(return_value=httpx.Response(429))
    with pytest.raises(AkahuHTTPError):
        await akahu_client.get_me()
    assert sleeps == [1.0, 2.0]


@pytest.mark.parametrize(
    ("path", "body", "call", "message"),
    [
        ("/me", {"item": None}, lambda c: c.get_me(), "/me: no item"),
        ("/accounts", {"items": [1, 2]}, lambda c: c.list_accounts(), "/accounts: no items list"),
    ],
)
async def test_malformed_entries_raise_tool_error(
    akahu_client: Any,
    respx_mock: respx.MockRouter,
    path: str,
    body: dict[str, Any],
    call: Any,
    message: str,
) -> None:
    from fastmcp.exceptions import ToolError

    respx_mock.get(path).mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(ToolError, match=message):
        await call(akahu_client)


async def test_page_iteration_restarts_cleanly(
    akahu_client: Any, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nz_openbank_mcp.client as client_mod

    item = load_fixture("transactions")["items"][0]
    respx_mock.get("/transactions").mock(
        side_effect=[
            httpx.Response(200, json={"items": [item], "cursor": {"next": "more"}}),
            httpx.Response(200, json={"items": [item], "cursor": {"next": None}}),
        ]
    )
    monkeypatch.setattr(client_mod, "MAX_PAGES", 1)
    pages = akahu_client.iter_transactions()
    assert len([t async for t in pages]) == 1
    assert pages.truncated is True
    assert len([t async for t in pages]) == 1
    assert pages.truncated is False

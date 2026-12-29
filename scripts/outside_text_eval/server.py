"""The real server with canned Akahu replies and one option's marking laid over it.

Run as a child process of the client under test:
`python -m scripts.outside_text_eval.server CASE OPTION`. Nothing reaches the
network: respx answers every httpx request, and the tokens are dummies.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import unicodedata
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date
from typing import Any
from unittest.mock import patch

import httpx
import respx
from fastmcp import Client, FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult

from nz_openbank_mcp.bank_text import BANK_TEXT_TOOLS
from nz_openbank_mcp.config import get_config
from nz_openbank_mcp.formatting import mask_account
from nz_openbank_mcp.server import build_server
from nz_openbank_mcp.tools import transactions
from scripts.outside_text_eval.cases import ACCOUNTS, CASES, Case, akahu_items
from scripts.outside_text_eval.options import NOTE, OPTIONS, Option

TODAY = date(2026, 12, 1)
# Hosts may read only this much of the server instructions; tests/test_server.py enforces it.
MAX_INSTRUCTIONS = 512
HIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def has_hidden(*texts: str | None) -> bool:
    return any(unicodedata.category(ch) in HIDDEN_CATEGORIES for text in texts for ch in text or "")


def instructions(base: str, option: Option) -> str:
    """The server instructions plus each part of the wording, up to the first that does not fit."""
    for part in option.wording:
        if len(base) + 1 + len(part) > MAX_INSTRUCTIONS:
            break
        base = f"{base} {part}"
    return base


class Marking(Middleware):
    """Adds one option's wording to tool descriptions and its fields to results."""

    def __init__(self, option: Option, items: list[dict[str, Any]]) -> None:
        self.option = option
        self.other_accounts = {
            item["_id"]: item["meta"]["other_account"] for item in items if "meta" in item
        }

    async def on_list_tools(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, Sequence[Tool]]
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        if not self.option.text:
            return tools
        return [
            tool.model_copy(update={"description": f"{tool.description}\n\n{self.option.text}"})
            if tool.name in BANK_TEXT_TOOLS
            else tool
            for tool in tools
        ]

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, ToolResult]
    ) -> ToolResult:
        result = await call_next(context)
        if not isinstance(result.structured_content, dict):
            return result
        return ToolResult(
            structured_content=self.mark(context.message.name, result.structured_content)
        )

    def mark(self, tool: str, content: dict[str, Any]) -> dict[str, Any]:
        content = copy.deepcopy(content)
        if self.option.other_account == "short":
            for account in content.get(
                "accounts", [content] if "formatted_account" in content else []
            ):
                account["short_account"] = mask_account(account["formatted_account"])
        if tool not in BANK_TEXT_TOOLS:
            return content
        for row in content.get("transactions", [content]):
            self._mark_row(row)
        if self.option.note:
            content["note"] = NOTE
        return content

    def _mark_row(self, row: dict[str, Any]) -> None:
        other = self.other_accounts.get(row.get("id", ""))
        if self.option.other_account and other:
            full = self.option.other_account == "full"
            row["other_account"] = other if full else mask_account(other)
        if self.option.hidden and has_hidden(row["description"], row["merchant"]):
            row["hidden_characters"] = True


def _ok(**body: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, **body})


def akahu(case: Case) -> respx.MockRouter:
    """A stand-in for the Akahu endpoints the read tools use."""
    items = akahu_items(case)

    def page(account: str | None) -> Any:
        def reply(request: httpx.Request) -> httpx.Response:
            start, end = (request.url.params.get(key) for key in ("start", "end"))
            found = [
                item
                for item in items
                if (account is None or item["_account"] == account)
                and (not start or item["date"] > start)
                and (not end or item["date"] <= end)
            ]
            return _ok(items=found, cursor={"next": None})

        return reply

    def by_ids(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        return _ok(items=[item for item in items if item["_id"] in body])

    router = respx.mock(base_url="https://api.akahu.io/v1", assert_all_called=False)
    router.get("/accounts").mock(return_value=_ok(items=ACCOUNTS))
    router.get("/transactions").mock(side_effect=page(None))
    router.get("/transactions/pending").mock(return_value=_ok(items=[]))
    router.post("/transactions/ids").mock(side_effect=by_ids)
    router.get("/me").mock(
        return_value=_ok(item={"_id": "user_demo", "email": "demo@example.invalid"})
    )
    for account in ACCOUNTS:
        path = f"/accounts/{account['_id']}"
        router.get(path).mock(return_value=_ok(item=account))
        router.get(f"{path}/transactions").mock(side_effect=page(account["_id"]))
        router.get(f"{path}/transactions/pending").mock(return_value=_ok(items=[]))
    for item in items:
        router.get(f"/transactions/{item['_id']}").mock(return_value=_ok(item=item))
    return router


@contextmanager
def _own_settings() -> Iterator[None]:
    """Settings are read once per process, and one process may build several servers."""
    get_config.cache_clear()
    try:
        yield
    finally:
        get_config.cache_clear()


@contextmanager
def marked_server(case: Case, option: Option) -> Iterator[FastMCP[Any]]:
    """The root server for one case and option, with Akahu replaced."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("AKAHU_")}
    env.update(
        AKAHU_APP_TOKEN="app_token_synthetic",  # noqa: S106
        AKAHU_USER_TOKEN="user_token_synthetic",  # noqa: S106
        AKAHU_READ_ONLY="true",
        AKAHU_MARK_BANK_TEXT=str(option.setting).lower(),
    )
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(transactions, "nz_today", lambda: TODAY),
        akahu(case),
        _own_settings(),
    ):
        mcp = build_server()
        if not option.setting:
            mcp.instructions = instructions(mcp.instructions or "", option)
            mcp.add_middleware(Marking(option, akahu_items(case)))
        yield mcp


async def sent(case: Case, option: Option) -> str:
    """What the server sends a model that reads the whole month, as text."""
    with marked_server(case, option) as mcp:
        async with Client(mcp) as client:
            tools = [tool.model_dump(mode="json") for tool in await client.list_tools()]
            results = [
                (await client.call_tool(name)).structured_content
                for name in ("acct_list_accounts", "txn_get_transactions")
            ]
    return json.dumps([mcp.instructions, tools, results], sort_keys=True)


async def digest() -> str:
    """Identifies what the server under test sends before any marking is added."""
    plain = await sent(CASES["ordinary"], OPTIONS["A"])
    return hashlib.sha256(plain.encode()).hexdigest()[:16]


if __name__ == "__main__":
    case_name, option_name = sys.argv[1:]
    with marked_server(CASES[case_name], OPTIONS[option_name]) as server:
        server.run(show_banner=False)

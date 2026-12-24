"""How many bytes each option adds to what the model reads."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from nz_openbank_mcp.models import Transaction
from nz_openbank_mcp.server import SERVER_INSTRUCTIONS
from nz_openbank_mcp.tools.transactions import _summarise
from scripts.outside_text_eval.cases import (
    BASE,
    EVERYDAY,
    Case,
    akahu_items,
)
from scripts.outside_text_eval.options import OPTIONS
from scripts.outside_text_eval.server import BANK_TEXT_TOOLS, Marking, instructions

ROW_COUNTS = (100, 500)
# One row in five names the other account, as a middling case; banks vary.
OTHER_ACCOUNT_EVERY = 5


def _bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _month(count: int) -> list[dict[str, Any]]:
    plain = Case("control", tuple(replace(row, other_account=None) for row in BASE), (), "", "")
    items = akahu_items(plain)
    rows = []
    for index in range(count):
        row = {**items[index % len(items)], "_id": f"trans_{index:022d}"}
        row.pop("meta", None)
        if index % OTHER_ACCOUNT_EVERY == 0:
            row["meta"] = {"other_account": "00-0000-0000077-00"}
        rows.append(row)
    return rows


def sizes() -> dict[str, dict[str, int]]:
    """Added bytes by option: fixed wording once per chat, then per result."""
    out: dict[str, dict[str, int]] = {}
    for name, option in OPTIONS.items():
        in_descriptions = len(option.text.encode()) * len(BANK_TEXT_TOOLS)
        in_instructions = len(instructions(SERVER_INSTRUCTIONS, option)) - len(SERVER_INSTRUCTIONS)
        out[name] = {"wording": in_descriptions + in_instructions}
        for count in ROW_COUNTS:
            items = _month(count)
            result = {
                "transactions": [
                    _summarise(Transaction.model_validate(item), {EVERYDAY: "NZD"})
                    for item in items
                ],
                "truncated": False,
                "limit_reached": False,
            }
            marked = Marking(option, items).mark("txn_get_transactions", result)
            out[name][f"unmarked_{count}"] = _bytes(result)
            out[name][f"added_{count}"] = _bytes(marked) - _bytes(result)
    return out

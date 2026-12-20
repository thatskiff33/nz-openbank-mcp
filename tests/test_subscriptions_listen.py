"""FastMCP's `subscriptions/listen` streams stay off unless the operator turns them on.

FastMCP 4.2.5 and later serve `subscriptions/listen` by default on the 2026-07-28
protocol. Earlier releases have no such setting, so these tests check the
behaviour (no listen handler, no `listChanged` or `subscribe` advertised) and
hold on either version.
"""

from __future__ import annotations

import os
import subprocess
import sys

import fastmcp
import pytest
from fastmcp import Client

SETTING = "FASTMCP_ENABLE_SUBSCRIPTIONS_LISTEN"
HAS_SETTING = hasattr(fastmcp.settings, "enable_subscriptions_listen")


def _probe(operator_value: str | None) -> list[str]:
    """Import the package in a fresh process; return the env value and FastMCP's setting."""
    env = {k: v for k, v in os.environ.items() if k != SETTING}
    if operator_value is not None:
        env[SETTING] = operator_value
    probe = (
        "import os, nz_openbank_mcp, fastmcp; "
        f"print(os.environ[{SETTING!r}]); "
        "print(getattr(fastmcp.settings, 'enable_subscriptions_listen', None))"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.split()


def test_listen_defaults_off() -> None:
    assert _probe(None) == ["false", "False" if HAS_SETTING else "None"]


@pytest.mark.parametrize("value", ["true", "1"])
def test_operator_value_is_kept(value: str) -> None:
    assert _probe(value) == [value, "True" if HAS_SETTING else "None"]


def test_server_has_no_listen_bus_or_handler(fake_env: None) -> None:
    from nz_openbank_mcp.server import build_server

    low_level = build_server()._mcp_server
    assert getattr(low_level, "subscriptions", None) is None
    assert "subscriptions/listen" not in low_level._request_handlers


async def test_modern_capabilities_do_not_advertise_listen(fake_env: None) -> None:
    from nz_openbank_mcp.server import build_server

    async with Client(build_server(), mode="auto") as client:
        assert client.protocol_version == "2026-07-28"
        caps = client.server_capabilities

    assert caps is not None
    assert caps.tools is not None
    assert not caps.tools.list_changed
    assert caps.resources is None or not (caps.resources.list_changed or caps.resources.subscribe)
    assert caps.prompts is None or not caps.prompts.list_changed

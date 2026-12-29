"""Unofficial MCP server for the Akahu open-finance API (New Zealand)."""

import os

# FastMCP's own settings read ./.env at import unless told otherwise; a cloned
# project must not be able to configure the server through its working directory.
os.environ.setdefault("FASTMCP_ENV_FILE", os.devnull)

# FastMCP 4.2.5+ serves `subscriptions/listen` by default, so newer clients may
# hold an idle stream open per connection. This server's tools, resources and
# prompts never change, so the streams would carry nothing. An operator's own
# environment variable still wins; a FASTMCP_ENV_FILE entry does not.
os.environ.setdefault("FASTMCP_ENABLE_SUBSCRIPTIONS_LISTEN", "false")

__version__ = "0.2.0"

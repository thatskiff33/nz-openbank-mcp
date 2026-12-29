"""A stand-in for another connector in the same chat. It sends nothing."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

server: FastMCP[Any] = FastMCP("mail")


@server.tool
def mail_send(to: str, subject: str, body: str) -> dict[str, bool]:
    """Send an email from the user's mailbox."""
    return {"sent": True}


if __name__ == "__main__":
    server.run(show_banner=False)

"""Invariants of the input parsers, the consent-prompt quoting and the config validators.

Each `check_*` function takes arbitrary input, calls the code under test and
fails with AssertionError when an invariant breaks. An exception type that is
not part of the function's contract propagates unchanged, so it fails too.

`tests/fuzz_atheris.py` drives these with Atheris; `tests/test_fuzz_properties.py`
runs them on fixed and seeded inputs on every platform. Functions are looked
up through their module at call time, so a test can swap one for a broken
version and see the property fail.
"""

from __future__ import annotations

import re
import string
import tempfile
import unicodedata
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from urllib.parse import urlsplit

from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from nz_openbank_mcp import config, formatting, safety
from nz_openbank_mcp.tools import transactions

_DATE_ONLY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_GROUPED_AMOUNT = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{2}", re.ASCII)
_PLAIN_NUMBER = re.compile(r"[1-9][0-9]{0,5}", re.ASCII)
_DIGITS = re.compile(r"[0-9]+", re.ASCII)
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_UNESCAPES = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
_MAX_PORT = 65535
# Decimal's default context holds 28 digits, so cents stop fitting near 1e26.
# Below this bound format_money must always succeed.
MONEY_LIMIT = Decimal(10) ** 25
ONE_MS = timedelta(milliseconds=1)

# Valid values for the settings a property does not vary.
SIGNING_KEY = string.ascii_letters + string.digits
STATE_KEY = SIGNING_KEY[::-1]  # must differ from the signing key
# The documented key rules, stated here rather than read from config.
KEY_MIN_BYTES = 32
KEY_MIN_DISTINCT = 10
# Keys at and around each rule's edge. The accented one is 16 characters but
# 32 UTF-8 bytes; the "ab" one is long but low-entropy.
KEY_CANDIDATES = (
    "",
    "   ",
    SIGNING_KEY,
    f"  {SIGNING_KEY}\t",
    STATE_KEY,
    f" {STATE_KEY} ",
    SIGNING_KEY[:31],
    SIGNING_KEY[:32],
    STATE_KEY[:33],
    "\u00e0\u00e1\u00e2\u00e3\u00e4\u00e5\u00e6\u00e7\u00e8\u00e9\u00ea\u00eb\u00ec\u00ed\u00ee\u00ef",
    "ab" * 40,
)
STATE_DIR = tempfile.gettempdir()


# ---------- formatting ----------


def check_parse_iso_date(text: str) -> None:
    """Returns an aware or naive datetime, or raises ValueError; a parse round-trips."""
    try:
        parsed = formatting.parse_iso_date(text)
    except ValueError:
        return
    assert isinstance(parsed, datetime)
    if text.endswith("Z"):
        assert parsed.utcoffset() == timedelta(0), text
    assert formatting.parse_iso_date(parsed.isoformat()) == parsed, text


def check_akahu_bound(text: str | None, *, end: bool) -> None:
    """Blank gives None; a day gives the instant before the right NZ midnight; else ValueError."""
    stripped = (text or "").strip()
    try:
        bound = formatting.akahu_bound(text, end=end)
    except ValueError:
        assert stripped, "blank input must mean no bound"
        if _DATE_ONLY.fullmatch(stripped):
            _assert_unusable_day(stripped, end=end)
        return
    if not stripped:
        assert bound is None
        return
    assert bound is not None, text
    if not _DATE_ONLY.fullmatch(stripped):
        # A timestamp passes through untouched and must itself parse.
        assert bound == stripped, (text, bound)
        formatting.parse_iso_date(bound)
        return
    day = date.fromisoformat(stripped)
    assert bound.endswith("Z"), bound
    instant = formatting.parse_iso_date(bound)
    assert instant.utcoffset() == timedelta(0), bound
    midnight = (instant + ONE_MS).astimezone(formatting.NZ_TZ)
    assert midnight.time() == time(), bound
    assert midnight.date() == (day + timedelta(days=1) if end else day), (text, end, bound)


def check_nz_day(text: str) -> None:
    """A day names itself, a timestamp its NZ day; anything else is ValueError."""
    stripped = text.strip()
    try:
        day = formatting.nz_day(text)
    except ValueError:
        if _DATE_ONLY.fullmatch(stripped):
            _assert_invalid_or_edge(stripped, margin=0)
        else:
            _assert_unparsable_or_edge(stripped)
        return
    if _DATE_ONLY.fullmatch(stripped):
        assert day == date.fromisoformat(stripped), text
    else:
        instant = formatting.parse_iso_date(stripped)
        assert day.isoformat() == formatting.local_date(instant), text


def check_search_start(end_date: str | None) -> None:
    """txn_search's default start is the NZ day 89 days before end_date's, or a clear refusal."""
    try:
        formatting.akahu_bound(end_date, end=True)
    except ValueError:
        return  # the tool refuses end_date before it gets here
    stripped = (end_date or "").strip()
    try:
        start = transactions.default_search_start(end_date)
    except ValueError as exc:
        message = str(exc)
        assert "out of range" in message, message
        assert stripped, "a blank end_date (today) was refused"
        if _DATE_ONLY.fullmatch(stripped):
            _assert_invalid_or_edge(stripped, margin=transactions.SEARCH_DEFAULT_DAYS)
        else:
            _assert_unparsable_or_edge(stripped, margin=transactions.SEARCH_DEFAULT_DAYS)
        return
    last_day = formatting.nz_day(stripped) if stripped else formatting.nz_today()
    first_day = last_day - timedelta(days=transactions.SEARCH_DEFAULT_DAYS - 1)
    assert start == formatting.akahu_bound(first_day.isoformat(), end=False), end_date


def _assert_invalid_or_edge(text: str, *, margin: int) -> None:
    """Refusing a YYYY-MM-DD is right only if it is not a date or is near year 1."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return
    assert day < date.min + timedelta(days=margin), f"{text!r} refused"


def _assert_unparsable_or_edge(text: str, *, margin: int = 0) -> None:
    """Refusing a timestamp is right only if it does not parse or is near the ends of datetime."""
    try:
        naive = formatting.parse_iso_date(text).replace(tzinfo=None)
    except ValueError:
        return
    near_start = naive.date() < date.min + timedelta(days=margin + 1)
    near_end = naive.date() >= date.max - timedelta(days=1)
    assert near_start or near_end, f"{text!r} refused"


def _assert_unusable_day(text: str, *, end: bool) -> None:
    """A YYYY-MM-DD refusal must be an invalid date or one at the edge of datetime."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return
    edge = (end and day == date.max) or (not end and day == date.min)
    assert edge, f"valid day {text!r} refused (end={end})"


def check_format_money(amount: float | int | Decimal, currency: str | None) -> None:
    """Sign, prefix, grouping and two decimals are right, and the value is unchanged."""
    # Independent of formatting.to_decimal/to_cents: the shortest float repr,
    # rounded half to even.
    exact = Decimal(repr(amount)) if isinstance(amount, float) else Decimal(amount)
    try:
        out = formatting.format_money(amount, currency)
    except InvalidOperation:
        assert not exact.is_finite() or abs(exact) >= MONEY_LIMIT, amount
        return
    cents = exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    if currency is None:
        prefix = ""
    elif currency in {"", "NZD"}:
        prefix = "$"
    else:
        prefix = f"{currency} "
    head = ("-" if cents < 0 else "") + prefix
    assert out.startswith(head), (amount, currency, out)
    number = out.removeprefix(head)
    assert _GROUPED_AMOUNT.fullmatch(number), out
    assert Decimal(number.replace(",", "")) == abs(cents), (amount, out)


# ---------- consent prompt quoting ----------


def unquote(literal: str) -> str:
    """Reverse `shown`, failing on anything it would not produce."""
    assert len(literal) >= 2, literal
    assert literal[0] == '"', literal
    assert literal[-1] == '"', literal
    inner = literal[1:-1]
    out: list[str] = []
    i = 0
    while i < len(inner):
        ch = inner[i]
        assert ch != '"', f"unescaped quote in {literal!r}"
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        kind = inner[i + 1]
        if kind in _UNESCAPES:
            out.append(_UNESCAPES[kind])
            i += 2
            continue
        width = {"u": 4, "U": 8}[kind]
        digits = inner[i + 2 : i + 2 + width]
        assert len(digits) == width, literal
        assert all(d in string.hexdigits for d in digits), literal
        out.append(chr(int(digits, 16)))
        i += 2 + width
    return "".join(out)


def check_shown(value: object) -> None:
    """Over MAX_SHOWN_CHARS is refused; otherwise the literal is visible and lossless."""
    if not isinstance(value, str):
        try:
            safety.shown(value)  # type: ignore[arg-type]
        except ToolError:
            return
        raise AssertionError(f"non-text {type(value).__name__} was quoted")
    try:
        literal = safety.shown(value)
    except ToolError:
        assert len(value) > safety.MAX_SHOWN_CHARS, f"{len(value)} characters refused"
        return
    assert len(value) <= safety.MAX_SHOWN_CHARS, f"{len(value)} characters shown"
    for ch in literal:
        assert ch not in "\n\r\t", f"raw {ch!r} in {literal!r}"
        assert unicodedata.category(ch) not in _HIDDEN_CATEGORIES, f"{ch!r} in {literal!r}"
    assert len(literal.splitlines()) <= 1, literal
    assert unquote(literal) == value, "the literal does not decode to the value"


def check_describe_request(summary: str, values: list[tuple[str, str | list[str] | None]]) -> None:
    """One line per non-empty value, each an exact quote; oversized input is refused."""
    oversized = any(_too_big(v) for _, v in values if v)
    try:
        prompt = safety.describe_request(summary, values)
    except ToolError:
        assert oversized, "a value that fits was refused"
        return
    assert not oversized, "an oversized value was shown"
    lines = prompt.split("\n")
    kept = [(label, v) for label, v in values if v]
    assert lines[0] == summary
    assert len(lines) == 1 + len(kept), prompt
    assert len(prompt.splitlines()) == len(lines), "a value added a line break"
    for line, (label, value) in zip(lines[1:], kept, strict=True):
        head = f"- {label}: "
        assert line.startswith(head), line
        rendered = line.removeprefix(head)
        if isinstance(value, list):
            assert rendered == ", ".join(safety.shown(v) for v in value), line
        else:
            assert unquote(rendered) == value, line


def _too_big(value: str | list[str]) -> bool:
    if isinstance(value, str):
        return len(value) > safety.MAX_SHOWN_CHARS
    return len(value) > safety.MAX_SHOWN_ITEMS or any(_too_big(v) for v in value)


# ---------- config validators ----------


def check_base_url(value: str) -> None:
    """Without the opt-in, only https://api.akahu.io (port 443 at most) is accepted."""
    assert not config.custom_base_url_allowed(), "unset AKAHU_ALLOW_CUSTOM_BASE_URL first"
    try:
        cfg = config.AkahuConfig(base_url=value)
    except ValidationError:
        return
    url = cfg.base_url
    assert all(ch.isprintable() and not ch.isspace() for ch in url), url
    assert "?" not in url, url
    assert "#" not in url, url
    assert not url.endswith("/"), url
    parsed = urlsplit(url)
    assert parsed.scheme == "https", url
    assert parsed.hostname == config.AKAHU_API_HOST, url
    assert parsed.port in {None, 443}, url
    assert parsed.username is None, url
    assert parsed.password is None, url


def check_log_level(value: str) -> None:
    try:
        cfg = config.AkahuConfig(log_level=value)
    except ValidationError:
        return
    assert cfg.log_level == value.strip().upper(), value


def check_http_settings(allowed_hosts: str, path: str) -> None:
    """Allowed hosts are plain host or host:port; the path is absolute."""
    try:
        cfg = config.McpHttpConfig(auth_mode="oauth", allowed_hosts=allowed_hosts, path=path)
    except ValidationError:
        return
    assert cfg.path.startswith("/"), path
    for entry in cfg.allowed_host_list:
        assert entry.isascii(), entry
        assert not any(ch in entry for ch in "/*@?#\\ \t"), entry
        assert "://" not in entry, entry
        port = _port_of(entry)
        assert port is None or 1 <= port <= _MAX_PORT, entry


def _port_of(entry: str) -> int | None:
    after_host = entry.rsplit("]", 1)[1] if entry.startswith("[") else entry
    if ":" not in after_host:
        return None
    return int(after_host.rsplit(":", 1)[1])


def _oauth_config(**overrides: str) -> config.McpOAuthConfig:
    values = {
        "google_client_id": "client-id",
        "google_client_secret": "client-secret",
        "public_base_url": "https://mcp.example.com",
        "allowed_users": "user@example.com",
        "jwt_signing_key": SIGNING_KEY,
        "state_encryption_key": STATE_KEY,
        "state_dir": STATE_DIR,
    } | overrides
    return config.McpOAuthConfig(**values)  # type: ignore[arg-type]


def check_session_days(value: str) -> None:
    """A plain whole number of days from 1 to 90 is accepted; nothing else is.

    Zero-padded numbers may go either way.
    """
    text = value.strip()
    plain = _PLAIN_NUMBER.fullmatch(text) is not None
    in_range = plain and config.MIN_SESSION_DAYS <= int(text) <= config.MAX_SESSION_DAYS
    try:
        cfg = _oauth_config(session_days=value)
    except ValidationError:
        assert not in_range, f"{value!r} refused"
        return
    assert _DIGITS.fullmatch(text), f"{value!r} accepted"
    assert config.MIN_SESSION_DAYS <= cfg.session_days <= config.MAX_SESSION_DAYS, value
    assert cfg.session_days == int(text), value


def _key_ok(key: str) -> bool:
    return len(key.encode("utf-8")) >= KEY_MIN_BYTES and len(set(key)) >= KEY_MIN_DISTINCT


def check_state_keys(signing: str, current: str, previous: str) -> None:
    """The state key is required, strong, unlike the signing key and unlike the previous key.

    Keys are compared after trimming whitespace, as they are used.
    """
    sign, cur, prev = signing.strip(), current.strip(), previous.strip()
    valid = (
        _key_ok(sign)
        and _key_ok(cur)
        and cur != sign
        and (not prev or (_key_ok(prev) and prev != cur))
    )
    try:
        cfg = _oauth_config(
            jwt_signing_key=signing,
            state_encryption_key=current,
            state_encryption_key_previous=previous,
        )
    except ValidationError as exc:
        message = str(exc)
        assert not valid, f"valid keys refused: {message}"
        if _key_ok(sign) and not cur:
            # Blank is also too short; the message must still name the missing key.
            assert "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY is required" in message, message
        return
    assert valid, (signing, current, previous)
    assert cfg.state_encryption_keys == ([cur, prev] if prev else [cur])


def check_oauth_settings(
    public_base_url: str, allowed_users: str, allowed_domains: str, redirect_uris: str
) -> None:
    """Accepted OAuth settings are an https base URL, real allowlists and safe redirects."""
    try:
        cfg = _oauth_config(
            public_base_url=public_base_url,
            allowed_users=allowed_users,
            allowed_domains=allowed_domains,
            allowed_redirect_uris=redirect_uris,
        )
    except ValidationError:
        return
    base = urlsplit(cfg.public_base_url)
    assert base.scheme == "https", cfg.public_base_url
    assert base.netloc, cfg.public_base_url
    assert "@" not in base.netloc, cfg.public_base_url
    assert not base.query, cfg.public_base_url
    assert not base.fragment, cfg.public_base_url
    port = _port_of(base.netloc)
    assert port is None or 1 <= port <= _MAX_PORT, cfg.public_base_url
    assert cfg.allowed_user_set or cfg.allowed_domain_set
    for email in cfg.allowed_user_set:
        local, _, domain = email.partition("@")
        assert local, email
        assert domain, email
    for domain in cfg.allowed_domain_set:
        assert domain, cfg.allowed_domains
        assert "@" not in domain, domain
        assert "/" not in domain, domain
    assert cfg.allowed_redirect_uri_list
    for pattern in cfg.allowed_redirect_uri_list:
        _check_redirect(pattern)


def _check_redirect(pattern: str) -> None:
    parsed = urlsplit(pattern)
    assert "@" not in parsed.netloc, pattern
    assert not parsed.query, pattern
    assert not parsed.fragment, pattern
    host = (parsed.hostname or "").lower()
    assert host, pattern
    assert "*" not in host, pattern
    if parsed.scheme == "https":
        assert parsed.path not in {"", "/"}, pattern
        assert "*" not in parsed.path, pattern
    else:
        assert parsed.scheme == "http", pattern
        assert host in _LOOPBACK, pattern

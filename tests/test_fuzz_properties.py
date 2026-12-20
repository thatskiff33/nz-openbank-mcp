"""The fuzz invariants on fixed and seeded inputs, on every platform.

Atheris runs only on Linux x86_64 with CPython 3.14 (see tests/fuzz_atheris.py).
These tests keep the invariants themselves exercised elsewhere, check that
they fail when the code under test breaks, and replay seeded random input
through the harness where Atheris is installed.
"""

from __future__ import annotations

import random
import re
from decimal import Decimal
from pathlib import Path

import pytest

from nz_openbank_mcp import formatting, safety
from tests import fuzz_properties as props

HARNESS = Path(__file__).with_name("fuzz_atheris.py")
LIMIT = safety.MAX_SHOWN_CHARS

# Characters that have broken quoting, parsing or URL handling before, or could.
ALPHABET = (
    'aZ09 -:.+/@*?#[]%"\\\n\r\t\x00\x07\x1b\x7f\x85\xa0\xad'
    "\u061c\u200b\u200d\u200e\u202e\u2028\u2029\u2066\ufeff\ufffd\U000e0001\U0001f600"
    "\ud800\udcff\uf8ff\U0010ffff\uff12Zz"
)


@pytest.fixture(autouse=True)
def _no_custom_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AKAHU_ALLOW_CUSTOM_BASE_URL", raising=False)
    monkeypatch.delenv("AKAHU_ENV_FILE", raising=False)


def _random_text(rng: random.Random, limit: int = 40) -> str:
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, limit)))


# ---------- fixed inputs ----------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Z",
        "2026-05-20T00:00:00.000Z",
        "2026-05-20",
        "2026-05-20T25:00",
        "2026-13-01",
        "\uff12\uff10\uff12\uff16-05-20",
        "2026-05-20T00:00:00+14:00",
        "0001-01-01T00:00:00Z",
        "2026-05-20 \udcff",
    ],
)
def test_parse_iso_date_invariants(text: str) -> None:
    props.check_parse_iso_date(text)


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "   ",
        "2026-04-07",
        " 2026-04-07 ",
        "2026-02-29",
        "2028-02-29",
        "2026-09-27",
        "2026-04-05",
        "0001-01-01",
        "9999-12-31",
        "2026-05-20T10:00:00Z",
        "2026-5-1",
        "\uff12\uff10\uff12\uff16-01-01",
        "2026-01-01\n",
        "yesterday",
    ],
)
@pytest.mark.parametrize("end", [False, True])
def test_akahu_bound_invariants(text: str | None, end: bool) -> None:
    props.check_akahu_bound(text, end=end)


EDGE_DATES = [
    "",
    "2026-04-07",
    "2026-04-07T10:00:00Z",
    "0001-01-01",
    "0001-03-31",
    "0001-04-01",
    "0001-04-01T00:00:00+14:00",
    "0001-01-01T00:00:00+14:00",
    "9999-12-31",
    "9999-12-31T23:00:00-12:00",
    "2026-02-30",
    "soon",
]


@pytest.mark.parametrize("text", EDGE_DATES)
def test_nz_day_invariants(text: str) -> None:
    props.check_nz_day(text)


@pytest.mark.parametrize("end_date", [None, "   ", *EDGE_DATES])
def test_search_start_invariants(end_date: str | None) -> None:
    props.check_search_start(end_date)


@pytest.mark.parametrize(
    "amount",
    [
        0,
        -0.0,
        0.005,
        0.015,
        -0.005,
        2.675,
        -1234.565,
        999.995,
        10**15,
        -(10**24),
        Decimal("1e25"),
        Decimal("-1e30"),
        Decimal("NaN"),
        Decimal("-Infinity"),
        float("inf"),
    ],
)
@pytest.mark.parametrize("currency", [None, "", "NZD", "USD", "-", "$ "])
def test_format_money_invariants(amount: float | int | Decimal, currency: str | None) -> None:
    props.check_format_money(amount, currency)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "plain",
        'say "hi"',
        "back\\slash",
        "a\nb\r\tc",
        "\u202eevil",
        "\u2028\u2029",
        "\ud800",
        "\U000e0041",
        "\x85",
        "\u00a0",
        "x" * LIMIT,
        "x" * (LIMIT + 1),
        "\U0001f600" * LIMIT,
        b"bytes",
        7,
        None,
    ],
)
def test_shown_invariants(value: object) -> None:
    props.check_shown(value)


@pytest.mark.parametrize(
    "values",
    [
        [],
        [("a", None), ("b", ""), ("c", [])],
        [("a", "one\nline"), ("b", ["x", "y\u2028z"])],
        [("a", ["v"] * safety.MAX_SHOWN_ITEMS)],
        [("a", ["v"] * (safety.MAX_SHOWN_ITEMS + 1))],
        [("a", "x" * (LIMIT + 1))],
        [("a", ["x" * (LIMIT + 1)])],
    ],
)
def test_describe_request_invariants(values: list[tuple[str, str | list[str] | None]]) -> None:
    props.check_describe_request("Send this?", values)


@pytest.mark.parametrize(
    "url",
    [
        "https://api.akahu.io/v1",
        "https://api.akahu.io:443/v1/",
        "https://API.akahu.io/v1",
        "http://api.akahu.io/v1",
        "https://api.akahu.io:8443/v1",
        "https://user@api.akahu.io",
        "https://api.akahu.io/v1?x",
        "https://api.akahu.io.evil/v1",
        "https://[::1",
        "https://api.akahu.io:99999",
        " https://api.akahu.io/v1 ",
        "https://api.akahu.io/\u200b",
    ],
)
def test_base_url_invariants(url: str) -> None:
    props.check_base_url(url)


@pytest.mark.parametrize("level", ["info", " Debug ", "trace", ""])
def test_log_level_invariants(level: str) -> None:
    props.check_log_level(level)


@pytest.mark.parametrize(
    ("hosts", "path"),
    [
        ("", "/mcp"),
        ("mcp.example.com, [::1]:8443", "/mcp"),
        ("a:0", "/"),
        ("a:65536", "/"),
        ("https://a", "/"),
        ("*.example.com", "/"),
        ("a/b", "/"),
        ("ok", "mcp"),
    ],
)
def test_http_settings_invariants(hosts: str, path: str) -> None:
    props.check_http_settings(hosts, path)


@pytest.mark.parametrize(
    "days", ["1", "30", " 90 ", "090", "0", "91", "-1", "1.5", "", "\uff13\uff10", "9" * 5000]
)
def test_session_days_invariants(days: str) -> None:
    props.check_session_days(days)


@pytest.mark.parametrize("current", props.KEY_CANDIDATES)
@pytest.mark.parametrize(
    "previous", ["", props.SIGNING_KEY, props.STATE_KEY, f" {props.STATE_KEY}"]
)
@pytest.mark.parametrize("signing", [props.SIGNING_KEY, f"\t{props.SIGNING_KEY} "])
def test_state_keys_invariants(signing: str, current: str, previous: str) -> None:
    props.check_state_keys(signing, current, previous)


@pytest.mark.parametrize(
    ("base", "users", "domains", "redirects"),
    [
        ("https://mcp.example.com", "a@b.c", "", "http://localhost:*"),
        ("https://mcp.example.com/", "", "@example.com", "https://app.example.com/cb"),
        ("http://mcp.example.com", "a@b.c", "", "http://localhost:*"),
        ("https://mcp.example.com", "@b.c", "", "http://localhost:*"),
        ("https://mcp.example.com", "", "a/b", "http://localhost:*"),
        ("https://mcp.example.com", "a@b.c", "", "https://app.example.com/"),
        ("https://mcp.example.com", "a@b.c", "", "https://*.example.com/cb"),
        ("https://mcp.example.com", "a@b.c", "", "http://example.com/cb"),
        ("https://mcp.example.com", "a@b.c", "", "http://[::1]:*/cb"),
        ("https://mcp.example.com:0", "a@b.c", "", "http://localhost:*"),
        ("https://mcp.example.com:65536", "a@b.c", "", "http://localhost:*"),
    ],
)
def test_oauth_settings_invariants(base: str, users: str, domains: str, redirects: str) -> None:
    props.check_oauth_settings(base, users, domains, redirects)


# ---------- seeded random inputs ----------


def test_seeded_random_inputs_hold_every_invariant() -> None:
    rng = random.Random(95)  # noqa: S311 - repeatable test input, not a secret
    prefixes = ["", "https://", "http://localhost:", "https://api.akahu.io", "2026-04-"]
    for _ in range(400):
        text = _random_text(rng)
        props.check_parse_iso_date(text)
        props.check_nz_day(rng.choice(prefixes) + text)
        props.check_search_start(
            f"{rng.randint(1, 9999):04d}-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}"
        )
        props.check_akahu_bound(rng.choice(prefixes) + text, end=rng.random() < 0.5)
        props.check_shown(_random_text(rng, LIMIT + 20) if rng.random() < 0.1 else text)
        props.check_describe_request(
            "Send?", [("a", text), ("b", [_random_text(rng, 5) for _ in range(rng.randint(0, 22))])]
        )
        props.check_format_money(
            Decimal(rng.randint(-(10**30), 10**30)).scaleb(rng.randint(-8, 4)),
            rng.choice([None, "", "NZD", text]),
        )
        setting = text.encode("utf-8", "replace").decode("utf-8")
        props.check_base_url(rng.choice(prefixes) + setting)
        props.check_http_settings(setting, "/" + setting)
        props.check_session_days(rng.choice(["", "1", "45", " 9"]) + setting[:3])
        props.check_oauth_settings(
            rng.choice(prefixes) + setting, setting, setting, rng.choice(prefixes) + setting
        )


# ---------- the invariants catch broken code ----------


def test_shown_property_fails_when_a_value_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    real = safety.shown
    monkeypatch.setattr(safety, "shown", lambda value: real(value[:LIMIT]))
    with pytest.raises(AssertionError, match="characters shown"):
        props.check_shown("x" * (LIMIT + 1))


def test_shown_property_fails_on_a_raw_invisible_character(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(safety, "shown", lambda value: f'"{value}"')
    with pytest.raises(AssertionError):
        props.check_shown("a\u202eb")


def test_describe_request_property_fails_on_an_added_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(safety, "shown", lambda value: f'"{value}"')
    with pytest.raises(AssertionError):
        props.check_describe_request("Send?", [("a", "x\u2028- b: forged")])


def test_akahu_bound_property_fails_on_the_wrong_day(monkeypatch: pytest.MonkeyPatch) -> None:
    real = formatting.akahu_bound
    monkeypatch.setattr(formatting, "akahu_bound", lambda value, *, end: real(value, end=not end))
    with pytest.raises(AssertionError):
        props.check_akahu_bound("2026-04-07", end=True)


def test_akahu_bound_property_fails_on_a_valid_day_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(value: str | None, *, end: bool) -> str | None:
        raise ValueError(value)

    monkeypatch.setattr(formatting, "akahu_bound", refuse)
    with pytest.raises(AssertionError, match="refused"):
        props.check_akahu_bound("2026-04-07", end=False)


def test_search_start_property_fails_on_an_overflow(monkeypatch: pytest.MonkeyPatch) -> None:
    from nz_openbank_mcp.tools import transactions

    def overflow(end_date: str | None) -> str | None:
        raise OverflowError("date value out of range")

    monkeypatch.setattr(transactions, "default_search_start", overflow)
    with pytest.raises(OverflowError):
        props.check_search_start("0001-03-01")


def test_search_start_property_fails_on_a_wrong_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from nz_openbank_mcp.tools import transactions

    monkeypatch.setattr(
        transactions,
        "default_search_start",
        lambda end_date: formatting.akahu_bound("2026-01-01", end=False),
    )
    with pytest.raises(AssertionError):
        props.check_search_start("2026-04-07")


def test_format_money_property_fails_on_a_lost_sign(monkeypatch: pytest.MonkeyPatch) -> None:
    real = formatting.format_money
    monkeypatch.setattr(
        formatting, "format_money", lambda amount, currency: real(abs(amount), currency)
    )
    with pytest.raises(AssertionError):
        props.check_format_money(-5, "NZD")


def test_unquote_refuses_what_shown_never_produces() -> None:
    for literal in ['"a"b"', '"\\x41"', '"\\u12"', "no quotes"]:
        with pytest.raises((AssertionError, KeyError)):
            props.unquote(literal)


# ---------- the Atheris harness ----------


def test_harness_is_visible_to_scorecard() -> None:
    # OpenSSF Scorecard credits Python fuzzing when a .py file has a line
    # matching `import atheris` (checks/raw/fuzzing.go).
    assert re.search(r"^import atheris$", HARNESS.read_text(encoding="utf-8"), re.MULTILINE)


def test_harness_runs_seeded_input() -> None:
    pytest.importorskip("atheris")
    from tests import fuzz_atheris

    rng = random.Random(95)  # noqa: S311 - repeatable test input, not a secret
    for _ in range(2000):
        fuzz_atheris.test_one_input(rng.randbytes(rng.randint(0, 256)))

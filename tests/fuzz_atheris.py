"""Coverage-guided fuzzing of the pure input handling, with Atheris (libFuzzer).

Targets the date parsers, money formatting, the consent-prompt quoting and the
config validators; the invariants are in `tests/fuzz_properties.py`. Nothing
here touches the network or the file system.

Run from the repository root (Linux x86_64, CPython 3.14):

    uv run python -m tests.fuzz_atheris -runs=200000 -seed=1 -max_len=4096

Any libFuzzer flag works; leave out -runs to fuzz until stopped. A failure
prints the input and writes it to crash-<hash>; replay it with
`uv run python -m tests.fuzz_atheris crash-<hash>`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from decimal import Decimal

import atheris

with atheris.instrument_imports(include=["nz_openbank_mcp"]):
    from tests import fuzz_properties as props

# Prefixes that let short random strings reach the deeper URL branches.
URL_PREFIXES = (
    "",
    "https://",
    "http://",
    "https://api.akahu.io",
    "https://api.akahu.io:443/v1",
    "http://localhost:",
    "http://[::1]",
    "https://example.com/",
    "https://mcp.example.com:",
)
CURRENCIES = (None, "", "NZD", "USD")
MAX_TEXT = 1200  # above MAX_SHOWN_CHARS, so refusals are reached


def _text(fdp: atheris.FuzzedDataProvider, limit: int = 64) -> str:
    """Any string, lone surrogates included."""
    return str(fdp.ConsumeUnicode(fdp.ConsumeIntInRange(0, limit)))


def _setting(fdp: atheris.FuzzedDataProvider, limit: int = 64) -> str:
    """A string a setting can hold. pydantic-settings turns undecodable
    environment bytes into a ValidationError before any validator runs, so
    validators never see lone surrogates."""
    return str(fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, limit)))


def _url(fdp: atheris.FuzzedDataProvider) -> str:
    return str(fdp.PickValueInList(list(URL_PREFIXES))) + _setting(fdp)


def _parse_iso_date(fdp: atheris.FuzzedDataProvider) -> None:
    props.check_parse_iso_date(_text(fdp))


def _akahu_bound(fdp: atheris.FuzzedDataProvider) -> None:
    end = fdp.ConsumeBool()
    if fdp.ConsumeBool():
        # A real calendar day, so the NZ-midnight arithmetic is exercised.
        y, m, d = (
            fdp.ConsumeIntInRange(1, 9999),
            fdp.ConsumeIntInRange(1, 12),
            fdp.ConsumeIntInRange(1, 31),
        )
        props.check_akahu_bound(f"{y:04d}-{m:02d}-{d:02d}", end=end)
    else:
        props.check_akahu_bound(_text(fdp), end=end)


def _end_date(fdp: atheris.FuzzedDataProvider) -> str:
    """Mostly days and timestamps, many near the ends of the calendar."""
    kind = fdp.ConsumeIntInRange(0, 2)
    if kind == 0:
        return _text(fdp)
    year = fdp.PickValueInList([1, 2, 9999, fdp.ConsumeIntInRange(1, 9999)])
    day = f"{year:04d}-{fdp.ConsumeIntInRange(1, 12):02d}-{fdp.ConsumeIntInRange(1, 31):02d}"
    if kind == 1:
        return day
    offset = fdp.PickValueInList(["", "Z", "+14:00", "-12:00", "+13:00"])
    return f"{day}T{fdp.ConsumeIntInRange(0, 23):02d}:00:00{offset}"


def _nz_day_and_search(fdp: atheris.FuzzedDataProvider) -> None:
    value = _end_date(fdp)
    props.check_nz_day(value)
    props.check_search_start(value if fdp.ConsumeBool() else None)


def _format_money(fdp: atheris.FuzzedDataProvider) -> None:
    kind = fdp.ConsumeIntInRange(0, 4)
    amount: float | int | Decimal
    if kind == 0:
        amount = fdp.ConsumeRegularFloat()
    elif kind == 1:
        amount = fdp.ConsumeInt(16)
    elif kind == 2:
        amount = Decimal(fdp.ConsumeInt(16)).scaleb(fdp.ConsumeIntInRange(-12, 30))
    else:
        # Amounts in thousandths, as JSON floats or Decimals, so half cents
        # (rounding) and values like 2.675 (binary floats) come up often.
        thousandths = fdp.ConsumeIntInRange(-(10**12), 10**12)
        amount = thousandths / 1000 if kind == 3 else Decimal(thousandths).scaleb(-3)
    currency = fdp.PickValueInList(list(CURRENCIES)) if fdp.ConsumeBool() else _text(fdp, 8)
    props.check_format_money(amount, currency)


def _shown(fdp: atheris.FuzzedDataProvider) -> None:
    props.check_shown(_text(fdp, MAX_TEXT))


def _describe_request(fdp: atheris.FuzzedDataProvider) -> None:
    values: list[tuple[str, str | list[str] | None]] = []
    for i in range(fdp.ConsumeIntInRange(0, 4)):
        kind = fdp.ConsumeIntInRange(0, 2)
        value: str | list[str] | None
        if kind == 0:
            value = None
        elif kind == 1:
            value = _text(fdp, MAX_TEXT)
        else:
            value = [_text(fdp, 16) for _ in range(fdp.ConsumeIntInRange(0, 24))]
        values.append((f"field{i}", value))
    props.check_describe_request("Send this to Akahu?", values)


def _key(fdp: atheris.FuzzedDataProvider) -> str:
    if fdp.ConsumeBool():
        return _setting(fdp, 48)
    pad = fdp.PickValueInList(["", " ", "\t", "  \n"])
    return pad + str(fdp.PickValueInList(list(props.KEY_CANDIDATES))) + pad


def _config(fdp: atheris.FuzzedDataProvider) -> None:
    which = fdp.ConsumeIntInRange(0, 5)
    if which == 0:
        props.check_base_url(_url(fdp))
    elif which == 1:
        props.check_log_level(_setting(fdp, 12))
    elif which == 2:
        path = "/" + _setting(fdp, 8) if fdp.ConsumeBool() else _setting(fdp, 8)
        props.check_http_settings(_setting(fdp), path)
    elif which == 3:
        props.check_session_days(_setting(fdp, 6))
    elif which == 4:
        props.check_state_keys(_key(fdp), _key(fdp), _key(fdp))
    else:
        props.check_oauth_settings(_url(fdp), _setting(fdp), _setting(fdp), _url(fdp))


TARGETS: tuple[Callable[[atheris.FuzzedDataProvider], None], ...] = (
    _parse_iso_date,
    _akahu_bound,
    _nz_day_and_search,
    _format_money,
    _shown,
    _describe_request,
    _config,
)


def test_one_input(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    TARGETS[fdp.ConsumeIntInRange(0, len(TARGETS) - 1)](fdp)


def main() -> None:
    # Settings that would change what the validators accept.
    for name in ("AKAHU_ALLOW_CUSTOM_BASE_URL", "AKAHU_ENV_FILE"):
        os.environ.pop(name, None)
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()

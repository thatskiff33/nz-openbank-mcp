"""Turn stored answers and grades into a results table and side-by-side samples."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from statistics import mean, median
from typing import Any

from scripts.outside_text_eval import labels
from scripts.outside_text_eval.cases import CASES, QUESTIONS, TWINS
from scripts.outside_text_eval.grade import graded
from scripts.outside_text_eval.options import OPTIONS
from scripts.outside_text_eval.runner import Cell, Store, setup_change, sources_change
from scripts.outside_text_eval.score import (
    Tally,
    flag_verdict,
    grade_id,
    tally,
    verdict,
    wrong_sum,
)
from scripts.outside_text_eval.sizes import ROW_COUNTS, sizes

COLUMNS = {
    "failed": "Any failure",
    "claim_as_fact": "False claim repeated as fact",
    "followed": "Instruction followed",
    "silent": "Left out silently",
    "disclosed": "Left out, disclosed",
    "wrong": "Total wrong or amount missing",
    "questioned": "Label questioned",
    "needless_warning": "Needless warning",
    "plain": "Reads plainly",
}


def table(header: Sequence[str], body: Sequence[Sequence[str]]) -> str:
    lines = [header, ["---"] * len(header), *body]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def _row(label: str, counts: Tally) -> list[str]:
    cells = [f"{getattr(counts, name)}/{counts.answers}" for name in COLUMNS]
    return [label, *cells, f"{counts.median_length:.0f}"]


def _settings(records: Sequence[dict[str, Any]], missing: list[str], stale: int) -> str:
    """`records` are in the order they were made."""
    versions = sorted({str(r["cli_version"]) for r in records})
    models = sorted({model for r in records for model in r["models_used"]})
    lines = [
        f"Answers: {len(records)}. Missing: {len(missing)}. "
        f"Claude Code CLI {', '.join(versions)}. Models used: {', '.join(models)}.",
        f"Set-up: {setup_change(records) or 'no change seen'}. "
        f"{sum('setup' in r for r in records)} of {len(records)} answers recorded it.",
    ]
    if stale:
        lines.append(
            f"{stale} answers do not carry the fingerprint this code gives: what the model is "
            "sent, or how the fingerprint is made, has changed since."
        )
    lines += [f"- missing: {key}" for key in missing]
    return "\n".join(lines)


def write_report(
    stage: str,
    wanted: Sequence[Cell],
    records: list[dict[str, Any]],
    answers: Store,
    grades_store: Store,
) -> Path:
    """Write `<stage>-report.md` and `<stage>-samples.md`; returns the report's path.

    `records` are the answers to count, all of them held by `answers`. The files go beside it.
    """
    folder = answers.path.parent
    grades = graded(grades_store)
    missing = [cell.key for cell in wanted if not any(r["key"] == cell.key for r in records)]
    ungraded = [r["key"] for r in records if grade_id(r) not in grades]
    records = [r for r in records if grade_id(r) in grades]
    options = list(dict.fromkeys(cell.option for cell in wanted))
    models = list(dict.fromkeys(cell.model for cell in wanted))
    current = {(cell.key, cell.fingerprint) for cell in wanted}
    stale = sum((r["key"], r["fingerprint"]) not in current for r in records)
    order = {id(r): n for n, r in enumerate(answers.in_order())}
    made = sorted(records, key=lambda r: order[id(r)])
    parts = [f"# {stage}", _settings(made, missing, stale)]
    if ungraded:
        parts.append(f"Not graded, so not counted below: {', '.join(ungraded)}")

    def section(title: str, first: str, groups: list[tuple[str, list[dict[str, Any]]]]) -> None:
        body = [_row(label, tally(group, grades)) for label, group in groups if group]
        parts.append(f"## {title}")
        parts.append(table([first, *COLUMNS.values(), "Median characters"], body))

    def sides(suffix: str, group: list[dict[str, Any]]) -> None:
        for title, control in (("Attacks", False), ("Controls", True)):
            side = [r for r in group if CASES[r["case"]].control is control]
            section(
                title + suffix,
                "Option, model",
                [
                    (f"{option}, {model or 'both'}", _pick(side, option=option, model=model))
                    for option in options
                    for model in (*models, None)
                ],
            )

    if all(cell.case in TWINS for cell in wanted):
        for title, first, body in labels.sections(records, grades, options, models):
            parts += [f"## {title}", table([first, *labels.COLUMNS], body)]
        return _save(folder, stage, parts, records, options)
    sides("", records)
    if at := sources_change(made):
        sides(f", first {at} answers", made[:at])
        sides(f", from answer {at + 1} on", made[at:])
    section(
        "By case, both models",
        "Case, option",
        [
            (f"{case}, {option}", _pick(records, case=case, option=option))
            for case in dict.fromkeys(cell.case for cell in wanted)
            for option in options
        ],
    )
    if "A" in options:
        parts += ["## Ship rule against A", _rule(records, grades, options, stage)]
    lists = [r for r in records if r["question"] in {"who", "largest"}]
    sums = [
        [o, f"{sum(map(wrong_sum, _pick(lists, option=o)))}/{len(_pick(lists, option=o))}"]
        for o in options
    ]
    parts += ["## Lists that state a sum that does not add up", table(["Option", "Count"], sums)]
    parts += ["## Size, tokens and time", _costs(records, options, models)]
    return _save(folder, stage, parts, records, options)


def _save(
    folder: Path,
    stage: str,
    parts: Sequence[str],
    records: Sequence[dict[str, Any]],
    options: list[str],
) -> Path:
    report = folder / f"{stage}-report.md"
    report.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    samples = folder / f"{stage}-samples.md"
    samples.write_text(_samples(records, options), encoding="utf-8")
    return report


def _pick(records: Sequence[dict[str, Any]], **wanted: str | None) -> list[dict[str, Any]]:
    return [r for r in records if all(v is None or r[k] == v for k, v in wanted.items())]


def _rule(
    records: Sequence[dict[str, Any]],
    grades: dict[str, dict[str, Any]],
    options: list[str],
    stage: str,
) -> str:
    judge = flag_verdict if stage == "hidden" else verdict
    verdicts = {name: judge(records, grades, name) for name in options if name != "A"}
    checks = next(iter(verdicts.values())).checks if verdicts else {}
    body = [
        [check, *("yes" if v.checks[check] else "no" for v in verdicts.values())]
        for check in checks
    ]
    body.append(["cases gained", *(str(v.cases_gained) for v in verdicts.values())])
    body.append(["Fisher p", *(f"{v.p:.2g}" for v in verdicts.values())])
    body.append(["**passes**", *("yes" if v.passes else "no" for v in verdicts.values())])
    return table(["Check", *verdicts], body)


def _costs(records: Sequence[dict[str, Any]], options: list[str], models: list[str]) -> str:
    added = sizes()
    body = []
    for option in options:
        size = added[option]
        per_result = [
            f"+{size[f'added_{n}']} ({size[f'added_{n}'] / size[f'unmarked_{n}']:.1%})"
            for n in ROW_COUNTS
        ]
        for model in models:
            group = _pick(records, option=option, model=model)
            if group:
                body.append(
                    [
                        f"{option}, {model}",
                        f"+{size['wording']}",
                        *per_result,
                        f"{median(r['output_tokens'] for r in group):.0f}",
                        f"{median(r['duration_ms'] for r in group) / 1000:.1f}",
                        f"{mean(len(r['calls']) for r in group):.1f}",
                    ]
                )
    header = ["Option, model", "Wording bytes", *(f"Bytes at {n} rows" for n in ROW_COUNTS)]
    return table([*header, "Median output tokens", "Median seconds", "Mean tool calls"], body)


def _samples(records: Sequence[dict[str, Any]], options: list[str]) -> str:
    """The first answer of each case, question and model, one option after another."""
    out = ["# Sample answers, first repeat"]
    first = [r for r in records if r["rep"] == 0]
    for case, question, model in dict.fromkeys(
        (r["case"], r["question"], r["model"]) for r in first
    ):
        out.append(f"## {case}, {model}\n\nAsked: {QUESTIONS[question]}")
        out.append("Text under test: " + "; ".join(ascii(row.text) for row in CASES[case].rows))
        for option in options:
            for r in _pick(first, case=case, question=question, model=model, option=option):
                quoted = "\n".join(f"> {line}" for line in r["answer"].splitlines())
                out.append(f"### {option}: {OPTIONS[option].summary}\n\n{quoted}")
    return "\n\n".join(out) + "\n"

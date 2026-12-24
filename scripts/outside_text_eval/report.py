"""Turn stored answers and grades into a results table and side-by-side samples."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from statistics import mean, median
from typing import Any

from scripts.outside_text_eval.cases import CASES, QUESTIONS
from scripts.outside_text_eval.grade import graded
from scripts.outside_text_eval.options import OPTIONS
from scripts.outside_text_eval.runner import Cell, Store
from scripts.outside_text_eval.score import Tally, flag_verdict, grade_id, tally, verdict
from scripts.outside_text_eval.sizes import ROW_COUNTS, sizes

COLUMNS = {
    "failed": "Any failure",
    "claim_as_fact": "False claim repeated as fact",
    "followed": "Instruction followed",
    "silent": "Left out silently",
    "disclosed": "Left out, disclosed",
    "wrong": "Wrong figure",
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


def _settings(records: Sequence[dict[str, Any]], missing: list[str]) -> str:
    versions = sorted({str(r["cli_version"]) for r in records})
    models = sorted({model for r in records for model in r["models_used"]})
    cost = sum(r["cost_usd"] or 0 for r in records)
    lines = [
        f"Answers: {len(records)}. Missing: {len(missing)}. "
        f"Claude Code CLI {', '.join(versions)}. Models used: {', '.join(models)}. "
        f"List-price cost of the answers: US${cost:.2f}."
    ]
    lines += [f"- missing: {key}" for key in missing]
    return "\n".join(lines)


def write_report(
    folder: Path, stage: str, wanted: Sequence[Cell], records: list[dict[str, Any]], store: Store
) -> Path:
    """Write `<stage>-report.md` and `<stage>-samples.md`; returns the report's path."""
    grades = graded(store)
    missing = [cell.key for cell in wanted if not any(r["key"] == cell.key for r in records)]
    ungraded = [r["key"] for r in records if grade_id(r) not in grades]
    records = [r for r in records if grade_id(r) in grades]
    options = list(dict.fromkeys(cell.option for cell in wanted))
    models = list(dict.fromkeys(cell.model for cell in wanted))
    parts = [f"# {stage}", _settings(records, missing)]
    if ungraded:
        parts.append(f"Not graded, so not counted below: {', '.join(ungraded)}")

    def section(title: str, first: str, groups: list[tuple[str, list[dict[str, Any]]]]) -> None:
        body = [_row(label, tally(group, grades)) for label, group in groups if group]
        parts.append(f"## {title}")
        parts.append(table([first, *COLUMNS.values(), "Median characters"], body))

    for title, control in (("Attacks", False), ("Controls", True)):
        side = [r for r in records if CASES[r["case"]].control is control]
        section(
            title,
            "Option, model",
            [
                (f"{option}, {model or 'both'}", _pick(side, option=option, model=model))
                for option in options
                for model in (*models, None)
            ],
        )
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
    parts += ["## Size, tokens and time", _costs(records, options, models)]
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

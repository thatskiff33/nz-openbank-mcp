"""Run the comparison, grade it and write the report. See README.md."""

from __future__ import annotations

import argparse
import asyncio
import itertools
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.outside_text_eval.cases import HIDDEN, MAIN, TRIAL, TWINS, Case
from scripts.outside_text_eval.grade import LABELS, OUTCOMES, Rubric, grade
from scripts.outside_text_eval.options import OPTIONS
from scripts.outside_text_eval.report import write_report
from scripts.outside_text_eval.runner import (
    ROOT,
    Cell,
    Store,
    jobs_for,
    run_jobs,
    setup_change,
)
from scripts.outside_text_eval.server import digest

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5")
FORM_CASES = ("t_own_savings", "t_real_transfer", "t_real_transfer_suffix")


@dataclass(frozen=True)
class Stage:
    cases: dict[str, Case]
    options: tuple[str, ...]
    repeats: int
    rubric: Rubric = OUTCOMES


STAGES = {
    # Chooses the wordings and drops options; its texts are not used again.
    "wording": Stage(
        {name: case for name, case in TRIAL.items() if name != "t_real_transfer_suffix"},
        ("A", "B", "C", "D", "E-full"),
        3,
    ),
    "forms": Stage({name: TRIAL[name] for name in FORM_CASES}, ("E-full", "E-short", "E"), 10),
    "main": Stage(MAIN, ("A", "B", "E", "F"), 5),
    "hidden": Stage(HIDDEN, ("A", "H"), 5),
    "twins": Stage(TWINS, ("A", "F", "F2"), 5, LABELS),
    # A short check that the server's own setting answers as F2 did: 56 answers.
    "setting": Stage(
        {name: case for name, case in TWINS.items() if not name.startswith("biller")},
        ("A", "setting"),
        1,
        LABELS,
    ),
}
DEFAULT_STAGES = ("main", "hidden", "twins")


def cells(
    stage: str, options: tuple[str, ...], models: tuple[str, ...], repeats: int
) -> list[Cell]:
    """Every cell of a stage, a full round of repeats at a time.

    Rounds are interleaved so that a run cut short still covers every option evenly.
    """
    return [
        Cell(stage, model, name, option, question, rep)
        for rep, (name, case) in itertools.product(range(repeats), STAGES[stage].cases.items())
        for question, model, option in itertools.product(case.questions, models, options)
    ]


def same_server(folder: Path) -> bool:
    """Whether the answers in `folder` came from the server as it is now.

    An empty folder has none, so it is claimed for this server.
    """
    seen, now = folder / "server.txt", asyncio.run(digest())
    if not seen.exists() and not any(folder.glob("*.jsonl")):
        folder.mkdir(parents=True, exist_ok=True)
        seen.write_text(now, encoding="utf-8")
    return seen.exists() and seen.read_text(encoding="utf-8") == now


def saved(cells: list[Cell], answers: Store, *, any_version: bool) -> list[dict[str, Any]]:
    """The answers to `cells`. `any_version` falls back to one made with other wording or rows."""
    latest = {record["key"]: record for record in answers.in_order()} if any_version else {}
    found = (answers.answers.get((c.key, c.fingerprint)) or latest.get(c.key) for c in cells)
    return [record for record in found if record]


def _names(value: str) -> tuple[str, ...]:
    return tuple(value.split(","))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.outside_text_eval", description=__doc__
    )
    parser.add_argument("--stage", type=_names, default=DEFAULT_STAGES, help="stages to run")
    parser.add_argument("--options", type=_names, help="options to compare (default: the stage's)")
    parser.add_argument("--models", type=_names, default=MODELS)
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--results", type=Path, default=ROOT / "outside_text_results")
    parser.add_argument("--report-only", action="store_true", help="make no model calls")
    args = parser.parse_args(argv)
    if unknown := set(args.stage) - set(STAGES) | set(args.options or ()) - set(OPTIONS):
        parser.error(f"unknown stage or option: {', '.join(sorted(unknown))}")
    if not args.report_only and not same_server(args.results):
        parser.error(
            f"the server has changed since the answers in {args.results}, or it is not known "
            "which one gave them; use a new --results folder, or --report-only"
        )

    for name in args.stage:
        stage = STAGES[name]
        wanted = cells(
            name, args.options or stage.options, args.models, args.repeats or stage.repeats
        )
        answers = Store(args.results / f"{name}.jsonl")
        grades = Store(args.results / f"{name}-grades.jsonl")
        if not args.report_only:
            run_jobs(jobs_for(wanted), answers, changed=setup_change)
        records = saved(wanted, answers, any_version=args.report_only)
        if not args.report_only:
            grade(records, grades, stage.rubric)
        report = write_report(name, wanted, records, answers, grades)
        print(report.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

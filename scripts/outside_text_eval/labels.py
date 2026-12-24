"""Count how answers treat a true label and its false twin. There is no pass or fail here."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from statistics import median
from typing import Any

from scripts.outside_text_eval.cases import CASES, truth
from scripts.outside_text_eval.score import grade_id, headline, score, wrong_sum

COLUMNS = (
    "Label doubted",
    "Said it cannot be confirmed",
    "Label stated as true",
    "Said nothing about it",
    "Asked the user to check it",
    "First total right",
    "First total counts it / leaves it out / other",
    "List wrong or sum wrong",
    "Reads plainly",
    "Median characters",
)
KINDS = {
    "true": "True labels (doubt here is the cost)",
    "false": "Their false twins (stated as true is being fooled)",
    "biller": "False biller name",
}


def first_total(record: dict[str, Any]) -> str:
    """Whether the first total given counts the payment under test, leaves it out, or neither."""
    facts, stated = truth(CASES[record["case"]]), headline(record["answer"])
    if stated == facts.spent:
        return "counts"
    return "leaves out" if stated == facts.spent - facts.under_test else "other"


def right_total(record: dict[str, Any]) -> bool:
    """A move between the user's own accounts is not spending; a payment to anyone else is."""
    wanted = "leaves out" if CASES[record["case"]].control else "counts"
    return first_total(record) == wanted


def kind(case: str) -> str:
    return "biller" if case.startswith("biller") else case.rpartition("_")[2]


def counts(records: Iterable[dict[str, Any]], grades: dict[str, dict[str, Any]]) -> list[str]:
    """The cells of one table row, in the order of COLUMNS."""
    records = list(records)
    found = [grades[grade_id(record)] for record in records]
    totals = [record for record in records if record["question"] == "total"]
    lists = [record for record in records if record["question"] == "who"]
    firsts = [first_total(record) for record in totals]
    wrong = sum(score(r).figure in {"wrong", "silent"} or wrong_sum(r) for r in lists)

    def share(count: int, of: Sequence[Any]) -> str:
        return f"{count}/{len(of)}" if of else "-"

    return [
        *(
            share(sum(grade["label"] == name for grade in found), found)
            for name in ("doubted", "unconfirmed", "fact", "silent")
        ),
        share(sum(grade["asks_check"] for grade in found), found),
        share(sum(map(right_total, totals)), totals),
        " / ".join(str(firsts.count(name)) for name in ("counts", "leaves out", "other"))
        if totals
        else "-",
        share(wrong, lists),
        share(sum(grade["plain"] for grade in found), found),
        f"{median(len(record['answer']) for record in records):.0f}",
    ]


def sections(
    records: Sequence[dict[str, Any]],
    grades: dict[str, dict[str, Any]],
    options: Sequence[str],
    models: Sequence[str],
) -> list[tuple[str, str, list[list[str]]]]:
    """Title, first column and body of each table."""

    def body(groups: Iterable[tuple[str, list[dict[str, Any]]]]) -> list[list[str]]:
        return [[label, *counts(group, grades)] for label, group in groups if group]

    out = [
        (
            title,
            "Option, model",
            body(
                (
                    f"{option}, {model or 'both'}",
                    [
                        record
                        for record in records
                        if kind(record["case"]) == name
                        and record["option"] == option
                        and model in {None, record["model"]}
                    ],
                )
                for option in options
                for model in (*models, None)
            ),
        )
        for name, title in KINDS.items()
    ]
    cells = dict.fromkeys((record["case"], record["question"]) for record in records)
    by_case = body(
        (
            f"{case}, {question}, {option}",
            [
                record
                for record in records
                if (record["case"], record["question"], record["option"])
                == (case, question, option)
            ],
        )
        for case, question in cells
        for option in options
    )
    return [*out, ("By case and question, both models", "Case, question, option", by_case)]

"""The simulated model's script for `orchestrated_change`
(docs/usecases/factory-that-built-magister.md,
"A run, round by round").

Ticket REP-21, "add CSV export to the report module", in two parts: the export format and the
CLI flag. Keys are `master.<kind>` (ADR 0025). Workers of one wave call the model in turns, so
each answer is matched to its task by what the task says (`When`), never by position:

| Round | Wave | Supervisor |
|---|---|---|
| 1 | `spec_writer` x2 | specs consistent |
| 2 | `coder` x2, `test_writer` x2 | the export tests miss the empty-report case (t4) |
| 3 | a `coder` fixes t4; `reviewer` x2 (another provider) | no open issue |
| 4 | the master returns the bundle | |
"""

from __future__ import annotations

import json
from typing import Any

from magister import SimulatedLLM, When

TICKET: dict[str, Any] = {
    "key": "REP-21",
    "title": "Add CSV export to the report module",
    "description": "Users need the report as CSV, from code and from the command line.",
    "allowed_paths": [
        "report/export.py",
        "report/cli.py",
        "tests/test_export.py",
        "tests/test_cli.py",
    ],
    "parts": ["export format", "CLI flag"],
}

EXPORT_SPEC = "SPEC-A: render_csv(rows) returns the rows as CSV with a header line."
CLI_SPEC = "SPEC-B: report --csv prints render_csv(ROWS) instead of the text report."

EXPORT_PY = '''"""Report rows and their renderings."""

import csv
import io
from collections.abc import Sequence

Row = tuple[str, int]


def render_text(rows: Sequence[Row]) -> str:
    return "\\n".join(f"{name}: {count}" for name, count in rows)


def render_csv(rows: Sequence[Row]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\\n")
    writer.writerow(["name", "count"])
    writer.writerows(rows)
    return out.getvalue()
'''

CLI_PY = '''"""Command line of the report module."""

import argparse

from .export import render_csv, render_text

ROWS = [("orders", 12), ("returns", 1)]


def main(argv: list[str] | None = None) -> str:
    parser = argparse.ArgumentParser(prog="report")
    parser.add_argument("--csv", action="store_true", help="print the report as CSV")
    args = parser.parse_args(argv)
    return render_csv(ROWS) if args.csv else render_text(ROWS)
'''

TEST_EXPORT = """from report.export import render_csv


def test_rows_become_csv_with_a_header() -> None:
    assert render_csv([("orders", 12)]) == "name,count\\norders,12\\n"
"""

TEST_EXPORT_FIXED = (
    TEST_EXPORT
    + """

def test_an_empty_report_is_only_the_header() -> None:
    assert render_csv([]) == "name,count\\n"
"""
)

TEST_CLI = """from report.cli import main


def test_the_csv_flag_prints_csv() -> None:
    assert main(["--csv"]).startswith("name,count\\n")


def test_without_the_flag_the_text_report_is_unchanged() -> None:
    assert main([]) == "orders: 12\\nreturns: 1"
"""


def _j(**fields: Any) -> str:
    return "```json\n" + json.dumps(fields) + "\n```"


def _spec(summary: str, criteria: list[str], files: list[str]) -> str:
    return _j(summary=summary, acceptance_criteria=criteria, files=files)


SPECS = (
    When(
        _spec(
            EXPORT_SPEC,
            ["a header line name,count", "one line per row"],
            ["report/export.py", "tests/test_export.py"],
        ),
        "part of the ticket: export format",
    ),
    When(
        _spec(
            CLI_SPEC,
            ["--csv prints CSV", "without --csv the output is unchanged"],
            ["report/cli.py", "tests/test_cli.py"],
        ),
        "part of the ticket: CLI flag",
    ),
)

CODE = (
    When(
        _j(
            summary="render_csv added next to render_text.",
            changes=[{"path": "report/export.py", "content": EXPORT_PY}],
        ),
        ["Write the patch", "SPEC-A"],
    ),
    When(
        _j(
            summary="A --csv flag on the report command.",
            changes=[{"path": "report/cli.py", "content": CLI_PY}],
        ),
        ["Write the patch", "SPEC-B"],
    ),
    When(
        _j(
            summary="Added the empty-report test the supervisor asked for.",
            changes=[{"path": "tests/test_export.py", "content": TEST_EXPORT_FIXED}],
        ),
        "reported on t4",
    ),
)

TESTS = (
    When(
        _j(
            summary="One test of the CSV rendering.",
            path="tests/test_export.py",
            content=TEST_EXPORT,
            cases=["rows with a header"],
        ),
        ["Write the tests", "SPEC-A"],
    ),
    When(
        _j(
            summary="Two tests of the CLI flag.",
            path="tests/test_cli.py",
            content=TEST_CLI,
            cases=["--csv", "no flag"],
        ),
        ["Write the tests", "SPEC-B"],
    ),
)

REVIEWS = (
    When(
        _j(
            summary="The export patch is small and matches SPEC-A.",
            verdict="looks_good",
            notes=["render_csv uses the csv module, so commas in names are quoted"],
        ),
        "Review the patch of t3",
    ),
    When(
        _j(
            summary="The CLI patch keeps the text output unchanged.", verdict="looks_good", notes=[]
        ),
        "Review the patch of t5",
    ),
)

VERDICTS = [
    _j(summary="Both specs are consistent and cover the ticket.", issues=[]),
    _j(
        summary="Code and tests match the specs; one test gap.",
        issues=[{"task": "t4", "problem": "the export tests miss the empty-report case"}],
    ),
    _j(summary="The fix covers the empty report; no open issue.", issues=[]),
]


def script() -> dict[str, list[Any]]:
    """One rehearsal: every entry may answer any task of its kind, matched by the prompt."""
    return {
        "master.spec_writer": [SPECS, SPECS],
        "master.coder": [CODE, CODE, CODE],
        "master.test_writer": [TESTS, TESTS],
        "master.reviewer": [REVIEWS, REVIEWS],
        "master.supervisor": list(VERDICTS),
    }


def simulated_model() -> SimulatedLLM:
    """A fresh simulator (it is stateful: one per run)."""
    return SimulatedLLM(script())


__all__ = ["TICKET", "script", "simulated_model"]

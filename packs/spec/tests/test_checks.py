"""The deterministic consistency checks and the published document."""

from __future__ import annotations

from typing import Any

import pytest

from magister_spec.checks import (
    build_document,
    check,
    open_markers,
    render_markdown,
    summary,
    uncovered,
)
from magister_spec.schemas import Acceptance, Clarifications, Request, Spec


def clarify(*resolutions: tuple[str | None, bool]) -> Clarifications:
    items = [
        {
            "id": f"Q{n + 1}",
            "kind": "missing",
            "question": f"Question {n + 1}?",
            "proposed_assumption": f"Assumption {n + 1}.",
            "answer": answer,
            "accept_assumption": accept,
        }
        for n, (answer, accept) in enumerate(resolutions)
    ]
    return Clarifications.model_validate({"summary": "s", "items": items, "how_to_resolve": "x"})


def spec(*texts: tuple[str, str]) -> Spec:
    return Spec.model_validate(
        {
            "title": "T",
            "summary": "S",
            "requirements": [{"id": i, "text": t, "priority": "must"} for i, t in texts],
        }
    )


def criteria(*pairs: tuple[str, str]) -> Acceptance:
    return Acceptance.model_validate(
        {
            "criteria": [
                {"id": c, "requirement": r, "given": "g", "when": "w", "then": "t"}
                for c, r in pairs
            ]
        }
    )


def codes(problems: list[dict[str, str]]) -> list[str]:
    return [p["code"] for p in problems]


def test_a_complete_spec_passes() -> None:
    assert (
        check(clarify(("yes", False), (None, True)), spec(("R1", "a")), criteria(("AC1", "R1")))
        == []
    )


def test_every_problem_is_reported_not_only_the_first() -> None:
    problems = check(
        clarify((None, False), ("  ", False)),  # a blank answer is no answer
        spec(("R1", "a TODO here"), ("R1", "dup"), ("R2", "b")),
        criteria(("AC1", "R1"), ("AC1", "R9")),
    )
    assert codes(problems) == [
        "open_question",
        "open_question",
        "duplicate_requirement",
        "duplicate_criterion",
        "uncovered_requirement",
        "orphan_criterion",
        "open_marker",
    ]
    assert "R2 has no criterion" in summary(problems)


@pytest.mark.parametrize(
    "text",
    ["TODO", "todo: decide", "the period is TBD.", "FIXME", "giorni DA DEFINIRE", "da  chiarire"],
)
def test_open_markers_are_found(text: str) -> None:
    assert open_markers(text)


@pytest.mark.parametrize("text", ["TODOS are words", "mastodon", "a todolist", "definire"])
def test_open_markers_are_whole_words(text: str) -> None:
    assert not open_markers(text)


def test_markers_in_criteria_and_out_of_scope_fail_too() -> None:
    sp = Spec.model_validate(
        {
            "title": "T",
            "summary": "S",
            "requirements": [{"id": "R1", "text": "a", "priority": "must"}],
            "out_of_scope": ["TBD"],
        }
    )
    ac = Acceptance.model_validate(
        {
            "criteria": [
                {"id": "AC1", "requirement": "R1", "given": "g", "when": "TODO", "then": "t"}
            ]
        }
    )
    assert codes(check(clarify(("a", False)), sp, ac)) == ["open_marker", "open_marker"]


def test_uncovered_lists_requirements_without_criteria() -> None:
    assert uncovered(spec(("R1", "a"), ("R2", "b")), criteria(("AC1", "R2"))) == ["R1"]


def _request() -> Request:
    return Request.model_validate(
        {
            "key": "ABC-1",
            "title": "t",
            "description": "d",
            "source_format": "text",
            "source_file": "ABC-1.txt",
            "source_sha256": "0" * 64,
        }
    )


def test_document_is_deterministic_and_nests_criteria() -> None:
    args: tuple[Any, ...] = (
        "run-1",
        _request(),
        clarify(("yes", False), (None, True)),
        spec(("R1", "a"), ("R2", "b")),
        criteria(("AC1", "R2"), ("AC2", "R1")),
    )
    doc = build_document(*args)
    assert doc == build_document(*args)
    assert [c["id"] for c in doc["requirements"][0]["acceptance_criteria"]] == ["AC2"]
    assert [q["resolution"] for q in doc["clarifications"]] == ["answered", "assumption accepted"]


def test_markdown_makes_untrusted_text_inert() -> None:
    hostile = (
        "<script>alert(1)</script> [click](https://evil.example/x) ![img](http://x/y.png) "
        "@everyone **bold** | col |"
    )
    doc = build_document(
        "run-1",
        _request(),
        clarify(("ok", False)),
        spec(("R1", hostile)),
        criteria(("AC1", "R1")),
    )
    md = render_markdown(doc)
    assert "<script>" not in md and "&lt;script&gt;" in md
    assert "](https" not in md and "`https://evil.example/x)`" in md
    assert "@everyone" not in md and "\\*\\*bold\\*\\*" in md and "\\|" in md


def test_markdown_escapes_line_starts() -> None:
    doc = build_document(
        "run-1", _request(), clarify(("ok", False)), spec(("R1", "# not a heading")),
        criteria(("AC1", "R1")),
    )  # fmt: skip
    assert "\n\\# not a heading\n" in render_markdown(doc)

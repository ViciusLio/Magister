from __future__ import annotations

from typing import Any

from magister_sdd.models import Requirements, Tasks
from magister_sdd.trace import build_matrix, render_matrix

OK = "THE checkout SHALL charge no fee"
REQS = Requirements.model_validate(
    {
        "introduction": "x",
        "requirements": [
            {
                "id": "REQ-1",
                "title": "a",
                "user_story": "s",
                "criteria": [{"id": "REQ-1.AC-1", "text": OK}, {"id": "REQ-1.AC-2", "text": OK}],
            },
            {
                "id": "REQ-2",
                "title": "b",
                "user_story": "s",
                "criteria": [{"id": "REQ-2.AC-1", "text": OK}],
            },
        ],
    }
)


def _tasks(*serves: list[str]) -> Tasks:
    return Tasks.model_validate(
        {
            "tasks": [
                {"id": f"T-{n}", "title": "t", "serves": s, "depends_on": [], "files": ["a.py"]}
                for n, s in enumerate(serves, start=1)
            ]
        }
    )


def _check(*cases: tuple[list[str], bool]) -> list[dict[str, Any]]:
    return [
        {
            "path": "check_a.py",
            "passed": all(ok for _, ok in cases),
            "problem": None,
            "cases": [
                {"input": str(i), "ok": ok, "verifies": v} for i, (v, ok) in enumerate(cases)
            ],
        }
    ]


def test_full_coverage_is_release_ready() -> None:
    m = build_matrix(
        REQS,
        _tasks(["REQ-1"], ["REQ-2.AC-1"]),
        ["a.py"],
        _check((["REQ-1.AC-1"], True), (["REQ-1.AC-2", "REQ-2.AC-1"], True)),
    )
    assert m["release_ready"] and m["blockers"] == []
    assert m["coverage"]["verified_percent"] == 100.0
    row = m["rows"][0]["criteria"][1]
    assert row["tasks"] == ["T-1"] and row["files"] == ["a.py"] and row["status"] == "verified"
    assert "Release ready" in render_matrix(m)


def test_criterion_without_check_blocks_the_release() -> None:
    m = build_matrix(
        REQS, _tasks(["REQ-1"], ["REQ-2"]), ["a.py"], _check((["REQ-1.AC-1", "REQ-1.AC-2"], True))
    )
    assert m["criteria_without_check"] == ["REQ-2.AC-1"]
    assert m["coverage"]["checked_percent"] == 66.7
    assert not m["release_ready"]
    assert "criteria with no check: REQ-2.AC-1" in render_matrix(m)


def test_failing_case_blocks_and_marks_the_criterion() -> None:
    m = build_matrix(
        REQS,
        _tasks(["REQ-1", "REQ-2"]),
        ["a.py"],
        _check((["REQ-1.AC-1"], True), (["REQ-1.AC-2"], False), (["REQ-2.AC-1"], True)),
    )
    assert m["criteria_failing"] == ["REQ-1.AC-2"]
    assert m["check_files_failed"] == ["check_a.py"]
    assert m["coverage"]["verified"] == 2 and not m["release_ready"]


def test_untraced_tasks_cases_and_requirements_are_reported() -> None:
    m = build_matrix(
        REQS,
        _tasks(["REQ-1"], []),
        ["a.py"],
        _check(
            (["REQ-1.AC-1", "REQ-1.AC-2"], True), (["REQ-2.AC-1"], True), (["REQ-9.AC-1"], True)
        ),
    )
    assert m["tasks_without_requirement"] == ["T-2"]
    assert m["requirements_without_task"] == ["REQ-2"]
    assert [c["verifies"] for c in m["cases_without_criterion"]] == [["REQ-9.AC-1"]]
    assert len(m["blockers"]) == 3


def test_files_come_only_from_the_patch() -> None:
    m = build_matrix(REQS, _tasks(["REQ-1", "REQ-2"]), [], _check((["REQ-1.AC-1"], True)))
    assert m["rows"][0]["criteria"][0]["files"] == []

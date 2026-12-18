from __future__ import annotations

from typing import Any

from magister_sdd.models import Requirements, Tasks, parse_claims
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


# ------------------------------------------------------------------ self-report vs evidence
def _claim(task: str, status: str = "done", passing: bool = True) -> dict[str, Any]:
    return {"task_id": task, "claimed_status": status, "claimed_checks_passing": passing}


def _report(claims: list[dict[str, Any]], *cases: tuple[list[str], bool]) -> dict[str, Any]:
    m = build_matrix(REQS, _tasks(["REQ-1"], ["REQ-2"]), ["a.py"], _check(*cases), claims)
    return dict(m["self_report"])


ALL_PASS = ((["REQ-1.AC-1", "REQ-1.AC-2"], True), (["REQ-2.AC-1"], True))


def test_claims_that_match_the_evidence_are_confirmed() -> None:
    sr = _report([_claim("T-1"), _claim("T-2")], *ALL_PASS)
    assert sr["claims_made"] == sr["claims_confirmed"] == 2
    assert sr["accuracy"] == 1.0
    assert all(t["verdict"] == "confirmed" for t in sr["tasks"])


def test_claimed_done_with_a_failing_linked_check_disagrees_twice() -> None:
    sr = _report(
        [_claim("T-1"), _claim("T-2")],
        (["REQ-1.AC-1"], True),
        (["REQ-1.AC-2"], False),
        (["REQ-2.AC-1"], True),
    )
    t1 = sr["tasks"][0]
    assert t1["verdict"] == "disagrees"
    assert t1["disagreements"] == [
        "claimed done, linked check failed (REQ-1.AC-2)",
        "claimed checks passing, some failed (REQ-1.AC-2)",
    ]
    assert sr["tasks"][1]["verdict"] == "confirmed"
    assert sr["accuracy"] == 0.5


def test_claimed_checks_passing_alone_disagrees_when_a_check_fails() -> None:
    sr = _report(
        [_claim("T-1", "partial", True)],
        (["REQ-1.AC-1"], False),
        (["REQ-1.AC-2", "REQ-2.AC-1"], True),
    )
    assert sr["tasks"][0]["disagreements"] == ["claimed checks passing, some failed (REQ-1.AC-1)"]


def test_claimed_done_with_criteria_without_a_check_disagrees() -> None:
    sr = _report([_claim("T-1"), _claim("T-2")], (["REQ-1.AC-1", "REQ-1.AC-2"], True))
    assert sr["tasks"][0]["verdict"] == "confirmed"
    assert sr["tasks"][1]["disagreements"] == [
        "claimed done, criteria without a check (REQ-2.AC-1)"
    ]


def test_understated_claims_disagree_too() -> None:
    sr = _report([_claim("T-1", "not_done", False)], *ALL_PASS)
    assert sr["tasks"][0]["disagreements"] == [
        "claimed not done, evidence verified",
        "claimed checks failing, all passed",
    ]


def test_missing_claims_are_marked_and_not_counted() -> None:
    sr = _report([_claim("T-2")], *ALL_PASS)
    assert sr["tasks"][0]["verdict"] == "no claim"
    assert sr["no_claim"] == ["T-1"]
    assert sr["claims_made"] == 1 and sr["accuracy"] == 1.0
    assert _report([], *ALL_PASS)["accuracy"] is None


def test_claims_never_change_the_release_rule() -> None:
    m = build_matrix(
        REQS,
        _tasks(["REQ-1"], ["REQ-2"]),
        ["a.py"],
        _check((["REQ-1.AC-1", "REQ-1.AC-2"], True)),
        [_claim("T-1"), _claim("T-2")],
    )
    assert not m["release_ready"]
    assert "SELF-REPORT DISAGREES: T-2" in render_matrix(m)


def test_parse_claims_is_lenient_and_counts_malformed_entries() -> None:
    tasks = _tasks(["REQ-1"], ["REQ-2"])
    assert parse_claims(None, tasks) == ([], 0)
    assert parse_claims("all done!", tasks) == ([], 1)
    claims, bad = parse_claims(
        [
            _claim("T-1"),
            _claim("T-1"),  # a second claim for the same task
            _claim("T-9"),  # unknown task
            {"task_id": "T-2", "claimed_status": "finished", "claimed_checks_passing": True},
            {"task_id": "T-2", "claimed_status": "done"},  # missing field
            "T-2 done",
            {**_claim("T-2"), "extra": 1},
        ],
        tasks,
    )
    assert [c["task_id"] for c in claims] == ["T-1"]
    assert bad == 6


def test_json_artifacts_carry_a_versioned_format_id() -> None:
    m = build_matrix(REQS, _tasks(["REQ-1"], ["REQ-2"]), ["a.py"], _check(*ALL_PASS))
    assert m["format"] == "magister.sdd.traceability/1"
    assert m["self_report"]["format"] == "magister.sdd.self-report/1"

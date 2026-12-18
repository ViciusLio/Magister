from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from magister_pm.generator import DEFAULT_SEED, build_issues, generate
from magister_pm.loader import ExportError, load_export, parse_date
from magister_pm.metrics import compute_metrics


def _write(
    inbox: Path, issues: list[dict[str, Any]], project: dict[str, Any] | None = None
) -> None:
    inbox.mkdir(parents=True, exist_ok=True)
    proj = {
        "name": "P",
        "start": "2026-01-05",
        "weeks_total": 4,
        "milestone": "M",
        "milestone_date": "2026-01-30",
        "as_of": "2026-01-16",
    }
    proj.update(project or {})
    (inbox / "project.json").write_text(json.dumps(proj), encoding="utf-8")
    (inbox / "issues.json").write_text(json.dumps({"issues": issues}), encoding="utf-8")


def issue(key: str, status: str = "To Do", **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": key,
        "summary": "s",
        "status": status,
        "assignee_role": "Developer",
        "created": "2026-01-05",
        "points": 2,
    }
    if status == "Done":
        base["resolved"] = "2026-01-14"
    base.update(kw)
    return base


def test_json_and_csv_exports_load_to_the_same_tickets(tmp_path: Path) -> None:
    generate(tmp_path / "j", fmt="json")
    generate(tmp_path / "c", fmt="csv")
    a, b = load_export(tmp_path / "j"), load_export(tmp_path / "c")
    assert a.tickets == b.tickets and len(a.tickets) == 32
    assert any(t.links for t in a.tickets)


def test_hand_made_metrics(tmp_path: Path) -> None:
    inbox = tmp_path / "in"
    _write(
        inbox,
        [
            issue("AB-1", "Done", points=3, resolved="2026-01-14"),  # this week
            issue("AB-2", "Done", points=5, resolved="2026-01-08"),  # last week
            issue("AB-3", "In Progress", due="2026-01-09", points=2),  # overdue
            issue("AB-4", "To Do", links=[{"type": "is blocked by", "key": "AB-3"}], points=1),
            issue("AB-5", "Blocked", points=2, due="2026-01-30"),
            issue("AB-6", "To Do", created="2026-01-15", points=4),  # added this week
        ],
    )
    m = compute_metrics(load_export(inbox))
    f = m["figures"]
    assert (f["tickets_total"], f["tickets_done"], f["tickets_open"]) == (6, 2, 4)
    assert (f["throughput_tickets"], f["throughput_points"]) == (1, 3)
    assert m["lists"]["overdue_keys"] == ["AB-3"] and f["overdue_count"] == 1
    assert m["lists"]["blocked_keys"] == ["AB-4", "AB-5"]
    assert m["lists"]["added_keys"] == ["AB-6"] and f["scope_points_delta"] == 4
    assert m["scope_basis"] == "created_dates"
    assert f["points_remaining"] == 9 and f["velocity_points_avg3"] == round(8 / 3, 1)
    assert f["weeks_to_milestone"] == 2 and f["week_number"] == 2
    assert m["burn_up"][-1] == {
        "week": 2,
        "week_end": "2026-01-16",
        "scope_points": 17,
        "done_points": 8,
    }
    assert f["slip_weeks"] == 1.4 and m["suggested_rag"] == "red"


def test_no_throughput_means_no_forecast_and_red(tmp_path: Path) -> None:
    inbox = tmp_path / "in"
    _write(inbox, [issue("AB-1", "To Do")])
    m = compute_metrics(load_export(inbox))
    assert "slip_weeks" not in m["figures"] and m["suggested_rag"] == "red"


def test_default_seed_tells_a_slipping_milestone(tmp_path: Path) -> None:
    generate(tmp_path / "i", seed=DEFAULT_SEED)
    m = compute_metrics(load_export(tmp_path / "i"))
    assert m["figures"]["slip_weeks"] > 1 and m["suggested_rag"] == "red"
    assert m["figures"]["blocked_count"] == 2 and m["figures"]["overdue_count"] >= 3
    assert build_issues(DEFAULT_SEED) == build_issues(DEFAULT_SEED)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda i: i[0].update(status="Parked"), "unknown status"),
        (lambda i: i[0].update(key="nope"), "not like PROJ-123"),
        (lambda i: i[0].update(assignee_role=""), "no assignee role"),
        (lambda i: i[0].pop("resolved"), "disagree"),
        (lambda i: i[1].update(key="AB-1"), "duplicate"),
        (lambda i: i[1].update(links=[{"type": "blocks", "key": "ZZ-9"}]), "not in the export"),
        (lambda i: i[1].update(created="2026-02-01"), "after the reporting date"),
        (lambda i: i[1].update(points=-1), "out of range"),
        (lambda i: i[1].update(due="31/31/2026"), "unsupported date"),
        (lambda i: i[1].update(summary="x" * 500), "longer than"),
    ],
)
def test_bad_exports_are_refused_not_guessed(tmp_path: Path, mutate: Any, message: str) -> None:
    issues = [issue("AB-1", "Done"), issue("AB-2")]
    mutate(issues)
    _write(tmp_path / "in", issues)
    with pytest.raises(ExportError, match=message):
        load_export(tmp_path / "in")


def test_inbox_needs_exactly_one_issue_file(tmp_path: Path) -> None:
    _write(tmp_path / "in", [issue("AB-1")])
    (tmp_path / "in" / "issues.csv").write_text("Issue key\n", encoding="utf-8")
    with pytest.raises(ExportError, match="exactly one"):
        load_export(tmp_path / "in")


def test_csv_without_required_columns_is_refused(tmp_path: Path) -> None:
    _write(tmp_path / "in", [])
    (tmp_path / "in" / "issues.json").unlink()
    (tmp_path / "in" / "issues.csv").write_text("Issue key,Summary\nA-1,x\n", encoding="utf-8")
    with pytest.raises(ExportError, match="no column for"):
        load_export(tmp_path / "in")


def test_jira_date_format_and_empty_dates() -> None:
    assert parse_date("18/Nov/26 9:14 AM", "d") == date(2026, 11, 18)
    assert parse_date("2026-11-18T09:14:00.000+0100", "d") == date(2026, 11, 18)
    assert parse_date("", "d") is None


def test_a_previous_report_must_be_older_and_use_real_keys(tmp_path: Path) -> None:
    _write(tmp_path / "in", [issue("AB-1")])
    prev = tmp_path / "in" / "previous_report.json"
    prev.write_text(json.dumps({"as_of": "2026-01-16", "scope_keys": [], "scope_points": 0}))
    with pytest.raises(ExportError, match="not older"):
        load_export(tmp_path / "in")
    prev.write_text(json.dumps({"as_of": "2026-01-09", "scope_keys": ["<b>"], "scope_points": 0}))
    with pytest.raises(ExportError, match="ticket keys"):
        load_export(tmp_path / "in")


def test_previous_report_drives_the_scope_change(tmp_path: Path) -> None:
    _write(tmp_path / "in", [issue("AB-1"), issue("AB-2")])
    (tmp_path / "in" / "previous_report.json").write_text(
        json.dumps({"as_of": "2026-01-09", "scope_keys": ["AB-1", "AB-9"], "scope_points": 5})
    )
    export = load_export(tmp_path / "in")
    assert export.previous is not None
    m = compute_metrics(
        export, previous_scope=(set(export.previous.scope_keys), export.previous.scope_points)
    )
    assert m["lists"]["added_keys"] == ["AB-2"] and m["lists"]["removed_keys"] == ["AB-9"]
    assert m["figures"]["scope_points_delta"] == -1 and m["scope_basis"] == "previous_report"


def test_symlinked_inbox_files_are_refused(tmp_path: Path) -> None:
    _write(tmp_path / "in", [issue("AB-1")])
    real = tmp_path / "real.json"
    real.write_text("{}")
    (tmp_path / "in" / "issues.json").unlink()
    try:
        (tmp_path / "in" / "issues.json").symlink_to(real)
    except OSError:
        pytest.skip("symbolic links are not available here")
    with pytest.raises(ExportError, match="not a regular file"):
        load_export(tmp_path / "in")

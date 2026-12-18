"""A synthetic Jira-like project: 8 weeks, reporting at the end of week 6, milestone slipping.

Deterministic for a seed. The shape is planted, not random: scope creeps in the last two weeks,
throughput dips, two tickets are blocked (one by a still-open ticket) and a handful are overdue,
so the weekly metrics have something real to say. Names are roles, never people.
"""

from __future__ import annotations

import csv
import io
import itertools
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .loader import load_export
from .metrics import compute_metrics, week_end

PROJECT: dict[str, Any] = {
    "name": "Customer Portal Migration",
    "start": "2026-10-19",
    "weeks_total": 8,
    "milestone": "Beta release",
    "milestone_date": "2026-12-11",
    "as_of": "2026-11-27",
}

_AREAS: dict[str, tuple[str, list[str]]] = {
    "Developer": (
        "Auth and accounts",
        [
            "Single sign-on with the corporate identity provider",
            "Password reset by e-mail",
            "Session timeout and refresh",
            "Role-based access to invoices",
            "Audit trail for profile changes",
            "Rate limiting on the login endpoint",
            "Account merge for duplicate customers",
        ],
    ),
    "Data engineer": (
        "Data migration",
        [
            "Map legacy customer table to the new schema",
            "Migrate order history for the last 5 years",
            "Reconcile invoice totals after migration",
            "Deduplicate customer records",
            "Backfill missing country codes",
            "Archive attachments to object storage",
        ],
    ),
    "Designer": (
        "Portal UX",
        [
            "Dashboard layout for tablets",
            "Accessible colour palette review",
            "Invoice list filters",
            "Empty states and error messages",
            "Onboarding walkthrough",
        ],
    ),
    "QA engineer": (
        "Quality",
        [
            "Regression suite for checkout",
            "Load test of the invoice download",
            "Accessibility audit of the dashboard",
            "Test plan for the data migration",
            "Cross-browser smoke tests",
        ],
    ),
    "DevOps engineer": (
        "Platform",
        [
            "Provision staging environment",
            "Blue/green deployment pipeline",
            "Monitoring and alerts for the portal",
            "TLS certificates for the new domain",
            "Backup and restore rehearsal",
        ],
    ),
}
# Seed 4 is the demo default: the forecast finish slips by 1.5 weeks and the status is red.
DEFAULT_SEED = 4
_POINTS = [1, 2, 2, 3, 3, 3, 5]
_CAPACITY = [4, 8, 11, 12, 10, 10]  # points finished in weeks 1..6: flat while scope grows
_ADDED_BY_WEEK = {3: 1, 4: 2, 5: 2, 6: 3}  # scope creep


@dataclass(frozen=True)
class GroundTruth:
    seed: int
    tickets: int
    blocked_planted: tuple[str, ...]


def _friday(start: date, week: int) -> date:
    return week_end(start, week)


def build_issues(seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311  (synthetic data, not security)
    start = date.fromisoformat(PROJECT["start"])
    as_of = date.fromisoformat(PROJECT["as_of"])
    pool: list[tuple[str, str]] = []
    for role, (area, summaries) in _AREAS.items():
        pool += [(role, f"{area}: {s}") for s in summaries]
    rng.shuffle(pool)
    initial = pool[:24]
    extra = [
        *pool[24:],
        ("Developer", "Auth and accounts: Support for two-factor authentication"),
        ("Product Owner", "Scope: Export of invoices as PDF requested by finance"),
        ("Developer", "Portal UX: Dark mode requested by the sponsor"),
        ("Product Owner", "Scope: Second language (German) for the portal"),
    ]
    issues: list[dict[str, Any]] = []
    n = 100
    for i, (role, summary) in enumerate(initial):
        n += 1
        planned = 2 + (i * 6) // len(initial)  # planned finish: week 2..7
        issues.append(
            {
                "key": f"PORT-{n}",
                "summary": summary,
                "assignee_role": role,
                "created": (start - timedelta(days=rng.randint(0, 6))).isoformat(),
                "due": _friday(start, planned).isoformat(),
                "points": rng.choice(_POINTS),
                "_planned": planned,
            }
        )
    wanted = [w for w, c in _ADDED_BY_WEEK.items() for _ in range(c)]
    for (role, summary), week in zip(extra, wanted, strict=False):
        n += 1
        created = _friday(start, week) - timedelta(days=rng.randint(0, 3))
        issues.append(
            {
                "key": f"PORT-{n}",
                "summary": summary,
                "assignee_role": role,
                "created": created.isoformat(),
                "due": _friday(start, min(8, week + 3)).isoformat(),
                "points": rng.choice([2, 3, 5]),
                "_planned": min(8, week + 3),
            }
        )
    # Two tickets are blocked and never finish: one by status, one by an open ticket.
    candidates = [t for t in issues if 3 <= t["_planned"] <= 5]
    blocked_status, blocked_by_link = candidates[1], candidates[3]
    in_progress_blocker = candidates[5]
    stuck = {blocked_status["key"], blocked_by_link["key"], in_progress_blocker["key"]}
    # Finish tickets week by week in planned order, within each week's capacity.
    open_order = sorted(issues, key=lambda t: (t["_planned"], t["key"]))
    done: set[str] = set()
    for week in range(1, 7):
        cap = _CAPACITY[week - 1] + rng.randint(-1, 1)
        spent = 0.0
        for t in open_order:
            if t["key"] in done or t["key"] in stuck:
                continue
            created = date.fromisoformat(t["created"])
            if created > _friday(start, week) or spent + t["points"] > cap + 1:
                continue
            spent += t["points"]
            done.add(t["key"])
            day = _friday(start, week) - timedelta(days=rng.randint(0, 4))
            t["resolved"] = max(day, created).isoformat()
            if spent >= cap:
                break
    for t in issues:
        if "resolved" in t:
            t["status"] = "Done"
    open_tickets = [t for t in open_order if t["key"] not in done]
    active = [t for t in open_tickets if t["key"] not in stuck]
    for i, t in enumerate(active):
        t["status"] = "In Review" if i < 2 else ("In Progress" if i < 7 else "To Do")
    blocked_status["status"] = "Blocked"
    blocked_by_link["status"] = "To Do"
    in_progress_blocker["status"] = "In Progress"
    blocked_by_link["links"] = [{"type": "is blocked by", "key": in_progress_blocker["key"]}]
    in_progress_blocker["links"] = [{"type": "blocks", "key": blocked_by_link["key"]}]
    by_role: dict[str, list[dict[str, Any]]] = {}
    for t in issues:
        by_role.setdefault(t["assignee_role"], []).append(t)
    for group in by_role.values():
        for a, b in itertools.pairwise(group):
            if rng.random() < 0.15 and "links" not in a and "links" not in b:
                a["links"] = [{"type": "relates to", "key": b["key"]}]
    for t in issues:
        t.pop("_planned")
        t.setdefault("links", [])
        if t["created"] > as_of.isoformat():
            raise AssertionError("generator created a ticket after the reporting date")
    issues.sort(key=lambda t: int(t["key"].split("-")[1]))
    return issues


def issues_csv(issues: list[dict[str, Any]]) -> str:
    """The same issues in the shape of a Jira CSV export."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "Issue key",
            "Summary",
            "Status",
            "Assignee role",
            "Created",
            "Resolved",
            "Due date",
            "Story points",
            "Linked issues",
        ]
    )
    for t in issues:
        links = ";".join(f"{link['type']}:{link['key']}" for link in t["links"])
        writer.writerow(
            [
                t["key"],
                t["summary"],
                t["status"],
                t["assignee_role"],
                t["created"],
                t.get("resolved", ""),
                t["due"],
                t["points"],
                links,
            ]
        )
    return buffer.getvalue()


def generate(inbox: Path, *, seed: int = DEFAULT_SEED, fmt: str = "json") -> GroundTruth:
    """Write project.json, the issues, and last week's report into `inbox`."""
    if fmt not in ("json", "csv"):
        raise ValueError("fmt must be 'json' or 'csv'")
    inbox.mkdir(parents=True, exist_ok=True)
    issues = build_issues(seed)
    (inbox / "project.json").write_text(json.dumps(PROJECT, indent=2) + "\n", encoding="utf-8")
    if fmt == "json":
        (inbox / "issues.json").write_text(
            json.dumps({"issues": issues}, indent=1) + "\n", encoding="utf-8"
        )
    else:
        (inbox / "issues.csv").write_text(issues_csv(issues), encoding="utf-8")
    export = load_export(inbox)
    previous_day = export.project.as_of - timedelta(days=7)
    snapshot = compute_metrics(export, as_of=previous_day)
    keys = [t.key for t in export.tickets if t.created <= previous_day]
    points = sum(t.points for t in export.tickets if t.created <= previous_day)
    (inbox / "previous_report.json").write_text(
        json.dumps(
            {
                "as_of": previous_day.isoformat(),
                "scope_keys": keys,
                "scope_points": points,
                "rag": snapshot["suggested_rag"],
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    blocked = compute_metrics(export)["lists"]["blocked_keys"]
    return GroundTruth(seed=seed, tickets=len(issues), blocked_planted=tuple(blocked))

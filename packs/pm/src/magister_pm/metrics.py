"""Deterministic project metrics from the export. No model is involved, ever.

`figures` is the flat set of numbers a report may quote, by metric name; `lists` holds the
ticket keys behind them. The grounding check compares every number and every key a model writes
with these and nothing else.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from typing import Any

from .loader import Export
from .models import RAG, Category, Ticket

_KEY_ORDER = re.compile(r"^([A-Z0-9]+)-(\d+)$")


def key_order(key: str) -> tuple[str, int]:
    m = _KEY_ORDER.match(key)
    return (m.group(1), int(m.group(2))) if m else (key, 0)


def sorted_keys(keys: set[str] | list[str]) -> list[str]:
    return sorted(set(keys), key=key_order)


def week_end(start: date, week: int) -> date:
    """The Friday of project week `week` (week 1 starts on `start`)."""
    return start + timedelta(days=7 * (week - 1) + 4)


def _done(t: Ticket, on: date) -> bool:
    return t.resolved is not None and t.resolved <= on


def _blocked_keys(tickets: list[Ticket], on: date) -> set[str]:
    by_key = {t.key: t for t in tickets}
    out: set[str] = set()
    for t in tickets:
        if _done(t, on):
            continue
        if t.category is Category.BLOCKED:
            out.add(t.key)
        for link in t.links:
            if link.type == "is blocked by" and not _done(by_key[link.key], on):
                out.add(t.key)
    return out


def _round(value: float) -> float:
    return round(value + 0.0, 1)


def _num(value: float) -> float:
    return int(value) if float(value).is_integer() else value


def compute_metrics(
    export: Export,
    *,
    as_of: date | None = None,
    previous_scope: tuple[set[str], float] | None = None,
) -> dict[str, Any]:
    """All metrics as of a date (default: the reporting date)."""
    project = export.project
    on = as_of or project.as_of
    tickets = [t for t in export.tickets if t.created <= on]
    done = [t for t in tickets if _done(t, on)]
    open_ = [t for t in tickets if not _done(t, on)]
    week_start = on - timedelta(days=6)

    def points(items: list[Ticket]) -> float:
        return sum(t.points for t in items)

    done_week = [t for t in done if t.resolved is not None and t.resolved >= week_start]
    overdue = [t for t in open_ if t.due is not None and t.due < on]
    blocked = _blocked_keys(tickets, on)

    window_points: list[float] = []
    for k in range(3):
        hi = on - timedelta(days=7 * k)
        lo = hi - timedelta(days=7)
        window_points.append(
            sum(t.points for t in done if t.resolved is not None and lo < t.resolved <= hi)
        )
    velocity = sum(window_points) / 3

    current_keys = {t.key for t in tickets}
    if previous_scope is not None:
        prev_keys, prev_points = previous_scope
        basis = "previous_report"
    else:
        prev_cut = on - timedelta(days=7)
        prev_keys = {t.key for t in tickets if t.created <= prev_cut}
        prev_points = points([t for t in tickets if t.created <= prev_cut])
        basis = "created_dates"
    added = sorted_keys(current_keys - prev_keys)
    removed = sorted_keys(prev_keys - current_keys)

    remaining = points(open_)
    to_milestone = max(0, math.ceil((project.milestone_date - on).days / 7))
    projected = _round(remaining / velocity) if velocity > 0 else None
    slip = _round(projected - to_milestone) if projected is not None else None
    total_points = points(tickets)

    figures: dict[str, float] = {
        "week_number": (on - project.start).days // 7 + 1,
        "weeks_total": project.weeks_total,
        "weeks_to_milestone": to_milestone,
        "tickets_total": len(tickets),
        "tickets_done": len(done),
        "tickets_open": len(open_),
        "points_total": _num(total_points),
        "points_done": _num(points(done)),
        "points_remaining": _num(remaining),
        "percent_points_done": _round(100 * points(done) / total_points) if total_points else 0,
        "throughput_tickets": len(done_week),
        "throughput_points": _num(points(done_week)),
        "velocity_points_avg3": _round(velocity),
        "overdue_count": len(overdue),
        "blocked_count": len(blocked),
        "scope_added_count": len(added),
        "scope_removed_count": len(removed),
        "scope_points_delta": _num(_round(total_points - prev_points)),
    }
    if projected is not None and slip is not None:
        figures["projected_weeks_to_finish"] = projected
        figures["slip_weeks"] = slip

    rag, reasons = suggest_rag(figures)
    weeks = max(1, (on - project.start).days // 7 + 1)
    burn_up = [
        {
            "week": w,
            "week_end": week_end(project.start, w).isoformat(),
            "scope_points": _num(
                points([t for t in tickets if t.created <= week_end(project.start, w)])
            ),
            "done_points": _num(points([t for t in done if _done(t, week_end(project.start, w))])),
        }
        for w in range(1, weeks + 1)
    ]
    roles = sorted({t.assignee_role for t in tickets})
    return {
        "as_of": on.isoformat(),
        "project": project.name,
        "milestone": project.milestone,
        "milestone_date": project.milestone_date.isoformat(),
        "figures": figures,
        "lists": {
            "overdue_keys": sorted_keys([t.key for t in overdue]),
            "blocked_keys": sorted_keys(blocked),
            "done_this_week_keys": sorted_keys([t.key for t in done_week]),
            "added_keys": added,
            "removed_keys": removed,
        },
        "burn_up": burn_up,
        "scope_basis": basis,
        "roles": roles,
        "suggested_rag": rag,
        "rag_reasons": reasons,
    }


def suggest_rag(figures: dict[str, float]) -> tuple[RAG, list[str]]:
    """The least favourable status the numbers allow. A report may be more cautious, never
    greener (the grounding check enforces it): a model cannot whitewash a slipping milestone."""
    reasons: list[str] = []
    slip = figures.get("slip_weeks")
    if "slip_weeks" not in figures:
        reasons.append("no throughput in the last 3 weeks: no forecast")
        return "red", reasons
    red = False
    if slip is not None and slip > 1:
        red = True
        reasons.append("forecast finish is more than 1 week after the milestone")
    if figures["overdue_count"] >= 5:
        red = True
        reasons.append("5 or more overdue tickets")
    amber = False
    if slip is not None and slip > 0:
        amber = True
        reasons.append("forecast finish is after the milestone")
    if figures["overdue_count"] > 0:
        amber = True
        reasons.append("there are overdue tickets")
    if figures["blocked_count"] > 0:
        amber = True
        reasons.append("there are blocked tickets")
    if red:
        return "red", reasons
    if amber:
        return "amber", reasons
    return "green", ["on track by every rule"]

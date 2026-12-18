"""The simulated model of the demo: scripted answers derived from the export's own metrics.

The first status draft and the first RAID log plant three kinds of mistake a real model can make
(a status greener than the numbers, an invented ticket, a wrong or unsupported number, a RAID
item without evidence). The second answers are correct. Nothing here is used with a real model.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

from magister import SimulatedLLM, When
from magister.simulation import ScriptEntry

from .loader import Export, load_export
from .metrics import compute_metrics


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _fig(m: dict[str, Any], *names: str) -> list[dict[str, Any]]:
    return [{"metric": n, "value": m["figures"][n]} for n in names if n in m["figures"]]


def _claim(
    kind: str, text: str, tickets: list[str], figures: list[dict[str, Any]]
) -> dict[str, Any]:
    return {"kind": kind, "text": text, "tickets": tickets, "figures": figures}


def _blocked_by(export: Export) -> list[tuple[str, str]]:
    return [
        (t.key, link.key)
        for t in export.tickets
        for link in t.links
        if link.type == "is blocked by"
    ]


def _forecast(m: dict[str, Any], tickets: list[str]) -> dict[str, Any]:
    f = m["figures"]
    names: tuple[str, ...]
    if "slip_weeks" in f and f["slip_weeks"] > 0:
        text = (
            f"The {m['milestone']} is forecast {_fmt(f['slip_weeks'])} weeks late: "
            f"{_fmt(f['points_remaining'])} points remain at {_fmt(f['velocity_points_avg3'])} "
            f"points per week with {_fmt(f['weeks_to_milestone'])} weeks left."
        )
        names = ("slip_weeks", "points_remaining", "velocity_points_avg3", "weeks_to_milestone")
    else:
        text = (
            f"The {m['milestone']} is on track: {_fmt(f['points_remaining'])} points remain "
            f"with {_fmt(f['weeks_to_milestone'])} weeks left."
        )
        names = ("points_remaining", "weeks_to_milestone")
    return _claim("forecast", text, tickets, _fig(m, *names))


def good_draft(m: dict[str, Any]) -> dict[str, Any]:
    f, ls = m["figures"], m["lists"]
    focus = (ls["overdue_keys"] + ls["blocked_keys"] + ls["done_this_week_keys"])[:3]
    claims: list[dict[str, Any]] = []
    if ls["done_this_week_keys"]:
        keys = ls["done_this_week_keys"]
        claims.append(
            _claim(
                "completed",
                f"{_fmt(f['throughput_tickets'])} tickets ({_fmt(f['throughput_points'])} points) "
                f"were completed this week: {', '.join(keys)}.",
                keys,
                _fig(m, "throughput_tickets", "throughput_points"),
            )
        )
    if ls["overdue_keys"]:
        keys = ls["overdue_keys"]
        claims.append(
            _claim(
                "overdue",
                f"{_fmt(f['overdue_count'])} tickets are overdue: {', '.join(keys)}.",
                keys,
                _fig(m, "overdue_count"),
            )
        )
    if ls["blocked_keys"]:
        keys = ls["blocked_keys"]
        claims.append(
            _claim(
                "blocked",
                f"{_fmt(f['blocked_count'])} tickets are blocked: {', '.join(keys)}.",
                keys,
                _fig(m, "blocked_count"),
            )
        )
    if ls["added_keys"]:
        keys = ls["added_keys"]
        claims.append(
            _claim(
                "scope_added",
                f"Scope grew by {_fmt(f['scope_added_count'])} tickets "
                f"({_fmt(f['scope_points_delta'])} points) since last week: {', '.join(keys)}.",
                keys,
                _fig(m, "scope_added_count", "scope_points_delta"),
            )
        )
    claims.append(
        _claim(
            "progress",
            f"{_fmt(f['percent_points_done'])}% of the points are done "
            f"({_fmt(f['points_done'])} of {_fmt(f['points_total'])}).",
            ls["done_this_week_keys"][:2] or focus[:1],
            _fig(m, "percent_points_done", "points_done", "points_total"),
        )
    )
    return {"rag": m["suggested_rag"], "headline": _forecast(m, focus), "claims": claims}


def bad_draft(m: dict[str, Any], known_keys: Collection[str]) -> dict[str, Any]:
    """Greener than the numbers allow, a wrong figure, an invented ticket, an unsupported number."""
    d = good_draft(m)
    d["rag"] = "green"
    f = m["figures"]
    prefix = next(iter(known_keys)).split("-")[0]
    invented = f"{prefix}-{max(int(k.split('-')[1]) for k in known_keys) + 200}"
    for c in d["claims"]:
        if c["kind"] == "overdue":
            wrong = f["overdue_count"] + 8
            c["text"] = f"{_fmt(wrong)} tickets are overdue: {', '.join(c['tickets'])}, {invented}."
            c["figures"] = [{"metric": "overdue_count", "value": wrong}]
            c["tickets"] = [*c["tickets"], invented]
        if c["kind"] == "completed":
            c["text"] = f"{_fmt(f['throughput_tickets'] + 3)} tickets were completed this week."
            c["figures"] = []
    return d


def good_raid(m: dict[str, Any], export: Export) -> dict[str, Any]:
    f, ls = m["figures"], m["lists"]
    role = {t.key: t.assignee_role for t in export.tickets}
    pm = "Project Manager"
    items: list[dict[str, Any]] = []
    risk_keys = (ls["overdue_keys"] + ls["blocked_keys"])[:4]
    if risk_keys:
        slip = "slip_weeks" in f and f["slip_weeks"] > 0
        items.append(
            {
                "category": "risk",
                "title": f"{m['milestone']} may slip",
                "description": (
                    f"The forecast finish is {_fmt(f['projected_weeks_to_finish'])} weeks away "
                    f"against {_fmt(f['weeks_to_milestone'])} weeks to the milestone."
                    if "projected_weeks_to_finish" in f
                    else "There is no recent throughput to forecast from."
                ),
                "probability": "high" if slip else "medium",
                "impact": "high",
                "owner_role": pm,
                "mitigation": "Agree with the sponsor whether to cut scope or move the date.",
                "evidence": risk_keys,
                "figures": _fig(m, "projected_weeks_to_finish", "weeks_to_milestone"),
            }
        )
    if ls["blocked_keys"]:
        keys = ls["blocked_keys"]
        items.append(
            {
                "category": "issue",
                "title": "Blocked tickets",
                "description": (
                    f"{_fmt(f['blocked_count'])} tickets cannot progress: {', '.join(keys)}."
                ),
                "probability": "high",
                "impact": "medium",
                "owner_role": role[keys[0]],
                "mitigation": "Escalate the blockers at the next steering call and name an owner.",
                "evidence": keys,
                "figures": _fig(m, "blocked_count"),
            }
        )
    if ls["added_keys"]:
        keys = ls["added_keys"]
        items.append(
            {
                "category": "risk",
                "title": "Scope creep",
                "description": f"Scope grew by {_fmt(f['scope_added_count'])} tickets "
                f"({_fmt(f['scope_points_delta'])} points) in the last week.",
                "probability": "medium",
                "impact": "high",
                "owner_role": pm,
                "mitigation": "Require a sponsor decision before accepting more scope.",
                "evidence": keys,
                "figures": _fig(m, "scope_added_count", "scope_points_delta"),
            }
        )
    for waiting, blocker in _blocked_by(export)[:1]:
        items.append(
            {
                "category": "dependency",
                "title": f"{waiting} waits for {blocker}",
                "description": f"{waiting} cannot start before {blocker} is done.",
                "probability": "high",
                "impact": "medium",
                "owner_role": role[blocker],
                "mitigation": f"Finish {blocker} first or split {waiting}.",
                "evidence": [waiting, blocker],
                "figures": [],
            }
        )
    if ls["done_this_week_keys"]:
        items.append(
            {
                "category": "assumption",
                "title": "Team velocity holds",
                "description": (
                    f"The forecast assumes {_fmt(f['velocity_points_avg3'])} points per week."
                ),
                "probability": "medium",
                "impact": "high",
                "owner_role": pm,
                "mitigation": "Re-forecast weekly and flag a drop at once.",
                "evidence": ls["done_this_week_keys"][:2],
                "figures": _fig(m, "velocity_points_avg3"),
            }
        )
    return {"items": items}


def bad_raid(m: dict[str, Any], export: Export) -> dict[str, Any]:
    """One item with no evidence and one citing a ticket that does not exist."""
    items = good_raid(m, export)["items"]
    keys = {t.key for t in export.tickets}
    prefix = next(iter(keys)).split("-")[0]
    invented = f"{prefix}-{max(int(k.split('-')[1]) for k in keys) + 300}"
    kept = items[:2]
    kept.append(
        {
            **items[-1],
            "title": "Vendor delay",
            "description": "The vendor may deliver late.",
            "evidence": [],
            "figures": [],
        }
    )
    kept.append(
        {
            **items[-1],
            "title": "Environment outage",
            "description": "Staging may be down.",
            "evidence": [invented],
            "figures": [],
        }
    )
    return {"items": kept}


def stakeholder(m: dict[str, Any]) -> dict[str, Any]:
    f, ls = m["figures"], m["lists"]
    focus = (ls["overdue_keys"] + ls["blocked_keys"] + ls["done_this_week_keys"])[:3]
    points = []
    if ls["done_this_week_keys"]:
        points.append(
            _claim(
                "completed",
                f"{_fmt(f['throughput_tickets'])} tickets were completed this week.",
                ls["done_this_week_keys"],
                _fig(m, "throughput_tickets"),
            )
        )
    if ls["blocked_keys"]:
        points.append(
            _claim(
                "blocked",
                f"{_fmt(f['blocked_count'])} tickets are blocked: {', '.join(ls['blocked_keys'])}.",
                ls["blocked_keys"],
                _fig(m, "blocked_count"),
            )
        )
    if ls["added_keys"]:
        points.append(
            _claim(
                "scope_added",
                f"Scope grew by {_fmt(f['scope_added_count'])} tickets.",
                ls["added_keys"],
                _fig(m, "scope_added_count"),
            )
        )
    asks = [
        _claim(
            "other",
            "Decide whether to cut scope or move the milestone.",
            (ls["added_keys"] or focus)[:2],
            [],
        )
    ]
    return {
        "rag": m["suggested_rag"],
        "headline": _forecast(m, focus),
        "key_points": points,
        "asks": asks,
    }


def _json(obj: Any) -> str:
    import json

    return "```json\n" + json.dumps(obj, ensure_ascii=False) + "\n```"


def build_script(inbox: Path) -> dict[str, list[ScriptEntry]]:
    """Scripted answers for the export in `inbox`, derived from its metrics."""
    export = load_export(inbox)
    previous = (
        (set(export.previous.scope_keys), export.previous.scope_points)
        if export.previous is not None
        else None
    )
    m = compute_metrics(export, previous_scope=previous)
    keys = {t.key for t in export.tickets}
    return {
        "status_draft": [
            _json(bad_draft(m, keys)),
            # The reviewer's note may be English or Italian: any one fragment is enough.
            tuple(
                When(_json(good_draft(m)), [f], section="feedback")
                for f in ("grounded", "Grounded", "export", "fondat", "Fondat", "basat", "Basat")
            ),
        ],
        "raid": [_json(bad_raid(m, export)), _json(good_raid(m, export))],
        "stakeholder_report": [_json(stakeholder(m))],
    }


def build_llm(inbox: Path, script: dict[str, list[ScriptEntry]] | None = None) -> SimulatedLLM:
    return SimulatedLLM(script if script is not None else build_script(inbox))

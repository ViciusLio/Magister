"""The deterministic grounding check: what a model wrote against what the export says.

Pure functions, no model, no I/O. A text is *grounded* when
- every ticket key in it, and every key a claim cites, exists in the export;
- a claim of kind overdue/blocked/completed/scope_added/scope_removed cites only keys that
  are in the matching list of the metrics;
- every number in it is declared as a figure of that same claim, and every declared figure
  (metric name, value) equals the metrics;
- every date in it is a date of the export;
- every RAID item cites existing evidence and names a role that exists in the export;
- the traffic light is not greener than the metrics allow.

What it cannot decide: whether a cited ticket really supports the sentence, whether prose is
fair, or numbers spelled out in words. That stays with the person at the gate.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .models import KEY_PATTERN, RAG_RANK, Claim, DraftReport, Figure, RaidLog, StakeholderReport

_KEY_IN_TEXT = re.compile(rf"(?<![A-Za-z0-9-])({KEY_PATTERN})(?![A-Za-z0-9-])")
_DATE_IN_TEXT = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?")

KIND_LIST = {
    "overdue": "overdue_keys",
    "blocked": "blocked_keys",
    "completed": "done_this_week_keys",
    "scope_added": "added_keys",
    "scope_removed": "removed_keys",
}


@dataclass(frozen=True)
class Violation:
    where: str  # for example "claims[2]" or "raid[0].mitigation"
    code: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"where": self.where, "code": self.code, "detail": self.detail}

    def __str__(self) -> str:
        return f"{self.where}: {self.detail}"


@dataclass(frozen=True)
class Grounds:
    """Everything a text may be compared with, taken from the tickets and the metrics."""

    keys: frozenset[str]
    dates: frozenset[str]
    roles: frozenset[str]
    figures: dict[str, float]
    lists: dict[str, frozenset[str]]
    suggested_rag: str

    @classmethod
    def build(
        cls, tickets: Iterable[dict[str, Any]], metrics: dict[str, Any], project: dict[str, Any]
    ) -> Grounds:
        rows = list(tickets)
        dates = {
            str(t[f]) for t in rows for f in ("created", "resolved", "due") if t.get(f) is not None
        }
        dates |= {str(project[f]) for f in ("start", "milestone_date", "as_of")}
        dates |= {str(b["week_end"]) for b in metrics["burn_up"]}
        keys = {str(t["key"]) for t in rows}
        return cls(
            keys=frozenset(keys),
            dates=frozenset(dates),
            roles=frozenset({*metrics["roles"], "Project Manager"}),
            figures={k: float(v) for k, v in metrics["figures"].items()},
            lists={k: frozenset(v) for k, v in metrics["lists"].items()},
            suggested_rag=str(metrics["suggested_rag"]),
        )


def _same(a: float, b: float) -> bool:
    return abs(a - b) < 1e-9


def _check_figures(where: str, figures: list[Figure], g: Grounds) -> list[Violation]:
    out: list[Violation] = []
    for f in figures:
        known = g.figures.get(f.metric)
        if known is None:
            out.append(Violation(where, "unknown_metric", f"'{_clip(f.metric)}' is not a metric"))
        elif not _same(known, f.value):
            out.append(
                Violation(
                    where,
                    "figure_mismatch",
                    f"{_clip(f.metric)} is {_fmt(known)} in the metrics, the text says "
                    f"{_fmt(f.value)}",
                )
            )
    return out


def _check_text(where: str, text: str, figures: list[Figure], g: Grounds) -> list[Violation]:
    out: list[Violation] = []
    for key in dict.fromkeys(_KEY_IN_TEXT.findall(text)):
        if key not in g.keys:
            out.append(Violation(where, "unknown_ticket", f"ticket {key} is not in the export"))
    for day in dict.fromkeys(_DATE_IN_TEXT.findall(text)):
        if day not in g.dates:
            out.append(Violation(where, "unknown_date", f"date {day} is not a date of the export"))
    bare = _DATE_IN_TEXT.sub(" ", _KEY_IN_TEXT.sub(" ", text))
    declared = [f.value for f in figures]
    for token in dict.fromkeys(_NUMBER.findall(bare)):
        if not any(_same(float(token), v) for v in declared):
            known = [m for m, v in g.figures.items() if _same(v, float(token))]
            hint = (
                f" (it equals {known[0]} in the metrics: declare it as a figure)"
                if known
                else " (no metric has this value)"
            )
            out.append(Violation(where, "undeclared_number", f"number {token} in the text{hint}"))
    return out


def _check_citations(
    where: str, keys: list[str], g: Grounds, *, need: bool = True
) -> list[Violation]:
    out: list[Violation] = []
    if need and not keys:
        out.append(Violation(where, "no_evidence", "cites no ticket"))
    for key in dict.fromkeys(keys):
        if key not in g.keys:
            out.append(
                Violation(
                    where, "unknown_ticket", f"cited ticket {_clip(key, 20)} is not in the export"
                )
            )
    return out


def check_claim(where: str, claim: Claim, g: Grounds) -> list[Violation]:
    out = _check_citations(f"{where}.tickets", claim.tickets, g)
    wanted = KIND_LIST.get(claim.kind)
    if wanted is not None:
        allowed = g.lists[wanted]
        for key in dict.fromkeys(claim.tickets):
            if key in g.keys and key not in allowed:
                out.append(
                    Violation(
                        f"{where}.tickets",
                        "kind_mismatch",
                        f"{key} is not in {wanted} of the metrics, so it cannot back a "
                        f"'{claim.kind}' claim",
                    )
                )
    out += _check_figures(f"{where}.figures", claim.figures, g)
    out += _check_text(f"{where}.text", claim.text, claim.figures, g)
    return out


def check_rag(where: str, rag: str, g: Grounds) -> list[Violation]:
    if RAG_RANK[rag] < RAG_RANK[g.suggested_rag]:
        return [
            Violation(
                where,
                "rag_whitewash",
                f"status {rag} is greener than the metrics allow ({g.suggested_rag})",
            )
        ]
    return []


def check_draft(draft: DraftReport, g: Grounds) -> list[Violation]:
    out = check_rag("rag", draft.rag, g) + check_claim("headline", draft.headline, g)
    for i, claim in enumerate(draft.claims):
        out += check_claim(f"claims[{i}]", claim, g)
    return out


def check_raid(raid: RaidLog, g: Grounds) -> list[Violation]:
    out: list[Violation] = []
    if not raid.items:
        out.append(Violation("raid", "empty", "the RAID log has no item"))
    for i, item in enumerate(raid.items):
        where = f"raid[{i}]"
        out += _check_citations(f"{where}.evidence", item.evidence, g)
        if item.owner_role not in g.roles:
            out.append(
                Violation(
                    f"{where}.owner_role",
                    "unknown_owner_role",
                    f"'{_clip(item.owner_role)}' is not a role of the export",
                )
            )
        out += _check_figures(f"{where}.figures", item.figures, g)
        for name in ("title", "description", "mitigation"):
            out += _check_text(f"{where}.{name}", getattr(item, name), item.figures, g)
    return out


def check_stakeholder(report: StakeholderReport, draft_rag: str, g: Grounds) -> list[Violation]:
    out = check_rag("rag", report.rag, g)
    if report.rag != draft_rag:
        out.append(
            Violation(
                "rag",
                "rag_changed",
                f"status {report.rag} differs from the approved draft ({draft_rag})",
            )
        )
    out += check_claim("headline", report.headline, g)
    for i, claim in enumerate(report.key_points):
        out += check_claim(f"key_points[{i}]", claim, g)
    for i, claim in enumerate(report.asks):
        out += check_claim(f"asks[{i}]", claim, g)
    return out


def summarise(violations: list[Violation], *, limit: int = 12) -> dict[str, Any]:
    """The preview shown at a gate and the result recorded by the check."""
    return {
        "ok": not violations,
        "violation_count": len(violations),
        "violations": [v.as_dict() for v in violations[:limit]],
    }


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _clip(text: str, n: int = 40) -> str:
    return "".join(c if c.isprintable() else "?" for c in text[:n])

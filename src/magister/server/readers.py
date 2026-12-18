"""What a reader may see of free text in run state: agents never see Andon reasons.

The Architect's decision of 2026-12-17 (ADR 0020, decision 5, now Accepted): an Andon reason
is a person's words about why the line stopped, and agent and system tokens never read it.
Nor do they read a run's end reason, which can repeat it or carry an error message. The
structure stays: that a run stopped, by whom, automatically or not, and when.

Used by the Control Room API (`/api/v1/runs`, `/api/v1/runs/{id}`, `/api/v1/andon`) and by
the visual views. People with a role read everything, as before.
"""

from __future__ import annotations

from typing import TypeVar

from ..principals import Principal, PrincipalKind
from .models import AndonOut, AndonStateOut, RecordOut, RunDetail, RunSummary

# Records whose `reason` is an Andon reason or an end reason that may repeat one.
REASON_RECORDS = frozenset(
    {"andon.pulled", "andon.released", "run.halted", "run.resumed", "run.ended"}
)

S = TypeVar("S", bound=RunSummary)


def may_read_free_text(principal: Principal) -> bool:
    """People with a role. Agent and system tokens, and people without a role, do not."""
    return principal.kind is PrincipalKind.HUMAN and principal.role is not None


def _andon(andon: AndonOut | None) -> AndonOut | None:
    return andon.model_copy(update={"reason": ""}) if andon is not None else None


def summary_for(principal: Principal, summary: S) -> S:
    """`summary` as `principal` may read it."""
    if may_read_free_text(principal):
        return summary
    return summary.model_copy(update={"andon": _andon(summary.andon), "end_reason": None})


def _record(record: RecordOut) -> RecordOut:
    if record.type not in REASON_RECORDS or "reason" not in record.data:
        return record
    data = {k: v for k, v in record.data.items() if k != "reason"}
    return record.model_copy(update={"data": data})


def detail_for(principal: Principal, detail: RunDetail) -> RunDetail:
    """A run's detail page as `principal` may read it: the Andon and end reasons withheld from
    the summary and from the timeline's records."""
    if may_read_free_text(principal):
        return detail
    out = summary_for(principal, detail)
    return out.model_copy(update={"timeline": [_record(r) for r in detail.timeline]})


def andon_state_for(principal: Principal, state: AndonStateOut) -> AndonStateOut:
    if may_read_free_text(principal):
        return state
    return state.model_copy(
        update={
            "global_andon": _andon(state.global_andon),
            "runs": [summary_for(principal, s) for s in state.runs],
        }
    )


__all__ = [
    "REASON_RECORDS",
    "andon_state_for",
    "detail_for",
    "may_read_free_text",
    "summary_for",
]

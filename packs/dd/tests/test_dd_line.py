"""The line: its parallel group, its checks, and its live worst case (ADR 0016, ADR 0024)."""

from __future__ import annotations

from typing import Any

import pytest
from magister import LineDefinitionError
from magister.budget import runs_per_station
from magister.line import LineDef
from magister.llm import LLMAdapter, LLMResponse

from magister_dd import budget
from magister_dd.demo import load_dd_line
from magister_dd.handlers import AGENT_SYSTEMS

LARGE, SMALL = 0.10, 0.005


class Priced:
    """A BudgetAware adapter whose per-call bound depends only on its tier."""

    provider = "fake"

    def __init__(self, tier: str | None) -> None:
        self.tier = tier

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return LARGE if self.tier == "large" else SMALL

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete_bounded(self, **kw: Any) -> LLMResponse:
        raise AssertionError("no call in this test")

    def complete(self, **kw: Any) -> LLMResponse:
        raise AssertionError("no call in this test")

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        return Priced(model)


def test_the_three_reviewers_form_one_parallel_group() -> None:
    line = load_dd_line()
    assert line.parallel_groups() == [("reviews", 2, 4)]
    assert [s.id for s in line.stations[2:5]] == [
        "legal_review",
        "financial_review",
        "technical_review",
    ]
    assert line.station_model("legal_review") == ("large", 3000)
    assert line.station_model("technical_review") == ("small", 1500)
    assert line.station_model("cross_check") == ("small", 800)


def test_the_worst_case_matches_the_use_case_document() -> None:
    line = load_dd_line()
    assert runs_per_station(line) == {
        "legal_review": 2,
        "financial_review": 2,
        "technical_review": 2,
        "cross_check": 2,
    }
    assert budget.max_model_calls(line, json_repairs=1) == 16
    worst = budget.worst_case(line, Priced(None), json_repairs=1)
    # docs/usecases/parallel-agents.md, "Budget worst case": $0.84 with these bounds
    assert worst.total_usd == pytest.approx(0.84)
    assert worst.calls == 16
    assert budget.branch_calls(1) == 2  # one execution of the step: 2x0.10+2x0.10+2x0.005=0.41


def test_the_live_prompt_bound_covers_the_largest_request() -> None:
    longest = max(len(s.encode()) for s, _ in AGENT_SYSTEMS.values())
    assert budget.prompt_bytes() > longest + 60_000


def _variant(**change: Any) -> dict[str, Any]:
    data = load_dd_line().model_dump(mode="json")
    for st in data["stations"]:
        if st["id"] in change:
            st.update(change[st["id"]])
    return data


def test_a_reviewer_that_reads_a_sibling_is_refused() -> None:
    with pytest.raises(LineDefinitionError, match="cannot read each other"):
        LineDef.from_dict(
            _variant(financial_review={"inputs": ["intake", "ratios", "legal_review"]})
        )


def test_rejections_must_rerun_the_whole_group() -> None:
    data = _variant(gate_reviews={"on_reject": "technical_review"})
    with pytest.raises(LineDefinitionError, match="first member 'legal_review'"):
        LineDef.from_dict(data)


def test_the_report_needs_every_reviewer_reviewed_at_a_gate() -> None:
    """S6 (ADR 0005, ADR 0016 section 6): leaving one branch unreviewed is refused."""
    data = _variant(gate_reviews={"reviews": ["legal_review", "financial_review"]})
    with pytest.raises(LineDefinitionError, match="technical_review"):
        LineDef.from_dict(data)

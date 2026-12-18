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
    assert line.station_model("technical_review") == ("small", 4096)
    assert line.station_model("cross_check") == ("small", 2048)


def test_the_worst_case_counts_every_station_twice() -> None:
    line = load_dd_line()
    assert runs_per_station(line) == {
        "legal_review": 2,
        "financial_review": 2,
        "technical_review": 2,
        "cross_check": 2,
    }
    assert budget.max_model_calls(line, json_repairs=1) == 16
    worst = budget.worst_case(line, Priced(None), json_repairs=1)
    assert worst.total_usd == pytest.approx(2 * 2 * (0.10 + 0.10 + 0.005 + 0.005))
    assert worst.calls == 16
    table = budget.station_bounds(line, Priced(None), json_repairs=1)
    assert table["legal_review"] == {"per_call_usd": 0.10, "calls": 2}
    assert table["technical_review"] == {"per_call_usd": 0.005, "calls": 2}


# docs/models.md prices (USD per 1M tokens): large 2 in / 10 out, small 0.10 / 0.50.
PRICES = {"large": (2.0, 10.0), "small": (0.10, 0.50)}


class Tokens(Priced):
    """Prices a call as ADR 0024 does: one token per byte, the answer as long as max_tokens."""

    def __init__(self, tier: str | None, max_tokens: int | None = None) -> None:
        super().__init__(tier)
        self.max_tokens = max_tokens

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        p_in, p_out = PRICES[self.tier or "small"]
        tokens_in = len(system.encode()) + len(prompt.encode())
        return (tokens_in * p_in + (self.max_tokens or 0) * p_out) / 1e6

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        return Tokens(model, max_tokens)


def test_the_worst_case_with_the_documented_prices_fits_the_three_dollar_budget() -> None:
    """docs/usecases/parallel-agents.md, "Budget worst case": the intake limits, the tiers and
    max_tokens of the line give a worst case under the owner's $3; the step's shares fit."""
    line = load_dd_line()
    worst = budget.worst_case(line, Tokens(None), json_repairs=1)
    assert 2.6 < worst.total_usd < budget.LIVE_BUDGET_USD
    table = budget.station_bounds(line, Tokens(None), json_repairs=1)
    shares = {s: table[s]["per_call_usd"] * table[s]["calls"] for s in table}
    step = shares["legal_review"] + shares["financial_review"] + shares["technical_review"]
    assert step < budget.LIVE_BUDGET_USD / 2
    sizes = budget.station_prompt_bytes()
    assert sizes["legal_review"] > 150_000 and sizes["technical_review"] > 60_000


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


class Capped(Tokens):
    """The documented prices, with a provider cap that has only $1 left."""

    def remaining_budget_usd(self) -> float | None:
        return 1.0

    def check_line(self, line: LineDef) -> None:
        pass

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        return Capped(model, max_tokens)


def test_the_live_demo_refuses_a_provider_cap_below_the_worst_case(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import magister.live

    from magister_dd import demo

    class Registry:
        def router(self, provider: str, *, model: str | None = None) -> Capped:
            return Capped(None)

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        magister.live.ModelRegistry, "from_file", staticmethod(lambda *a, **k: Registry())
    )
    assert demo.main(["--live", "--provider", "fake"]) == 2
    err = capsys.readouterr().err
    assert "provider cap has $1.0000 left, below the line's worst case $2.7" in err


class Pricier(Capped):
    """Three times the documented prices, no provider cap: the worst case is above $3."""

    def remaining_budget_usd(self) -> float | None:
        return None

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 3 * super().estimate_max_cost_usd(system=system, prompt=prompt)

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        return Pricier(model, max_tokens)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ([], "is above the default $3.00: pass --budget-usd (at most $7.00)"),
        (["--budget-usd", "7.5"], "--budget-usd is above the owner's $7.00 a run"),
    ],
)
def test_the_live_demo_never_raises_the_owners_budget_silently(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
    message: str,
) -> None:
    import magister.live

    from magister_dd import demo

    class Registry:
        def router(self, provider: str, *, model: str | None = None) -> Pricier:
            return Pricier(None)

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        magister.live.ModelRegistry, "from_file", staticmethod(lambda *a, **k: Registry())
    )
    assert demo.main(["--live", "--provider", "fake", *extra]) == 2
    assert message in capsys.readouterr().err

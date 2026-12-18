"""The deterministic grounding check, one rule at a time."""

from __future__ import annotations

from typing import Any

import pytest
from magister.structured import parse_json_model

from magister_pm import sim
from magister_pm.grounding import (
    Grounds,
    check_claim,
    check_draft,
    check_raid,
    check_stakeholder,
)
from magister_pm.loader import Export
from magister_pm.models import Claim, DraftReport, Figure, RaidLog, StakeholderReport


def codes(violations: list[Any]) -> set[str]:
    return {v.code for v in violations}


def claim(
    kind: str = "other",
    text: str = "ok",
    tickets: list[str] | None = None,
    figures: list[Figure] | None = None,
) -> Claim:
    return Claim.model_validate(
        {
            "kind": kind,
            "text": text,
            "tickets": tickets or [],
            "figures": [f.model_dump() for f in figures or []],
        }
    )


def test_the_correct_texts_of_the_script_pass(
    metrics: dict[str, Any], export: Export, grounds: Grounds
) -> None:
    draft = DraftReport.model_validate(sim.good_draft(metrics))
    raid = RaidLog.model_validate(sim.good_raid(metrics, export))
    report = StakeholderReport.model_validate(sim.stakeholder(metrics))
    assert check_draft(draft, grounds) == []
    assert check_raid(raid, grounds) == []
    assert check_stakeholder(report, draft.rag, grounds) == []


def test_the_planted_mistakes_are_all_found(
    metrics: dict[str, Any], export: Export, grounds: Grounds
) -> None:
    draft = DraftReport.model_validate(sim.bad_draft(metrics, grounds.keys))
    found = codes(check_draft(draft, grounds))
    assert {"rag_whitewash", "unknown_ticket", "figure_mismatch", "undeclared_number"} <= found
    raid = RaidLog.model_validate(sim.bad_raid(metrics, export))
    assert {"no_evidence", "unknown_ticket"} <= codes(check_raid(raid, grounds))


def test_an_invented_ticket_in_text_or_citation(grounds: Grounds) -> None:
    assert codes(
        check_claim("c", claim(text="PORT-9999 is late", tickets=["PORT-101"]), grounds)
    ) == {"unknown_ticket"}
    assert "unknown_ticket" in codes(check_claim("c", claim(tickets=["PORT-9999"]), grounds))
    assert "no_evidence" in codes(check_claim("c", claim(), grounds))


def test_a_ticket_key_inside_a_longer_token_is_not_a_key(grounds: Grounds) -> None:
    ok = claim(text="see XPORT-x and PORT-101", tickets=["PORT-101"])
    assert check_claim("c", ok, grounds) == []


def test_numbers_must_be_declared_and_equal_the_metrics(grounds: Grounds) -> None:
    overdue = grounds.figures["overdue_count"]
    good = claim(
        text=f"{overdue:g} are overdue",
        tickets=["PORT-101"],
        figures=[Figure(metric="overdue_count", value=overdue)],
    )
    assert check_claim("c", good, grounds) == []
    undeclared = claim(text=f"{overdue:g} are overdue", tickets=["PORT-101"])
    assert codes(check_claim("c", undeclared, grounds)) == {"undeclared_number"}
    wrong = claim(
        text="99 are overdue",
        tickets=["PORT-101"],
        figures=[Figure(metric="overdue_count", value=99)],
    )
    assert codes(check_claim("c", wrong, grounds)) == {"figure_mismatch"}
    lying = claim(
        text=f"{overdue:g} are overdue",
        tickets=["PORT-101"],
        figures=[Figure(metric="overdue_count", value=99)],
    )
    assert {"figure_mismatch", "undeclared_number"} == codes(check_claim("c", lying, grounds))
    nameless = claim(
        text="5 things", tickets=["PORT-101"], figures=[Figure(metric="made_up", value=5)]
    )
    assert "unknown_metric" in codes(check_claim("c", nameless, grounds))


def test_decimals_percentages_and_dates(grounds: Grounds) -> None:
    pct = grounds.figures["percent_points_done"]
    text = f"{pct:g}% done by 2026-11-27"
    ok = claim(
        text=text, tickets=["PORT-101"], figures=[Figure(metric="percent_points_done", value=pct)]
    )
    assert check_claim("c", ok, grounds) == []
    bad_date = claim(
        text=f"{pct:g}% done by 2026-12-31",
        tickets=["PORT-101"],
        figures=[Figure(metric="percent_points_done", value=pct)],
    )
    assert codes(check_claim("c", bad_date, grounds)) == {"unknown_date"}


def test_a_kind_can_cite_only_keys_of_its_metric_list(grounds: Grounds) -> None:
    overdue = sorted(grounds.lists["overdue_keys"])[0]
    done = sorted(grounds.lists["done_this_week_keys"])[0]
    assert check_claim("c", claim("overdue", "late", [overdue]), grounds) == []
    assert codes(check_claim("c", claim("overdue", "late", [done]), grounds)) == {"kind_mismatch"}
    assert check_claim("c", claim("progress", "fine", [done]), grounds) == []


def test_status_cannot_be_greener_than_the_metrics(
    metrics: dict[str, Any], grounds: Grounds
) -> None:
    assert grounds.suggested_rag == "red"
    for rag, expected in (("green", True), ("amber", True), ("red", False)):
        data = sim.good_draft(metrics)
        data["rag"] = rag
        found = "rag_whitewash" in codes(check_draft(DraftReport.model_validate(data), grounds))
        assert found is expected


def test_raid_needs_evidence_a_real_role_and_grounded_text(
    metrics: dict[str, Any], export: Export, grounds: Grounds
) -> None:
    data = sim.good_raid(metrics, export)
    data["items"][0]["owner_role"] = "Wizard"
    data["items"][1]["description"] = "Costs 12345 euro."
    data["items"][2]["evidence"] = []
    found = codes(check_raid(RaidLog.model_validate(data), grounds))
    assert {"unknown_owner_role", "undeclared_number", "no_evidence"} <= found
    assert "empty" in codes(check_raid(RaidLog(items=[]), grounds))


def test_the_executive_report_keeps_the_approved_status(
    metrics: dict[str, Any], grounds: Grounds
) -> None:
    data = sim.stakeholder(metrics)
    report = StakeholderReport.model_validate(data)
    assert "rag_changed" in codes(check_stakeholder(report, "amber", grounds))


def test_known_limit_numbers_in_words_are_not_detected(grounds: Grounds) -> None:
    """Documented non-guarantee (README): a number spelled out is not a digit token. The prompt
    forbids it and the person at the gate reads the text; the check cannot catch it."""
    sneaky = claim(text="Eleven tickets are overdue", tickets=["PORT-101"])
    assert check_claim("c", sneaky, grounds) == []


def test_known_limit_a_real_ticket_may_not_support_the_sentence(grounds: Grounds) -> None:
    """Documented non-guarantee: kind-less relevance is not checked."""
    other = grounds.lists["done_this_week_keys"]
    text = claim("progress", "The migration is finished", [sorted(other)[0]])
    assert check_claim("c", text, grounds) == []


@pytest.mark.parametrize(
    "answer", ['{"rag": "green"}', "not json", '{"rag":"pink","headline":{},"claims":[]}']
)
def test_invalid_model_answers_do_not_parse(answer: str) -> None:
    with pytest.raises(ValueError):
        parse_json_model(answer, DraftReport)

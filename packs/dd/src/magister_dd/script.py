"""The simulated model's script: what each reviewer answers, attempt by attempt.

Planted for the demo:
- the first financial review says there is no material litigation exposure, while the legal
  review cites a 6.5 million EUR claim with no provision (annual report 2025, p.3);
- the first technical review cites page 5 of a three-page questionnaire.
A rejection note at gate_reviews that names the provision, and T3, gets reviews that fix both:
the answers depend on what the reviewer was told (`When`, matched only in the feedback
section). In chaos mode the first financial answer is not valid JSON and the repair call costs
a hundred times more, which stops the run at the budget Andon in the middle of the step.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from magister import SimulatedLLM, When
from magister.llm import LLMResponse
from magister.simulation import ScriptEntry

AR25, AR24, CONTRACT, SQ = (
    "annual_report_2025",
    "annual_report_2024",
    "contract",
    "security_questionnaire",
)


def _cite(document: str, page: int, quote: str) -> dict[str, Any]:
    return {"document": document, "page": page, "quote": quote}


def _review(summary: str, findings: list[dict[str, Any]]) -> str:
    return json.dumps({"summary": summary, "findings": findings})


def _f(fid: str, area: str, severity: str, claim: str, *cites: dict[str, Any]) -> dict[str, Any]:
    return {"id": fid, "area": area, "severity": severity, "claim": claim, "citations": list(cites)}


# The passages each finding quotes, verbatim from the dossier (check_citations looks for them).
Q_CAP = "The cap also applies to breaches of the data protection clauses."
Q_TERM = "There is no termination for convenience."
Q_CLAIM = "a former customer filed a claim of 6.5 million EUR"
Q_SUBPROC = "the Vendor may add sub-processors with 7 days' notice"
Q_MARGIN_25, Q_MARGIN_24 = "an operating margin of 6.1%", "an operating margin of 8.0%"
Q_LIABILITIES = "current liabilities 12.6 million EUR"
Q_LEVERAGE = "borrowings 18.0 million EUR, equity 11.0 million EUR"
Q_REVENUE = "Revenue grew to 41.2 million EUR"
Q_NO_PROVISION = "No provision has been recognised."
Q_EQUITY = "equity 11.0 million EUR"
Q_ISO = "ISO/IEC 27001 certificate issued on 2022-11-04, valid for three years."
Q_NOTICE = "affected customers were notified after 9 days"
Q_DESK = "one support desk outside the EU"

LEGAL = _review(
    "Two clauses need negotiation and a pending claim needs follow-up.",
    [
        _f("L1", "legal", "high", "The liability cap (3 months of fees) also covers data "
           "protection breaches.", _cite(CONTRACT, 2, Q_CAP)),
        _f("L2", "legal", "medium", "No termination for convenience; 180 days' notice for "
           "breach.", _cite(CONTRACT, 3, Q_TERM)),
        _f("L3", "legal", "high", "A former customer's claim of 6.5 million EUR is pending.",
           _cite(AR25, 3, Q_CLAIM)),
        _f("L4", "legal", "medium", "Sub-processors can be added with only 7 days' notice.",
           _cite(CONTRACT, 4, Q_SUBPROC)),
    ],
)  # fmt: skip

_FIN_COMMON = [
    _f("F1", "financial", "medium", "Operating margin fell from 8.0% to 6.1%.",
       _cite(AR25, 2, Q_MARGIN_25), _cite(AR24, 2, Q_MARGIN_24)),
    _f("F2", "financial", "low", "Current ratio 1.11: liquidity is adequate but thin.",
       _cite(AR25, 4, Q_LIABILITIES)),
    _f("F3", "financial", "medium", "Debt to equity rose to 1.64.",
       _cite(AR25, 4, Q_LEVERAGE)),
]  # fmt: skip
# The quote is on the page, the claim is still wrong: what check_citations does not prove.
FINANCIAL_FIRST = _review(
    "Revenue grows; margins and leverage worsen.",
    [
        *_FIN_COMMON,
        _f("F4", "financial", "low", "No material litigation exposure noted.",
           _cite(AR25, 1, Q_REVENUE)),
    ],
)  # fmt: skip
FINANCIAL_FIXED = _review(
    "Revenue grows; margins and leverage worsen; an unprovisioned claim is material.",
    [
        *_FIN_COMMON,
        _f("F4", "financial", "high", "A 6.5 million EUR claim is pending with no provision: "
           "59% of equity.", _cite(AR25, 3, Q_NO_PROVISION), _cite(AR25, 4, Q_EQUITY)),
    ],
)  # fmt: skip

_TECH_COMMON = [
    _f("T1", "technical", "high", "The ISO/IEC 27001 certificate expired on 2025-11-03.",
       _cite(SQ, 1, Q_ISO)),
    _f("T2", "technical", "medium", "Customers were notified 9 days after a breach of 212 "
       "accounts.", _cite(SQ, 2, Q_NOTICE)),
]  # fmt: skip
TECHNICAL_FIRST = _review(
    "Certification lapsed; incident handling was slow.",
    [*_TECH_COMMON, _f("T3", "technical", "medium", "A support desk outside the EU is a "
                       "sub-processor.", _cite(SQ, 5, Q_DESK))],
)  # fmt: skip
TECHNICAL_FIXED = _review(
    "Certification lapsed; incident handling was slow.",
    [*_TECH_COMMON, _f("T3", "technical", "medium", "A support desk outside the EU is a "
                       "sub-processor.", _cite(SQ, 3, Q_DESK))],
)  # fmt: skip

CROSS_CONSISTENT = json.dumps(
    {
        "contradictions": [],
        "gaps": ["No review covers insurance that could back the liability cap."],
        "verdict": "consistent",
    }
)
CROSS_CONTRADICTION = json.dumps(
    {
        "contradictions": [
            {
                "id": "X1",
                "between": ["legal_review", "financial_review"],
                "claim": "Legal cites a pending 6.5 million EUR claim; financial says there is "
                "no material litigation exposure.",
                "citations": [_cite(AR25, 3, Q_NO_PROVISION)],
            }
        ],
        "gaps": [],
        "verdict": "contradictions_found",
    }
)
NOT_JSON = "Here is my review: the vendor looks fine overall, see the reports."

# What a reviewer's note must name for the script to answer with the fixed review: the
# provision and T3 (the note a person writes, and the suggested note in the Control Room), or
# the citation check the gate shows (the Control Room's simulated careful person writes "The
# checks fail: 1 citation of a page the dossier does not have"). The simulated reviewers, sent
# back over a citation, re-read every page they relied on: that is when the financial one
# finds the claim on page 3 with no provision.
FIX_FINANCIAL = "provision"
FIX_TECHNICAL = "T3"
FIX_CITATION = "citation"
CHAOS_STATION = "financial_review"
CHAOS_MULTIPLIER = 100.0


def script(*, chaos: bool = False) -> dict[str, list[ScriptEntry]]:
    fixed_fin = (
        When(FINANCIAL_FIXED, FIX_FINANCIAL, section="feedback"),
        When(FINANCIAL_FIXED, FIX_CITATION, section="feedback"),
    )
    fixed_tech = (
        When(TECHNICAL_FIXED, FIX_TECHNICAL, section="feedback"),
        When(TECHNICAL_FIXED, FIX_CITATION, section="feedback"),
    )
    cross = (
        When(CROSS_CONSISTENT, "with no provision"),
        When(CROSS_CONTRADICTION, "No material litigation exposure"),
    )
    if chaos:
        financial: list[ScriptEntry] = [NOT_JSON, FINANCIAL_FIRST, FINANCIAL_FIRST, fixed_fin]
        technical: list[ScriptEntry] = [TECHNICAL_FIRST, TECHNICAL_FIRST, fixed_tech]
    else:
        financial = [FINANCIAL_FIRST, fixed_fin]
        technical = [TECHNICAL_FIRST, fixed_tech]
    return {
        "legal_review": [LEGAL, LEGAL],
        "financial_review": financial,
        "technical_review": technical,
        "cross_check": [cross, cross],
    }


# The evaluated line (ADR 0027): the citation check's code for a page the dossier does not have.
# The technical reviewer, sent back automatically, cites the right page; the person still has
# to catch the financial review's missing provision (a quote that is on its page).
CHECK_PAGE_MISSING = "citation_page_missing"


def evaluated_script() -> dict[str, list[ScriptEntry]]:
    """The script of `vendor_due_diligence_evaluated`. The simulator hands out answers per
    station by call number, so the technical reviewer has three: its first review, the
    automatic retry (which answers the check's note in the `evaluation` section), and its
    re-run after the person rejects the reviews over the provision."""
    fixed_fin = (
        When(FINANCIAL_FIXED, FIX_FINANCIAL, section="feedback"),
        When(FINANCIAL_FIXED, FIX_CITATION, section="feedback"),
    )
    cross = (
        When(CROSS_CONSISTENT, "with no provision"),
        When(CROSS_CONTRADICTION, "No material litigation exposure"),
    )
    return {
        "legal_review": [LEGAL, LEGAL],
        "financial_review": [FINANCIAL_FIRST, fixed_fin],
        "technical_review": [
            TECHNICAL_FIRST,
            When(TECHNICAL_FIXED, CHECK_PAGE_MISSING, section="evaluation"),
            TECHNICAL_FIXED,
        ],
        "cross_check": [cross, cross],
    }


def answers_by_station() -> dict[str, list[str]]:
    """The plain answers of a clean run, for a fake live model in tests."""
    return {
        "legal_review": [LEGAL, LEGAL],
        "financial_review": [FINANCIAL_FIXED, FINANCIAL_FIXED],
        "technical_review": [TECHNICAL_FIXED, TECHNICAL_FIXED],
        "cross_check": [CROSS_CONSISTENT, CROSS_CONSISTENT],
    }


class ChaosLLM(SimulatedLLM):
    """The simulator, with one call of one station priced `multiplier` times: a cost spike."""

    def __init__(
        self,
        script: Mapping[str, Sequence[ScriptEntry]],
        *,
        station: str = CHAOS_STATION,
        call: int = 2,
        multiplier: float = CHAOS_MULTIPLIER,
    ) -> None:
        super().__init__(script)
        self._spike = (station, call, multiplier)
        self._seen: dict[str, int] = {}

    def _answer(
        self, system: str, prompt: str, station_id: str, model: str, max_tokens: int | None
    ) -> LLMResponse:
        station, call, multiplier = self._spike
        n = self._seen.get(station_id, 0) + 1
        self._seen[station_id] = n
        if station_id != station or n != call:
            return super()._answer(system, prompt, station_id, model, max_tokens)
        saved, self.cost_multiplier = self.cost_multiplier, multiplier
        try:
            return super()._answer(system, prompt, station_id, model, max_tokens)
        finally:
            self.cost_multiplier = saved


def simulated_model(*, chaos: bool = False, evaluated: bool = False) -> SimulatedLLM:
    """A new, stateful simulator for one run. `evaluated`: for the line with the automatic
    evaluator (ADR 0027)."""
    if evaluated:
        return SimulatedLLM(evaluated_script())
    return ChaosLLM(script(chaos=True)) if chaos else SimulatedLLM(script())

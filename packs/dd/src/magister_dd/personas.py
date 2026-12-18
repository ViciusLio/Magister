"""Simulated people (ADR 0003). They decide through `Engine.decide`, as registered principals
other than the one who started the run.

- careful: the validator reads the three reviews side by side. The legal review cites a pending
  claim; if the financial review does not address a provision for it, or a citation points to a
  page the dossier does not have, the validator rejects with a note: the three reviewers run
  again, at the same time, and each gets the note. The findings are approved when consistent.
- rubberstamp: approves whatever is shown. The citation check then stops the line.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from magister import Decision, Principal, Role, Run

PROCUREMENT = Principal.human("procurement.lead", Role.MANAGER)  # starts runs, holds the cord
VALIDATOR = Principal.human("dd.validator", Role.VALIDATOR)
RUBBERSTAMP = Principal.human("rubber.stamp", Role.VALIDATOR)


@dataclass(frozen=True)
class Verdict:
    principal: Principal
    decision: Decision
    note: str
    reasoning: str


class Persona(Protocol):
    name: str
    people: tuple[Principal, ...]

    def review(self, run: Run) -> Verdict | None: ...


def _reviews(run: Run) -> dict[str, dict[str, Any]]:
    assert run.pending_gate is not None  # noqa: S101
    out: dict[str, dict[str, Any]] = {}
    for aid in run.pending_gate.artifact_ids:
        artifact = run.artifacts.get(aid)
        if artifact.name != "report":  # a reviewer's own citation check sits next to its review
            out[artifact.station_id] = artifact.payload
    return out


def _page_counts(run: Run) -> dict[str, int]:
    (intake,) = run.artifacts.current("intake")
    docs = intake.payload["documents"]
    return {doc: len(entry["pages"]) for doc, entry in docs.items()}


class Careful:
    name = "careful"
    people: tuple[Principal, ...] = (VALIDATOR,)

    def review(self, run: Run) -> Verdict | None:
        assert run.pending_gate is not None  # noqa: S101
        gate = run.pending_gate.gate_id
        if gate == "gate_reviews":
            return self._reviews(run)
        if gate == "gate_findings":
            cross = _reviews(run)["cross_check"]
            if cross["contradictions"]:
                return Verdict(
                    VALIDATOR,
                    Decision.REJECT,
                    "The contradictions must be resolved before the report is filed.",
                    "the inspector found contradictions",
                )
            return Verdict(VALIDATOR, Decision.APPROVE, "", "the reviews are consistent")
        return None

    def _reviews(self, run: Run) -> Verdict:
        reviews = _reviews(run)
        problems: list[str] = []
        legal_claims = " ".join(f["claim"] for f in reviews["legal_review"]["findings"])
        fin_claims = " ".join(f["claim"] for f in reviews["financial_review"]["findings"])
        if "claim" in legal_claims and "provision" not in fin_claims:
            problems.append(
                "Financial review: the legal review cites a pending 6.5 million EUR claim "
                "(annual_report_2025 p.3); say whether there is a provision for it."
            )
        pages = _page_counts(run)
        for review in reviews.values():
            for f in review["findings"]:
                for c in f["citations"]:
                    if not 1 <= c["page"] <= pages.get(c["document"], 0):
                        problems.append(
                            f"{f['id']} cites {c['document']} p.{c['page']}, which does not exist."
                        )
        if problems:
            return Verdict(
                VALIDATOR,
                Decision.REJECT,
                " ".join(problems),
                "read the three reviews side by side",
            )
        return Verdict(VALIDATOR, Decision.APPROVE, "", "every finding is cited and addressed")


class Rubberstamp:
    name = "rubberstamp"
    people: tuple[Principal, ...] = (RUBBERSTAMP,)

    def review(self, run: Run) -> Verdict | None:
        return Verdict(RUBBERSTAMP, Decision.APPROVE, "", "approves without reading")


PERSONAS: dict[str, type[Careful] | type[Rubberstamp]] = {
    "careful": Careful,
    "rubberstamp": Rubberstamp,
}

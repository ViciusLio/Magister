"""Simulated people at the gates of the spec line (ADR 0003). They read what a real reviewer
would read, decide through `Engine.decide`, and bind each decision to the hashes of what they
read (`seen_sha256`) and of what the write step after the gate will act on
(`seen_context_sha256`, ADR 0009).

- careful: the product owner answers or accepts every clarification by editing it; a second
  person approves the edit; requirements with a TODO and requirements without a criterion are
  sent back with a note; the final review approves only a green consistency report.
- rubberstamp: approves every gate without reading. The deterministic checks in `publish`
  still refuse an incomplete spec.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from magister import Decision, Principal, Role, Run
from magister.artifacts import CONSUMABLE
from magister.audit import sha256_hex
from magister.engine import INITIAL_KEY
from magister.line import SideEffect

from .checks import open_markers, uncovered
from .schemas import Acceptance, Clarifications, Spec

STARTER = Principal.human("marco.manager", Role.MANAGER)  # starts runs, may spend real money
PRODUCT_OWNER = Principal.human("giulia.owner", Role.VALIDATOR)
SECOND_REVIEWER = Principal.human("paolo.lead", Role.VALIDATOR)  # approves the owner's edits
RUBBERSTAMP = Principal.human("rita.rubberstamp", Role.VALIDATOR)
EVERYONE = (STARTER, PRODUCT_OWNER, SECOND_REVIEWER, RUBBERSTAMP)


@dataclass(frozen=True)
class Verdict:
    principal: Principal
    decision: Decision
    note: str
    reasoning: str  # what the persona looked at, printed in the timeline
    replacements: Mapping[str, Any] | None = field(default=None)


def under_review(run: Run) -> dict[str, Any]:
    assert run.pending_gate is not None  # noqa: S101
    return {aid: run.artifacts.get(aid).payload for aid in run.pending_gate.artifact_ids}


def seen(run: Run) -> dict[str, str]:
    """Hash what is shown for review, computed by the reader, as a review page would."""
    return {aid: sha256_hex(payload) for aid, payload in under_review(run).items()}


def shown_context(run: Run) -> dict[str, str]:
    """What a gate page shows besides the content under review (ADR 0009): the current
    artifacts that the write steps after the gate will read, and the initial data."""
    assert run.pending_gate is not None  # noqa: S101
    line = run.line
    reviewed = set(run.pending_gate.artifact_ids)
    context = {INITIAL_KEY: sha256_hex(run.initial)}
    for st in line.stations[line.index_of(run.pending_gate.gate_id) + 1 :]:
        if st.side_effect is SideEffect.READ:
            continue
        for source in st.inputs:
            for artifact in run.artifacts.current(source):
                if artifact.id not in reviewed and artifact.status in CONSUMABLE:
                    context[artifact.id] = artifact.content_hash
    return context


class Persona(Protocol):
    name: str

    def review(self, run: Run) -> Verdict | None:
        """Decide on the pending gate request, or None to leave it waiting."""


def _only(run: Run) -> tuple[str, Any]:
    ((aid, payload),) = under_review(run).items()
    return aid, payload


def _current_spec(run: Run) -> Spec:
    return Spec.model_validate(run.artifacts.current("spec")[0].payload)


class Careful:
    """Reads everything. `answers` are the product owner's answers for a known sample
    (None: accept the proposed assumption); questions it has no answer for (a live model asks
    its own) get their assumption accepted, which the owner states in the edit note."""

    name = "careful"

    def __init__(self, answers: Mapping[str, str | None] | None = None) -> None:
        self.answers = dict(answers or {})

    def review(self, run: Run) -> Verdict | None:
        assert run.pending_gate is not None  # noqa: S101
        gate = run.pending_gate.gate_id
        aid, payload = _only(run)
        if gate == "gate_clarify":
            return self._clarify(run, aid, payload)
        if gate == "gate_requirements":
            spec = Spec.model_validate(payload)
            marked = [
                f"{r.id} ({open_markers(r.text)[0]})"
                for r in spec.requirements
                if open_markers(r.text)
            ]
            looked = f"read {len(spec.requirements)} requirements"
            if marked:
                return Verdict(
                    PRODUCT_OWNER,
                    Decision.REJECT,
                    f"Still open in {', '.join(marked)}: use the answers at gate_clarify, "
                    "and write no TODO.",
                    f"{looked}; {len(marked)} still open",
                )
            return Verdict(
                PRODUCT_OWNER,
                Decision.APPROVE,
                "Requirements match the answers.",
                f"{looked}; each matches the answers",
            )
        if gate == "gate_criteria":
            criteria = Acceptance.model_validate(payload)
            missing = uncovered(_current_spec(run), criteria)
            looked = f"matched {len(criteria.criteria)} criteria to the requirements"
            if missing:
                return Verdict(
                    PRODUCT_OWNER,
                    Decision.REJECT,
                    f"{', '.join(missing)} has no acceptance criterion: add at least one "
                    "Given/When/Then for each requirement.",
                    f"{looked}; no criterion for {', '.join(missing)}",
                )
            return Verdict(
                PRODUCT_OWNER,
                Decision.APPROVE,
                "Every requirement is testable.",
                f"{looked}; every requirement covered",
            )
        report = payload
        if report.get("passed") is not True:
            details = "; ".join(p["detail"] for p in report.get("problems", []))
            return Verdict(
                PRODUCT_OWNER,
                Decision.REJECT,
                f"Not publishing: {details}",
                "read the consistency report: it failed",
            )
        return Verdict(
            PRODUCT_OWNER,
            Decision.APPROVE,
            "Consistency report green; document read. Publish.",
            f"read the report ({report['requirements']} requirements, {report['criteria']} "
            f"criteria) and the document, sha256 {report['document_sha256'][:12]}",
        )

    def _clarify(self, run: Run, aid: str, payload: Any) -> Verdict:
        if run.artifacts.get(aid).edited_by == PRODUCT_OWNER.id:
            cl = Clarifications.model_validate(payload)
            done = sum(i.resolved for i in cl.items)
            return Verdict(
                SECOND_REVIEWER,
                Decision.APPROVE,
                "Read the owner's answers and accepted assumptions: approved.",
                f"second pair of eyes on {PRODUCT_OWNER.id}'s edit: {done}/{len(cl.items)} "
                "items resolved",
            )
        cl = Clarifications.model_validate(payload)
        items = []
        answered, accepted = [], []
        for item in cl.items:
            answer = self.answers.get(item.id)
            if answer:
                items.append({**item.model_dump(), "answer": answer, "accept_assumption": False})
                answered.append(item.id)
            else:
                items.append({**item.model_dump(), "answer": None, "accept_assumption": True})
                accepted.append(item.id)
        edited = {**cl.model_dump(), "items": items}
        parts = []
        if answered:
            parts.append(f"answered {', '.join(answered)}")
        if accepted:
            parts.append(f"accepted the assumptions of {', '.join(accepted)}")
        said = "; ".join(parts)
        return Verdict(
            PRODUCT_OWNER,
            Decision.EDIT,
            said[0].upper() + said[1:] + ".",
            f"read {len(cl.items)} questions; {said}",
            replacements={aid: edited},
        )


class RubberStamp:
    """Approves every gate without reading. The line must still be safe."""

    name = "rubberstamp"

    def review(self, run: Run) -> Verdict | None:
        return Verdict(RUBBERSTAMP, Decision.APPROVE, "Approved.", "approved without reading")


PERSONAS = ("careful", "rubberstamp")


def make_persona(name: str, answers: Mapping[str, str | None] | None = None) -> Persona:
    if name == "careful":
        return Careful(answers)
    if name == "rubberstamp":
        return RubberStamp()
    raise ValueError(f"unknown persona {name!r}")

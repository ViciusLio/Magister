"""Simulated humans. They read what a real reviewer would read and decide through
`Engine.decide`, as registered principals different from the one who started the run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from magister import Decision, Principal, Role, Run
from magister.artifacts import CONSUMABLE
from magister.audit import sha256_hex
from magister.engine import INITIAL_KEY
from magister.line import SideEffect

ARCHITECT = Principal.human("anna.architect", Role.ARCHITECT)  # designs the line, starts runs
MANAGER = Principal.human("marco.manager", Role.MANAGER)  # watches cost, releases the Andon


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    note: str
    reasoning: str  # what the persona looked at, shown in the timeline
    seen_sha256: dict[str, str]
    seen_context_sha256: dict[str, str]


def _under_review(run: Run) -> dict[str, Any]:
    assert run.pending_gate is not None  # noqa: S101
    return {aid: run.artifacts.get(aid).payload for aid in run.pending_gate.artifact_ids}


def seen(run: Run) -> dict[str, str]:
    """Hash what is shown for review, independently of the hashes the gate request recorded."""
    return {aid: sha256_hex(payload) for aid, payload in _under_review(run).items()}


def shown_context(run: Run) -> dict[str, str]:
    """What the page shows besides the content under review (ADR 0009): the current artifacts
    that the write steps after this gate will read, and the run's initial data."""
    assert run.pending_gate is not None  # noqa: S101
    line = run.line
    under_review = set(run.pending_gate.artifact_ids)
    context = {INITIAL_KEY: sha256_hex(run.initial)}
    for st in line.stations[line.index_of(run.pending_gate.gate_id) + 1 :]:
        if st.side_effect is SideEffect.READ:
            continue
        for source in st.inputs:
            for artifact in run.artifacts.current(source):
                if artifact.id not in under_review and artifact.status in CONSUMABLE:
                    context[artifact.id] = artifact.content_hash
    return context


def _verdict(run: Run, decision: Decision, note: str, reasoning: str) -> Verdict:
    return Verdict(decision, note, reasoning, seen(run), shown_context(run))


class Persona(Protocol):
    name: str
    principal: Principal

    def review(self, run: Run) -> Verdict | None:
        """Decide on the pending gate request, or return None to leave it waiting."""


def _problems(run: Run) -> list[str]:
    """The details in the grounding previews among the artifacts under review."""
    out: list[str] = []
    for payload in _under_review(run).values():
        if isinstance(payload, dict) and "violations" in payload:
            out += [v["detail"] for v in payload["violations"]]
            if payload["violation_count"] > len(payload["violations"]):
                out.append("and more")
    return out


class Careful:
    """The project manager who reads the grounding preview and the numbers before approving."""

    name = "careful"
    principal = Principal.human("paola.careful", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        assert run.pending_gate is not None  # noqa: S101
        problems = _problems(run)
        n = len(_under_review(run))
        if problems:
            note = (
                "These statements are not grounded in the export: "
                + "; ".join(problems[:6])
                + ". Quote only metric figures, cite only tickets that exist and keep the "
                "status as cautious as the metrics."
            )
            return _verdict(
                run,
                Decision.REJECT,
                note,
                f"read {n} artifact(s) and the grounding preview: {len(problems)} problem(s)",
            )
        return _verdict(
            run,
            Decision.APPROVE,
            "Figures match the metrics, the cited tickets exist and support the sentences.",
            f"read {n} artifact(s); the grounding preview is clean",
        )


class RubberStamp:
    """Approves everything at every gate without reading. The line must still be safe."""

    name = "rubberstamp"
    principal = Principal.human("rita.rubberstamp", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        return _verdict(run, Decision.APPROVE, "Approved.", "approved without reading")


class Absent:
    """Never shows up: the run waits at the gate (it never auto-approves)."""

    name = "absent"
    principal = Principal.human("ada.absent", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        return None


PERSONAS: dict[str, type[Careful] | type[RubberStamp] | type[Absent]] = {
    "careful": Careful,
    "rubberstamp": RubberStamp,
    "absent": Absent,
}


def make_persona(name: str) -> Persona:
    try:
        return PERSONAS[name]()
    except KeyError:
        raise ValueError(f"unknown persona '{name}'") from None

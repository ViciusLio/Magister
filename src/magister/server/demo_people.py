"""A simulated second person for a presenter who is alone (ADR 0020, Architect, 2026-12-17).

In demo mode only (`magister serve --demo`, loopback, the token identity provider), a person
signed in to the Control Room may ask a demo person (vera, hugo, ...) to decide the pending
gate with a scripted behaviour:

- `careful`: approves only when no check report the reviewer can read fails; otherwise
  rejects, with a note made from the report ("4 unanswered questions, ...");
- `rubber_stamp`: approves everything with the note "ok", to show that the deterministic
  checks still stop an incomplete result;
- `reject`: rejects with the presenter's note.

The decision is taken by the engine **as that demo person**: every engine check (separation of
duties, the editor rule, the role, the Andon, the hashes of what is reviewed) applies to them,
exactly as if they had clicked. Nothing is bypassed: asking for the starter of the run is
refused by the engine like any other decision of theirs. `gate.decided` records
`simulated_person: true`, the `behaviour` and who asked (`requested_by`); the run counts its
simulated decisions, and every view shows them.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from ..audit import sha256_hex
from ..engine import Run
from ..line import StationKind
from ..principals import Permission, Principal, PrincipalKind
from .app import ApiError, Auth, RunId, _state
from .demo import demo_mode, loopback_client
from .guide import failing_check, problems_phrase
from .identity_config import identity_provider_kind
from .models import RunSummary
from .readers import may_read_free_text

Behaviour = Literal["careful", "rubber_stamp", "reject"]
PersonId = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._@-]+$")]
RequestId = Annotated[str, Field(min_length=1, max_length=200)]


class SimulateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    behaviour: Behaviour
    note: str = Field(default="", max_length=2000)
    person: PersonId | None = None  # default: the first demo person who may decide


class SimulateOut(BaseModel):
    person: str
    behaviour: Behaviour
    decision: str
    note: str
    run: RunSummary


class Candidates(BaseModel):
    """Who could decide this gate instead of the signed-in person, in demo mode."""

    people: list[str]


def _directory(request: Request) -> dict[str, Principal]:
    directory = getattr(_state(request).room.engine, "_directory", None) or {}
    return dict(directory)


def _guard(request: Request, ctx: Any) -> None:
    mode = demo_mode(request)
    if mode is None:
        raise ApiError(404, "not_found", "the server is not in demo mode")
    if not loopback_client(request):
        raise ApiError(403, "forbidden", "simulated people work only on this machine")
    config = _state(request).config
    provider = identity_provider_kind(config)
    if provider != "tokens":  # also refused at start (check_demo); checked again here
        raise ApiError(403, "forbidden", "simulated people need the token identity provider")
    if not may_read_free_text(ctx.principal):
        raise ApiError(403, "forbidden", "only people may ask a simulated person to decide")


def candidates(run: Run, directory: dict[str, Principal], me: str) -> list[str]:
    """Demo people the engine would let decide the pending gate: humans who may decide gates,
    not the signed-in person, not the starter (separation of duties), not an editor of what is
    reviewed. Only a hint for the page: the engine decides."""
    gate = run.pending_gate
    if gate is None:
        return []
    editors = {run.artifacts.get(a).edited_by for a in gate.artifact_ids}
    out = []
    for p in sorted(directory.values(), key=lambda p: p.id):
        if p.kind is not PrincipalKind.HUMAN or not p.has(Permission.DECIDE_GATE):
            continue
        if p.id == me or p.id in editors:
            continue
        if run.line.separation_of_duties and p.id == run.triggered_by.id:
            continue
        out.append(p.id)
    return out


def _failing(run: Run) -> dict[str, int]:
    """Problem counts of the failing check reports a reviewer at this gate can read: what is
    under review, and the current output of the tools and inspectors before the gate."""
    gate = run.pending_gate
    assert gate is not None  # noqa: S101
    payloads: list[Any] = [run.artifacts.get(a).payload for a in gate.artifact_ids]
    # An internal gate of an orchestration (ADR 0025) sits at its master: `<master>:plan:...`.
    at = (
        gate.gate_id
        if gate.gate_id in {s.id for s in run.line.stations}
        else gate.gate_id.split(":")[0]
    )
    for st in run.line.stations[: run.line.index_of(at)]:
        if st.kind in (StationKind.TOOL, StationKind.INSPECTOR):
            payloads += [a.payload for a in run.artifacts.current(st.id)]
    counts: dict[str, int] = {}
    for payload in payloads:
        try:
            found = failing_check(payload)
        except Exception:  # a damaged artifact: the engine refuses the decision anyway
            found = None
        for code, n in (found or {}).items():
            counts[code] = max(counts.get(code, 0), n)
    return counts


def _verdict(run: Run, behaviour: Behaviour, note: str) -> tuple[str, str]:
    if behaviour == "rubber_stamp":
        return "approve", "ok"
    if behaviour == "reject":
        return "reject", note.strip() or "Sent back by the presenter."
    problems = _failing(run)
    if problems:
        return "reject", f"The checks fail: {problems_phrase(problems, 'en')}. Fix them first."
    return "approve", "Read it all; the checks are clean."


def demo_people_router() -> APIRouter:
    api = APIRouter(prefix="/api/v1/demo", tags=["demo"])

    @api.get("/runs/{run_id}/gate/people")
    def get_candidates(run_id: RunId, ctx: Auth, request: Request) -> Candidates:
        """Demo people who could decide the pending gate (a hint; the engine decides)."""
        _guard(request, ctx)
        run = _state(request).room.run(run_id)
        return Candidates(people=candidates(run, _directory(request), ctx.principal.id))

    @api.post("/runs/{run_id}/gates/{request_id}/simulate")
    def simulate(
        run_id: RunId, request_id: RequestId, body: SimulateIn, ctx: Auth, request: Request
    ) -> SimulateOut:
        """Let a demo person decide this gate with a scripted behaviour. The engine decides as
        that person, with every check; the record says it was simulated and who asked."""
        _guard(request, ctx)
        room = _state(request).room
        run = room.run(run_id)
        if run.pending_gate is None or run.pending_gate.id != request_id:
            raise ApiError(409, "conflict", "this gate is no longer waiting")
        directory = _directory(request)
        if body.person is not None:
            person = directory.get(body.person)
            if person is None or person.kind is not PrincipalKind.HUMAN:
                raise ApiError(422, "invalid", "not a demo person")
        else:
            names = candidates(run, directory, ctx.principal.id)
            if not names:
                raise ApiError(409, "conflict", "no demo person may decide this gate")
            person = directory[names[0]]
        decision, note = _verdict(run, body.behaviour, body.note)
        seen = {
            aid: sha256_hex(run.artifacts.get(aid).payload) for aid in run.pending_gate.artifact_ids
        }
        # ADR 0027: the demo person is shown every attempt and verdict, as a real one is.
        seen_evaluation = {
            aid: sha256_hex(run.artifacts.get(aid).payload)
            for aid in run.pending_gate.evaluation_sha256
        }
        after = room.decide(
            run_id,
            request_id,
            person,
            decision=decision,
            note=note,
            seen_sha256=seen,
            replacements=None,
            # ADR 0026: a scripted person read no supplied document; say so in the record.
            unseen_context=room.input_carriers(run) or None,
            simulated_person={"behaviour": body.behaviour, "requested_by": ctx.principal.id},
            seen_evaluation_sha256=seen_evaluation or None,
        )
        return SimulateOut(
            person=person.id,
            behaviour=body.behaviour,
            decision=decision,
            note=note,
            run=room.summary(after),
        )

    return api


__all__ = ["SimulateIn", "SimulateOut", "candidates", "demo_people_router"]

"""The automatic evaluator before a gate (ADR 0027, phase 1: the deterministic check).

A station with an `evaluate:` block runs in a bounded loop inside one execution: the engine runs
the station, gives its attempt to the station's `check` (a registered handler, no model), and
either keeps the attempt for the gate or marks it `returned` and runs the station again with the
check's notes. The loop never decides a gate, never ends the run and never chooses which attempt
a person reviews: whatever ends it, the last attempt goes to the gate, and the gate request lists
every attempt and every evaluation (decision 7).

Records, in this order inside the loop (decision 6): `station.started` -> the attempt's
`artifact.proposed` -> `station.finished` -> `evaluation.recorded` -> either `artifact.returned`
and the next `station.started`, or `evaluation.ended`. No gate opens before `evaluation.ended`.

The loop's state is in `Run.evaluations` (saved with the run, ADR 0013): an Andon release resumes
an open loop with the attempts it has left; a new execution (after a human rejection) starts a
fresh loop.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from . import telemetry
from .artifacts import Artifact, ArtifactStatus
from .audit import canonical_json
from .errors import LineStopped, MagisterError
from .line import EVALUATION_SUFFIX, LineDef, StationDef
from .principals import Principal

if TYPE_CHECKING:  # pragma: no cover
    from .engine import Engine, Run
    from .parallel import _Branch

__all__ = [
    "MAX_NOTES_SHOWN",
    "MAX_NOTE_CHARS",
    "MAX_PROBLEMS",
    "EvaluationContext",
    "EvaluationView",
    "auto_attempts",
    "evaluated_station",
    "evaluation_station",
    "notes_text",
    "retry_prompt_bytes",
]

MAX_PROBLEMS = 50  # a check reporting more is an evaluator error, never cut
MAX_NOTES_SHOWN = 12  # notes shown back to the station's retry (decision 10)
MAX_NOTE_CHARS = 300  # one problem's detail
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

# How a loop ends (decision 4).
PASSED = "passed"
EXHAUSTED = "exhausted"
NO_IMPROVEMENT = "no_improvement"
EVALUATOR_ERROR = "evaluator_error"
TOO_LARGE = "too_large_to_retry"


@dataclass(frozen=True)
class EvaluationContext:
    """What a check sees: exactly what the station read, plus the attempt (decision 6). It is
    not a `StationContext`: ordinary handlers still cannot read a proposed artifact."""

    run_id: str
    station: StationDef
    principal: Principal
    initial: dict[str, Any]
    inputs: dict[str, dict[str, Any]]
    attempt: dict[str, Any]  # the attempt's outputs, by artifact name
    auto_attempt: int


CheckHandler = Callable[[EvaluationContext], Sequence[Mapping[str, Any]]]


@dataclass(frozen=True)
class EvaluationView:
    """What a retry is shown (`StationContext.evaluation`; None on a first attempt). The notes
    are machine output: treat them as data, apart from the human `feedback`."""

    auto_attempt: int  # this attempt's number in the loop, 2 or more
    failing: tuple[str, ...]  # the previous attempt's problem codes
    notes: tuple[str, ...]  # "code: detail", at most MAX_NOTES_SHOWN
    more: int  # problems not shown
    previous: dict[str, Any]  # the previous attempt's outputs, by artifact name


def notes_text(view: EvaluationView | None) -> str:
    """The notes as one text block for a prompt section (`compose_prompt(..., evaluation=...)`)."""
    if view is None:
        return "none"
    lines = list(view.notes)
    if view.more:
        lines.append(f"... and {view.more} more problems")
    return "\n".join(lines)


def evaluation_station(station_id: str) -> str:
    return station_id + EVALUATION_SUFFIX


def evaluated_station(station_id: str) -> str | None:
    """The evaluated station of an evaluation artifact's station id, or None."""
    if station_id.endswith(EVALUATION_SUFFIX):
        return station_id[: -len(EVALUATION_SUFFIX)]
    return None


def retry_prompt_bytes(line: LineDef, station_id: str) -> int:
    """What a retry may add to the station's prompt (decision 3): its previous attempt (at most
    `max_attempt_bytes`) and the notes (at most MAX_NOTES_SHOWN of "code: detail", 4 bytes per
    character in the worst case, plus the "and N more" line). 0 for a station not evaluated."""
    spec = line.station(station_id).evaluate
    if spec is None:
        return 0
    note = (64 + 2 + MAX_NOTE_CHARS) * 4 + 1
    return spec.max_attempt_bytes + MAX_NOTES_SHOWN * note + 64


def station_handlers(st: StationDef) -> list[str]:
    """The handlers one station calls: its own and its check's (ADR 0027)."""
    names = [st.handler] if st.handler else []
    if st.evaluate is not None:
        names.append(st.evaluate.check)
    return names


def handler_names(line: LineDef) -> set[str]:
    """Every handler a run of `line` calls."""
    return {h for s in line.stations for h in station_handlers(s)}


def auto_attempts(line: LineDef, station_id: str) -> int:
    """How many attempts one execution of the station may make: 1 + max_auto_retries."""
    st = line.station(station_id)
    return 1 if st.evaluate is None else 1 + st.evaluate.max_auto_retries


# --------------------------------------------------------------------------- the loop state
@dataclass
class _Loop:
    """One station's loop, as saved in the run state."""

    next: int = 1  # the attempt to run (1-based); grows only when an attempt was evaluated
    open: bool = True
    ended: str | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    items_first: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "next": self.next,
            "open": self.open,
            "ended": self.ended,
            "attempts": copy.deepcopy(self.attempts),
            "items_first": self.items_first,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> _Loop:
        return cls(
            next=int(data["next"]),
            open=data["open"] is True,
            ended=None if data["ended"] is None else str(data["ended"]),
            attempts=[dict(a) for a in data["attempts"]],
            items_first=None if data["items_first"] is None else int(data["items_first"]),
        )


def saved_loops(run: Run) -> dict[str, Any]:
    return {sid: loop.to_json() for sid, loop in sorted(run.evaluations.items())}


def load_loops(data: Mapping[str, Any] | None, line: LineDef) -> dict[str, _Loop]:
    loops: dict[str, _Loop] = {}
    for sid, item in (data or {}).items():
        if line.station(sid).evaluate is None:
            raise ValueError(f"saved evaluation for '{sid}', which is not evaluated")
        loops[str(sid)] = _Loop.from_json(item)
    return loops


# --------------------------------------------------------------------------- checking
def _problems(raw: object) -> list[dict[str, str]]:
    """Validate a check's answer: a list of {code, detail}. Anything else raises."""
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Sequence):
        raise MagisterError("a check must return a list of problems")
    if len(raw) > MAX_PROBLEMS:
        raise MagisterError(f"a check returned more than {MAX_PROBLEMS} problems")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping) or set(item) != {"code", "detail"}:
            raise MagisterError("each problem must have exactly a code and a detail")
        code, detail = item["code"], item["detail"]
        if not isinstance(code, str) or not _CODE.match(code):
            raise MagisterError("a problem code must match ^[a-z][a-z0-9_]{0,63}$")
        if not isinstance(detail, str) or not 0 < len(detail) <= MAX_NOTE_CHARS:
            raise MagisterError(f"a problem detail must be 1 to {MAX_NOTE_CHARS} characters")
        out.append({"code": code, "detail": detail})
    return out


def _improved(before: Sequence[Mapping[str, str]], after: Sequence[Mapping[str, str]]) -> bool:
    """An attempt improved on the one before when it has fewer problems and no new kind of
    problem (decision 4's "no improvement", counted, not by score)."""
    old = {p["code"] for p in before}
    return len(after) < len(before) and {p["code"] for p in after} <= old


def _count_items(outputs: Mapping[str, Any], path: str | None) -> int | None:
    if path is None:
        return None
    name, key = path.split(".", 1)
    value = outputs.get(name)
    items = value.get(key) if isinstance(value, Mapping) else None
    return len(items) if isinstance(items, list) else None


def view_for(run: Run, station_id: str) -> tuple[EvaluationView | None, list[str]]:
    """The view a retry gets, and the artifact ids it is derived from (the previous attempt's
    evaluation): everything shown to the call is in its provenance (ADR 0025, section 3)."""
    loop = run.evaluations.get(station_id)
    if loop is None or not loop.attempts or loop.next == 1:
        return None, []
    last = loop.attempts[-1]
    problems = last["problems"]
    previous = {
        run.artifacts.get(aid).name: run.artifacts.get(aid).payload for aid in last["artifacts"]
    }
    view = EvaluationView(
        auto_attempt=loop.next,
        failing=tuple(sorted({p["code"] for p in problems})),
        notes=tuple(f"{p['code']}: {p['detail']}" for p in problems[:MAX_NOTES_SHOWN]),
        more=max(0, len(problems) - MAX_NOTES_SHOWN),
        previous=copy.deepcopy(previous),
    )
    return view, [last["evaluation"]]


def run_loop(
    engine: Engine,
    run: Run,
    st: StationDef,
    branch: _Branch | None,
    execute: Callable[..., list[str]],
) -> None:
    """One execution of an evaluated station: attempts until the loop ends (decision 4)."""
    spec = st.evaluate
    assert spec is not None  # noqa: S101  (only called for evaluated stations)
    group: dict[str, Any] = {} if branch is None else {"parallel": branch.group}
    with run.commit:
        loop = run.evaluations.get(st.id)
        if loop is None or not loop.open:
            loop = _Loop()
            run.evaluations[st.id] = loop
    handlers = run.handlers if run.handlers is not None else engine._handlers
    check = cast("CheckHandler", handlers[spec.check])
    actor = f"system:{st.id}:check"
    while True:
        number = loop.next
        produced = execute(run, st, branch, auto_attempt=number)
        if branch is not None:
            branch.checkpoint()
        if engine._stopped(run):
            raise LineStopped("the Andon was pulled while the station ran")
        with run.commit:
            attempt = [run.artifacts.get(aid) for aid in produced]
            outputs = {a.name: copy.deepcopy(a.payload) for a in attempt}
            inputs, consumed = engine._collect_inputs(run, st)
        size = len(canonical_json(outputs))
        error: str | None = None
        try:
            problems = _problems(
                check(
                    EvaluationContext(
                        run_id=run.id,
                        station=st,
                        principal=Principal.system(actor),
                        initial=copy.deepcopy(run.initial),
                        inputs=inputs,
                        attempt=outputs,
                        auto_attempt=number,
                    )
                )
            )
        except LineStopped:
            raise
        except Exception as exc:  # an evaluator failure is not a work failure (decision 6)
            problems, error = [], type(exc).__name__
        outcome = "error" if error is not None else ("fail" if problems else "pass")
        items = _count_items(outputs, spec.items)
        previous = loop.attempts[-1] if loop.attempts else None
        if outcome == "pass":
            reason: str | None = PASSED
        elif outcome == "error":
            reason = EVALUATOR_ERROR
        elif size > spec.max_attempt_bytes:
            reason = TOO_LARGE
        elif number > spec.max_auto_retries:
            reason = EXHAUSTED
        elif previous is not None and not _improved(previous["problems"], problems):
            reason = NO_IMPROVEMENT
        else:
            reason = None  # send it back
        if branch is not None:
            branch.checkpoint()
        with run.commit:
            if branch is not None:
                branch.check()
            verdict = {
                "station": st.id,
                "auto_attempt": number,
                "evaluator": "check",
                "outcome": outcome,
                "problems": problems,
                "evaluated": {a.id: a.content_hash for a in attempt},
                "proves": "only what the check tests; it approves nothing",
                **({"error_type": error} if error is not None else {}),
                **({"items": items} if items is not None else {}),
            }
            evaluation = run.artifacts.add(
                station_id=evaluation_station(st.id),
                name="verdict",
                payload=verdict,
                status=ArtifactStatus.RELEASED,
                produced_by=actor,
                derived_from=(*consumed, *produced),
            )
            run.audit.append(
                "evaluation.recorded",
                actor,
                station=st.id,
                auto_attempt=number,
                evaluator="check",
                outcome=outcome,
                evaluated=verdict["evaluated"],
                artifact=evaluation.id,
                content_sha256=evaluation.content_hash,
                failing=sorted({p["code"] for p in problems}),
                **({"error_type": error} if error is not None else {}),
                **({"items": items} if items is not None else {}),
                **group,
            )
            if loop.items_first is None and items is not None:
                loop.items_first = items
            loop.attempts.append(
                {
                    "auto_attempt": number,
                    "artifacts": [a.id for a in attempt],
                    "evaluation": evaluation.id,
                    "outcome": outcome,
                    "problems": problems,
                    **({"items": items} if items is not None else {}),
                }
            )
            telemetry.evaluation_attempts.add(
                1, {"line": run.line.name, "station": st.id, "outcome": outcome}
            )
            if reason is None:
                for a in attempt:
                    a.status = ArtifactStatus.RETURNED  # inactive from this record on
                loop.next = number + 1
                run.audit.append(
                    "artifact.returned",
                    "magister",
                    station=st.id,
                    auto_attempt=number,
                    artifacts=[a.id for a in attempt],
                    evaluation=evaluation.id,
                    next_attempt=number + 1,
                    **group,
                )
                continue
            loop.open, loop.ended = False, reason
            removed = (
                loop.items_first - items
                if loop.items_first is not None and items is not None and items < loop.items_first
                else 0
            )
            run.audit.append(
                "evaluation.ended",
                "magister",
                station=st.id,
                attempts=number,
                reason=reason,
                artifacts=[a.id for a in attempt],
                **({"items_removed": removed} if removed else {}),
                **group,
            )
            return


# --------------------------------------------------------------------------- the gate
def gate_evaluation(
    run: Run, reviews: Sequence[str], pending: Sequence[Artifact]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """What a gate request carries about the loops of the stations it reviews (decision 7):
    one summary per evaluated station whose loop produced an artifact under review, and the
    hashes of every returned attempt and every evaluation, which a decision must bind."""
    under_review = {a.id for a in pending}
    # An edit at the gate (decision 7) replaces an attempt with a new artifact derived from it:
    # the next person still sees the loop that produced what was edited.
    reviewed = set(under_review)
    for a in pending:
        edited = a
        while edited.edited_by is not None and edited.derived_from:
            edited = run.artifacts.get(edited.derived_from[0])
            reviewed.add(edited.id)
    summaries: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    for sid in reviews:
        loop = run.evaluations.get(sid)
        if loop is None or loop.open or not loop.attempts:
            continue
        if not set(loop.attempts[-1]["artifacts"]) & reviewed:
            continue  # an older loop: its station's current work is from a later execution
        attempts: list[dict[str, Any]] = []
        for item in loop.attempts:
            evaluation = run.artifacts.get(item["evaluation"])
            hashes[evaluation.id] = evaluation.content_hash
            artifacts = {aid: run.artifacts.get(aid).content_hash for aid in item["artifacts"]}
            # Everything shown that is not itself under review (bound by `seen_sha256`):
            # returned attempts, and an attempt a person has since replaced with an edit.
            hashes.update({aid: h for aid, h in artifacts.items() if aid not in under_review})
            attempts.append(
                {
                    "auto_attempt": item["auto_attempt"],
                    "artifacts": artifacts,
                    "evaluation": evaluation.id,
                    "outcome": item["outcome"],
                    "failing": sorted({p["code"] for p in item["problems"]}),
                }
            )
        summary: dict[str, Any] = {"station": sid, "ended": loop.ended, "attempts": attempts}
        first, final = loop.attempts[0].get("items"), loop.attempts[-1].get("items")
        if first is not None and final is not None and final < first:
            summary["items_removed"] = first - final  # as in `evaluation.ended`
        summaries.append(summary)
    return summaries, dict(sorted(hashes.items()))


def check_seen_evaluation(
    expected: Mapping[str, str],
    seen: Mapping[str, str] | None,
    unopened: Sequence[str] | None,
) -> list[str]:
    """A decision at a gate carrying an evaluation must bind every attempt and evaluation the
    page showed (decision 7). Returns the checked `unopened` list."""
    if not expected:
        if seen is not None or unopened is not None:
            raise MagisterError("this gate has no automatic evaluation to bind")
        return []
    if seen is None:
        raise MagisterError(
            "this gate carries an automatic evaluation: the decision must bind every attempt "
            "and evaluation shown (seen_evaluation_sha256)"
        )
    if not isinstance(seen, Mapping) or dict(seen) != dict(expected):
        raise MagisterError("the evaluation changed since the human looked at it")
    if unopened is None:
        # Not said: nothing is known to be opened (as ADR 0025's `opened`), never "all of it".
        return sorted(expected)
    if isinstance(unopened, (str, bytes)) or not all(isinstance(a, str) for a in unopened):
        raise MagisterError("unopened must be a list of artifact ids")
    out = list(dict.fromkeys(unopened))
    if not set(out) <= set(expected):
        raise MagisterError("unopened may name only the evaluation's attempts and verdicts")
    return out

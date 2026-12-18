"""The engine's side of orchestrated lines (ADR 0025): rounds, waves, internal gates, the
supervisor and the end gate's closure. Called by `Engine`; the data and the checks are in
`magister.orchestration`.

A round: the master plans (refused if beyond any bound) -> the plan gate (a person) -> the wave
(the tasks run in parallel as an ADR 0016 step, one budget share each) -> the supervisor
(advisory) -> `orchestration.round_ended` -> the results gate (opt-in). Then the next round, until
the master returns its bundle, which the line's end gate reviews with the whole closure.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from . import telemetry
from .artifacts import CONSUMABLE, Artifact, ArtifactStatus
from .audit import canonical_json
from .errors import (
    ArtifactIntegrityError,
    GateViolation,
    LineStopped,
    MagisterError,
    ModelBudgetExceeded,
)
from .line import OrchestrationDef, PlanGate, StationDef, StationKind, WorkerFailure
from .orchestration import (
    ORCHESTRATION_STATE_LIMIT,
    SUMMARY_LIMIT,
    MasterView,
    OrchestrationState,
    PlanRefused,
    TaskState,
    TaskView,
    bundle_refs,
    check_plan,
    check_result,
    closure,
    kind_station,
    kinds_used,
    message_station,
    nbytes,
)
from .principals import Principal

if TYPE_CHECKING:
    from .engine import Decision, Engine, GateRequest, Handler, Run
    from .parallel import _Branch

__all__ = [
    "advance_orchestration",
    "after_internal_decision",
    "check_edit",
    "end_gate_closure",
    "execute_task",
]


def _orch(st: StationDef) -> OrchestrationDef:
    orch = st.orchestrates
    if orch is None:  # pragma: no cover - only masters reach this module
        raise MagisterError(f"station '{st.id}' orchestrates nothing")
    return orch


def _clean(text: str, limit: int) -> str:
    from .engine import _clean as clean

    return clean(text, limit)


# ------------------------------------------------------------------------------- entry
def advance_orchestration(engine: Engine, run: Run, st: StationDef) -> bool:
    """Run the orchestration of master `st` until it rests: True when its bundle is out and
    the run goes past it; False when it waits at a gate, stops or ends."""
    try:
        return _advance(engine, run, st)
    except LineStopped:
        engine._halt(run)
        return False
    except PlanRefused as exc:  # beyond a bound: refused, never trimmed (section 4)
        state = run.orchestrations.get(st.id)
        engine._try_append(
            run,
            "orchestration.refused",
            "magister",
            station=st.id,
            round=state.round if state is not None else 0,
            code=exc.code,
            reason=_clean(exc.detail, 300),
        )
        engine._finish_safely(run, f"orchestration refused at '{st.id}' ({exc.code})")
        return False
    except GateViolation as exc:  # includes ArtifactIntegrityError
        engine._try_append(run, "gate.violation", "magister", station=st.id, detail=str(exc))
        engine._finish_safely(run, f"gate violation at '{st.id}'")
        return False
    except Exception as exc:  # the master failed (or a record, a save, an admission)
        charged = getattr(exc, "charged_usd", 0.0)
        extra = (
            {"charged_usd": charged}
            if isinstance(charged, float) and math.isfinite(charged) and charged > 0
            else {}
        )
        engine._try_append(
            run,
            "station.failed",
            f"tool:{st.id}",
            station=st.id,
            error_type=type(exc).__name__,
            error=_clean(str(exc), 300),
            **extra,
        )
        engine._finish_safely(run, f"station '{st.id}' failed")
        return False


def _advance(engine: Engine, run: Run, st: StationDef) -> bool:
    state = run.orchestrations.get(st.id)
    if state is None or state.phase == "done":
        state = _begin(engine, run, st, state)
    while True:
        if engine._stopped(run):
            raise LineStopped("the Andon is pulled")
        phase = state.phase
        if phase == "plan":
            _plan(engine, run, st, state)
        elif phase == "plan_gate":
            _open_internal(engine, run, st, state, "plan")
            return False
        elif phase == "wave":
            outcome = _wave(engine, run, st, state)
            if outcome == "failed":
                return False
            if outcome == "stopped":
                if not engine._stopped(run):
                    continue  # released meanwhile: run the unfinished tasks again
                engine._halt(run)
                return False
        elif phase == "supervise":
            _supervise(engine, run, st, state)
        elif phase == "round_end":
            _round_end(run, st, state)
        elif phase == "results_gate":
            _open_internal(engine, run, st, state, "results")
            return False
        elif phase == "next_round":
            _next_round(st, state)
        elif phase == "bundled":
            state.phase = "done"
            run.cursor += 1
            engine._save_quietly(run)  # past the master
            return True
        else:  # pragma: no cover - a saved state is validated at restore
            raise MagisterError(f"unknown orchestration phase '{phase}'")
        engine._save_quietly(run)  # at every round boundary (section 6)


# ------------------------------------------------------------------------------ begin
def _begin(
    engine: Engine, run: Run, st: StationDef, previous: OrchestrationState | None
) -> OrchestrationState:
    """Start (or, after an end-gate send-back, start again with the counters reset, question
    14) the orchestration: check the master's inputs against `max_input_bytes`, record the
    station's start."""
    orch = _orch(st)
    with run.commit:
        inputs, consumed = engine._collect_inputs(run, st)
    state = OrchestrationState(
        station=st.id,
        started=previous.started + 1 if previous is not None else 1,
        approvers=list(previous.approvers) if previous is not None else [],
        inputs=list(consumed),
    )
    with run.commit:
        attempt = run.executions.get(st.id, 0) + 1
        run.executions[st.id] = attempt
    run.orchestrations[st.id] = state
    engine._save(run)  # before the station's first record (ADR 0013)
    run.audit.append(
        "station.started",
        f"tool:{st.id}",
        station=st.id,
        kind=st.kind.value,
        side_effect=st.side_effect.value,
        attempt=attempt,
        consumed=consumed,
    )
    if orch.max_input_bytes is not None:
        size = nbytes({"initial": run.initial, "inputs": inputs})
        if size > orch.max_input_bytes:
            raise PlanRefused(
                "inputs_too_large",
                f"the master's inputs are {size} bytes, max_input_bytes is {orch.max_input_bytes}",
            )
    return state


# ------------------------------------------------------------------------------- plan
def _readable(run: Run, state: OrchestrationState) -> list[str]:
    """What a task may attach: what the master itself can read (section 3), less what a person
    rejected at a results gate (review N4)."""
    return [*state.inputs, *(m for m in state.messages if not _rejected(run, m))]


def _rejected(run: Run, artifact_id: str | None) -> bool:
    return (
        artifact_id is not None and run.artifacts.get(artifact_id).status is ArtifactStatus.REJECTED
    )


def _summary(run: Run, artifact_id: str | None) -> str:
    if artifact_id is None:
        return ""
    payload = run.artifacts.get(artifact_id).payload
    text = payload.get("summary", "") if isinstance(payload, Mapping) else ""
    return text[:SUMMARY_LIMIT] if isinstance(text, str) else ""


def _view(run: Run, st: StationDef, state: OrchestrationState) -> MasterView:
    """A result a person rejected at a results gate is shown as the task id and the status
    `rejected` only: no summary, id, hash or payload (section 5, review N4)."""
    orch = _orch(st)
    used = kinds_used(state)
    rejected = {t.id for t in state.tasks if _rejected(run, t.result)}
    digest = tuple(
        {
            "task": t.id,
            "kind": t.kind,
            "round": t.round,
            "status": "rejected",
            "summary": "",
            "message": t.message,
            "result": None,
            "sha256": None,
        }
        if t.id in rejected
        else {
            "task": t.id,
            "kind": t.kind,
            "round": t.round,
            "status": t.status,
            "summary": _summary(run, t.result),
            "message": t.message,
            "result": t.result,
            "sha256": run.artifacts.get(t.result).content_hash if t.result else None,
            **({"error_type": t.error_type} if t.error_type else {}),
        }
        for t in state.tasks
    )
    last = tuple(
        {
            "task": t.id,
            "kind": t.kind,
            "status": "rejected" if t.id in rejected else t.status,
            "result": None if t.id in rejected else t.result,
            "payload": run.artifacts.get(t.result).payload
            if t.result and t.id not in rejected
            else None,
        }
        for t in state.tasks
        if state.last_wave is not None and t.plan == state.last_wave
    )
    verdicts = {
        r: (run.artifacts.get(v).payload if v is not None and not _rejected(run, v) else None)
        for r, v in state.verdicts.items()
    }
    replied = {t.reply_to for t in state.tasks if t.reply_to}
    return MasterView(
        round=state.round,
        attempt=state.attempt,
        final=state.final,
        max_rounds=orch.max_rounds,
        tasks_left=orch.max_tasks - len(state.tasks),
        kinds_left={
            w.kind: orch.effective_cap(w.kind) - used.get(w.kind, 0) for w in orch.dispatchable()
        },
        max_workers=orch.max_workers,
        digest=digest,
        last_wave=last,
        verdicts=verdicts,
        feedback=tuple(state.feedback),
        open_questions=tuple(
            t.id for t in state.tasks if t.status == "question" and t.id not in replied
        ),
        readable=tuple(_readable(run, state)),
    )


def _message(
    run: Run,
    st: StationDef,
    state: OrchestrationState,
    *,
    name: str,
    payload: Any,
    kind: str,
    sender: str,
    receiver: str,
    derived_from: Sequence[str],
    status: ArtifactStatus = ArtifactStatus.RELEASED,
    task: str | None = None,
    ai_generated: bool = False,
    actor: str | None = None,
) -> Artifact:
    """An orchestration message (section 3): an artifact of the run under `<master>:orch`, its
    `artifact.*` record, and `message.sent`. Call under `run.commit`."""
    artifact = run.artifacts.add(
        station_id=message_station(st.id),
        name=name,
        payload=payload,
        status=status,
        produced_by=actor or sender,
        derived_from=tuple(derived_from),
    )
    who = actor or sender
    run.audit.append(
        "artifact.proposed" if status is ArtifactStatus.PROPOSED else "artifact.released",
        who,
        artifact=artifact.id,
        content_sha256=artifact.content_hash,
        derived_from=list(derived_from),
        ai_generated=ai_generated,
    )
    run.audit.append(
        "message.sent",
        who,
        message=artifact.id,
        kind=kind,
        **{"from": sender, "to": receiver},
        round=state.round,
        task=task,
        content_sha256=artifact.content_hash,
        derived_from=list(derived_from),
    )
    state.messages.append(artifact.id)
    return artifact


def _plan(engine: Engine, run: Run, st: StationDef, state: OrchestrationState) -> None:
    """Call the master: a plan for this round, or its bundle."""
    from .engine import StationContext, _NoLLM

    orch = _orch(st)
    engine._save(run)  # before the master's records: never re-run after a crash (section 6)
    with run.commit:
        inputs, consumed = engine._collect_inputs(run, st)
    if consumed != state.inputs:
        raise GateViolation(f"the inputs of master '{st.id}' changed during its orchestration")
    view = _view(run, st, state)
    ctx = StationContext(
        run_id=run.id,
        station=st,
        principal=Principal.system(f"tool:{st.id}"),
        initial=copy.deepcopy(run.initial),
        inputs=inputs,
        feedback=list(run.feedback.get(st.id, [])),
        attempt=run.executions.get(st.id, 1),
        llm=_NoLLM(),
        orchestration=view,
    )
    assert st.handler is not None  # noqa: S101
    handlers = run.handlers if run.handlers is not None else engine._handlers
    out = cast("Handler", handlers[st.handler])(ctx)
    if engine._stopped(run):
        raise LineStopped("the Andon was pulled while the master planned")
    if not isinstance(out, Mapping) or len(out) != 1 or next(iter(out)) not in ("plan", "done"):
        raise MagisterError("a master returns {'plan': [tasks]} or {'done': {name: payload}}")
    derived = [*state.inputs, *state.messages]  # everything shown to the call (section 3)
    actor = f"tool:{st.id}"
    if "done" in out:
        _bundle(engine, run, st, state, out["done"], derived)
        return
    tasks = check_plan(
        orch, state, out["plan"], readable=_readable(run, state), artifacts=run.artifacts
    )
    gated = orch.plan_gate is PlanGate.EVERY_ROUND or state.round == 1
    with run.commit:
        plan = _message(
            run,
            st,
            state,
            name=f"r{state.round}.plan",
            payload={"round": state.round, "attempt": state.attempt, "tasks": tasks},
            kind="plan",
            sender=actor,
            receiver="engine",
            derived_from=derived,
            status=ArtifactStatus.PROPOSED if gated else ArtifactStatus.RELEASED,
        )
    state.plan = plan.id
    state.phase = "plan_gate" if gated else "wave"


def _bundle(
    engine: Engine,
    run: Run,
    st: StationDef,
    state: OrchestrationState,
    done: object,
    derived: list[str],
) -> None:
    """The master's final output: the station's artifacts, for the end gate (section 5)."""
    if not isinstance(done, Mapping) or not done:
        raise MagisterError("a master's bundle maps output names to payloads")
    mine = set(state.messages)
    for payload in done.values():
        for aid, sha in bundle_refs(payload):
            if aid not in mine:
                raise GateViolation(f"the bundle references {aid[:80]}, not a message of its run")
            ref = run.artifacts.get(aid)
            if ref.content_hash != sha:
                raise GateViolation(f"the bundle references {aid} with another hash")
            if ref.status not in CONSUMABLE:  # review N3: before a person's decision is spent
                raise PlanRefused(
                    "bundle_not_consumable",
                    f"the bundle references {aid}, which is {ref.status.value}",
                )
    actor = f"tool:{st.id}"
    gate = run.line.reviewing_gate(st.id)
    produced: list[str] = []
    with run.commit:
        for name, payload in done.items():
            artifact = run.artifacts.add(
                station_id=st.id,
                name=str(name),
                payload=payload,
                status=ArtifactStatus.PROPOSED,  # an end gate always reviews a master
                produced_by=actor,
                derived_from=tuple(derived),
            )
            produced.append(artifact.id)
            run.audit.append(
                "artifact.proposed",
                actor,
                artifact=artifact.id,
                content_sha256=artifact.content_hash,
                derived_from=derived,
                ai_generated=True,  # it carries what AI workers wrote (rule 2)
            )
            run.audit.append(
                "message.sent",
                actor,
                message=artifact.id,
                kind="bundle",
                **{"from": actor, "to": gate.id if gate is not None else "end_gate"},
                round=state.round,
                task=None,
                content_sha256=artifact.content_hash,
                derived_from=derived,
            )
        run.audit.append("station.finished", actor, station=st.id, artifacts=produced)
    state.bundle = produced
    state.phase = "bundled"


# ------------------------------------------------------------------------------- wave
def _dispatch(run: Run, st: StationDef, state: OrchestrationState) -> list[TaskState]:
    """The tasks of the approved plan, as messages to their workers (once per plan)."""
    from .orchestration import actor as worker_actor

    orch = _orch(st)
    assert state.plan is not None  # noqa: S101
    mine = [t for t in state.tasks if t.plan == state.plan]
    if mine:
        return mine
    plan = run.artifacts.get(state.plan)
    if plan.status not in CONSUMABLE or not plan.intact():
        raise GateViolation(f"the plan {plan.id} is not approved")
    payload = plan.payload
    # Checked again as approved (the master's plan, or a person's edit): within every bound.
    tasks = check_plan(
        orch, state, payload["tasks"], readable=_readable(run, state), artifacts=run.artifacts
    )
    with run.commit:
        for spec in tasks:
            tid = f"t{len(state.tasks) + 1}"
            w = orch.kind(spec["kind"])
            assert w is not None  # noqa: S101
            task = TaskState(
                id=tid,
                kind=spec["kind"],
                round=state.round,
                instructions=spec["instructions"],
                attach=list(spec["attach"]),
                reply_to=spec["reply_to"],
                plan=plan.id,
            )
            message = _message(
                run,
                st,
                state,
                name=f"{tid}.task",
                payload={
                    "task": tid,
                    "kind": task.kind,
                    "round": task.round,
                    "instructions": task.instructions,
                    "attach": task.attach,
                    "reply_to": task.reply_to,
                },
                kind="reply" if task.reply_to else "task",
                sender=f"tool:{st.id}",
                receiver=worker_actor(st.id, w.station_kind, w.kind, tid),
                derived_from=[plan.id, *task.attach],
                task=tid,
            )
            task.message = message.id
            state.tasks.append(task)
    return [t for t in state.tasks if t.plan == state.plan]


def _check_state_size(state: OrchestrationState) -> None:
    size = len(canonical_json(state.to_json()))
    if size > ORCHESTRATION_STATE_LIMIT:
        raise MagisterError(
            f"the orchestration's state is {size} bytes, over the {ORCHESTRATION_STATE_LIMIT} "
            "limit (ADR 0025, section 6)"
        )


def _wave(engine: Engine, run: Run, st: StationDef, state: OrchestrationState) -> str:
    """Run the round's tasks at the same time, as one parallel step (ADR 0016): one budget
    share per task, all or nothing; fail fast unless `report_to_master`. Returns completed,
    stopped or failed (the run has then ended)."""
    from .engine import kind_adapter
    from .parallel import _Branch, _Step

    orch = _orch(st)
    wave = _dispatch(run, st, state)
    to_run = [t for t in wave if t.status in ("planned", "cancelled", "not_started")]
    if not to_run:
        if orch.on_worker_failure is WorkerFailure.REPORT_TO_MASTER:
            _failed_results(run, st, state, wave)
        _after_wave(st, state)
        return "completed"
    _check_state_size(state)
    engine._save(run)  # the tasks are dispatched
    line = run.line
    shares = engine._admit(
        run,
        [
            (
                t.id,
                f"{st.id}.{t.kind}"
                if (w := orch.kind(t.kind)) and w.station_kind is not StationKind.TOOL
                else None,
                lambda a, k=t.kind: kind_adapter(a, line, st.id, k),
            )
            for t in to_run
        ],
    )
    group = f"{st.id}:r{state.round}"
    ids = [t.id for t in to_run]
    try:
        state.executing = list(ids)
        state.shares_usd = dict(shares or {})
        engine._save(run)  # before the wave's first record (section 6)
        deterministic = (
            run.model_simulated
            if engine._deterministic_parallel is None
            else engine._deterministic_parallel
        )
        limit = line.max_parallel or engine._max_parallel
        width = min(limit, orch.max_workers, len(to_run))
        run.audit.append(
            "orchestration.round_started", "magister", station=st.id, round=state.round, tasks=ids
        )
        run.audit.append(
            "parallel.started",
            "magister",
            group=group,
            tasks=ids,
            max_parallel=width,
            **({"shares_usd": shares} if shares is not None else {}),
        )
    except BaseException:
        with run.commit:
            run.reserved_usd = 0.0  # no task started: the shares go back
        raise
    step = _Step(group, ids, width, deterministic, engine._turn_timeout)
    report = orch.on_worker_failure is WorkerFailure.REPORT_TO_MASTER
    branches = [
        _Branch(
            engine,
            run,
            step,
            st,
            t.executions + 1,
            None if shares is None else shares.get(t.id, 0.0),
            task=t,
            report_failure=report,
        )
        for t in to_run
    ]

    def finished_one(bid: str) -> None:
        state.executing.remove(bid)

    outcomes = engine._run_branches(run, step, branches, finished_one)
    with run.commit:
        run.reserved_usd = 0.0  # every task released its share
    reported: list[str] = []
    for b in branches:
        t = b.task
        assert t is not None  # noqa: S101
        outcome = outcomes[t.id]
        if outcome == "failed":
            t.status, t.error_type = "failed", b.error_type
            if step.failed_by is None:
                reported.append(t.id)
        elif outcome in ("cancelled", "not_started"):
            t.status = outcome
        telemetry.orchestration_tasks.add(
            1, {"line": line.name, "kind": t.kind, "outcome": outcome}
        )
    cancelled = [i for i in ids if outcomes[i] == "cancelled"]
    not_started = [i for i in ids if outcomes[i] == "not_started"]
    finished = [i for i in ids if outcomes[i] == "finished"]
    if step.failed_by is not None:
        result = "failed"
    elif cancelled or not_started:
        result = "stopped"
    else:
        result = "completed"
    state.executing, state.shares_usd = [], {}
    run.audit.append(
        "parallel.joined",
        "magister",
        group=group,
        outcome=result,
        finished=finished,
        cancelled=cancelled,
        not_started=not_started,
        **({"failed": step.failed_by} if step.failed_by is not None else {}),
        **({"failed_reported": reported} if reported else {}),
    )
    if result == "failed":
        engine._finish_safely(run, step.failure or f"a task of '{st.id}' failed")
        return "failed"
    if report:  # report_to_master: the failure is a result (section 7), also when stopped
        _failed_results(run, st, state, wave)
    if result == "stopped":
        return "stopped"
    state.last_wave = state.plan
    _after_wave(st, state)
    return "completed"


def _failed_results(
    run: Run, st: StationDef, state: OrchestrationState, wave: Sequence[TaskState]
) -> None:
    """Every failed task of the wave without a result gets its engine-written result (review
    N2): a task that failed in a wave an Andon stopped is not run again, and the master must
    still see its failure."""
    for t in wave:
        if t.status == "failed" and t.result is None and t.message is not None:
            _failed_result(run, st, state, t)


def _failed_result(run: Run, st: StationDef, state: OrchestrationState, t: TaskState) -> None:
    from .orchestration import actor as worker_actor

    w = _orch(st).kind(t.kind)
    assert w is not None and t.message is not None  # noqa: S101
    with run.commit:
        artifact = _message(
            run,
            st,
            state,
            name=f"{t.id}.result",
            payload={"status": "failed", "summary": "", "error_type": t.error_type or "Error"},
            kind="result",
            sender=worker_actor(st.id, w.station_kind, w.kind, t.id),
            receiver=f"tool:{st.id}",
            derived_from=[t.message],
            task=t.id,
            actor="magister",  # written by the engine: no model text (section 7)
        )
    t.result = artifact.id


def _after_wave(st: StationDef, state: OrchestrationState) -> None:
    state.phase = "supervise" if _orch(st).supervisor is not None else "round_end"


def execute_task(engine: Engine, run: Run, branch: _Branch) -> None:
    """One task of a wave, on its branch's thread: the worker sees only its task and its
    attachments, by id; its result is checked (section 3) and becomes a message to the master."""
    from .engine import StationContext, _MeteredLLM, _NoLLM

    st, t = branch.station, branch.task
    assert t is not None and t.message is not None  # noqa: S101
    orch = _orch(st)
    w = orch.kind(t.kind)
    assert w is not None  # noqa: S101
    state = run.orchestrations[st.id]
    actor = branch.actor
    with run.commit:
        t.executions = branch.attempt
        consumed = [t.message, *t.attach]
        attachments: dict[str, Any] = {}
        for aid in consumed:
            a = run.artifacts.get(aid)
            if not a.intact():
                raise ArtifactIntegrityError(f"{aid} no longer matches its recorded hash")
            if a.status not in CONSUMABLE:
                raise GateViolation(f"task '{t.id}' tried to read {aid}, which is {a.status.value}")
            if aid != t.message:
                attachments[aid] = a.payload
        run.audit.append(
            "station.started",
            actor,
            station=st.id,
            kind=w.station_kind.value,
            side_effect=w.side_effect.value,
            attempt=branch.attempt,
            consumed=consumed,
            worker=branch.worker,
        )
        branch.started = True
    branch.checkpoint()  # the other tasks start too
    tool = w.station_kind is StationKind.TOOL
    ctx = StationContext(
        run_id=run.id,
        station=kind_station(st, t.kind),
        principal=Principal.system(actor) if tool else Principal.agent(actor),
        initial={},  # a worker sees only its task and its attachments
        inputs={},
        feedback=[],
        attempt=branch.attempt,
        llm=_NoLLM() if tool else _MeteredLLM(engine, run, st, branch, worker=branch.worker),
        attachments=attachments,
        task=TaskView(
            id=t.id,
            kind=t.kind,
            round=t.round,
            instructions=t.instructions,
            attach=tuple(t.attach),
            reply_to=t.reply_to,
        ),
    )
    handlers = run.handlers if run.handlers is not None else engine._handlers
    out = cast("Handler", handlers[w.handler])(ctx)
    branch.checkpoint()  # another task failed or an Andon: commit nothing
    if engine._stopped(run):
        raise LineStopped("the Andon was pulled while the task ran")
    data = check_result(out, orch.max_result_bytes)
    question = data["status"] == "question"
    with run.commit:
        branch.check()
        artifact = _message(
            run,
            st,
            state,
            name=f"{t.id}.{'question' if question else 'result'}",
            payload=data,
            kind="question" if question else "result",
            sender=actor,
            receiver=f"tool:{st.id}",
            derived_from=consumed,
            task=t.id,
            ai_generated=not tool,
        )
        run.audit.append(
            "station.finished", actor, station=st.id, artifacts=[artifact.id], worker=branch.worker
        )
        t.status, t.result = ("question" if question else "finished"), artifact.id


# ------------------------------------------------------------------------- supervisor
def _supervise(engine: Engine, run: Run, st: StationDef, state: OrchestrationState) -> None:
    """The supervisor reads the wave's tasks and results and writes a verdict: advisory, never
    an approval (section 1). If it fails, the results stand and the verdict is missing."""
    from .engine import StationContext, _MeteredLLM

    orch = _orch(st)
    sup = orch.supervisor
    assert sup is not None  # noqa: S101
    wave = [t for t in state.tasks if t.plan == state.plan]
    attach = [x for t in wave for x in (t.message, t.result) if x is not None]
    key = f"{st.id}.{sup}"
    with run.commit:
        attempt = run.executions.get(key, 0) + 1
        run.executions[key] = attempt
    tid = f"r{state.round}"
    worker = {"kind": sup, "task": tid, "round": state.round}
    actor = f"agent:{st.id}/{sup}/{tid}"
    engine._save(run)  # before the supervisor's records
    with run.commit:
        run.audit.append(
            "station.started",
            actor,
            station=st.id,
            kind=StationKind.INSPECTOR.value,
            side_effect="read",
            attempt=attempt,
            consumed=attach,
            worker=worker,
        )
    w = orch.kind(sup)
    assert w is not None  # noqa: S101
    ctx = StationContext(
        run_id=run.id,
        station=kind_station(st, sup),
        principal=Principal.agent(actor),
        initial={},
        inputs={},
        feedback=[],
        attempt=attempt,
        llm=_MeteredLLM(engine, run, st, None, worker=worker),
        attachments={aid: run.artifacts.get(aid).payload for aid in attach},
        task=TaskView(id=tid, kind=sup, round=state.round, instructions="", attach=tuple(attach)),
    )
    handlers = run.handlers if run.handlers is not None else engine._handlers
    try:
        out = cast("Handler", handlers[w.handler])(ctx)
        if engine._stopped(run):
            raise LineStopped("the Andon was pulled while the supervisor ran")
        data = check_result(out, orch.max_result_bytes, verdict=True)
    except (LineStopped, GateViolation):
        raise
    except Exception as exc:
        charged = getattr(exc, "charged_usd", 0.0)
        engine._try_append(
            run,
            "station.failed",
            actor,
            station=st.id,
            error_type=type(exc).__name__,
            error=_clean(str(exc), 300),
            worker=worker,
            **(
                {"charged_usd": charged}
                if isinstance(charged, float) and math.isfinite(charged) and charged > 0
                else {}
            ),
        )
        engine._try_append(  # review: why the verdict is missing, as its own record
            run,
            "orchestration.verdict_missing",
            "magister",
            station=st.id,
            round=state.round,
            reason="budget" if isinstance(exc, ModelBudgetExceeded) else "error",
            error_type=type(exc).__name__,
        )
        state.verdicts[str(state.round)] = None  # missing: the next gate shows it
        state.phase = "round_end"
        return
    with run.commit:
        verdict = _message(
            run,
            st,
            state,
            name=f"r{state.round}.verdict",
            payload=data,
            kind="verdict",
            sender=actor,
            receiver=f"tool:{st.id}",
            derived_from=attach,
            task=tid,
            ai_generated=True,
        )
        run.audit.append(
            "station.finished", actor, station=st.id, artifacts=[verdict.id], worker=worker
        )
    state.verdicts[str(state.round)] = verdict.id
    state.phase = "round_end"


# ------------------------------------------------------------------------------ rounds
def _round_end(run: Run, st: StationDef, state: OrchestrationState) -> None:
    wave = [t for t in state.tasks if t.plan == state.plan]
    run.audit.append(
        "orchestration.round_ended",
        "magister",
        station=st.id,
        round=state.round,
        outcome="completed",
        finished=[t.id for t in wave if t.status == "finished"],
        failed=[t.id for t in wave if t.status == "failed"],
        questions=[t.id for t in wave if t.status == "question"],
        **({"verdict_missing": True} if state.verdicts.get(str(state.round), "") is None else {}),
    )
    telemetry.orchestration_rounds.add(1, {"line": run.line.name})
    state.phase = "results_gate" if _orch(st).results_gate else "next_round"


def _next_round(st: StationDef, state: OrchestrationState) -> None:
    orch = _orch(st)
    if state.round >= orch.max_rounds:
        # Rounds ran out: the master is called once more and must return its bundle (section 7)
        state.final = True
    else:
        state.round += 1
    state.attempt = 1
    state.plan = None
    state.phase = "plan"


# ------------------------------------------------------------------------- internal gates
def _open_internal(
    engine: Engine, run: Run, st: StationDef, state: OrchestrationState, what: str
) -> None:
    """A plan or results gate (section 5): a gate of the run, not a station of the line."""
    from .engine import GateRequest, RunStatus

    if what == "plan":
        assert state.plan is not None  # noqa: S101
        ids = [state.plan]
        gate_id = f"{st.id}:plan:{state.round}:{state.attempt}"
    else:
        wave = [t for t in state.tasks if t.plan == state.plan]
        ids = [t.result for t in wave if t.result is not None]
        verdict = state.verdicts.get(str(state.round))
        if verdict is not None:
            ids.append(verdict)  # the supervisor's verdict, next to the raw results
        gate_id = f"{st.id}:results:{state.round}"
    shown = [run.artifacts.get(a) for a in ids]
    if not all(a.intact() for a in shown):
        raise ArtifactIntegrityError(f"an artifact under review at '{gate_id}' was altered")
    run.gate_seq += 1
    request = GateRequest(
        id=f"{run.id}:gate:{run.gate_seq}",
        gate_id=gate_id,
        artifact_ids=[a.id for a in shown],
        content_sha256={a.id: a.content_hash for a in shown},
    )
    run.pending_gate = request
    run.status = RunStatus.AWAITING_GATE
    run.audit.append(
        "gate.requested",
        "magister",
        gate=gate_id,
        request=request.id,
        artifacts=request.artifact_ids,
        content_sha256=request.content_sha256,
        round=state.round,
    )


def _internal(run: Run, gate_id: str) -> tuple[StationDef, OrchestrationState, str]:
    master, what = gate_id.split(":")[:2]
    st = run.line.station(master)
    state = run.orchestrations.get(master)
    if st.orchestrates is None or state is None or what not in ("plan", "results"):
        raise MagisterError(f"'{gate_id[:80]}' is not a gate of an orchestration of this run")
    return st, state, what


def check_edit(run: Run, request: GateRequest, edits: Mapping[str, Any]) -> None:
    """An edit at a plan gate is checked against every bound before anything changes (section
    5): a person's edit cannot exceed what the line allows either. Results are not edited."""
    st, state, what = _internal(run, request.gate_id)
    if what != "plan":
        raise MagisterError("results under review cannot be edited: approve or reject them")
    for value in edits.values():
        if (
            not isinstance(value, Mapping)
            or set(value) != {"round", "attempt", "tasks"}
            or value["round"] != state.round
            or value["attempt"] != state.attempt
        ):
            raise MagisterError(
                "an edited plan keeps its form {round, attempt, tasks} and its round and attempt"
            )
        try:
            check_plan(
                _orch(st),
                state,
                value["tasks"],
                readable=_readable(run, state),
                artifacts=run.artifacts,
            )
        except PlanRefused as exc:
            raise MagisterError(f"the edited plan is beyond the line's bounds: {exc}") from exc


def after_internal_decision(
    engine: Engine,
    run: Run,
    request: GateRequest,
    decision: Decision,
    note: str,
    principal: Principal,
    edited: Sequence[Artifact],
) -> bool:
    """Move the orchestration after a decision at one of its gates (its own attempts and
    feedback, no cursor move). False when the run has ended (the plan attempts are used)."""
    from .engine import Decision, RunStatus

    st, state, what = _internal(run, request.gate_id)
    orch = _orch(st)
    if decision is Decision.EDIT:
        # The edited plan returns to the gate for a second person (as at every gate).
        new = edited[0]
        with run.commit:
            run.audit.append(  # the edited plan is a message too (review): who sent it
                "message.sent",
                principal.id,
                message=new.id,
                kind="plan",
                **{"from": principal.id, "to": "engine"},
                round=state.round,
                task=None,
                content_sha256=new.content_hash,
                derived_from=list(new.derived_from),
            )
        state.plan = new.id
        state.messages.append(new.id)
        return True
    if decision is Decision.APPROVE:
        if principal.id not in state.approvers:
            state.approvers.append(principal.id)
        if what == "plan":
            if orch.plan_gate is PlanGate.FIRST_ROUND and state.first_kinds is None:
                assert state.plan is not None  # noqa: S101
                tasks = run.artifacts.get(state.plan).payload["tasks"]
                state.first_kinds = sorted({t["kind"] for t in tasks})
            state.phase = "wave"
        else:
            state.phase = "next_round"
        return True
    # REJECT: a new plan for the same round, counted in max_plan_attempts (and max_tasks).
    state.attempt += 1
    if state.attempt > orch.max_plan_attempts:
        engine._finish(
            run,
            RunStatus.REJECTED,
            f"rejected at '{request.gate_id}': max_plan_attempts ({orch.max_plan_attempts}) used",
        )
        return False
    state.feedback.append(note)
    state.plan = None
    state.phase = "plan"
    return True


# ---------------------------------------------------------------------------- end gate
def end_gate_closure(run: Run, pending: Sequence[Artifact]) -> list[Artifact]:
    """The orchestration messages in the `derived_from` closure of the artifacts under review
    (section 5), every path walked. Each bundle reference must be in it with its hash."""
    ids = closure(run.artifacts, [a.id for a in pending])
    found = [run.artifacts.get(i) for i in ids]
    for a in found:
        if not a.intact():
            raise GateViolation(f"has an altered artifact in its closure ({a.id})")
    inside = set(ids)
    for bundle in pending:
        if run.line.station(bundle.station_id).orchestrates is None:
            continue
        for aid, sha in bundle_refs(bundle.payload):
            if aid not in inside:
                raise GateViolation(f"references {aid[:80]}, which is not in its closure")
            if run.artifacts.get(aid).content_hash != sha:
                raise GateViolation(f"references {aid} with another hash")
    return found

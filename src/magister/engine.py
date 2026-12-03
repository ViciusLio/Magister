"""The domain-agnostic engine: runs lines, enforces gates, pulls the Andon, keeps the audit."""

from __future__ import annotations

import copy
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol

from . import telemetry
from .artifacts import CONSUMABLE, Artifact, ArtifactStatus, ArtifactStore
from .audit import AuditLog, AuditStore, MemoryAuditStore, canonical_json, sha256_hex
from .errors import (
    ArtifactIntegrityError,
    GateViolation,
    LineDefinitionError,
    LineStopped,
    MagisterError,
    PermissionDenied,
)
from .line import LineDef, StationDef, StationKind
from .llm import LLMAdapter, LLMResponse
from .principals import Permission, Principal, PrincipalKind

SYSTEM = Principal.system("magister")


class RunStatus(str, Enum):
    RUNNING = "running"
    AWAITING_GATE = "awaiting_gate"
    STOPPED = "stopped"  # Andon pulled
    COMPLETED = "completed"
    REJECTED = "rejected"  # a human ended the run at a gate
    FAILED = "failed"


TERMINAL = frozenset({RunStatus.COMPLETED, RunStatus.REJECTED, RunStatus.FAILED})


class Decision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    EDIT = "edit"


@dataclass
class AndonState:
    reason: str
    by: str
    automatic: bool


@dataclass
class GateRequest:
    id: str
    gate_id: str
    artifact_ids: list[str]
    content_sha256: dict[str, str] = field(default_factory=dict)


class LLMClient(Protocol):
    def complete(self, *, system: str, prompt: str) -> LLMResponse: ...


@dataclass
class StationContext:
    """Everything a handler may use. Inputs only ever contain approved or released data."""

    run_id: str
    station: StationDef
    principal: Principal
    initial: dict[str, Any]
    inputs: dict[str, dict[str, Any]]
    feedback: list[str]  # notes from humans who rejected earlier attempts
    attempt: int
    llm: LLMClient


Handler = Callable[[StationContext], Mapping[str, Any]]


@dataclass
class Run:
    id: str
    line: LineDef
    triggered_by: Principal
    initial: dict[str, Any]
    audit: AuditLog
    artifacts: ArtifactStore = field(default_factory=ArtifactStore)
    status: RunStatus = RunStatus.RUNNING
    cursor: int = 0
    cost_usd: float = 0.0
    budget_usd: float | None = None
    andon: AndonState | None = None
    resume_status: RunStatus | None = None
    pending_gate: GateRequest | None = None
    feedback: dict[str, list[str]] = field(default_factory=dict)
    attempts: dict[str, int] = field(default_factory=dict)  # per gate: rejections so far
    executions: dict[str, int] = field(default_factory=dict)  # per station: times executed
    gate_seq: int = 0
    end_reason: str | None = None
    line_fingerprint: str = ""
    handlers: dict[str, Handler] | None = field(default=None, repr=False)  # per-run override
    llm: LLMAdapter | None = field(default=None, repr=False)  # per-run override
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class _NoLLM:
    """Tools are deterministic code: they never get a model."""

    def complete(self, *, system: str, prompt: str) -> LLMResponse:
        raise MagisterError("tool stations cannot call a model; use an agent station")


class _MeteredLLM:
    """Wraps the adapter: checks the Andon, records every call, enforces the budget."""

    def __init__(self, engine: Engine, run: Run, station: StationDef) -> None:
        self._engine = engine
        self._run = run
        self._station = station

    def complete(self, *, system: str, prompt: str) -> LLMResponse:
        engine, run, st = self._engine, self._run, self._station
        if engine._stopped(run):
            raise LineStopped("the Andon is pulled")
        adapter = run.llm if run.llm is not None else engine._llm
        if adapter is None:
            raise MagisterError("this engine has no LLM adapter configured")
        if run.budget_usd is not None and run.cost_usd >= run.budget_usd:
            engine._auto_andon(
                run, "budget_exceeded", spent_usd=run.cost_usd, budget_usd=run.budget_usd
            )
            raise LineStopped("budget exhausted before the call")
        with telemetry.tracer.start_as_current_span(
            "magister.llm.call", attributes={"magister.station": st.id}
        ) as span:
            response = adapter.complete(system=system, prompt=prompt, station_id=st.id)
            span.set_attribute("gen_ai.system", response.provider)
            span.set_attribute("gen_ai.request.model", response.model)
            span.set_attribute("gen_ai.usage.input_tokens", response.tokens_in)
            span.set_attribute("gen_ai.usage.output_tokens", response.tokens_out)
        run.cost_usd = round(run.cost_usd + response.cost_usd, 8)
        run.audit.append(
            "llm.call",
            f"agent:{st.id}",
            station=st.id,
            provider=response.provider,
            model=response.model,
            model_version=response.model_version,
            prompt_sha256=sha256_hex({"system": system, "prompt": prompt}),
            response_sha256=sha256_hex(response.text),
            tokens_in=response.tokens_in,
            tokens_out=response.tokens_out,
            cost_usd=response.cost_usd,
            latency_ms=response.latency_ms,
        )
        attrs = {"station": st.id, "model": response.model}
        telemetry.llm_cost.add(response.cost_usd, attrs)
        telemetry.llm_tokens.add(response.tokens_in, {**attrs, "direction": "in"})
        telemetry.llm_tokens.add(response.tokens_out, {**attrs, "direction": "out"})
        if run.budget_usd is not None and run.cost_usd > run.budget_usd:
            engine._auto_andon(
                run, "budget_exceeded", spent_usd=run.cost_usd, budget_usd=run.budget_usd
            )
            raise LineStopped("budget exceeded")
        return response


class Engine:
    def __init__(
        self,
        handlers: Mapping[str, Handler],
        *,
        llm: LLMAdapter | None = None,
        audit_store: AuditStore | None = None,
        clock: Callable[[], datetime] = _utc_now,
        simulated: bool = False,
        directory: Mapping[str, Principal] | None = None,
        audit_key: bytes | None = None,
    ) -> None:
        self._directory = (
            {k.strip().casefold(): v for k, v in directory.items()} if directory else None
        )
        self._audit_key = audit_key
        self._handlers = dict(handlers)
        self._llm = llm
        self._store: AuditStore = audit_store if audit_store is not None else MemoryAuditStore()
        self._clock = clock
        self._simulated = simulated
        self._runs: list[Run] = []
        self._global_andon: AndonState | None = None

    def _authenticate(self, principal: Principal) -> None:
        """With a directory configured, only registered identities are accepted."""
        if self._directory is None or principal.kind is not PrincipalKind.HUMAN:
            return
        if self._directory.get(principal.id) != principal:
            raise PermissionDenied(f"{principal.id} is not a registered identity")

    # ------------------------------------------------------------------ start
    def start(
        self,
        line: LineDef,
        *,
        triggered_by: Principal,
        initial: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        handlers: Mapping[str, Handler] | None = None,
        llm: LLMAdapter | None = None,
        simulated: bool | None = None,
    ) -> Run:
        """Start a run. `handlers`, `llm` and `simulated` replace the engine's own for this run
        only, so one engine (one directory, one global Andon, one audit store) can host runs
        that each need their own workspace or stateful model adapter, and the audit chain of
        a simulated run is flagged as such even when the engine also hosts real ones."""
        if triggered_by.kind is PrincipalKind.AGENT:
            raise PermissionDenied("agents cannot start runs")
        self._authenticate(triggered_by)
        line = LineDef.from_dict(
            line.model_dump()
        )  # never trust an object that may have been altered
        run_handlers = dict(handlers) if handlers is not None else None
        available = run_handlers if run_handlers is not None else self._handlers
        missing = sorted(
            {s.handler for s in line.stations if s.handler and s.handler not in available}
        )
        if missing:
            raise LineDefinitionError(f"no handler registered for: {', '.join(missing)}")
        rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
        if self._store.records(rid):
            raise MagisterError(f"run id '{rid}' already exists")
        initial_data = copy.deepcopy(dict(initial or {}))
        audit = AuditLog(
            rid,
            self._store,
            clock=self._clock,
            simulated=self._simulated if simulated is None else simulated,
            key=self._audit_key,
        )
        run = Run(
            id=rid,
            line=line,
            triggered_by=triggered_by,
            initial=initial_data,
            audit=audit,
            budget_usd=line.budget_usd,
            line_fingerprint=line.fingerprint(),
            handlers=run_handlers,
            llm=llm,
        )
        audit.append(
            "run.started",
            triggered_by.id,
            line=line.name,
            line_version=str(line.version),
            line_sha256=line.fingerprint(),
            separation_of_duties=line.separation_of_duties,
            budget_usd=line.budget_usd,
            initial_sha256=sha256_hex(initial_data),
        )
        telemetry.runs_started.add(1, {"line": line.name})
        self._runs.append(run)
        return self.advance(run)

    # ---------------------------------------------------------------- advance
    def advance(self, run: Run) -> Run:
        """Execute stations until the run needs a human, stops, ends or fails."""
        with (
            run.lock,
            telemetry.tracer.start_as_current_span(
                "magister.run.advance",
                attributes={"magister.run_id": run.id, "magister.line": run.line.name},
            ),
        ):
            while run.status is RunStatus.RUNNING:
                if run.line.fingerprint() != run.line_fingerprint:
                    run.audit.append("line.tampered", "magister", expected=run.line_fingerprint)
                    self._finish(
                        run, RunStatus.FAILED, "the line definition changed during the run"
                    )
                    break
                if self._stopped(run):
                    self._halt(run)
                    break
                if run.cursor >= len(run.line.stations):
                    self._finish(run, RunStatus.COMPLETED, "all stations done")
                    break
                station = run.line.stations[run.cursor]
                if station.kind is StationKind.GATE:
                    self._open_gate(run, station)
                    break
                try:
                    self._execute(run, station)
                except LineStopped:
                    self._halt(run)
                    break
                except GateViolation as exc:  # includes ArtifactIntegrityError
                    run.audit.append(
                        "gate.violation", "magister", station=station.id, detail=str(exc)
                    )
                    self._finish(run, RunStatus.FAILED, f"gate violation at '{station.id}'")
                    break
                except Exception as exc:
                    run.audit.append(
                        "station.failed",
                        f"agent:{station.id}",
                        station=station.id,
                        error_type=type(exc).__name__,
                        error=str(exc)[:300],
                    )
                    self._finish(run, RunStatus.FAILED, f"station '{station.id}' failed")
                    break
                run.cursor += 1
        return run

    def _execute(self, run: Run, st: StationDef) -> None:
        actor = f"agent:{st.id}" if st.kind is not StationKind.TOOL else f"tool:{st.id}"
        attempt = run.executions.get(st.id, 0) + 1
        run.executions[st.id] = attempt
        with telemetry.tracer.start_as_current_span(
            f"magister.station {st.id}",
            attributes={
                "magister.run_id": run.id,
                "magister.station": st.id,
                "magister.station.kind": st.kind.value,
                "magister.attempt": attempt,
            },
        ):
            inputs, consumed = self._collect_inputs(run, st)
            run.audit.append(
                "station.started",
                actor,
                station=st.id,
                kind=st.kind.value,
                side_effect=st.side_effect.value,
                attempt=attempt,
                consumed=consumed,
            )
            ctx = StationContext(
                run_id=run.id,
                station=st,
                principal=Principal.agent(actor)
                if st.kind is not StationKind.TOOL
                else Principal.system(actor),
                initial=copy.deepcopy(run.initial),
                inputs=inputs,
                feedback=list(run.feedback.get(st.id, [])),
                attempt=attempt,
                llm=_NoLLM() if st.kind is StationKind.TOOL else _MeteredLLM(self, run, st),
            )
            assert st.handler is not None  # noqa: S101  (guaranteed by the line validator)
            handlers = run.handlers if run.handlers is not None else self._handlers
            outputs = handlers[st.handler](ctx)
            if self._stopped(run):  # a handler may have swallowed LineStopped; commit nothing
                raise LineStopped("the Andon was pulled while the station ran")
            if not outputs:
                raise MagisterError(f"station '{st.id}' produced no artifacts")
            gated = run.line.reviewing_gate(st.id) is not None
            produced: list[str] = []
            for name, payload in outputs.items():
                artifact = run.artifacts.add(
                    station_id=st.id,
                    name=name,
                    payload=payload,
                    status=ArtifactStatus.PROPOSED if gated else ArtifactStatus.RELEASED,
                    produced_by=actor,
                    derived_from=tuple(consumed),
                )
                produced.append(artifact.id)
                run.audit.append(
                    "artifact.proposed" if gated else "artifact.released",
                    actor,
                    artifact=artifact.id,
                    content_sha256=artifact.content_hash,
                    derived_from=consumed,
                    ai_generated=st.kind is not StationKind.TOOL,
                )
            run.audit.append("station.finished", actor, station=st.id, artifacts=produced)

    def _collect_inputs(
        self, run: Run, st: StationDef
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        inputs: dict[str, dict[str, Any]] = {}
        consumed: list[str] = []
        for sid in st.inputs:
            artifacts = run.artifacts.current(sid)
            if not artifacts:
                raise MagisterError(f"station '{st.id}' reads '{sid}', which produced nothing")
            for a in artifacts:
                if not a.intact():
                    raise ArtifactIntegrityError(f"{a.id} no longer matches its recorded hash")
                if a.status not in CONSUMABLE:
                    raise GateViolation(
                        f"'{st.id}' tried to read {a.id}, which is {a.status.value}, not approved"
                    )
                consumed.append(a.id)
            inputs[sid] = {a.name: a.payload for a in artifacts}
        return inputs, consumed

    # ------------------------------------------------------------------ gates
    def _open_gate(self, run: Run, gate: StationDef) -> None:
        pending: list[Artifact] = [
            a
            for sid in gate.reviews
            for a in run.artifacts.current(sid)
            if a.status is ArtifactStatus.PROPOSED
        ]
        if not pending:
            run.audit.append(
                "station.failed", "magister", station=gate.id, error="nothing to review"
            )
            self._finish(run, RunStatus.FAILED, f"gate '{gate.id}' had nothing to review")
            return
        if not all(a.intact() for a in pending):
            run.audit.append(
                "gate.violation", "magister", station=gate.id, detail="artifact altered"
            )
            self._finish(
                run, RunStatus.FAILED, f"an artifact under review at '{gate.id}' was altered"
            )
            return
        run.gate_seq += 1
        request = GateRequest(
            id=f"{run.id}:gate:{run.gate_seq}",
            gate_id=gate.id,
            artifact_ids=[a.id for a in pending],
            content_sha256={a.id: a.content_hash for a in pending},
        )
        run.pending_gate = request
        run.status = RunStatus.AWAITING_GATE
        run.audit.append(
            "gate.requested",
            "magister",
            gate=gate.id,
            request=request.id,
            artifacts=request.artifact_ids,
            content_sha256=request.content_sha256,
        )

    def decide(
        self,
        run: Run,
        request_id: str,
        *,
        principal: Principal,
        decision: Decision | str,
        note: str = "",
        replacements: Mapping[str, Any] | None = None,
        seen_sha256: Mapping[str, str] | None = None,
    ) -> Run:
        """A human decides at a gate. Agents and unauthorised humans are refused and logged.

        `seen_sha256` lets a UI bind the decision to the exact content the human looked at.
        An edit does not approve: the edited artifact returns to the gate for a second person.
        """
        try:
            decision = Decision(decision)
        except ValueError as exc:
            raise MagisterError(f"unknown decision {decision!r}") from exc
        with run.lock:
            self._authenticate(principal)
            request = run.pending_gate
            if request is None or request.id != request_id:
                raise MagisterError(f"no pending gate request '{request_id}' on run {run.id}")

            reason = None
            if principal.kind is not PrincipalKind.HUMAN:
                reason = "only humans can decide gates"
            elif not principal.has(Permission.DECIDE_GATE):
                reason = "role does not allow deciding gates"
            elif run.line.separation_of_duties and principal.id == run.triggered_by.id:
                reason = "separation of duties: the person who started the run cannot approve it"
            elif any(run.artifacts.get(a).edited_by == principal.id for a in request.artifact_ids):
                reason = "the person who edited an artifact cannot approve their own edit"
            if reason:
                run.audit.append(
                    "gate.decision_denied", principal.id, gate=request.gate_id, reason=reason
                )
                raise PermissionDenied(reason)
            if run.status is RunStatus.STOPPED or self._stopped(run):
                raise LineStopped("the Andon is pulled: gates cannot be decided")
            if run.status is not RunStatus.AWAITING_GATE:
                raise MagisterError(f"run {run.id} is not waiting at a gate")

            # Validate everything first; nothing is changed until all checks pass.
            if decision is Decision.REJECT and not note.strip():
                raise MagisterError("a rejection needs a note explaining why")
            edits = dict(replacements or {})
            if decision is Decision.EDIT:
                if not edits or not set(edits) <= set(request.artifact_ids):
                    raise MagisterError("an edit needs replacements keyed by ids under review")
                for value in edits.values():
                    canonical_json(value)  # raises TypeError on non-JSON replacements
            elif edits:
                raise MagisterError("replacements are only allowed with the edit decision")
            for aid in request.artifact_ids:
                if not run.artifacts.get(aid).intact():
                    raise ArtifactIntegrityError(f"{aid} was altered while under review")
            if seen_sha256 is not None and dict(seen_sha256) != request.content_sha256:
                raise MagisterError("the content changed since the human looked at it")

            resulting: list[str] = []
            for aid in request.artifact_ids:
                artifact = run.artifacts.get(aid)
                if decision is Decision.REJECT:
                    artifact.status = ArtifactStatus.REJECTED
                    artifact.decided_by, artifact.note = principal.id, note
                elif aid in edits:
                    artifact.status = ArtifactStatus.SUPERSEDED
                    artifact.decided_by, artifact.note = principal.id, note
                    new = run.artifacts.add(
                        station_id=artifact.station_id,
                        name=artifact.name,
                        payload=edits[aid],
                        status=ArtifactStatus.PROPOSED,  # a second person must approve it
                        produced_by=principal.id,
                        derived_from=(aid,),
                        edited_by=principal.id,
                    )
                    resulting.append(new.id)
                    run.audit.append(
                        "artifact.edited",
                        principal.id,
                        artifact=new.id,
                        replaces=aid,
                        content_sha256=new.content_hash,
                    )
                else:
                    artifact.status = ArtifactStatus.APPROVED
                    artifact.decided_by, artifact.note = principal.id, note
                    resulting.append(aid)
            run.audit.append(
                "gate.decided",
                principal.id,
                gate=request.gate_id,
                request=request.id,
                decision=decision.value,
                artifacts=request.artifact_ids,
                content_sha256=request.content_sha256,
                resulting=resulting,
                note=note,
            )
            telemetry.gate_decisions.add(1, {"gate": request.gate_id, "decision": decision.value})

            run.pending_gate = None
            run.status = RunStatus.RUNNING
            if decision is Decision.REJECT:
                gate = run.line.station(request.gate_id)
                run.attempts[gate.id] = run.attempts.get(gate.id, 0) + 1
                if gate.on_reject == "end" or run.attempts[gate.id] > gate.max_retries:
                    self._finish(run, RunStatus.REJECTED, f"rejected at gate '{gate.id}'")
                    return run
                run.feedback.setdefault(gate.on_reject, []).append(note)
                run.cursor = run.line.index_of(gate.on_reject)
            elif decision is Decision.APPROVE:
                run.cursor += 1
            # EDIT: the cursor stays on the gate, which reopens for the edited artifacts.
            return self.advance(run)

    # ------------------------------------------------------------------ Andon
    @property
    def global_andon(self) -> AndonState | None:
        """The line-wide Andon, if one is pulled (a copy: changing it changes nothing)."""
        andon = self._global_andon
        return None if andon is None else AndonState(andon.reason, andon.by, andon.automatic)

    def _stopped(self, run: Run) -> bool:
        return run.andon is not None or self._global_andon is not None

    def _halt(self, run: Run) -> None:
        if run.status in TERMINAL or run.status is RunStatus.STOPPED:
            return
        run.resume_status = run.status
        run.status = RunStatus.STOPPED
        reason = run.andon or self._global_andon
        run.audit.append("run.halted", "magister", reason=reason.reason if reason else "andon")

    def _auto_andon(self, run: Run, reason: str, **details: Any) -> None:
        run.andon = AndonState(reason=reason, by=SYSTEM.id, automatic=True)
        run.audit.append(
            "andon.pulled", SYSTEM.id, scope="run", automatic=True, reason=reason, **details
        )
        telemetry.andon_pulled.add(1, {"automatic": True, "reason": reason})

    def _require_andon(
        self, runs: list[Run], principal: Principal, permission: Permission, scope: str
    ) -> None:
        """Refuse and record the refusal in every affected live run, like gate decisions."""
        if principal.has(permission):
            return
        for run in runs:
            if run.status not in TERMINAL:
                run.audit.append(
                    "andon.denied",
                    principal.id,
                    action=permission.value,
                    scope=scope,
                    reason="role does not allow this Andon action",
                )
        principal.require(permission)  # raises PermissionDenied

    def pull_andon(self, run: Run, principal: Principal, reason: str) -> Run:
        """Stop one run (managers and architects). Takes effect at the next check at the latest."""
        self._authenticate(principal)
        self._require_andon([run], principal, Permission.PULL_ANDON, "run")
        if run.status in TERMINAL:
            raise MagisterError("the run has already ended")
        run.andon = AndonState(reason=reason, by=principal.id, automatic=False)
        run.audit.append("andon.pulled", principal.id, scope="run", automatic=False, reason=reason)
        telemetry.andon_pulled.add(1, {"automatic": False, "reason": reason})
        self._halt_if_idle(run)
        return run

    def release_andon(
        self,
        run: Run,
        principal: Principal,
        reason: str,
        *,
        extra_budget_usd: float | None = None,
    ) -> Run:
        """Resume a stopped run. Needs a human; a budget stop needs extra budget to move on."""
        self._authenticate(principal)
        self._require_andon([run], principal, Permission.RELEASE_ANDON, "run")
        with run.lock:
            if run.andon is None:
                raise MagisterError("this run has no Andon pulled")
            if run.andon.reason == "budget_exceeded" and not extra_budget_usd:
                raise MagisterError("a budget stop can only be released with extra_budget_usd")
            if extra_budget_usd is not None:
                if extra_budget_usd <= 0:
                    raise MagisterError("extra budget must be positive")
                run.budget_usd = max(run.budget_usd or 0.0, run.cost_usd) + extra_budget_usd
            run.audit.append(
                "andon.released",
                principal.id,
                reason=reason,
                extra_budget_usd=extra_budget_usd,
                budget_usd=run.budget_usd,
            )
            run.andon = None
            return self._resume(run)

    def pull_global_andon(self, principal: Principal, reason: str) -> None:
        self._authenticate(principal)
        self._require_andon(self._runs, principal, Permission.PULL_ANDON, "global")
        self._global_andon = AndonState(reason=reason, by=principal.id, automatic=False)
        for run in self._runs:
            if run.status not in TERMINAL:
                run.audit.append(
                    "andon.pulled", principal.id, scope="global", automatic=False, reason=reason
                )
                self._halt_if_idle(run)
        telemetry.andon_pulled.add(1, {"automatic": False, "reason": reason})

    def release_global_andon(self, principal: Principal, reason: str) -> None:
        self._authenticate(principal)
        self._require_andon(self._runs, principal, Permission.RELEASE_ANDON, "global")
        self._global_andon = None
        for run in self._runs:
            with run.lock:
                if run.status is RunStatus.STOPPED and run.andon is None:
                    run.audit.append("andon.released", principal.id, scope="global", reason=reason)
                    self._resume(run)

    def _halt_if_idle(self, run: Run) -> None:
        """Halt now unless a station is executing; that one halts at its next check."""
        if run.lock.acquire(blocking=False):
            try:
                self._halt(run)
            finally:
                run.lock.release()

    def _resume(self, run: Run) -> Run:
        if run.andon is not None or self._global_andon is not None:
            return run
        if run.status is RunStatus.STOPPED:
            run.status = run.resume_status or RunStatus.RUNNING
            run.resume_status = None
        return self.advance(run) if run.status is RunStatus.RUNNING else run

    # --------------------------------------------------------------- finishing
    def _finish(self, run: Run, status: RunStatus, reason: str) -> None:
        run.status = status
        run.end_reason = reason
        run.audit.append(
            "run.completed" if status is RunStatus.COMPLETED else "run.ended",
            "magister",
            status=status.value,
            reason=reason,
            cost_usd=run.cost_usd,
            artifacts=sorted(a.id for a in run.artifacts.all()),
        )
        telemetry.runs_ended.add(1, {"line": run.line.name, "status": status.value})

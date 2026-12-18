"""The domain-agnostic engine: runs lines, enforces gates, pulls the Andon, keeps the audit."""

from __future__ import annotations

import contextvars
import copy
import dataclasses
import json
import logging
import math
import queue
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Protocol, TypeVar, cast

from . import evaluation as _evaluation
from . import telemetry
from .artifacts import CONSUMABLE, Artifact, ArtifactStatus, ArtifactStore
from .audit import (
    SIMULATED_PROVIDER,
    AuditLog,
    AuditStore,
    MemoryAuditStore,
    canonical_json,
    sha256_hex,
)
from .errors import (
    ArtifactIntegrityError,
    AuditIntegrityError,
    GateViolation,
    LineDefinitionError,
    LineStopped,
    MagisterError,
    ModelBudgetExceeded,
    ModelCallError,
    PermissionDenied,
    UnboundedSpendError,
)
from .line import AI_KINDS, LineDef, StationDef, StationKind
from .llm import BudgetAware, LLMAdapter, LLMResponse, ModelRouting
from .orchestration import MasterView, OrchestrationState, TaskState, TaskView
from .principals import Permission, Principal, PrincipalKind
from .state import RunStateStore, state_mac

log = logging.getLogger("magister.engine")
_LINE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,79}")  # recorded in run.start_denied
SYSTEM = Principal.system("magister")
CONTROL_LINE = "magister.control"  # `line` of the engine's own chain (see Engine.control_log)
INITIAL_KEY = "@initial"  # seen_context_sha256 key for the run's initial data (ADR 0009)
CONTROL_CHAIN_KEY = "control_chain"  # run-state store value: id of the control chain (ADR 0013)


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
    # ADR 0027, decision 7: the automatic evaluation of the reviewed stations (every attempt
    # and verdict) and the hashes a decision must bind (`seen_evaluation_sha256`). Empty for a
    # gate whose stations have no `evaluate`.
    evaluation: list[dict[str, Any]] = field(default_factory=list)
    evaluation_sha256: dict[str, str] = field(default_factory=dict)
    # ADR 0025, section 5: the orchestration messages in the derived_from closure of the
    # bundle under review (an end gate after a master); also in `artifact_ids`.
    closure: list[str] = field(default_factory=list)


@dataclass
class _DenialWindow:
    opened: datetime
    repeats: int = 0  # identical refusals seen since `opened` and not written
    log: AuditLog | None = field(default=None, repr=False, compare=False)


class LLMClient(Protocol):
    """What a handler sees. `purpose` labels an extra call in the audit (e.g. "json_repair")."""

    def complete(self, *, system: str, prompt: str, purpose: str | None = None) -> LLMResponse: ...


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
    # ADR 0027: on an automatic retry, what the station's evaluator found in the attempt
    # before (machine notes, data like any input; never mixed into the human `feedback`).
    evaluation: _evaluation.EvaluationView | None = None
    # ADR 0025: artifacts given by id. A worker's attachments (and nothing else of the run);
    # for a station after an end gate, the worker artifacts the approved bundle references.
    attachments: dict[str, Any] = field(default_factory=dict)
    task: TaskView | None = None  # a worker (or the supervisor): its task
    orchestration: MasterView | None = None  # a master: what the engine shows it


Handler = Callable[[StationContext], Mapping[str, Any]]
# What a run's handler table holds: station handlers and, for an `evaluate:` block (ADR 0027),
# check handlers, which take an `EvaluationContext` and return problems.
AnyHandler = Handler | _evaluation.CheckHandler
_H = TypeVar("_H", bound=AnyHandler)


@dataclass(frozen=True)
class RestoredRun:
    """What a host gets to re-bind a run after a restart (ADR 0013)."""

    run_id: str
    line: LineDef
    host_data: dict[str, Any]
    model_simulated: bool


@dataclass(frozen=True)
class RunBinding:
    """Handlers and model adapter a host gives back for a restored run."""

    handlers: Mapping[str, AnyHandler]
    llm: LLMAdapter | None


Rebind = Callable[[RestoredRun], RunBinding]


@dataclass
class RestoreReport:
    """What `Engine.restore` did: runs restored, runs ended (id -> reason)."""

    restored: list[str] = field(default_factory=list)
    ended: dict[str, str] = field(default_factory=dict)
    global_andon: bool = False


@dataclass
class ParallelState:
    """Where a run is inside a parallel step (ADR 0016), saved with its state (ADR 0013).

    `finished`: members done (their artifacts are in the run); a released Andon runs only the
    others. `executing`: members this execution of the step runs; a restore that finds any
    record of one of them after the saved position knows it was interrupted and never runs it
    again. `not_started`: members the last execution never started (queued behind
    `max_parallel` when it stopped). `shares_usd`: each executing AI member's reserved share
    of the run budget, for a real model (section 3)."""

    group: str
    finished: list[str] = field(default_factory=list)
    executing: list[str] = field(default_factory=list)
    not_started: list[str] = field(default_factory=list)
    shares_usd: dict[str, float] = field(default_factory=dict)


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
    handlers: dict[str, AnyHandler] | None = field(default=None, repr=False)  # per-run override
    llm: LLMAdapter | None = field(default=None, repr=False)  # per-run override
    # Provenance (ADR 0008), fixed at start: the model follows the adapter, the people are
    # declared by the caller. The record flag `simulated` is true only when both are.
    model_simulated: bool = False
    people_simulated: bool = False
    # Started on a server in demo mode (`magister serve --demo`): a demonstration, never
    # evidence of separation of duties (the Architect's decision of 2026-12-17, ADR 0020).
    demo: bool = False
    # Gate decisions a demo server took for a simulated person (ADR 0020, 2026-12-17)
    simulated_decisions: int = 0
    # What the host needs to re-bind the run after a restart (ADR 0013): JSON, never secrets.
    host_data: dict[str, Any] = field(default_factory=dict)
    # ADR 0016: the unused shares of the parallel step's AI members (0 outside a step).
    reserved_usd: float = 0.0
    # ADR 0016: the parallel step the run is in (running, or stopped inside it), else None.
    parallel: ParallelState | None = None
    # ADR 0016, question 9: per AI station, its per-call bound and calls per execution, as the
    # host computed them from the pack's LineSpec (None: not given; a simulated run).
    station_bounds: dict[str, dict[str, Any]] | None = None
    # ADR 0027: per evaluated station, its automatic evaluation loop (open while it runs).
    evaluations: dict[str, _evaluation._Loop] = field(default_factory=dict)
    # ADR 0025: per master station, its orchestration (kept after the bundle, for the end gate).
    orchestrations: dict[str, OrchestrationState] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)
    # Shared run state that parallel branches touch (cost, reservations, artifacts, executions)
    # changes under this lock; `lock` stays with the thread that advances the run (ADR 0016).
    commit: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def declares_simulated(adapter: object) -> bool:
    """An adapter that costs nothing real says so with `simulated = True` (the simulator)."""
    return getattr(adapter, "simulated", False) is True


# Largest provider cap or worst case the engine accepts as a real bound (1 billion USD).
MAX_BOUND_USD = 1e9


def _usd(value: object) -> float | None:
    """A finite, non-negative amount up to MAX_BOUND_USD, or None if it is anything else
    (bool, NaN, infinity, a string, a negative or absurd number)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > MAX_BOUND_USD:
        return None
    return number


def _flag(name: str, value: object) -> bool | None:
    if value is not None and not isinstance(value, bool):
        raise TypeError(f"{name} must be True or False, not {type(value).__name__}")
    return value


def _people(simulated: object, people_simulated: object) -> bool | None:
    """Resolve the people fact from the old keyword and the new one (ADR 0008)."""
    old, new = _flag("simulated", simulated), _flag("people_simulated", people_simulated)
    if old is not None and new is not None and old != new:
        raise ValueError("simulated and people_simulated disagree; pass only people_simulated")
    return new if new is not None else old


class _NoLLM:
    """Tools are deterministic code: they never get a model."""

    def complete(self, *, system: str, prompt: str, purpose: str | None = None) -> LLMResponse:
        raise MagisterError("tool stations cannot call a model; use an agent station")


class _MeteredLLM:
    """Wraps the adapter: checks the Andon, records every call, enforces the budget.

    A call of a sequential station must fit in what the run budget leaves. A call of a branch
    of a parallel step (ADR 0016, section 3) must fit in its own member's remaining share,
    reserved for it at step admission, and is told that share as its `max_cost_usd`: branches
    never compete for the same money, so nothing is counted twice and nothing can be
    overspent by two calls at once. Every charge (a call, a failed call that was billed) is
    taken from the share in the same critical section that adds it to the run's cost."""

    def __init__(
        self,
        engine: Engine,
        run: Run,
        station: StationDef,
        branch: _Branch | None = None,
        worker: dict[str, Any] | None = None,
    ) -> None:
        self._engine = engine
        self._run = run
        self._station = station
        self._branch = branch
        # ADR 0025: a worker (or the supervisor) of master `station`: {kind, task, round}. Its
        # calls are routed by kind, keyed `<master>.<kind>` for the adapter (the simulator's
        # script), recorded with `worker` and its own principal.
        self._worker = worker
        if worker is None:
            self._key, self._actor, self._extra = station.id, f"agent:{station.id}", {}
        else:
            self._key = f"{station.id}.{worker['kind']}"
            self._actor = f"agent:{station.id}/{worker['kind']}/{worker['task']}"
            self._extra = {"worker": dict(worker)}

    def _route(self, adapter: LLMAdapter) -> LLMAdapter:
        if self._worker is None:
            return station_adapter(adapter, self._run.line, self._station.id)
        return kind_adapter(adapter, self._run.line, self._station.id, self._worker["kind"])

    def complete(self, *, system: str, prompt: str, purpose: str | None = None) -> LLMResponse:
        engine, run = self._engine, self._run
        if self._branch is not None:
            self._branch.checkpoint()  # a turn in a rehearsal; stops a cancelled branch
        if engine._stopped(run):
            raise LineStopped("the Andon is pulled")
        adapter = run.llm if run.llm is not None else engine._llm
        if adapter is None:
            raise MagisterError("this engine has no LLM adapter configured")
        adapter = self._route(adapter)
        if run.model_simulated and not declares_simulated(adapter):
            # the run was recorded with a simulated model: a real one may not be swapped in
            raise MagisterError(
                "this run was started with a simulated model; its adapter is no longer one"
            )
        bounded = isinstance(adapter, BudgetAware)
        if not bounded and not declares_simulated(adapter):
            # fail closed (also refused at start): a real adapter must bound its cost
            raise MagisterError(
                f"model adapter '{getattr(adapter, 'provider', '?')}' cannot bound the cost of a "
                "call: implement BudgetAware (or declare simulated = True for a free simulator)"
            )
        left = self._check_budget(adapter, system, prompt)
        response = self._call(adapter, system, prompt, left)  # a billed failure is charged
        with run.commit:
            self._charge(response.cost_usd)
            try:
                self._append_call(response, system, prompt, purpose)
            except Exception:
                # The call was billed: it must not vanish. The station fails and its
                # `station.failed` record carries the charge (review 2026-12-04, item 1).
                raise ModelCallError(
                    "the audit record of a billed model call could not be written",
                    charged_usd=response.cost_usd,
                ) from None
            over = run.budget_usd is not None and run.cost_usd > run.budget_usd
            if over and run.andon is None:
                engine._auto_andon(
                    run, "budget_exceeded", spent_usd=run.cost_usd, budget_usd=run.budget_usd
                )
        attrs = {"station": self._key, "model": response.model}
        telemetry.llm_cost.add(response.cost_usd, attrs)
        telemetry.llm_tokens.add(response.tokens_in, {**attrs, "direction": "in"})
        telemetry.llm_tokens.add(response.tokens_out, {**attrs, "direction": "out"})
        if over:
            raise LineStopped("budget exceeded")
        return response

    def _call(
        self, adapter: LLMAdapter, system: str, prompt: str, left: float | None
    ) -> LLMResponse:
        """Send the call (no lock held) and check the answer's provenance."""
        engine, run, st = self._engine, self._run, self._station
        with telemetry.tracer.start_as_current_span(
            "magister.llm.call",
            attributes={"magister.station": st.id},
            record_exception=False,  # exception texts may quote model output: never in spans
            set_status_on_exception=False,
        ) as span:
            try:
                if isinstance(adapter, BudgetAware):
                    response = adapter.complete_bounded(
                        system=system, prompt=prompt, station_id=self._key, max_cost_usd=left
                    )
                else:
                    response = adapter.complete(system=system, prompt=prompt, station_id=self._key)
            except ModelCallError as exc:
                span.set_attribute("error.type", type(exc).__name__)
                self._record_failed_call(adapter, exc)
                if isinstance(exc, ModelBudgetExceeded):
                    with run.commit:
                        if run.andon is None:
                            engine._auto_andon(
                                run,
                                "provider_budget_exceeded",
                                provider=_clean(str(getattr(adapter, "provider", "unknown")), 60),
                            )
                    raise LineStopped("the provider's budget cap would be exceeded") from None
                raise
            if (response.provider == SIMULATED_PROVIDER) != declares_simulated(adapter):
                # The record must not disagree with the run's provenance: a real adapter may not
                # answer as `simulated`, and a "simulated" adapter must answer as `simulated`.
                disguised = ModelCallError(
                    "the model adapter's answer contradicts whether it is simulated (provider "
                    f"{_clean(response.provider, 60)!r})",
                    charged_usd=response.cost_usd if _usd(response.cost_usd) is not None else 0.0,
                )
                self._record_failed_call(adapter, disguised)
                raise disguised
            response = _clean_response(response)
            span.set_attribute("gen_ai.system", response.provider)
            span.set_attribute("gen_ai.request.model", response.model)
            span.set_attribute("gen_ai.usage.input_tokens", response.tokens_in)
            span.set_attribute("gen_ai.usage.output_tokens", response.tokens_out)
        return response

    def _charge(self, amount: float) -> None:
        """Add a charge to the run's cost and take it from the branch's share (call under
        `run.commit`). A share can go negative when a provider charges more than its own
        estimate (ADR 0007); its next call is then refused."""
        run = self._run
        run.cost_usd = round(run.cost_usd + amount, 8)
        branch = self._branch
        if branch is not None and branch.share is not None:
            before = max(branch.share_left, 0.0)
            branch.charged = round(branch.charged + amount, 8)
            used = before - max(branch.share_left, 0.0)
            run.reserved_usd = max(round(run.reserved_usd - used, 8), 0.0)

    def _append_call(
        self, response: LLMResponse, system: str, prompt: str, purpose: str | None
    ) -> None:
        run, st = self._run, self._station
        run.audit.append(
            "llm.call",
            self._actor,
            station=st.id,
            provider=response.provider,
            model=response.model,
            model_version=response.model_version,
            prompt_sha256=sha256_hex({"system": _utf8(system), "prompt": _utf8(prompt)}),
            response_sha256=sha256_hex(response.text),
            tokens_in=response.tokens_in,
            tokens_out=response.tokens_out,
            cost_usd=response.cost_usd,
            latency_ms=response.latency_ms,
            **self._optional_fields(response, purpose),
            **self._extra,
        )

    def _check_budget(self, adapter: LLMAdapter, system: str, prompt: str) -> float | None:
        """Stop before the call if its worst case does not fit: in what the run budget leaves
        (a sequential station), in the member's remaining share (a branch of a parallel step,
        ADR 0016), or in the provider's own cap (ADR 0007). Returns what the call may cost at
        most, for `max_cost_usd` (None: no run budget)."""
        engine, run, branch = self._engine, self._run, self._branch
        estimate = 0.0
        provider_left: float | None = None
        if isinstance(adapter, BudgetAware):
            raw_estimate = adapter.estimate_max_cost_usd(system=system, prompt=prompt)
            checked = _usd(raw_estimate)
            if checked is None:
                raise MagisterError("the model adapter gave no valid worst-case cost for the call")
            estimate = checked
            raw_left = adapter.remaining_budget_usd()
            if raw_left is not None:
                if _spent_cap(raw_left):
                    raw_left = 0.0  # a spent cap
                provider_left = _usd(raw_left)
                if provider_left is None:
                    raise MagisterError("the model adapter reported an invalid provider cap")
        with run.commit:
            if run.andon is not None:
                # another branch of this run pulled it meanwhile: one record, not two
                raise LineStopped("the Andon is pulled")
            left: float | None
            if branch is not None and branch.share is not None:
                share_left = branch.share_left
                if estimate > share_left:
                    engine._auto_andon(
                        run,
                        "budget_exceeded",
                        spent_usd=run.cost_usd,
                        budget_usd=run.budget_usd,
                        next_call_max_usd=round(estimate, 8),
                        share_left_usd=round(share_left, 8),
                        station=branch.station.id,
                        **({"task": branch.task.id} if branch.task is not None else {}),
                    )
                    raise LineStopped("the call does not fit in the member's share")
                left = max(share_left, 0.0)
            else:
                reserved = run.reserved_usd
                if run.budget_usd is not None and (
                    run.cost_usd >= run.budget_usd
                    or (estimate > 0 and run.cost_usd + reserved + estimate > run.budget_usd)
                ):
                    details: dict[str, Any] = {
                        "spent_usd": run.cost_usd,
                        "budget_usd": run.budget_usd,
                    }
                    if estimate > 0:
                        details["next_call_max_usd"] = round(estimate, 8)
                    engine._auto_andon(run, "budget_exceeded", **details)
                    raise LineStopped("budget exhausted before the call")
                left = (
                    None
                    if run.budget_usd is None
                    else max(run.budget_usd - run.cost_usd - reserved, 0.0)
                )
            if provider_left is not None and (provider_left <= 0 or estimate > provider_left):
                engine._auto_andon(
                    run,
                    "provider_budget_exceeded",
                    provider=str(getattr(adapter, "provider", "unknown")),
                    provider_remaining_usd=round(max(provider_left, 0.0), 8),
                    next_call_max_usd=round(estimate, 8),
                )
                raise LineStopped("the provider's budget cap would be exceeded")
        return left

    def _record_failed_call(self, adapter: LLMAdapter, exc: ModelCallError) -> None:
        """A failed call the provider may have billed: charge the run and record it."""
        run, st = self._run, self._station
        charged = exc.charged_usd if math.isfinite(exc.charged_usd) else 0.0
        if charged <= 0:
            return
        telemetry.llm_cost.add(charged, {"station": self._key, "model": "unknown"})
        with run.commit:
            self._charge(charged)
            try:
                run.audit.append(
                    "llm.call_failed",
                    self._actor,
                    station=st.id,
                    provider=_recorded_provider(adapter),
                    error_type=type(exc).__name__,
                    error=_clean(str(exc), 300),
                    charged_usd=charged,
                    **self._extra,
                )
            except Exception:
                # The original error goes on; `station.failed` (retried) carries `charged_usd`
                # and the closing record the run's cost, so the charge is not lost.
                log.error("could not write llm.call_failed for run %s", run.id)

    @staticmethod
    def _optional_fields(response: LLMResponse, purpose: str | None) -> dict[str, Any]:
        """Fields written only when they carry information, so simulated chains are unchanged."""
        extra: dict[str, Any] = {}
        if response.cost_basis != "priced":
            extra["cost_basis"] = response.cost_basis
            extra["cost_known"] = False
        if not response.usage_reported:
            extra["usage_reported"] = False
        if response.estimate_exceeded:
            extra["estimate_exceeded"] = True
        if purpose is not None:
            extra["purpose"] = _clean(str(purpose), 40)
        return extra


def _recorded_provider(adapter: object) -> str:
    """The adapter's provider name for the audit; never `simulated` for a real adapter."""
    name = _clean(str(getattr(adapter, "provider", "unknown")), 60)
    if name == SIMULATED_PROVIDER and not declares_simulated(adapter):
        return "unknown"
    return name


def _clean(text: str, limit: int) -> str:
    """Printable text only (no control, bidi or lone surrogate characters), shortened.
    Printable text is returned unchanged, so existing records keep their exact bytes."""
    out = "".join(
        ch if ch.isprintable() and not 0xD800 <= ord(ch) <= 0xDFFF else "?" for ch in text
    )
    return out[:limit]


def _utf8(text: str) -> str:
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:  # lone surrogates from a hostile answer
        return text.encode("utf-8", "replace").decode("utf-8")


def _clean_response(response: LLMResponse) -> LLMResponse:
    """Make an adapter's strings safe to hash and record, so a billed call always leaves its
    `llm.call` record. Already-clean responses are returned unchanged."""
    fields = {
        "text": _utf8(response.text),
        "provider": _clean(response.provider, 120),
        "model": _clean(response.model, 200),
        "model_version": _clean(response.model_version, 200),
    }
    if all(getattr(response, k) == v for k, v in fields.items()):
        return response
    return dataclasses.replace(
        response,
        text=fields["text"],
        provider=fields["provider"],
        model=fields["model"],
        model_version=fields["model_version"],
    )


def station_adapter(adapter: LLMAdapter, line: LineDef, station_id: str) -> LLMAdapter:
    """The adapter an AI station calls (ADR 0023). A station (or line) that names no model
    or token limit uses `adapter` itself, exactly as before. One that does gets the router's
    adapter for that choice; a real adapter that cannot route is refused, so a line never
    runs silently on another model than the one it names (a simulator may ignore it)."""
    model, max_tokens = line.station_model(station_id)
    if model is None and max_tokens is None:
        return adapter
    if isinstance(adapter, ModelRouting):
        routed = adapter.routed(model=model, max_tokens=max_tokens)
        if routed is None:
            raise MagisterError(f"the model router gave no adapter for station '{station_id}'")
        return routed
    if declares_simulated(adapter):
        return adapter
    raise MagisterError(
        f"station '{station_id}' names a model or max_tokens, and model adapter "
        f"'{_clean(str(getattr(adapter, 'provider', '?')), 60)}' cannot route per station: "
        "give the run a model router (ModelRegistry.router)"
    )


def kind_adapter(adapter: LLMAdapter, line: LineDef, station_id: str, kind: str) -> LLMAdapter:
    """The adapter a worker kind of master `station_id` calls (ADR 0025, rule 8: routing is
    kind-aware): routed like an AI station, by the kind's own model, else the line's."""
    model, max_tokens = line.kind_model(station_id, kind)
    if model is None and max_tokens is None:
        return adapter
    if isinstance(adapter, ModelRouting):
        routed = adapter.routed(model=model, max_tokens=max_tokens)
        if routed is None:
            raise MagisterError(f"the model router gave no adapter for '{station_id}.{kind}'")
        return routed
    if declares_simulated(adapter):
        return adapter
    raise MagisterError(
        f"worker kind '{station_id}.{kind}' names a model or max_tokens, and model adapter "
        f"'{_clean(str(getattr(adapter, 'provider', '?')), 60)}' cannot route per station: "
        "give the run a model router (ModelRegistry.router)"
    )


def _routing_entry(routed: LLMAdapter, ref: str | None, max_tokens: int | None) -> dict[str, Any]:
    limit = getattr(routed, "max_tokens", None)
    return {
        "model_ref": ref,
        "max_tokens": limit if isinstance(limit, int) else max_tokens,
        "provider": _recorded_provider(routed),
        "model": _clean(str(getattr(routed, "model", "") or ""), 200) or None,
    }


def model_routing_table(adapter: LLMAdapter | None, line: LineDef) -> dict[str, dict[str, Any]]:
    """What each AI station that names a model or max_tokens resolved to at start (ADR 0023):
    the line's choice and the provider, model and output limit that will serve it, so a chain
    says what `small` meant that day without the models file. Empty (and not written) when no
    station names one, so chains of lines without the fields keep their bytes."""
    table: dict[str, dict[str, Any]] = {}
    if adapter is None:
        return table
    for st in line.stations:
        if st.kind not in AI_KINDS:
            continue
        ref, max_tokens = line.station_model(st.id)
        if ref is None and max_tokens is None:
            continue
        table[st.id] = _routing_entry(station_adapter(adapter, line, st.id), ref, max_tokens)
    for sid, kind in line.ai_kinds():  # ADR 0025: worker kinds, keyed `<master>.<kind>`
        ref, max_tokens = line.kind_model(sid, kind)
        if ref is None and max_tokens is None:
            continue
        table[f"{sid}.{kind}"] = _routing_entry(
            kind_adapter(adapter, line, sid, kind), ref, max_tokens
        )
    return table


def _require_spend_bound(adapter: LLMAdapter | None, line: LineDef) -> None:
    """Fail closed at start: a real model must have a bound on what a run can spend."""
    name = _clean(str(getattr(adapter, "provider", "unknown")), 60)
    if name == SIMULATED_PROVIDER:
        raise UnboundedSpendError(
            "refused: a model adapter that is not simulated may not call itself 'simulated'"
        )
    if not isinstance(adapter, BudgetAware):
        raise UnboundedSpendError(
            f"refused: model adapter '{name}' is not simulated and cannot bound the cost of a "
            "call (it does not implement BudgetAware), so no budget could stop it in time"
        )
    try:
        raw = adapter.remaining_budget_usd()
    except Exception as exc:
        raise UnboundedSpendError(
            f"refused: model adapter '{name}' could not report its provider cap"
        ) from exc
    if raw is not None and _usd(raw) is None and not _spent_cap(raw):
        raise UnboundedSpendError(
            f"refused: model adapter '{name}' reported an invalid provider cap (it must be a "
            f"finite number of USD up to {MAX_BOUND_USD:.0e})"
        )
    if line.budget_usd is None and raw is None:
        raise UnboundedSpendError(
            f"refused: a run with the real model '{name}' needs a bound on spend, and there is "
            f"none: set budget_usd on line '{line.name}' or a budget_usd cap for the provider in "
            "the models config"
        )


def _spent_cap(value: object) -> bool:
    """A finite negative cap: the provider budget is already spent (a valid, stopping bound)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value < 0
    )


# ----------------------------------------------------------------- parallel steps (ADR 0016)
PARALLEL_SAFE_ATTR = "magister_parallel_safe"


def parallel_safe(handler: _H) -> _H:
    """Register `handler` as safe to run on its own thread, as a member of a parallel group
    (ADR 0016, rule 6). The contract: it uses only its `StationContext` (its own copies of
    inputs and initial data, its own `ctx.llm`), keeps no mutable state shared with other calls
    unless it locks it itself, and does not rely on the calling thread (thread-locals, signal
    handlers, the working directory). It calls `ctx.llm` only from the thread it was called on,
    never from threads of its own: the branch's share and checks assume one caller.
    `Engine.start` refuses a group member whose handler is not registered so."""
    setattr(handler, PARALLEL_SAFE_ATTR, True)
    return handler


def is_parallel_safe(handler: object) -> bool:
    return getattr(handler, PARALLEL_SAFE_ATTR, False) is True


def _station_bounds(line: LineDef, value: object) -> dict[str, dict[str, Any]]:
    """Validate a per-station worst-case table (ADR 0016, question 9): for AI stations of the
    line, and AI worker kinds of its masters as `<master>.<kind>` (ADR 0025), `per_call_usd`
    (a valid amount) and `calls` per execution, or per task (a positive integer)."""
    if not isinstance(value, Mapping):
        raise ValueError("station_bounds must map station ids to their bounds")
    table: dict[str, dict[str, Any]] = {}
    kinds = {f"{sid}.{kind}" for sid, kind in line.ai_kinds()}
    for sid, item in value.items():
        st = next((s for s in line.stations if s.id == sid), None)
        if sid not in kinds and (st is None or st.kind not in AI_KINDS):
            raise ValueError(f"station_bounds names '{sid}', not an AI station of the line")
        if not isinstance(item, Mapping) or set(item) != {"per_call_usd", "calls"}:
            raise ValueError(f"station_bounds['{sid}'] must have per_call_usd and calls")
        per_call, calls = _usd(item["per_call_usd"]), item["calls"]
        if per_call is None or isinstance(calls, bool) or not isinstance(calls, int) or calls < 1:
            raise ValueError(f"station_bounds['{sid}'] is invalid")
        table[str(sid)] = {"per_call_usd": round(per_call, 8), "calls": calls}
    return dict(sorted(table.items()))


def line_handlers(line: LineDef) -> set[str]:
    """Every handler a run of `line` calls: its stations', their checks' (ADR 0027) and its
    worker kinds' (ADR 0025)."""
    names = _evaluation.handler_names(line)
    for m in line.orchestrating():
        names |= {w.handler for w in m.orchestrates.workers}  # type: ignore[union-attr]
    return names


def concurrent_handlers(line: LineDef) -> set[str]:
    """Handlers that run on threads of their own and must be parallel-safe: members of a
    parallel group and their checks (ADR 0016, rule 6; ADR 0027), a master and its worker kinds
    (ADR 0025, section 1)."""
    names = {
        h
        for _, first, last in line.parallel_groups()
        for s in line.stations[first : last + 1]
        for h in _evaluation.station_handlers(s)
    }
    for m in line.orchestrating():
        assert m.handler is not None  # noqa: S101
        names.add(m.handler)
        names |= {w.handler for w in m.orchestrates.workers}  # type: ignore[union-attr]
    return names


def check_model_separation(adapter: LLMAdapter | None, line: LineDef, simulated: bool) -> None:
    """ADR 0025, rule 8: refuse a run whose kinds kept apart resolve to the same model
    (`different_model_from`) or provider (`different_provider_from`). It proves only that the
    configured names differ. With a simulated model every kind answers as `simulated`: the line's
    own model references are compared instead (a rehearsal proves the line names other tiers)."""
    for m in line.orchestrating():
        orch = m.orchestrates
        assert orch is not None  # noqa: S101
        for w in orch.workers:
            pairs = [(o, "model") for o in w.different_model_from] + [
                (o, "provider") for o in w.different_provider_from
            ]
            for other, what in pairs:
                if simulated or adapter is None:
                    mine, theirs = line.kind_model(m.id, w.kind)[0], line.kind_model(m.id, other)[0]
                    same = mine == theirs
                else:
                    a = kind_adapter(adapter, line, m.id, w.kind)
                    b = kind_adapter(adapter, line, m.id, other)
                    pa, pb = _recorded_provider(a), _recorded_provider(b)
                    same = pa == pb and (
                        what == "provider"
                        or str(getattr(a, "model", "")) == str(getattr(b, "model", ""))
                    )
                if same:
                    raise LineDefinitionError(
                        f"refused: worker kind '{m.id}.{w.kind}' must use a different {what} "
                        f"from '{other}' (different_{what}_from, ADR 0025 rule 8), and both "
                        "resolve to the same one in this models configuration"
                    )


class _Cancelled(LineStopped):
    """A branch stops at a check: a sibling failed (`sibling_failed:<id>`) or an Andon."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"branch cancelled ({reason})")
        self.reason = reason


class _Dead(BaseException):
    """A sibling branch raised a BaseException (the process is going down): write nothing."""


class _Turns:
    """Deterministic round-robin turns (ADR 0016, section 5). Only the branch holding the turn
    runs; it passes the turn on at fixed points (after `station.started`, before each model
    call, before committing its artifacts) to the next running branch in line order. At most
    `width` branches run; the next waiting one joins when one ends. The interleaving of the
    records is then a pure function of the line and the script, so a rehearsal's chain head is
    reproducible, and still shows branches overlapping. The order is defined within one
    process, which is all a golden chain needs. Waiting for the turn has a timeout: a branch
    that keeps the turn too long fails the step with a clear error instead of hanging the run;
    a branch always passes the turn on when it ends (`done`, in a `finally`)."""

    def __init__(self, order: Sequence[str], width: int, timeout: float) -> None:
        self._timeout = timeout
        self._rank = {bid: i for i, bid in enumerate(order)}
        self._active = list(order[:width])
        self._waiting = list(order[width:])
        self._turn: str | None = self._active[0] if self._active else None
        self._cv = threading.Condition()

    def _next_after(self, bid: str) -> str | None:
        if not self._active:
            return None
        later = [b for b in self._active if self._rank[b] > self._rank[bid]]
        return later[0] if later else self._active[0]

    def _await(self, bid: str) -> None:
        if not self._cv.wait_for(lambda: self._turn == bid, timeout=self._timeout):
            raise MagisterError(
                f"branch '{bid}' waited more than {self._timeout:g} s for its turn: another "
                "branch of the parallel step kept it"
            )

    def wait(self, bid: str) -> None:
        with self._cv:
            self._await(bid)

    def pass_turn(self, bid: str) -> None:
        with self._cv:
            self._turn = self._next_after(bid)
            self._cv.notify_all()
            self._await(bid)

    def done(self, bid: str) -> None:
        with self._cv:
            if bid in self._active:
                self._active.remove(bid)
                if self._waiting:
                    self._active.append(self._waiting.pop(0))
                    self._active.sort(key=self._rank.__getitem__)
            elif bid in self._waiting:
                self._waiting.remove(bid)
            if self._turn == bid or self._turn is None:
                self._turn = self._next_after(bid)
            self._cv.notify_all()


class _Step:
    """One execution of a parallel step: what its branches share."""

    def __init__(
        self,
        group: str,
        order: Sequence[str],
        width: int,
        deterministic: bool,
        turn_timeout: float,
    ) -> None:
        self.group = group
        self.turns = _Turns(order, width, turn_timeout) if deterministic else None
        self.slots = None if deterministic else threading.BoundedSemaphore(width)
        self.results: queue.Queue[tuple[str, str, BaseException | None]] = queue.Queue()
        self.failed_by: str | None = None  # the first branch that failed: the others stop
        self.failure: str | None = None  # the reason the run ends with
        self.dead = False
        self._lock = threading.Lock()

    def enter(self, bid: str) -> None:
        if self.turns is not None:
            self.turns.wait(bid)
        else:
            assert self.slots is not None  # noqa: S101
            self.slots.acquire()

    def leave(self, bid: str) -> None:
        if self.turns is not None:
            self.turns.done(bid)
        else:
            assert self.slots is not None  # noqa: S101
            self.slots.release()

    def fail(self, bid: str, reason: str) -> None:
        with self._lock:
            if self.failed_by is None:
                self.failed_by, self.failure = bid, reason


class _Branch:
    """One member of a parallel step, run on its own thread."""

    def __init__(
        self,
        engine: Engine,
        run: Run,
        step: _Step,
        station: StationDef,
        attempt: int,
        share: float | None,
        task: TaskState | None = None,
        report_failure: bool = False,
    ):
        self.engine = engine
        self.run = run
        self.step = step
        self.station = station
        self.attempt = attempt
        # ADR 0025: a task of a wave; `station` is its master. Its id is the branch's id.
        self.task = task
        self.bid = task.id if task is not None else station.id
        # on_worker_failure: report_to_master: a failure ends this task only, not the wave.
        self.report_failure = report_failure
        self.error_type: str | None = None
        self.started = False  # its `station.started` is written
        # ADR 0016, section 3: this member's reserved share of the run budget (None: no share,
        # a simulated run without bounds) and what it has been charged so far.
        self.share = share
        self.charged = 0.0

    @property
    def share_left(self) -> float:
        return round((self.share or 0.0) - self.charged, 8)

    def release_share(self) -> None:
        """Give the unused share back to the run budget (the branch has ended)."""
        if self.share is None:
            return
        with self.run.commit:
            unused = max(self.share_left, 0.0)
            self.run.reserved_usd = max(round(self.run.reserved_usd - unused, 8), 0.0)
            self.share = self.charged  # nothing left to release

    @property
    def group(self) -> str:
        return self.step.group

    @property
    def actor(self) -> str:
        st = self.station
        if self.task is not None:
            w = st.orchestrates.kind(self.task.kind) if st.orchestrates is not None else None
            kind = w.station_kind if w is not None else StationKind.AGENT
            prefix = "tool" if kind is StationKind.TOOL else "agent"
            return f"{prefix}:{st.id}/{self.task.kind}/{self.task.id}"
        return f"agent:{st.id}" if st.kind is not StationKind.TOOL else f"tool:{st.id}"

    @property
    def tags(self) -> dict[str, Any]:
        """What a branch's records carry: its parallel group, or the worker it is (ADR 0025)."""
        if self.task is not None:
            return {"worker": self.worker}
        return {"parallel": self.group}

    @property
    def worker(self) -> dict[str, Any]:
        assert self.task is not None  # noqa: S101
        return {"kind": self.task.kind, "task": self.task.id, "round": self.task.round}

    def check(self) -> None:
        """Stop here if the process is going down, a sibling failed or an Andon is pulled."""
        step = self.step
        if step.dead:
            raise _Dead
        if step.failed_by is not None and step.failed_by != self.bid:
            raise _Cancelled(f"sibling_failed:{step.failed_by}")
        if self.engine._stopped(self.run):
            raise _Cancelled("andon")

    def checkpoint(self) -> None:
        """A fixed point: pass the turn on (rehearsals), then check."""
        if self.step.turns is not None:
            self.step.turns.pass_turn(self.bid)
        self.check()


@dataclass
class _StepOutcome:
    outcome: str  # completed, failed, stopped
    failure: str | None = None


class Engine:
    def __init__(
        self,
        handlers: Mapping[str, AnyHandler],
        *,
        llm: LLMAdapter | None = None,
        audit_store: AuditStore | None = None,
        clock: Callable[[], datetime] = _utc_now,
        simulated: bool | None = None,
        directory: Mapping[str, Principal] | None = None,
        audit_key: bytes | None = None,
        denial_window_seconds: float = 60.0,
        people_simulated: bool | None = None,
        state_store: RunStateStore | None = None,
        max_parallel: int = 4,
        deterministic_parallel: bool | None = None,
        turn_timeout_s: float = 300.0,
    ) -> None:
        """`denial_window_seconds`: refusals of the same kind by the same principal on the same
        chain are written once per window; the next record carries how many were not written,
        and a run's closing record is preceded by the count still pending (no refusal is lost,
        but nobody can flood a chain).

        `people_simulated`: the people deciding at gates and acting on the Andon are scripted
        personas (ADR 0008). `simulated` is its older name and is used when it is not given.
        Whether the model is simulated is never declared: it follows the adapter.

        `state_store` (ADR 0013): the state of every run that has not ended is saved there, so
        `restore` can bring runs back after a restart. Without it nothing is saved and no
        record changes.

        `max_parallel` (ADR 0016): how many branches of one parallel step run at once, unless
        the line sets its own. `deterministic_parallel`: branches take turns in a fixed order
        (reproducible chains); None (the default) does so exactly when the run's model is
        simulated. `turn_timeout_s`: how long a branch waits for its turn before the step
        fails."""
        if isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or max_parallel < 1:
            raise ValueError("max_parallel must be a positive integer")
        if not math.isfinite(turn_timeout_s) or turn_timeout_s <= 0:
            raise ValueError("turn_timeout_s must be a positive number of seconds")
        self._max_parallel = max_parallel
        self._turn_timeout = float(turn_timeout_s)
        self._deterministic_parallel = _flag("deterministic_parallel", deterministic_parallel)
        self._directory = (
            {k.strip().casefold(): v for k, v in directory.items()} if directory else None
        )
        self._audit_key = audit_key
        self._handlers = dict(handlers)
        self._llm = llm
        self._store: AuditStore = audit_store if audit_store is not None else MemoryAuditStore()
        self._clock = clock
        self._people_simulated = bool(_people(simulated, people_simulated))
        self._runs: list[Run] = []
        self._global_andon: AndonState | None = None
        self._denial_window = timedelta(seconds=denial_window_seconds)
        self._denials: dict[tuple[str, str, str, str], _DenialWindow] = {}
        self._denials_lock = threading.Lock()
        self._control: AuditLog | None = None
        self._control_lock = threading.Lock()
        self._state = state_store

    # ------------------------------------------------------------- refusals
    def _record_denial(self, log: AuditLog, type_: str, actor: str, what: str, **data: Any) -> None:
        """Write a refusal, coalescing repeats per chain, principal, kind (`type_` and `what`,
        e.g. the action or the reason) and time window. Windows that have expired are evicted
        (their pending count is written first), so the table cannot grow without bound."""
        key = (log.run_id, actor, type_, what)
        now = self._clock()
        with self._denials_lock:
            evicted = self._evict_expired(now, keep=key)
            window = self._denials.get(key)
            if window is not None and now - window.opened < self._denial_window:
                window.repeats += 1
                write = False
            else:
                not_written = window.repeats if window is not None else 0
                self._denials[key] = _DenialWindow(now, log=log)
                write = True
        self._write_pending(evicted)
        if write:
            log.append(type_, actor, repeats_not_recorded=not_written, **data)

    def _evict_expired(
        self, now: datetime, keep: tuple[str, str, str, str] | None = None
    ) -> list[tuple[tuple[str, str, str, str], _DenialWindow]]:
        """Drop expired windows (call with the lock held); return those with pending counts."""
        expired = [
            (k, w)
            for k, w in self._denials.items()
            if k != keep and now - w.opened >= self._denial_window
        ]
        for k, _ in expired:
            del self._denials[k]
        return [(k, w) for k, w in expired if w.repeats]

    @staticmethod
    def _write_pending(pending: list[tuple[tuple[str, str, str, str], _DenialWindow]]) -> None:
        for (_, actor, type_, what), window in pending:
            if window.log is None:
                continue
            try:
                window.log.append(type_, actor, coalesced=what, repeats_not_recorded=window.repeats)
            except Exception as exc:  # a sealed or unwritable chain: counted in the log only
                log.warning("refusal count not written (%s)", type(exc).__name__)

    def _flush_denials(self, log: AuditLog) -> None:
        """Before a chain is sealed, write the refusals counted but not yet written."""
        with self._denials_lock:
            pending = [(k, w) for k, w in self._denials.items() if k[0] == log.run_id]
            for k, _ in pending:
                del self._denials[k]
        for (_, actor, type_, what), window in pending:
            if window.repeats:
                log.append(type_, actor, coalesced=what, repeats_not_recorded=window.repeats)

    def flush_denials(self) -> None:
        """Write every refusal count still pending (all chains). Hosts call it at shutdown,
        so coalesced refusals are not lost with the process."""
        with self._denials_lock:
            pending = [(k, w) for k, w in self._denials.items() if w.repeats]
            self._denials.clear()
        self._write_pending(pending)

    def control_log(self) -> AuditLog:
        """The engine's own chain for events that concern no single run: the global Andon
        and its refusals. Created on first use, signed like run chains."""
        with self._control_lock:
            if self._control is None:
                log = AuditLog(
                    f"control-{uuid.uuid4().hex[:12]}",
                    self._store,
                    clock=self._clock,
                    simulated=self._people_simulated,  # no model in this chain (ADR 0008)
                    key=self._audit_key,
                )
                log.append("run.started", SYSTEM.id, line=CONTROL_LINE, control=True)
                self._control = log
                if self._state is not None:  # the global Andon is rebuilt from it (ADR 0013)
                    self._state.set_value(CONTROL_CHAIN_KEY, log.run_id)
            return self._control

    def runs(self) -> list[Run]:
        """Every run this engine hosts (started or restored), oldest first."""
        return list(self._runs)

    @property
    def control_chain_id(self) -> str | None:
        return self._control.run_id if self._control is not None else None

    def effective_llm(self, llm: LLMAdapter | None) -> LLMAdapter | None:
        """The adapter a run started with `llm` would use (the engine's own if None)."""
        return llm if llm is not None else self._llm

    def check_can_start(
        self, principal: Principal, *, real_model: bool = False, line: str | None = None
    ) -> None:
        """The checks `start` makes on who starts a run, so a host can make them before it
        prepares anything (raises PermissionDenied).

        `real_model`: the run's model adapter is not simulated, so the run can spend real money.
        Only managers and architects may start such a run (`start_live_run`, ADR 0010); agents
        and system principals never can. Those refusals are written, coalesced, to the engine's
        control chain as `run.start_denied` (the run has no chain yet)."""
        # Every kind is checked against the directory before anything is recorded: an
        # unregistered identity cannot write to the control chain (review 2026-12-04).
        if (
            real_model
            and self._directory is not None
            and self._directory.get(principal.id) != principal
        ):
            raise PermissionDenied(f"{_clean(principal.id, 64)} is not a registered identity")
        if principal.kind is PrincipalKind.AGENT:
            if real_model:
                self._deny_start(principal, "agents cannot start runs", line)
            raise PermissionDenied("agents cannot start runs")
        self._authenticate(principal)
        if real_model and not principal.has(Permission.START_LIVE_RUN):
            reason = (
                "only a manager or an architect can start a run with a real model"
                if principal.kind is PrincipalKind.HUMAN
                else "system principals cannot start a run with a real model"
            )
            self._deny_start(principal, reason, line)
            raise PermissionDenied(reason)

    def _deny_start(self, principal: Principal, reason: str, line: str | None) -> None:
        """Coalesced per principal and reason (not per line name, which the caller chooses),
        with the actor and the line name capped: refusals cannot flood the control chain."""
        shown = line if isinstance(line, str) and _LINE_NAME.fullmatch(line) else "?"
        self._record_denial(
            self.control_log(),
            "run.start_denied",
            _clean(principal.id, 64),
            reason,
            reason=reason,
            line=shown,
            real_model=True,
        )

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
        handlers: Mapping[str, AnyHandler] | None = None,
        llm: LLMAdapter | None = None,
        simulated: bool | None = None,
        people_simulated: bool | None = None,
        demo: bool = False,
        host_data: Mapping[str, Any] | None = None,
        station_bounds: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> Run:
        """Start a run. `handlers`, `llm` and `people_simulated` (older name: `simulated`)
        replace the engine's own for this run only, so one engine (one directory, one global
        Andon, one audit store) can host runs that each need their own workspace or stateful
        model adapter, and each chain says truthfully what was simulated (ADR 0008).

        Refused with `UnboundedSpendError`, before anything is recorded, when the line has AI
        stations and a real model with no bound on spend (ADR 0007, amended). A run with a
        real model needs a manager or an architect as `triggered_by` (ADR 0010).

        `host_data`: JSON the host needs to re-bind the run after a restart (ADR 0013), saved
        with the run's state when the engine has a state store. Never put secrets in it.

        `station_bounds` (ADR 0016, question 9): per AI station, `{"per_call_usd", "calls"}`,
        its per-call bound with the adapter it is routed to and its calls per execution (asks x
        (1 + JSON repairs)), computed by the host from the pack's LineSpec
        (`magister.budget.station_bounds`). A parallel step reserves one share per AI member
        from it before any branch starts. Recorded in `run.started` for a line with a parallel
        group. A run with a real model of a line with a group is refused without it; a
        simulated run without it reserves nothing (the simulator costs nothing real)."""
        adapter = llm if llm is not None else self._llm
        model_simulated = adapter is None or declares_simulated(adapter)
        self.check_can_start(
            triggered_by, real_model=not model_simulated, line=str(getattr(line, "name", "?"))
        )
        line = LineDef.from_dict(
            line.model_dump()
        )  # never trust an object that may have been altered
        run_handlers = dict(handlers) if handlers is not None else None
        available = run_handlers if run_handlers is not None else self._handlers
        missing = sorted({h for h in line_handlers(line) if h not in available})
        if missing:
            raise LineDefinitionError(f"no handler registered for: {', '.join(missing)}")
        groups = line.parallel_groups()
        masters = line.orchestrating()
        unsafe = sorted(h for h in concurrent_handlers(line) if not is_parallel_safe(available[h]))
        if unsafe:
            raise LineDefinitionError(
                "a parallel group member's (or an orchestration's) handler is not registered as "
                f"parallel-safe (magister.parallel_safe, ADR 0016 rule 6): {', '.join(unsafe)}"
            )
        check_model_separation(adapter, line, model_simulated)  # ADR 0025, rule 8
        bounds = _station_bounds(line, station_bounds) if station_bounds is not None else None
        if (groups or masters) and not model_simulated:
            members = [
                s.id
                for _, first, last in groups
                for s in line.stations[first : last + 1]
                if s.kind in AI_KINDS
            ] + [f"{sid}.{kind}" for sid, kind in line.ai_kinds()]
            lacking = [sid for sid in members if bounds is None or sid not in bounds]
            if lacking:
                raise UnboundedSpendError(
                    "refused: a run with a real model of a line with parallel groups or an "
                    "orchestration needs the per-station worst-case table (station_bounds, "
                    f"ADR 0016 question 9, ADR 0025 rule 9); missing for: {', '.join(lacking)}"
                )
        if not model_simulated and (
            any(s.kind in AI_KINDS for s in line.stations) or line.ai_kinds()
        ):
            _require_spend_bound(adapter, line)
            # ADR 0023: each station's own model (another provider, perhaps without a cap)
            # needs its own bound; an unknown model name is refused here, before any record.
            for st in line.stations:
                if st.kind in AI_KINDS:
                    routed = station_adapter(adapter, line, st.id)  # type: ignore[arg-type]
                    if routed is not adapter:
                        _require_spend_bound(routed, line)
            for sid, kind in line.ai_kinds():  # ADR 0025: each worker kind's own model too
                routed = kind_adapter(adapter, line, sid, kind)  # type: ignore[arg-type]
                if routed is not adapter:
                    _require_spend_bound(routed, line)
        routing = model_routing_table(adapter, line)
        resolved = _people(simulated, people_simulated)
        people_simulated = self._people_simulated if resolved is None else resolved
        rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
        if self._store.records(rid):
            raise MagisterError(f"run id '{rid}' already exists")
        initial_data = copy.deepcopy(dict(initial or {}))
        host = json.loads(canonical_json(dict(host_data or {})))  # raises on non-JSON
        rehearsal = model_simulated and people_simulated
        audit = AuditLog(
            rid,
            self._store,
            clock=self._clock,
            simulated=rehearsal,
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
            model_simulated=model_simulated,
            people_simulated=people_simulated,
            demo=demo,
            host_data=host,
            station_bounds=bounds,
        )
        # Written only when the flag is false, so full rehearsals keep their exact bytes.
        provenance = (
            {}
            if rehearsal
            else {"model_simulated": model_simulated, "people_simulated": people_simulated}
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
            **provenance,
            # Written only for a demo run, so every other chain keeps its exact bytes.
            **({"demo": True} if demo else {}),
            **({"model_routing": routing} if routing else {}),
            # Written only for a line with a parallel group (ADR 0016, question 9) or an
            # orchestration (ADR 0025, section 4).
            **({"station_bounds": bounds} if bounds is not None and (groups or masters) else {}),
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
            try:
                self._advance_locked(run)
            except Exception:
                self._save_quietly(run)
                raise
            # Not saved on a BaseException (the process is going down): the last saved state
            # keeps its executing marker, so the station is never re-run (ADR 0013).
            self._save_quietly(run)  # where the run rests: a gate, a stop or its end
        return run

    def _advance_locked(self, run: Run) -> None:
        while run.status is RunStatus.RUNNING:
            if run.line.fingerprint() != run.line_fingerprint:
                run.audit.append("line.tampered", "magister", expected=run.line_fingerprint)
                self._finish(run, RunStatus.FAILED, "the line definition changed during the run")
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
            if station.orchestrates is not None:
                from .orchestrator import advance_orchestration

                if not advance_orchestration(self, run, station):
                    break
                continue
            group = run.line.parallel_group(run.cursor)
            if group is not None:
                if not self._advance_group(run, station, group):
                    break
                continue
            try:
                # Saved before the station's first record: after a crash, the engine knows
                # it was executing and never runs it again (ADR 0013). If the state cannot
                # be saved, the station does not run.
                self._save(run, executing=station.id)
                self._run_station(run, station)
            except LineStopped:
                self._halt(run)
                break
            except GateViolation as exc:  # includes ArtifactIntegrityError
                self._try_append(
                    run, "gate.violation", "magister", station=station.id, detail=str(exc)
                )
                self._finish_safely(run, f"gate violation at '{station.id}'")
                break
            except Exception as exc:
                charged = getattr(exc, "charged_usd", 0.0)
                extra = (
                    {"charged_usd": charged}
                    if isinstance(charged, float) and math.isfinite(charged) and charged > 0
                    else {}
                )
                self._try_append(
                    run,
                    "station.failed",
                    f"agent:{station.id}",
                    station=station.id,
                    error_type=type(exc).__name__,
                    error=_clean(str(exc), 300),
                    **extra,
                )
                self._finish_safely(run, f"station '{station.id}' failed")
                break
            run.cursor += 1
            self._save_quietly(run)  # between stations

    def _advance_group(self, run: Run, first: StationDef, group: tuple[str, int, int]) -> bool:
        """Run a parallel step; True when the run goes on (past the step, or into it again
        after a stop that was released meanwhile), False when it rests or ends (ADR 0016)."""
        name, start, end = group
        try:
            if start != run.cursor:
                raise MagisterError(f"the run is inside parallel group '{name}', not at its start")
            result = self._execute_group(run, name, start, end)
        except LineStopped:
            self._halt(run)
            return False
        except GateViolation as exc:  # before any branch started
            self._try_append(run, "gate.violation", "magister", station=first.id, detail=str(exc))
            self._finish_safely(run, f"gate violation at '{first.id}'")
            return False
        except Exception as exc:  # before any branch started (admission, saving, a record)
            self._try_append(
                run,
                "station.failed",
                f"agent:{first.id}" if first.kind is not StationKind.TOOL else f"tool:{first.id}",
                station=first.id,
                error_type=type(exc).__name__,
                error=_clean(str(exc), 300),
                parallel=name,
            )
            self._finish_safely(run, f"station '{first.id}' failed")
            return False
        if result.outcome == "failed":
            self._finish_safely(run, result.failure or f"parallel group '{name}' failed")
            return False
        if result.outcome == "stopped":
            if not self._stopped(run):
                # the stop was released while the branches wound down (a global pull racing a
                # global release): run the unfinished members again, nothing is skipped
                return True
            self._halt(run)
            return False
        run.parallel = None
        run.cursor = end + 1
        self._save_quietly(run)  # after the join
        return True

    def _execute_group(self, run: Run, name: str, start: int, end: int) -> _StepOutcome:
        """One execution of a parallel step: admit it against the budget, run its unfinished
        members as branches at the same time, join them (ADR 0016, sections 2-4 and 8)."""
        members = run.line.stations[start : end + 1]
        state = run.parallel if run.parallel is not None and run.parallel.group == name else None
        if state is None:
            state = ParallelState(group=name)
        to_run = [m for m in members if m.id not in state.finished]
        if not to_run:  # every member finished before an Andon stopped the run
            return _StepOutcome("completed")
        shares = self._admit_step(run, to_run)  # reserved in run.reserved_usd
        try:
            state.executing = [m.id for m in to_run]
            state.not_started = []
            state.shares_usd = dict(shares or {})
            run.parallel = state
            # Saved before the step's first record: after a crash, a member with any record
            # after the saved position is never run again (ADR 0013, ADR 0016 section 7).
            self._save(run)
            deterministic = (
                run.model_simulated
                if self._deterministic_parallel is None
                else self._deterministic_parallel
            )
            limit = run.line.max_parallel or self._max_parallel
            width = min(limit, len(to_run))
            run.audit.append(
                "parallel.started",
                "magister",
                group=name,
                stations=[m.id for m in to_run],
                max_parallel=width,
                **({"shares_usd": shares} if shares is not None else {}),
                **({"already_finished": list(state.finished)} if state.finished else {}),
            )
        except BaseException:
            with run.commit:
                run.reserved_usd = 0.0  # no branch started: the shares go back
            raise
        step = _Step(name, [m.id for m in to_run], width, deterministic, self._turn_timeout)
        branches = [
            _Branch(
                self,
                run,
                step,
                m,
                run.executions.get(m.id, 0) + 1,
                None if shares is None else shares.get(m.id, 0.0),
            )
            for m in to_run
        ]
        began = time.monotonic()

        def finished_one(bid: str) -> None:
            state.finished.append(bid)
            state.executing.remove(bid)

        outcomes = self._run_branches(run, step, branches, finished_one)
        order = [m.id for m in to_run]
        finished = [b for b in order if outcomes[b] == "finished"]
        cancelled = [b for b in order if outcomes[b] == "cancelled"]
        not_started = [b for b in order if outcomes[b] == "not_started"]
        if step.failed_by is not None:
            result = _StepOutcome("failed", step.failure)
        elif cancelled or not_started:
            result = _StepOutcome("stopped")
        else:
            result = _StepOutcome("completed")
        with run.commit:
            run.reserved_usd = 0.0  # every branch released its share; nothing stays reserved
        state.executing, state.not_started, state.shares_usd = [], not_started, {}
        run.audit.append(
            "parallel.joined",
            "magister",
            group=name,
            outcome=result.outcome,
            finished=finished,
            cancelled=cancelled,
            not_started=not_started,
            **({"failed": step.failed_by} if step.failed_by is not None else {}),
        )
        telemetry.parallel_steps.add(1, {"line": run.line.name, "outcome": result.outcome})
        telemetry.parallel_step_seconds.record(
            time.monotonic() - began, {"line": run.line.name, "outcome": result.outcome}
        )
        return result

    def _run_branches(
        self,
        run: Run,
        step: _Step,
        branches: Sequence[_Branch],
        finished_one: Callable[[str], None],
    ) -> dict[str, str]:
        """Start one thread per branch and join them all (ADR 0016, sections 2 and 8): each
        branch that finishes is reported to `finished_one`, then the run's state is saved. A
        branch that dies with a BaseException is re-raised here, after the join, and nothing
        more is saved or recorded (ADR 0013). Returns each branch's outcome by its id."""
        outcomes: dict[str, str] = {}
        crash: BaseException | None = None
        with telemetry.tracer.start_as_current_span(
            f"magister.parallel {step.group}",
            attributes={
                "magister.run_id": run.id,
                "magister.parallel.group": step.group,
                "magister.parallel.branches": len(branches),
            },
        ):
            for branch in branches:
                context = contextvars.copy_context()  # the step span is the branch's parent
                threading.Thread(
                    target=context.run,
                    args=(self._branch_main, run, branch),
                    name=f"magister-{run.id}-{branch.bid}",
                    daemon=True,
                ).start()
            try:
                while len(outcomes) < len(branches):
                    try:
                        bid, outcome, exc = step.results.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    outcomes[bid] = outcome
                    if exc is not None and crash is None:
                        crash = exc
                    if outcome == "finished":
                        finished_one(bid)
                        if crash is None and not step.dead:
                            self._save_quietly(run)  # this branch will not run again
            except BaseException:
                step.dead = True  # the process is going down: no branch writes anything more
                raise
        if crash is not None:
            raise crash  # nothing is saved or recorded after it (ADR 0013)
        return outcomes

    def _admit_step(self, run: Run, members: Sequence[StationDef]) -> dict[str, float] | None:
        """Admission of a parallel step of the line (see `_admit`)."""
        line = run.line
        return self._admit(
            run,
            [
                (
                    st.id,
                    st.id if st.kind in AI_KINDS else None,
                    lambda a, sid=st.id: station_adapter(a, line, sid),
                )
                for st in members
            ],
        )

    def _admit(
        self,
        run: Run,
        members: Sequence[tuple[str, str | None, Callable[[LLMAdapter], LLMAdapter]]],
    ) -> dict[str, float] | None:
        """Step admission (ADR 0016, section 3): one share per AI member, its worst case for one
        execution from the run's per-station table (tool members: 0). The sum must fit in what
        the run budget leaves, or no branch starts (an automatic Andon, all or nothing); it is
        then reserved in `run.reserved_usd`. The provider cap must cover the first call of
        every branch (not binding: each call still reserves its own worst case in the provider
        ledger). Returns the shares, or None for a simulated run without a table (nothing is
        reserved: the simulator costs nothing real)."""
        bounds = run.station_bounds
        if bounds is None:
            if not run.model_simulated:  # refused at start; never run a real step unbounded
                raise UnboundedSpendError("a parallel step with a real model needs its bounds")
            with run.commit:
                if run.andon is not None:
                    raise LineStopped("the Andon is pulled")
            return None
        shares: dict[str, float] = {}
        first_calls: dict[str, float] = {}
        provider_left: dict[str, float] = {}
        base = run.llm if run.llm is not None else self._llm
        for key, bound_key, route in members:
            if bound_key is None:  # a tool: no model call
                shares[key] = 0.0
                continue
            item = bounds.get(bound_key)
            if item is None:
                raise UnboundedSpendError(f"no worst-case bound for parallel member '{key}'")
            per_call = float(item["per_call_usd"])
            shares[key] = round(per_call * int(item["calls"]), 8)
            if run.model_simulated or base is None:
                continue
            adapter = route(base)
            if not isinstance(adapter, BudgetAware):
                continue  # refused at its first call (and at start)
            provider = _recorded_provider(adapter)
            first_calls[provider] = first_calls.get(provider, 0.0) + per_call
            raw_left = adapter.remaining_budget_usd()
            if raw_left is not None:
                left = 0.0 if _spent_cap(raw_left) else _usd(raw_left)
                if left is None:
                    raise MagisterError("the model adapter reported an invalid provider cap")
                provider_left[provider] = min(provider_left.get(provider, left), left)
        total = round(sum(shares.values()), 8)
        with run.commit:
            if run.andon is not None:
                raise LineStopped("the Andon is pulled")
            if run.budget_usd is not None and (
                run.cost_usd + run.reserved_usd + total > run.budget_usd
            ):
                self._auto_andon(
                    run,
                    "budget_exceeded",
                    spent_usd=run.cost_usd,
                    budget_usd=run.budget_usd,
                    step_max_usd=total,
                )
                raise LineStopped("the parallel step does not fit in the run budget")
            for provider, need in sorted(first_calls.items()):
                left = provider_left.get(provider)
                need = round(need, 8)  # a sum of floats: 0.1 * 3 must fit 0.30
                if left is not None and need > left:
                    self._auto_andon(
                        run,
                        "provider_budget_exceeded",
                        provider=provider,
                        provider_remaining_usd=round(left, 8),
                        step_first_calls_usd=round(need, 8),
                    )
                    raise LineStopped("the provider's cap cannot cover the parallel step")
            run.reserved_usd = round(run.reserved_usd + total, 8)
        return shares

    def _branch_main(self, run: Run, branch: _Branch) -> None:
        """A branch's thread: run its station (or its task, ADR 0025), record how it ended,
        report to the step."""
        step, st, bid = branch.step, branch.station, branch.bid
        actor = branch.actor
        outcome, crash = "failed", None
        telemetry.parallel_branches.add(1, {"line": run.line.name})
        try:
            try:
                step.enter(bid)  # a slot, or the turn (which may time out)
                branch.check()
                if branch.task is not None:
                    from .orchestrator import execute_task

                    execute_task(self, run, branch)
                else:
                    self._run_station(run, st, branch)
                outcome = "finished"
            except _Dead:
                outcome = "dead"
            except LineStopped as exc:  # a cancelled branch, or the Andon (budget, a person)
                reason = exc.reason if isinstance(exc, _Cancelled) else "andon"
                if branch.started:
                    self._try_append(
                        run,
                        "station.cancelled",
                        actor,
                        station=st.id,
                        reason=reason,
                        attempt=branch.attempt,
                        **branch.tags,
                    )
                outcome = "cancelled" if branch.started else "not_started"
            except GateViolation as exc:  # includes ArtifactIntegrityError
                self._try_append(
                    run,
                    "gate.violation",
                    "magister",
                    station=st.id,
                    detail=str(exc),
                    **branch.tags,
                )
                step.fail(bid, f"gate violation at '{st.id}'")
            except Exception as exc:
                charged = getattr(exc, "charged_usd", 0.0)
                extra = (
                    {"charged_usd": charged}
                    if isinstance(charged, float) and math.isfinite(charged) and charged > 0
                    else {}
                )
                self._try_append(
                    run,
                    "station.failed",
                    actor,
                    station=st.id,
                    error_type=type(exc).__name__,
                    error=_clean(str(exc), 300),
                    **branch.tags,
                    **extra,
                )
                branch.error_type = type(exc).__name__
                if not branch.report_failure:
                    what = (
                        f"task '{bid}' of '{st.id}'"
                        if branch.task is not None
                        else f"station '{st.id}'"
                    )
                    step.fail(bid, f"{what} failed")
            except BaseException as exc:  # the process is going down (a crash in a handler)
                step.dead = True
                outcome, crash = "dead", exc
        finally:
            # Each in its own guard, the report to the step last of all and always: a join
            # that never hears from a branch would hold the run for good.
            try:
                branch.release_share()  # on every exit, however the branch ended (section 3)
            except BaseException as exc:  # pragma: no cover - a lock or a float cannot fail
                crash = crash or exc
            try:
                telemetry.parallel_branches.add(-1, {"line": run.line.name})
                step.leave(bid)
            except BaseException as exc:  # pragma: no cover
                crash = crash or exc
            finally:
                step.results.put((bid, outcome, crash))

    def _run_station(self, run: Run, st: StationDef, branch: _Branch | None = None) -> None:
        """One execution of a station: with an `evaluate:` block, the bounded loop of
        automatic attempts (ADR 0027), else one attempt."""
        if st.evaluate is not None:
            _evaluation.run_loop(self, run, st, branch, self._execute)
        else:
            self._execute(run, st, branch)

    def _execute(
        self,
        run: Run,
        st: StationDef,
        branch: _Branch | None = None,
        *,
        auto_attempt: int | None = None,
    ) -> list[str]:
        """Run one station. A branch of a parallel step (ADR 0016) records its group, reads
        its own copy of its inputs, writes under the run's commit lock and checks for a stop
        before it commits. `auto_attempt` (ADR 0027): the attempt's number inside an evaluated
        station's loop; a retry (2 and more) is the same execution, shown its evaluation.
        Returns the ids of the artifacts it produced."""
        actor = f"agent:{st.id}" if st.kind is not StationKind.TOOL else f"tool:{st.id}"
        group: dict[str, Any] = {} if branch is None else {"parallel": branch.group}
        retry = auto_attempt is not None and auto_attempt > 1
        auto: dict[str, Any] = {"auto_attempt": auto_attempt} if retry else {}
        view, shown = _evaluation.view_for(run, st.id) if retry else (None, [])
        with run.commit:
            if retry:
                attempt = run.executions[st.id]  # executions count executions, not attempts
            else:
                attempt = branch.attempt if branch is not None else run.executions.get(st.id, 0) + 1
            run.executions[st.id] = attempt
        with telemetry.tracer.start_as_current_span(
            f"magister.station {st.id}",
            record_exception=False,  # exception texts may quote model output: never in spans
            set_status_on_exception=False,
            attributes={
                "magister.run_id": run.id,
                "magister.station": st.id,
                "magister.station.kind": st.kind.value,
                "magister.attempt": attempt,
            },
        ):
            with run.commit:
                inputs, consumed = self._collect_inputs(run, st)
                attachments = self._collect_refs(run, st, consumed)
                run.audit.append(
                    "station.started",
                    actor,
                    station=st.id,
                    kind=st.kind.value,
                    side_effect=st.side_effect.value,
                    attempt=attempt,
                    consumed=consumed,
                    **group,
                    **auto,
                )
                if branch is not None:
                    branch.started = True
            if branch is not None:
                branch.checkpoint()  # the siblings start too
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
                llm=_NoLLM() if st.kind is StationKind.TOOL else _MeteredLLM(self, run, st, branch),
                evaluation=view,
                attachments=attachments,
            )
            assert st.handler is not None  # noqa: S101  (guaranteed by the line validator)
            handlers = run.handlers if run.handlers is not None else self._handlers
            outputs = cast(Handler, handlers[st.handler])(ctx)
            if branch is not None:
                branch.checkpoint()  # a sibling failed or an Andon: commit nothing
            if self._stopped(run):  # a handler may have swallowed LineStopped; commit nothing
                raise LineStopped("the Andon was pulled while the station ran")
            if not outputs:
                raise MagisterError(f"station '{st.id}' produced no artifacts")
            gated = run.line.reviewing_gate(st.id) is not None
            produced: list[str] = []
            with run.commit:
                if branch is not None:
                    branch.check()  # nothing is committed after a sibling failed
                for name, payload in outputs.items():
                    artifact = run.artifacts.add(
                        station_id=st.id,
                        name=name,
                        payload=payload,
                        status=ArtifactStatus.PROPOSED if gated else ArtifactStatus.RELEASED,
                        produced_by=actor,
                        derived_from=(*consumed, *shown),
                    )
                    produced.append(artifact.id)
                    run.audit.append(
                        "artifact.proposed" if gated else "artifact.released",
                        actor,
                        artifact=artifact.id,
                        content_sha256=artifact.content_hash,
                        derived_from=[*consumed, *shown],
                        ai_generated=st.kind is not StationKind.TOOL,
                    )
                run.audit.append(
                    "station.finished", actor, station=st.id, artifacts=produced, **group, **auto
                )
        return produced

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

    @staticmethod
    def _collect_refs(run: Run, st: StationDef, consumed: list[str]) -> dict[str, Any]:
        """The worker artifacts an approved bundle references, for a station reading a master
        (ADR 0025, section 5): by id, approved, intact, with the hash the bundle names. Their
        ids are added to `consumed`, so the station's records show exactly what it read."""
        from .orchestration import bundle_refs

        out: dict[str, Any] = {}
        for sid in st.inputs:
            if run.line.station(sid).orchestrates is None:
                continue
            for bundle in run.artifacts.current(sid):
                for aid, sha in bundle_refs(bundle.payload):
                    try:
                        a = run.artifacts.get(aid)
                    except KeyError:
                        raise GateViolation(
                            f"the bundle {bundle.id} names no artifact {aid[:80]}"
                        ) from None
                    if not a.intact():
                        raise ArtifactIntegrityError(f"{aid} no longer matches its recorded hash")
                    if a.content_hash != sha:
                        raise GateViolation(f"the bundle {bundle.id} names {aid} with another hash")
                    if a.status not in CONSUMABLE:
                        raise GateViolation(
                            f"'{st.id}' tried to read {aid}, which is {a.status.value}, "
                            "not approved"
                        )
                    out[aid] = a.payload
                    if aid not in consumed:
                        consumed.append(aid)
        return out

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
        closure: list[Artifact] = []
        if any(run.line.station(sid).orchestrates is not None for sid in gate.reviews):
            from .orchestrator import end_gate_closure

            try:  # ADR 0025, section 5: the whole closure, every reference checked
                closure = end_gate_closure(run, pending)
            except GateViolation as exc:
                run.audit.append("gate.violation", "magister", station=gate.id, detail=str(exc))
                self._finish(run, RunStatus.FAILED, f"the bundle under review at '{gate.id}' {exc}")
                return
        evaluation, evaluation_sha256 = _evaluation.gate_evaluation(run, gate.reviews, pending)
        run.gate_seq += 1
        shown = [*pending, *closure]
        request = GateRequest(
            id=f"{run.id}:gate:{run.gate_seq}",
            gate_id=gate.id,
            artifact_ids=[a.id for a in shown],
            content_sha256={a.id: a.content_hash for a in shown},
            closure=[a.id for a in closure],
            evaluation=evaluation,
            evaluation_sha256=evaluation_sha256,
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
            # ADR 0027: only on a gate whose stations were evaluated (ADR 0019, additive).
            **(
                {"evaluation": evaluation, "evaluation_sha256": evaluation_sha256}
                if evaluation
                else {}
            ),
            **({"closure": request.closure} if request.closure else {}),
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
        seen_context_sha256: Mapping[str, str] | None = None,
        unseen_context: Sequence[str] | None = None,
        simulated_person: Mapping[str, str] | None = None,
        seen_evaluation_sha256: Mapping[str, str] | None = None,
        unopened: Sequence[str] | None = None,
        opened: Sequence[str] | None = None,
    ) -> Run:
        """A human decides at a gate. Agents and unauthorised humans are refused and logged.

        `seen_sha256` lets a UI bind the decision to the exact content the human looked at.
        `seen_context_sha256` (ADR 0009) adds other artifacts of the run the human had on
        screen, for example what the side-effect steps after the gate will read; each must be
        current, approved or released, not under review, intact and match, or the decision is
        refused. The key `@initial` binds the run's initial data. `unseen_context` lists
        artifacts the page listed without showing them (too large); they must exist in the
        run. Both are recorded in `gate.decided` only when given.
        `simulated_person` (ADR 0020): the decision was taken for `principal` by a script on
        the request of `requested_by`, with a `behaviour`. Refused unless the run itself was
        started as a demo run with a simulated model (whatever server now hosts it). Every
        check above still applies to `principal`; `gate.decided` records the three facts.
        An edit does not approve: the edited artifact returns to the gate for a second person.
        `seen_evaluation_sha256` (ADR 0027): required on a gate whose request carries an
        automatic evaluation, and it must match every returned attempt and verdict;
        `unopened` lists those the page showed but the person never opened. Both are recorded
        in `gate.decided` only on such a gate.

        Orchestrations (ADR 0025, section 5): the same checks apply at a plan or results gate
        (ids `<master>:plan:<round>:<attempt>`, `<master>:results:<round>`), which the engine
        keeps itself; an edited plan is checked against every bound first. At an end gate the
        request holds the bundle's closure: the decision approves (or rejects) all of it,
        `opened` lists the artifacts the person opened and the others are recorded as
        `unopened`; with `distinct_approvers` the person must not have approved any plan or
        results gate of the run.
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
            if simulated_person is not None and not (run.demo and run.model_simulated):
                # ADR 0020: the run's own record decides, not the server it is on now; a run
                # started outside demo mode, or with a real model, never takes a scripted person.
                reason = "a simulated person decides only in a demo run with a simulated model"
            elif principal.kind is not PrincipalKind.HUMAN:
                reason = "only humans can decide gates"
            elif not principal.has(Permission.DECIDE_GATE):
                reason = "role does not allow deciding gates"
            elif run.line.separation_of_duties and principal.id == run.triggered_by.id:
                reason = "separation of duties: the person who started the run cannot approve it"
            elif any(run.artifacts.get(a).edited_by == principal.id for a in request.artifact_ids):
                reason = "the person who edited an artifact cannot approve their own edit"
            elif self._approved_a_plan(run, request, principal):
                reason = (
                    "distinct approvers: this person approved a plan or results gate of the run "
                    "and cannot decide its end gate"
                )
            if reason:
                self._record_denial(
                    run.audit,
                    "gate.decision_denied",
                    principal.id,
                    reason,
                    gate=request.gate_id,
                    reason=reason,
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
            internal = ":" in request.gate_id  # an orchestration's own gate (ADR 0025)
            if decision is Decision.EDIT:
                editable = set(request.artifact_ids) - set(request.closure)
                if not edits or not set(edits) <= editable:
                    raise MagisterError("an edit needs replacements keyed by ids under review")
                for value in edits.values():
                    canonical_json(value)  # raises TypeError on non-JSON replacements
                if internal:
                    from .orchestrator import check_edit

                    check_edit(run, request, edits)  # an edited plan within every bound
            elif edits:
                raise MagisterError("replacements are only allowed with the edit decision")
            closure_unopened = self._check_opened(request, opened)
            for aid in request.artifact_ids:
                if not run.artifacts.get(aid).intact():
                    raise ArtifactIntegrityError(f"{aid} was altered while under review")
            if seen_sha256 is not None and dict(seen_sha256) != request.content_sha256:
                raise MagisterError("the content changed since the human looked at it")
            context = self._check_seen_context(run, request, seen_context_sha256)
            unseen = self._check_unseen(run, unseen_context, request)
            not_opened = _evaluation.check_seen_evaluation(
                request.evaluation_sha256, seen_evaluation_sha256, unopened
            )

            # Plan the outcome without changing anything, write the audit records, and only
            # then apply it: if the chain cannot be written, the run is left as it was.
            new_status = {
                Decision.REJECT: ArtifactStatus.REJECTED,
                Decision.APPROVE: ArtifactStatus.APPROVED,
                Decision.EDIT: ArtifactStatus.APPROVED,  # artifacts not edited are approved
            }[decision]
            planned: dict[str, Artifact] = {}
            resulting: list[str] = []
            for aid in request.artifact_ids:
                artifact = run.artifacts.get(aid)
                if decision is Decision.EDIT and aid in edits:
                    new = run.artifacts.prepare(
                        station_id=artifact.station_id,
                        name=artifact.name,
                        payload=edits[aid],
                        status=ArtifactStatus.PROPOSED,  # a second person must approve it
                        produced_by=principal.id,
                        derived_from=(aid,),
                        edited_by=principal.id,
                    )
                    planned[aid] = new
                    resulting.append(new.id)
                elif decision is not Decision.REJECT:
                    resulting.append(aid)
            for aid, new in planned.items():
                run.audit.append(
                    "artifact.edited",
                    principal.id,
                    artifact=new.id,
                    replaces=aid,
                    content_sha256=new.content_hash,
                )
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
                **({"seen_context_sha256": context} if context else {}),
                **({"unseen_context": unseen} if unseen else {}),
                **(
                    {"seen_evaluation_sha256": dict(request.evaluation_sha256)}
                    if request.evaluation_sha256
                    else {}
                ),
                # An end gate's closure (ADR 0025) and an evaluation's attempts (ADR 0027): one
                # list of the artifacts shown but not opened.
                **(
                    {"unopened": (closure_unopened if request.closure else []) + not_opened}
                    if request.closure or not_opened
                    else {}
                ),
                **(
                    {
                        "simulated_person": True,
                        "behaviour": str(simulated_person.get("behaviour", ""))[:40],
                        "requested_by": str(simulated_person.get("requested_by", ""))[:80],
                    }
                    if simulated_person is not None
                    else {}
                ),
            )
            if simulated_person is not None:
                run.simulated_decisions += 1
            for aid in request.artifact_ids:
                artifact = run.artifacts.get(aid)
                if aid in request.closure:
                    # released (or approved at a plan gate) -> approved or rejected; what an
                    # earlier gate rejected or an edit replaced stays as it is (section 5)
                    if artifact.status not in CONSUMABLE:
                        continue
                    if decision is Decision.REJECT:
                        artifact.status = ArtifactStatus.REJECTED
                    elif artifact.status is ArtifactStatus.RELEASED:
                        artifact.status = ArtifactStatus.APPROVED
                    else:
                        continue
                else:
                    artifact.status = ArtifactStatus.SUPERSEDED if aid in planned else new_status
                artifact.decided_by, artifact.note = principal.id, note
            for new in planned.values():
                run.artifacts.insert(new)
            telemetry.gate_decisions.add(1, {"gate": request.gate_id, "decision": decision.value})

            run.pending_gate = None
            run.status = RunStatus.RUNNING
            if internal:  # never looked up as a station of the line (ADR 0025, section 5)
                from .orchestrator import after_internal_decision

                if after_internal_decision(
                    self, run, request, decision, note, principal, list(planned.values())
                ):
                    return self.advance(run)
                return run
            if decision is Decision.REJECT:
                gate = run.line.station(request.gate_id)
                run.attempts[gate.id] = run.attempts.get(gate.id, 0) + 1
                if gate.on_reject == "end" or run.attempts[gate.id] > gate.max_retries:
                    self._finish(run, RunStatus.REJECTED, f"rejected at gate '{gate.id}'")
                    return run
                target = run.line.index_of(gate.on_reject)
                group = run.line.parallel_group(target)
                # A rejection sent to a parallel group runs every member again (ADR 0016, rule
                # 5); the note goes to every member whose artifact this gate reviewed (question
                # 10), or to every member when the gate reviewed none of them (it reviewed a
                # later station's work): each member that runs again must know why.
                if group is None:
                    members = [gate.on_reject]
                else:
                    everyone = [s.id for s in run.line.stations[group[1] : group[2] + 1]]
                    members = [m for m in everyone if m in gate.reviews] or everyone
                for member in members:
                    run.feedback.setdefault(member, []).append(note)
                run.cursor = target
            elif decision is Decision.APPROVE:
                run.cursor += 1
            # EDIT: the cursor stays on the gate, which reopens for the edited artifacts.
            return self.advance(run)

    @staticmethod
    def _check_seen_context(
        run: Run, request: GateRequest, given: Mapping[str, str] | None
    ) -> dict[str, str]:
        """Context hashes must name artifacts a person could have been shown as they are now
        (or `@initial`, the run's initial data). Returns the checked map."""
        if given is None:
            return {}
        if not isinstance(given, Mapping):
            raise MagisterError("seen context must map artifact ids to SHA-256 hex digests")
        context: dict[str, str] = {}
        for aid, digest in given.items():
            if not isinstance(aid, str) or not isinstance(digest, str):
                raise MagisterError("seen context must map artifact ids to SHA-256 hex digests")
            context[aid] = digest
        for aid, digest in context.items():
            if aid == INITIAL_KEY:
                if digest != sha256_hex(run.initial):
                    raise MagisterError("seen context: the initial data changed since shown")
                continue
            try:
                artifact = run.artifacts.get(aid)
            except KeyError:
                raise MagisterError(f"seen context: no artifact '{_clean(aid, 80)}'") from None
            if aid in request.artifact_ids:
                raise MagisterError(f"seen context: {aid} is under review (use seen_sha256)")
            if artifact.status not in CONSUMABLE or artifact not in run.artifacts.current(
                artifact.station_id
            ):
                raise MagisterError(f"seen context: {aid} is not a current, readable artifact")
            if not artifact.intact():
                raise ArtifactIntegrityError(f"{aid} no longer matches its recorded hash")
            if digest != artifact.content_hash:
                raise MagisterError(f"seen context: {aid} changed since the human looked at it")
        return context

    @staticmethod
    def _check_unseen(
        run: Run, given: Sequence[str] | None, request: GateRequest | None = None
    ) -> list[str]:
        if given is None:
            return []
        if isinstance(given, (str, bytes)) or not all(isinstance(a, str) for a in given):
            raise MagisterError("unseen context must be a list of artifact ids")
        unseen = list(dict.fromkeys(given))
        for aid in unseen:
            try:
                run.artifacts.get(aid)
            except KeyError:
                raise MagisterError(f"unseen context: no artifact '{_clean(aid, 80)}'") from None
            if request is not None and aid in request.closure:
                # ADR 0025, section 5: the closure is part of the request, shown, not "listed"
                raise MagisterError(f"unseen context: {aid} is under review at this gate")
        return unseen

    @staticmethod
    def _check_opened(request: GateRequest, given: Sequence[str] | None) -> list[str]:
        """The request's artifacts the person did not open (ADR 0025, section 5): allowed, and
        recorded for an end gate with a closure. Without `opened`, none is known to be opened."""
        if given is None:
            return list(request.artifact_ids)
        if isinstance(given, (str, bytes)) or not all(isinstance(a, str) for a in given):
            raise MagisterError("opened must be a list of artifact ids")
        seen = set(given)
        if not seen <= set(request.artifact_ids):
            raise MagisterError("opened names artifacts that are not under review")
        return [a for a in request.artifact_ids if a not in seen]

    @staticmethod
    def _approved_a_plan(run: Run, request: GateRequest, principal: Principal) -> bool:
        """`distinct_approvers` (ADR 0025, section 5): at the end gate of a master that sets
        it, a person who approved any plan or results gate of the run, in any round."""
        gate = next((s for s in run.line.stations if s.id == request.gate_id), None)
        if gate is None:  # an orchestration's own gate (or a line changed under the run)
            return False
        for sid in gate.reviews:
            reviewed = next((s for s in run.line.stations if s.id == sid), None)
            orch = reviewed.orchestrates if reviewed is not None else None
            state = run.orchestrations.get(sid)
            if (
                orch is not None
                and orch.distinct_approvers
                and state is not None
                and principal.id in state.approvers
            ):
                return True
        return False

    # ------------------------------------------------------------------ Andon
    @property
    def global_andon(self) -> AndonState | None:
        """The line-wide Andon, if one is pulled (a copy: changing it changes nothing)."""
        andon = self._global_andon
        return None if andon is None else AndonState(andon.reason, andon.by, andon.automatic)

    def _stopped(self, run: Run) -> bool:
        return run.andon is not None or self._global_andon is not None

    def _halt(self, run: Run) -> None:
        # Not if the stop was released meanwhile (a global pull racing a global release would
        # otherwise leave a run STOPPED with no Andon anywhere, and nothing could resume it).
        if run.status in TERMINAL or run.status is RunStatus.STOPPED or not self._stopped(run):
            return
        run.resume_status = run.status
        run.status = RunStatus.STOPPED
        reason = run.andon or self._global_andon
        run.audit.append("run.halted", "magister", reason=reason.reason if reason else "andon")

    def _auto_andon(self, run: Run, reason: str, **details: Any) -> None:
        """Pull the run Andon automatically. Setting it and writing its record happen together
        under the commit lock; if it is already pulled nothing is written (two branches hitting
        a limit at once give one record, ADR 0016 section 3)."""
        with run.commit:
            if run.andon is not None:
                return
            run.andon = AndonState(reason=reason, by=SYSTEM.id, automatic=True)  # stop first
            run.audit.append(
                "andon.pulled", SYSTEM.id, scope="run", automatic=True, reason=reason, **details
            )
        telemetry.andon_pulled.add(1, {"automatic": True, "reason": reason})

    def _require_andon(self, run: Run | None, principal: Principal, permission: Permission) -> None:
        """Refuse and record the refusal, like gate decisions: in the run's chain, or once in
        the engine's control chain for the global Andon (not once per live run)."""
        if principal.has(permission):
            return
        if run is None:
            log: AuditLog | None = self.control_log()
        else:
            log = run.audit if run.status not in TERMINAL else None
        if log is not None:
            self._record_denial(
                log,
                "andon.denied",
                principal.id,
                permission.value,
                action=permission.value,
                scope="run" if run is not None else "global",
                reason="role does not allow this Andon action",
            )
        principal.require(permission)  # raises PermissionDenied

    def pull_andon(self, run: Run, principal: Principal, reason: str) -> Run:
        """Stop one run (managers and architects). Takes effect at the next check at the latest."""
        self._authenticate(principal)
        self._require_andon(run, principal, Permission.PULL_ANDON)
        if run.status in TERMINAL:
            raise MagisterError("the run has already ended")
        with run.commit:
            # Stop first: an unwritable chain must not leave the run running. Recorded (who
            # pulled, and why) even when the Andon is already pulled, but the first reason
            # stays: a release must answer the stop that happened first.
            if run.andon is None:
                run.andon = AndonState(reason=reason, by=principal.id, automatic=False)
            run.audit.append(
                "andon.pulled", principal.id, scope="run", automatic=False, reason=reason
            )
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
        self._require_andon(run, principal, Permission.RELEASE_ANDON)
        with run.lock:
            if run.andon is None:
                raise MagisterError("this run has no Andon pulled")
            if run.andon.reason == "budget_exceeded" and not extra_budget_usd:
                raise MagisterError("a budget stop can only be released with extra_budget_usd")
            budget = run.budget_usd
            if extra_budget_usd is not None:
                if not math.isfinite(extra_budget_usd) or extra_budget_usd <= 0:
                    raise MagisterError("extra budget must be a positive, finite amount")
                budget = max(run.budget_usd or 0.0, run.cost_usd) + extra_budget_usd
            run.audit.append(  # first the record; nothing changes if it cannot be written
                "andon.released",
                principal.id,
                reason=reason,
                extra_budget_usd=extra_budget_usd,
                budget_usd=budget,
            )
            run.budget_usd = budget
            run.andon = None
            return self._resume(run)

    def pull_global_andon(self, principal: Principal, reason: str) -> None:
        """Stop every run. Recorded first in the control chain (nothing changes if that fails),
        then in each live run's chain as it is stopped."""
        self._authenticate(principal)
        self._require_andon(None, principal, Permission.PULL_ANDON)
        self.control_log().append("andon.pulled", principal.id, scope="global", reason=reason)
        if self._global_andon is None:  # a second pull is recorded; the first reason stays
            self._global_andon = AndonState(reason=reason, by=principal.id, automatic=False)
        failed = []
        for run in list(self._runs):
            if run.status not in TERMINAL:
                try:
                    with run.commit:  # in one order with the branches' commits (ADR 0016)
                        run.audit.append(
                            "andon.pulled",
                            principal.id,
                            scope="global",
                            automatic=False,
                            reason=reason,
                        )
                except Exception:  # its chain cannot be written; the global flag still stops it
                    failed.append(run.id)
                self._halt_if_idle(run)
        telemetry.andon_pulled.add(1, {"automatic": False, "reason": reason})
        if failed:
            raise AuditIntegrityError(f"stopped, but could not record it in: {', '.join(failed)}")

    def release_global_andon(self, principal: Principal, reason: str) -> None:
        """Resume runs stopped only by the global Andon. Recorded first in the control chain;
        a run is resumed only after its own release record is written."""
        self._authenticate(principal)
        self._require_andon(None, principal, Permission.RELEASE_ANDON)
        if self._global_andon is None:
            raise MagisterError("the global Andon is not pulled")
        self.control_log().append("andon.released", principal.id, scope="global", reason=reason)
        self._global_andon = None
        failed = []
        for run in list(self._runs):
            with run.lock:
                if run.status is RunStatus.STOPPED and run.andon is None:
                    try:
                        run.audit.append(
                            "andon.released", principal.id, scope="global", reason=reason
                        )
                    except Exception:  # left stopped: its chain says it never resumed
                        failed.append(run.id)
                        continue
                    self._resume(run)
        if failed:
            raise AuditIntegrityError(f"released, but these runs stay stopped: {failed}")

    def _halt_if_idle(self, run: Run) -> None:
        """Halt now unless a station is executing; that one halts at its next check."""
        if run.lock.acquire(blocking=False):
            try:
                self._halt(run)
                self._save_quietly(run)
            finally:
                run.lock.release()

    def _resume(self, run: Run) -> Run:
        if run.andon is not None or self._global_andon is not None:
            return run
        if run.status is RunStatus.STOPPED:
            run.status = run.resume_status or RunStatus.RUNNING
            run.resume_status = None
        if run.status is RunStatus.RUNNING:
            return self.advance(run)
        self._save_quietly(run)
        return run

    # --------------------------------------------------------------- finishing
    @staticmethod
    def _try_append(run: Run, type_: str, actor: str, **data: Any) -> None:
        """A failure record; if it cannot be written, the closing record is still tried."""
        try:
            run.audit.append(type_, actor, **data)
        except Exception as exc:
            log.error("could not write %s for run %s (%s)", type_, run.id, type(exc).__name__)

    def _finish_safely(self, run: Run, reason: str) -> None:
        """End a failed run. The closing record is always attempted (the audit store retries
        a locked database); if it still cannot be written, the run ends FAILED in memory, the
        reason says the chain has no closing record, and verification will show it unsealed
        (review 2026-12-04, item 1)."""
        try:
            self._finish(run, RunStatus.FAILED, reason)
        except Exception as exc:
            run.status = RunStatus.FAILED
            run.pending_gate = None
            run.end_reason = f"{reason}; the closing audit record could not be written"
            log.error("run %s: closing record not written (%s)", run.id, type(exc).__name__)
            self._save_quietly(run)

    def _finish(self, run: Run, status: RunStatus, reason: str) -> None:
        try:
            self._flush_denials(run.audit)
        except Exception as exc:  # the closing record below is still attempted
            log.error("run %s: pending refusal counts not written (%s)", run.id, type(exc).__name__)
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
        self._save_quietly(run)  # an ended run's state is removed: its chain is its history

    # ------------------------------------------------------------ persistence
    def _save(self, run: Run, executing: str | None = None) -> None:
        """Save the run's state (ADR 0013), or remove it once the run has ended. The document
        records the chain position it reflects and is authenticated with the audit key."""
        if self._state is None:
            return
        with run.lock:
            if run.status in TERMINAL:
                self._state.remove(run.id)
                return
            from .restore import run_document

            with run.commit:  # branches of a parallel step write under it (ADR 0016)
                document = run_document(run, executing)
            raw = canonical_json(document)
            mac = state_mac(self._audit_key, raw) if self._audit_key is not None else ""
            blob = canonical_json({"mac": mac, "state": document}).decode("utf-8")
            self._state.put(run.id, blob)

    def _save_quietly(self, run: Run) -> None:
        """Save at a resting point. A failure is logged, not raised: the chain is the
        authority, and a state that falls behind it is refused at restore (fail closed)."""
        try:
            self._save(run)
        except Exception as exc:
            log.error("run %s: state not saved (%s)", run.id, type(exc).__name__)

    def restore(self, rebind: Rebind) -> RestoreReport:
        """Bring back the runs saved in the state store by an earlier process (ADR 0013).
        Call once, before starting any run. `rebind` gives each run its handlers and model
        again; every run that fails a check is ended, failed, with the reason in its chain.
        The global Andon is rebuilt from the control chain."""
        from .restore import restore_engine

        return restore_engine(self, rebind)

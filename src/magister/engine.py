"""The domain-agnostic engine: runs lines, enforces gates, pulls the Andon, keeps the audit."""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
import math
import re
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Protocol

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


Handler = Callable[[StationContext], Mapping[str, Any]]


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

    handlers: Mapping[str, Handler]
    llm: LLMAdapter | None


Rebind = Callable[[RestoredRun], RunBinding]


@dataclass
class RestoreReport:
    """What `Engine.restore` did: runs restored, runs ended (id -> reason)."""

    restored: list[str] = field(default_factory=list)
    ended: dict[str, str] = field(default_factory=dict)
    global_andon: bool = False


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
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)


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
    """Wraps the adapter: checks the Andon, records every call, enforces the budget."""

    def __init__(self, engine: Engine, run: Run, station: StationDef) -> None:
        self._engine = engine
        self._run = run
        self._station = station

    def complete(self, *, system: str, prompt: str, purpose: str | None = None) -> LLMResponse:
        engine, run, st = self._engine, self._run, self._station
        if engine._stopped(run):
            raise LineStopped("the Andon is pulled")
        adapter = run.llm if run.llm is not None else engine._llm
        if adapter is None:
            raise MagisterError("this engine has no LLM adapter configured")
        adapter = station_adapter(adapter, run.line, st.id)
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
        self._check_budget(adapter, system, prompt)
        left = None if run.budget_usd is None else max(run.budget_usd - run.cost_usd, 0.0)
        with telemetry.tracer.start_as_current_span(
            "magister.llm.call",
            attributes={"magister.station": st.id},
            record_exception=False,  # exception texts may quote model output: never in spans
            set_status_on_exception=False,
        ) as span:
            try:
                if isinstance(adapter, BudgetAware):
                    response = adapter.complete_bounded(
                        system=system, prompt=prompt, station_id=st.id, max_cost_usd=left
                    )
                else:
                    response = adapter.complete(system=system, prompt=prompt, station_id=st.id)
            except ModelCallError as exc:
                span.set_attribute("error.type", type(exc).__name__)
                self._record_failed_call(adapter, exc)
                if isinstance(exc, ModelBudgetExceeded):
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
        run.cost_usd = round(run.cost_usd + response.cost_usd, 8)
        try:
            self._append_call(response, system, prompt, purpose)
        except Exception:
            # The call was billed: it must not vanish. The station fails and its
            # `station.failed` record carries the charge (review 2026-12-04, item 1).
            raise ModelCallError(
                "the audit record of a billed model call could not be written",
                charged_usd=response.cost_usd,
            ) from None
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

    def _append_call(
        self, response: LLMResponse, system: str, prompt: str, purpose: str | None
    ) -> None:
        run, st = self._run, self._station
        run.audit.append(
            "llm.call",
            f"agent:{st.id}",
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
        )

    def _check_budget(self, adapter: LLMAdapter, system: str, prompt: str) -> None:
        """Stop before the call if past spend, or past spend plus the adapter's worst case,
        would exceed the run's budget or the provider's own cap (ADR 0007)."""
        engine, run = self._engine, self._run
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
        if run.budget_usd is not None and (
            run.cost_usd >= run.budget_usd
            or (estimate > 0 and run.cost_usd + estimate > run.budget_usd)
        ):
            details: dict[str, Any] = {"spent_usd": run.cost_usd, "budget_usd": run.budget_usd}
            if estimate > 0:
                details["next_call_max_usd"] = round(estimate, 8)
            engine._auto_andon(run, "budget_exceeded", **details)
            raise LineStopped("budget exhausted before the call")
        if provider_left is not None and (provider_left <= 0 or estimate > provider_left):
            engine._auto_andon(
                run,
                "provider_budget_exceeded",
                provider=str(getattr(adapter, "provider", "unknown")),
                provider_remaining_usd=round(max(provider_left, 0.0), 8),
                next_call_max_usd=round(estimate, 8),
            )
            raise LineStopped("the provider's budget cap would be exceeded")

    def _record_failed_call(self, adapter: LLMAdapter, exc: ModelCallError) -> None:
        """A failed call the provider may have billed: charge the run and record it."""
        run, st = self._run, self._station
        charged = exc.charged_usd if math.isfinite(exc.charged_usd) else 0.0
        if charged <= 0:
            return
        run.cost_usd = round(run.cost_usd + charged, 8)
        telemetry.llm_cost.add(charged, {"station": st.id, "model": "unknown"})
        try:
            run.audit.append(
                "llm.call_failed",
                f"agent:{st.id}",
                station=st.id,
                provider=_recorded_provider(adapter),
                error_type=type(exc).__name__,
                error=_clean(str(exc), 300),
                charged_usd=charged,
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
        routed = station_adapter(adapter, line, st.id)
        limit = getattr(routed, "max_tokens", None)
        table[st.id] = {
            "model_ref": ref,
            "max_tokens": limit if isinstance(limit, int) else max_tokens,
            "provider": _recorded_provider(routed),
            "model": _clean(str(getattr(routed, "model", "") or ""), 200) or None,
        }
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


class Engine:
    def __init__(
        self,
        handlers: Mapping[str, Handler],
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
        record changes."""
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
        handlers: Mapping[str, Handler] | None = None,
        llm: LLMAdapter | None = None,
        simulated: bool | None = None,
        people_simulated: bool | None = None,
        demo: bool = False,
        host_data: Mapping[str, Any] | None = None,
    ) -> Run:
        """Start a run. `handlers`, `llm` and `people_simulated` (older name: `simulated`)
        replace the engine's own for this run only, so one engine (one directory, one global
        Andon, one audit store) can host runs that each need their own workspace or stateful
        model adapter, and each chain says truthfully what was simulated (ADR 0008).

        Refused with `UnboundedSpendError`, before anything is recorded, when the line has AI
        stations and a real model with no bound on spend (ADR 0007, amended). A run with a
        real model needs a manager or an architect as `triggered_by` (ADR 0010).

        `host_data`: JSON the host needs to re-bind the run after a restart (ADR 0013), saved
        with the run's state when the engine has a state store. Never put secrets in it."""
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
        missing = sorted(
            {s.handler for s in line.stations if s.handler and s.handler not in available}
        )
        if missing:
            raise LineDefinitionError(f"no handler registered for: {', '.join(missing)}")
        if not model_simulated and any(s.kind in AI_KINDS for s in line.stations):
            _require_spend_bound(adapter, line)
            # ADR 0023: each station's own model (another provider, perhaps without a cap)
            # needs its own bound; an unknown model name is refused here, before any record.
            for st in line.stations:
                if st.kind in AI_KINDS:
                    routed = station_adapter(adapter, line, st.id)  # type: ignore[arg-type]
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
            try:
                # Saved before the station's first record: after a crash, the engine knows
                # it was executing and never runs it again (ADR 0013). If the state cannot
                # be saved, the station does not run.
                self._save(run, executing=station.id)
                self._execute(run, station)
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

    def _execute(self, run: Run, st: StationDef) -> None:
        actor = f"agent:{st.id}" if st.kind is not StationKind.TOOL else f"tool:{st.id}"
        attempt = run.executions.get(st.id, 0) + 1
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
        seen_context_sha256: Mapping[str, str] | None = None,
        unseen_context: Sequence[str] | None = None,
        simulated_person: Mapping[str, str] | None = None,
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
            context = self._check_seen_context(run, request, seen_context_sha256)
            unseen = self._check_unseen(run, unseen_context)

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
                artifact.status = ArtifactStatus.SUPERSEDED if aid in planned else new_status
                artifact.decided_by, artifact.note = principal.id, note
            for new in planned.values():
                run.artifacts.insert(new)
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
    def _check_unseen(run: Run, given: Sequence[str] | None) -> list[str]:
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
        return unseen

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
        run.andon = AndonState(reason=reason, by=SYSTEM.id, automatic=True)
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
        self._global_andon = AndonState(reason=reason, by=principal.id, automatic=False)
        failed = []
        for run in list(self._runs):
            if run.status not in TERMINAL:
                try:
                    run.audit.append(
                        "andon.pulled", principal.id, scope="global", automatic=False, reason=reason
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

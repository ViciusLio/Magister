"""The Control Room service: one engine hosting every run, plus read models for the API.

Authorisation lives in the engine. This module looks things up, calls the engine with the
authenticated principal and turns engine state and the audit chain into response models.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..artifacts import Artifact, ArtifactStatus
from ..audit import SEALING_TYPES, AuditRecord, AuditStore, canonical_json, verify_records
from ..engine import TERMINAL, AndonState, Decision, Engine, Run
from ..errors import AuditIntegrityError, MagisterError
from ..hosting import LineSpec
from ..line import AI_KINDS, StationKind
from ..principals import Principal, PrincipalKind
from .models import (
    AndonOut,
    ArtifactOut,
    CostRow,
    GateDetail,
    GateQueueItem,
    GateSummary,
    LineOut,
    RecordOut,
    RunDetail,
    RunSummary,
    StationOut,
    VerifyOut,
)

MAX_TIMELINE = 5000
MAX_CONTEXT_CONTENT = 64 * 1024


class NotFound(MagisterError):
    """The run, gate or line does not exist (404)."""


class Busy(MagisterError):
    """The run is executing a station right now (409, retry shortly)."""


def _andon(state: AndonState | None) -> AndonOut | None:
    if state is None:
        return None
    return AndonOut(reason=state.reason, by=state.by, automatic=state.automatic)


def _str(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


class ControlRoom:
    def __init__(
        self,
        *,
        principals: list[Principal],
        lines: Mapping[str, LineSpec],
        store: AuditStore,
        audit_key: bytes,
        workspace_dir: Path,
    ) -> None:
        directory = {p.id: p for p in principals if p.kind is PrincipalKind.HUMAN}
        self.engine = Engine({}, audit_store=store, directory=directory, audit_key=audit_key)
        self.lines = dict(lines)
        self.store = store
        self._key = audit_key
        self.workspace_dir = workspace_dir
        self._runs: dict[str, Run] = {}
        self._run_line: dict[str, str] = {}
        self._started_at: dict[str, str] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------- lookups
    def run(self, run_id: str) -> Run:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise NotFound(f"no live run '{run_id}'")
        return run

    def live_runs(self) -> list[Run]:
        with self._lock:
            return list(self._runs.values())

    def _spec_for(self, run: Run) -> LineSpec | None:
        return self.lines.get(self._run_line.get(run.id, ""))

    # ------------------------------------------------------------------- actions
    def start_run(self, principal: Principal, line_key: str) -> Run:
        spec = self.lines.get(line_key)
        if spec is None:
            raise NotFound(f"no line '{line_key}'")
        run_id = f"{line_key}-{uuid.uuid4().hex[:12]}"
        workspace = self.workspace_dir / run_id
        workspace.mkdir(parents=True, exist_ok=False)
        try:
            bundle = spec.build(workspace)
            run = self.engine.start(  # the engine decides who may start
                spec.line,
                triggered_by=principal,
                initial=bundle.initial,
                run_id=run_id,
                handlers=bundle.handlers,
                llm=bundle.llm,
                simulated=spec.simulated,
            )
        except Exception:
            if not self.store.records(run_id):  # refused before anything was recorded
                shutil.rmtree(workspace, ignore_errors=True)
            raise
        first = self.store.records(run.id)[:1]
        with self._lock:
            self._runs[run.id] = run
            self._run_line[run.id] = line_key
            self._started_at[run.id] = first[0].ts if first else ""
        return run

    def decide(
        self,
        run_id: str,
        request_id: str,
        principal: Principal,
        *,
        decision: str,
        note: str,
        seen_sha256: Mapping[str, str],
        replacements: Mapping[str, str] | None,
    ) -> Run:
        run = self.run(run_id)
        parsed: dict[str, Any] | None = None
        if replacements is not None:
            parsed = {aid: parse_json_text(text) for aid, text in replacements.items()}
        return self.engine.decide(
            run,
            request_id,
            principal=principal,
            decision=Decision(decision),
            note=note,
            replacements=parsed,
            seen_sha256=dict(seen_sha256),
        )

    def pull_andon(self, run_id: str, principal: Principal, reason: str) -> Run:
        return self.engine.pull_andon(self.run(run_id), principal, reason)

    def release_andon(
        self, run_id: str, principal: Principal, reason: str, extra_budget_usd: float | None
    ) -> Run:
        return self.engine.release_andon(
            self.run(run_id), principal, reason, extra_budget_usd=extra_budget_usd
        )

    def pull_global_andon(self, principal: Principal, reason: str) -> None:
        self.engine.pull_global_andon(principal, reason)

    def release_global_andon(self, principal: Principal, reason: str) -> None:
        self.engine.release_global_andon(principal, reason)

    # ---------------------------------------------------------------- read models
    def line_out(self, spec: LineSpec) -> LineOut:
        line = spec.line
        stations = [
            StationOut(
                id=s.id,
                kind=s.kind.value,
                handler=s.handler,
                inputs=list(s.inputs),
                side_effect=s.side_effect.value,
                reviews=list(s.reviews),
                on_reject=s.on_reject if s.kind is StationKind.GATE else None,
                max_retries=s.max_retries if s.kind is StationKind.GATE else None,
            )
            for s in line.stations
        ]
        return LineOut(
            name=spec.name,
            title=spec.title,
            description=spec.description,
            simulated=spec.simulated,
            line_name=line.name,
            version=str(line.version),
            fingerprint=line.fingerprint(),
            budget_usd=line.budget_usd,
            separation_of_duties=line.separation_of_duties,
            stations=stations,
        )

    def summary(self, run: Run) -> RunSummary:
        spec = self._spec_for(run)
        gate = run.pending_gate
        return RunSummary(
            id=run.id,
            line=spec.name if spec else run.line.name,
            line_title=spec.title if spec else run.line.name,
            live=True,
            status=run.status.value,
            simulated=spec.simulated if spec else False,
            triggered_by=run.triggered_by.id,
            started_at=self._started_at.get(run.id) or None,
            cost_usd=run.cost_usd,
            budget_usd=run.budget_usd,
            andon=_andon(run.andon),
            pending_gate=None
            if gate is None
            else GateSummary(
                request_id=gate.id, gate_id=gate.gate_id, artifact_ids=list(gate.artifact_ids)
            ),
            end_reason=run.end_reason,
        )

    def _history_summary(self, run_id: str, records: list[AuditRecord]) -> RunSummary:
        """A run of an earlier process: only its persisted audit chain is left."""
        first, last = records[0], records[-1]
        sealed = last.type in SEALING_TYPES
        cost = (
            _num(last.data.get("cost_usd"))
            if sealed
            else sum(_num(r.data.get("cost_usd")) for r in records if r.type == "llm.call")
        )
        return RunSummary(
            id=run_id,
            line=_str(first.data.get("line"), "?"),
            line_title=_str(first.data.get("line"), "?"),
            live=False,
            status=_str(last.data.get("status"), "ended") if sealed else "interrupted",
            simulated=first.simulated,
            triggered_by=first.actor,
            started_at=first.ts,
            cost_usd=round(cost, 8),
            budget_usd=_num(first.data.get("budget_usd")) or None,
            andon=None,
            pending_gate=None,
            end_reason=(_str(last.data.get("reason")) or None)
            if sealed
            else "the server restarted: run state was in memory and is lost",
        )

    def summaries(self) -> list[RunSummary]:
        live = self.live_runs()
        out = [self.summary(r) for r in live]
        live_ids = {r.id for r in live}
        for run_id in self.store.run_ids():
            if run_id in live_ids:
                continue
            try:
                records = self.store.records(run_id)
            except (ValueError, TypeError):
                records = []
            if records:
                out.append(self._history_summary(run_id, records))
        out.sort(key=lambda s: s.started_at or "", reverse=True)
        return out

    def detail(self, run_id: str) -> RunDetail:
        with self._lock:
            run = self._runs.get(run_id)
        try:
            records = self.store.records(run_id)
        except (ValueError, TypeError) as exc:
            raise MagisterError("the audit chain of this run is unreadable; verify it") from exc
        if run is None and not records:
            raise NotFound(f"no run '{run_id}'")
        base = self.summary(run) if run is not None else self._history_summary(run_id, records)
        costs: dict[tuple[str, str], CostRow] = {}
        for r in records:
            if r.type != "llm.call":
                continue
            key = (_str(r.data.get("station"), "?"), _str(r.data.get("model"), "?"))
            row = costs.setdefault(
                key,
                CostRow(
                    station=key[0], model=key[1], calls=0, tokens_in=0, tokens_out=0, cost_usd=0
                ),
            )
            row.calls += 1
            row.tokens_in += int(_num(r.data.get("tokens_in")))
            row.tokens_out += int(_num(r.data.get("tokens_out")))
            row.cost_usd = round(row.cost_usd + _num(r.data.get("cost_usd")), 8)
        timeline = [
            RecordOut(
                seq=r.seq, ts=r.ts, type=r.type, actor=r.actor, simulated=r.simulated, data=r.data
            )
            for r in records[-MAX_TIMELINE:]
        ]
        return RunDetail(
            **base.model_dump(),
            costs=list(costs.values()),
            timeline=timeline,
            timeline_truncated=len(records) > MAX_TIMELINE,
        )

    def _artifact_out(self, run: Run, a: Artifact, *, full: bool) -> ArtifactOut:
        station = run.line.station(a.station_id)
        ai = station.kind in AI_KINDS and a.edited_by is None
        text = canonical_json(a.payload).decode("utf-8")
        intact = hashlib.sha256(text.encode("utf-8")).hexdigest() == a.content_hash
        show = full or (ai and len(text) <= MAX_CONTEXT_CONTENT)
        return ArtifactOut(
            id=a.id,
            station_id=a.station_id,
            station_kind=station.kind.value,
            name=a.name,
            version=a.version,
            status=a.status.value,
            produced_by=a.produced_by,
            ai_generated=ai,
            # Inspector verdicts, and AI output no gate reviews, inform people; they decide nothing.
            advisory=ai
            and (station.kind is StationKind.INSPECTOR or a.status is ArtifactStatus.RELEASED),
            edited_by=a.edited_by,
            decided_by=a.decided_by,
            derived_from=list(a.derived_from),
            content_sha256=a.content_hash,
            intact=intact,
            content=text if show else None,
        )

    def gate_detail(self, run_id: str) -> GateDetail:
        run = self.run(run_id)
        if not run.lock.acquire(timeout=2.0):
            raise Busy("the run is executing a station; try again in a moment")
        try:
            request = run.pending_gate
            if request is None:
                raise NotFound(f"run '{run_id}' is not waiting at a gate")
            reviewed = [run.artifacts.get(aid) for aid in request.artifact_ids]
            context_ids: list[str] = []
            for a in reviewed:
                for parent in a.derived_from:
                    if parent not in context_ids and parent not in request.artifact_ids:
                        context_ids.append(parent)
            gate = run.line.station(request.gate_id)
            spec = self._spec_for(run)
            return GateDetail(
                run_id=run.id,
                line=spec.name if spec else run.line.name,
                line_title=spec.title if spec else run.line.name,
                triggered_by=run.triggered_by.id,
                request_id=request.id,
                gate_id=request.gate_id,
                reviews=list(gate.reviews),
                on_reject=gate.on_reject,
                artifacts=[self._artifact_out(run, a, full=True) for a in reviewed],
                context=[
                    self._artifact_out(run, run.artifacts.get(aid), full=False)
                    for aid in context_ids
                ],
            )
        finally:
            run.lock.release()

    def gate_queue(self) -> list[GateQueueItem]:
        items: list[GateQueueItem] = []
        for run in self.live_runs():
            request = run.pending_gate
            if request is None:
                continue
            summary = self.summary(run)
            items.append(
                GateQueueItem(
                    run_id=run.id,
                    line=summary.line,
                    line_title=summary.line_title,
                    triggered_by=run.triggered_by.id,
                    request_id=request.id,
                    gate_id=request.gate_id,
                    artifacts=len(request.artifact_ids),
                    simulated=summary.simulated,
                )
            )
        return items

    def global_andon(self) -> AndonOut | None:
        return _andon(self.engine.global_andon)

    def verify(self, run_id: str) -> VerifyOut:
        """Recompute the chain from the database, with the key and, for live runs, the head
        this process holds in memory (so a truncated or rewritten chain is caught)."""
        with self._lock:
            run = self._runs.get(run_id)
        records: list[AuditRecord] = []
        head: str | None = None
        error: str | None = None
        try:
            for _ in range(3):  # a live run may append while we read; take a consistent pair
                records = self.store.records(run_id)
                expected = run.audit.head if run is not None else None
                if expected is None or (records and records[-1].hash == expected):
                    break
            if not records and run is None:
                raise NotFound(f"no run '{run_id}'")
            head = verify_records(
                records,
                key=self._key,
                expect_head=run.audit.head if run is not None else None,
                require_sealed=run is not None and run.status in TERMINAL,
            )
        except AuditIntegrityError as exc:
            error = str(exc)
        except (ValueError, TypeError, KeyError) as exc:  # a record that is not even valid JSON
            error = f"unreadable audit record ({type(exc).__name__})"
        return VerifyOut(
            run_id=run_id,
            ok=error is None,
            records=len(records),
            head=head,
            error=error,
            anchored=run is not None,
            sealed=bool(records) and records[-1].type in SEALING_TYPES,
            keyed=True,
        )

    def verify_all(self) -> list[VerifyOut]:
        return [self.verify(run_id) for run_id in self.store.run_ids()]


def parse_json_text(text: str) -> Any:
    """Parse a human edit. Strict JSON: no NaN or Infinity, nothing but JSON values."""

    def refuse(constant: str) -> Any:
        raise MagisterError(f"edits must be plain JSON ({constant} is not allowed)")

    try:
        value = json.loads(text, parse_constant=refuse)
    except json.JSONDecodeError as exc:
        raise MagisterError(f"the edit is not valid JSON (line {exc.lineno})") from exc
    except RecursionError as exc:
        raise MagisterError("the edit is nested too deeply") from exc
    canonical_json(value)
    return value

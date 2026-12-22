"""Saving and restoring the state of live runs across restarts (ADR 0013).

The audit chain is the authority. A saved document is accepted only if it is authenticated
with the audit key, matches the chain's `run.started`, sits at a position the chain contains,
and lists exactly the artifacts the chain recorded, with the same hashes. Anything else ends the
run, failed, with the reason in its chain. A station that was executing is never run again.
"""

from __future__ import annotations

import copy
import hmac
import json
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from . import state as _state_module
from . import telemetry
from .artifacts import Artifact, ArtifactStatus, ArtifactStore
from .audit import (
    SEALING_TYPES,
    AuditLog,
    AuditRecord,
    canonical_json,
    sha256_hex,
    verify_records,
)
from .documents.limits import check_restored_inputs
from .engine import (
    CONTROL_CHAIN_KEY,
    CONTROL_LINE,
    SYSTEM,
    AndonState,
    Engine,
    GateRequest,
    ParallelState,
    Rebind,
    RestoredRun,
    RestoreReport,
    Run,
    RunStatus,
    _station_bounds,
    _usd,
    concurrent_handlers,
    declares_simulated,
    is_parallel_safe,
    line_handlers,
    model_routing_table,
)
from .errors import AuditIntegrityError, MagisterError
from .evaluation import (
    evaluated_station,
    load_loops,
    saved_loops,
)
from .line import LineDef
from .orchestration import (
    ORCHESTRATION_STATE_LIMIT,
    OrchestrationState,
    master_of,
)
from .principals import Principal, PrincipalKind, Role
from .saving import grant, has_unknown_outcome, save_station, unresolved_write
from .state import state_mac

log = logging.getLogger("magister.restore")

# Records that change no run state: they may follow the saved head (refusals are written
# without saving the state, ADR 0013 decision 3).
NEUTRAL_TYPES = frozenset({"gate.decision_denied", "andon.denied"})
# `evaluation.recorded` creates the evaluation artifact of an evaluated station (ADR 0027).
_ARTIFACT_TYPES = frozenset(
    {"artifact.proposed", "artifact.released", "artifact.edited", "evaluation.recorded"}
)
RESTART_REASON = "restarted"
UNVERIFIABLE_CONTROL = "control_chain_unverifiable"


class _Refused(Exception):
    """The saved state cannot be trusted or used: the run is ended, failed."""

    def __init__(
        self, reason: str, interrupted: dict[str, Any] | list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.interrupted = interrupted
        self.saved_seq: int | None = None  # the chain position of the refused state, if known


# --------------------------------------------------------------------------- saving
def _andon(state: AndonState | None) -> dict[str, Any] | None:
    if state is None:
        return None
    return {"reason": state.reason, "by": state.by, "automatic": state.automatic}


def _artifact(a: Artifact) -> dict[str, Any]:
    return {
        "id": a.id,
        "station_id": a.station_id,
        "name": a.name,
        "version": a.version,
        "content_hash": a.content_hash,
        "status": a.status.value,
        "produced_by": a.produced_by,
        "derived_from": list(a.derived_from),
        "decided_by": a.decided_by,
        "edited_by": a.edited_by,
        "note": a.note,
        "json": a._json,
    }


def run_document(run: Run, executing: str | None) -> dict[str, Any]:
    """The JSON document saved for a live run. `executing`: the station about to run. Inside
    a parallel step (ADR 0016) `parallel` says which members finished, which are executing,
    which the last execution never started and each executing member's share; it is null
    otherwise (and the plain `executing` is null inside a step). `station_bounds`: the run's
    per-station worst-case table, or null (format 2, question 12)."""
    gate = run.pending_gate
    par = run.parallel
    return {
        "parallel": None
        if par is None
        else {
            "group": par.group,
            "finished": list(par.finished),
            "executing": list(par.executing),
            "not_started": list(par.not_started),
            "shares_usd": dict(par.shares_usd),
        },
        "station_bounds": None
        if run.station_bounds is None
        else {k: dict(v) for k, v in run.station_bounds.items()},
        # ADR 0025 (format 3): per master, its orchestration; message contents are artifacts.
        "orchestrations": {k: v.to_json() for k, v in run.orchestrations.items()},
        "format": _state_module.STATE_FORMAT,
        "run_id": run.id,
        "chain": {"seq": run.audit.length, "head": run.audit.head},
        "executing": executing,
        "line": run.line.model_dump(mode="json"),
        "line_fingerprint": run.line_fingerprint,
        "triggered_by": {
            "id": run.triggered_by.id,
            "kind": run.triggered_by.kind.value,
            "role": run.triggered_by.role.value if run.triggered_by.role else None,
        },
        "initial": run.initial,
        "status": run.status.value,
        "resume_status": run.resume_status.value if run.resume_status else None,
        "cursor": run.cursor,
        "cost_usd": run.cost_usd,
        "budget_usd": run.budget_usd,
        "andon": _andon(run.andon),
        "pending_gate": None
        if gate is None
        else {
            "id": gate.id,
            "gate_id": gate.gate_id,
            "artifact_ids": list(gate.artifact_ids),
            "content_sha256": dict(gate.content_sha256),
            "evaluation": copy.deepcopy(gate.evaluation),
            "evaluation_sha256": dict(gate.evaluation_sha256),
            "closure": list(gate.closure),
            "writes": copy.deepcopy(gate.writes),
        },
        "evaluations": saved_loops(run),
        "feedback": run.feedback,
        "attempts": run.attempts,
        "executions": run.executions,
        "gate_seq": run.gate_seq,
        "model_simulated": run.model_simulated,
        "people_simulated": run.people_simulated,
        "host_data": run.host_data,
        "artifacts": [_artifact(a) for a in run.artifacts.all()],
    }


# ------------------------------------------------------------------------ restoring
def restore_engine(engine: Engine, rebind: Rebind) -> RestoreReport:
    store = engine._state
    if store is None:
        raise MagisterError("this engine has no run-state store")
    if engine._runs:
        raise MagisterError("restore runs before starting any")
    if engine._audit_key is None:
        # Without a key a saved document cannot be authenticated (ADR 0013, decision 10).
        raise MagisterError(
            "restoring runs needs an audit key: without one the saved state cannot be "
            "authenticated (configure audit_key)"
        )
    report = RestoreReport()
    had_control = _restore_global_andon(engine)
    report.global_andon = engine._global_andon is not None
    for run_id, blob in store.items():
        try:
            outcome = _restore_run(engine, run_id, blob, rebind)
        except Exception as exc:  # never let one run stop the others or the host
            log.error("run %s: restore failed (%s)", run_id, type(exc).__name__)
            report.ended[run_id] = f"restore failed ({type(exc).__name__})"
            continue
        if outcome is None:
            continue
        if isinstance(outcome, Run):
            report.restored.append(run_id)
            telemetry.runs_restored.add(1, {"outcome": "restored"})
        else:
            report.ended[run_id] = outcome
            telemetry.runs_restored.add(1, {"outcome": "ended"})
    if had_control or report.restored or report.ended:
        engine.control_log().append(
            "engine.restored",
            SYSTEM.id,
            restored=len(report.restored),
            ended=len(report.ended),
            global_andon=report.global_andon,
        )
    return report


def _restore_global_andon(engine: Engine) -> bool:
    """Rebuild the global Andon from the control chains (ADR 0013, decision 6). The last global
    pull or release across every verifying control chain, by time, decides. The recorded current
    chain is reopened and continued. Fail closed: if the record of the current chain is missing,
    names a chain that is missing or not the latest, or any control chain does not verify, the
    Andon is pulled, in a new control chain. Returns whether any control chain existed."""
    store = engine._state
    assert store is not None  # noqa: S101
    chain_id = store.get_value(CONTROL_CHAIN_KEY)
    chains = [rid for rid in engine._store.run_ids() if rid.startswith("control-")]
    if not chain_id and not chains:
        return False
    problems: list[str] = []
    last_ts: dict[str, str] = {}
    events: list[tuple[str, str, int, AndonState | None]] = []
    first_records: dict[str, AuditRecord] = {}
    for cid in chains:
        records = engine._store.records(cid)
        try:
            verify_records(records, key=engine._audit_key)
            if records[0].data.get("line") != CONTROL_LINE:
                raise AuditIntegrityError("not a control chain")
        except (AuditIntegrityError, AttributeError, TypeError, ValueError):
            problems.append(f"control chain {cid[:40]} does not verify")
            continue
        first_records[cid] = records[0]
        last_ts[cid] = records[-1].ts
        for r in records:
            if r.type in ("andon.pulled", "andon.released") and r.data.get("scope") == "global":
                state = (
                    AndonState(
                        str(r.data.get("reason", "")), r.actor, r.data.get("automatic") is True
                    )
                    if r.type == "andon.pulled"
                    else None
                )
                events.append((r.ts, cid, r.seq, state))
    if not chain_id:
        problems.append("the record of the current control chain is missing")
    elif chain_id not in last_ts:
        problems.append("the recorded control chain is missing or does not verify")
    elif last_ts[chain_id] < max(last_ts.values()):
        problems.append("the recorded control chain is not the latest one")
    if problems:
        for problem in problems:
            log.error("global Andon pulled at restore: %s", problem)
        new = engine.control_log()  # a new control chain, recorded as the current one
        new.append(
            "andon.pulled",
            SYSTEM.id,
            scope="global",
            automatic=True,
            reason=UNVERIFIABLE_CONTROL,
            problems=[p[:120] for p in problems[:5]],
            previous_control_chain=(chain_id or "")[:80],
        )
        engine._global_andon = AndonState(UNVERIFIABLE_CONTROL, SYSTEM.id, True)
        telemetry.andon_pulled.add(1, {"automatic": True, "reason": UNVERIFIABLE_CONTROL})
        return True
    assert chain_id is not None  # noqa: S101  (checked above)
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    with engine._control_lock:
        engine._control = AuditLog(
            chain_id,
            engine._store,
            clock=engine._clock,
            simulated=first_records[chain_id].simulated,
            key=engine._audit_key,
        )
    engine._global_andon = events[-1][3] if events else None
    return True


def _restore_run(engine: Engine, run_id: str, blob: str, rebind: Rebind) -> Run | str | None:
    """A restored run, the reason it was ended, or None when there was nothing to do."""
    state_store = engine._state
    assert state_store is not None  # noqa: S101
    records = engine._store.records(run_id)
    try:
        verify_records(records, key=engine._audit_key)
    except AuditIntegrityError as exc:
        # Nothing can be appended to a chain that does not verify; it shows as unreadable.
        state_store.remove(run_id)
        log.error("run %s: audit chain does not verify (%s); state discarded", run_id, exc)
        return f"the audit chain does not verify: {exc}"
    if records[-1].type in SEALING_TYPES:  # it ended; only the removal of its state was lost
        state_store.remove(run_id)
        return None
    try:
        run = _rebuild(engine, run_id, blob, records, rebind)
    except _Refused as refusal:
        return _end(engine, run_id, records, refusal)
    _resume_restored(engine, run, records)
    return run


def _end(engine: Engine, run_id: str, records: Sequence[AuditRecord], refusal: _Refused) -> str:
    """Close the chain of a run that cannot be restored, failed, with the reason."""
    audit = AuditLog(
        run_id,
        engine._store,
        clock=engine._clock,
        simulated=records[0].simulated,
        key=engine._audit_key,
    )
    interrupted = refusal.interrupted
    for item in [interrupted] if isinstance(interrupted, dict) else interrupted or []:
        audit.append("station.interrupted", "magister", **item)
    lost = unresolved_write(records, refusal.saved_seq)
    if lost is not None:  # ADR 0031, decision 6: say which file a person has to look for
        audit.append("connector.unresolved", "magister", **lost)
    audit.append(
        "run.ended",
        "magister",
        status=RunStatus.FAILED.value,
        reason=refusal.reason,
        cost_usd=_chain_cost(records),
        artifacts=sorted(_chain_artifacts(records)),
    )
    assert engine._state is not None  # noqa: S101
    engine._state.remove(run_id)
    telemetry.runs_ended.add(1, {"line": str(records[0].data.get("line", "?")), "status": "failed"})
    log.warning("run %s ended at restore: %s", run_id, refusal.reason)
    return refusal.reason


def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _chain_cost(records: Sequence[AuditRecord]) -> float:
    total = 0.0
    for r in records:
        if r.type == "llm.call":
            total += _num(r.data.get("cost_usd"))
        elif r.type == "llm.call_failed":
            total += _num(r.data.get("charged_usd"))
    return round(total, 8)


def _chain_artifacts(records: Sequence[AuditRecord]) -> dict[str, str]:
    """Artifact id -> content hash, as the chain recorded them."""
    out: dict[str, str] = {}
    for r in records:
        if r.type in _ARTIFACT_TYPES:
            out[str(r.data.get("artifact"))] = str(r.data.get("content_sha256"))
    return out


def _parse(engine: Engine, run_id: str, blob: str) -> dict[str, Any]:
    try:
        outer = json.loads(blob)
        document = outer["state"]
        mac = outer["mac"]
        raw = canonical_json(document)
    except (ValueError, TypeError, KeyError) as exc:
        raise _Refused("the saved run state is unreadable") from exc
    key = engine._audit_key
    if key is not None and not (
        isinstance(mac, str) and hmac.compare_digest(mac, state_mac(key, raw))
    ):
        raise _Refused("the saved run state failed its integrity check")
    if not isinstance(document, dict):
        raise _Refused("the saved run state is unreadable")
    document = _migrate(document)
    if document.get("run_id") != run_id:
        raise _Refused("the saved run state belongs to another run")
    return document


def _migrate(document: dict[str, Any]) -> dict[str, Any]:
    """Bring an authenticated document of an earlier format to the current one, one version at
    a time (ADR 0013, decision 9). A newer or unknown format is refused, never guessed at."""
    current = _state_module.STATE_FORMAT
    version = document.get("format")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _Refused("the saved run state has an unknown format")
    if version > current:
        raise _Refused(f"the saved run state has format {version}, newer than this Magister")
    while version < current:
        step = _state_module.STATE_MIGRATIONS.get(version)
        if step is None:
            raise _Refused(f"no migration of the saved run state from format {version}")
        document = step(dict(document))
        version += 1
        if document.get("format") != version:
            raise _Refused(f"the migration from format {version - 1} did not produce {version}")
    return document


def _rebuild(
    engine: Engine, run_id: str, blob: str, records: list[AuditRecord], rebind: Rebind
) -> Run:
    doc = _parse(engine, run_id, blob)
    try:
        return _rebuild_from(engine, run_id, doc, records, rebind)
    except _Refused as refusal:
        refusal.saved_seq = _saved_seq(doc)
        raise
    except (KeyError, TypeError, ValueError, AttributeError, MagisterError) as exc:
        invalid = _Refused(f"the saved run state is invalid ({type(exc).__name__})")
        invalid.saved_seq = _saved_seq(doc)
        raise invalid from exc


def _saved_seq(doc: Mapping[str, Any]) -> int | None:
    chain = doc.get("chain")
    seq = chain.get("seq") if isinstance(chain, dict) else None
    return seq if isinstance(seq, int) else None


def _rebuild_from(
    engine: Engine,
    run_id: str,
    doc: dict[str, Any],
    records: list[AuditRecord],
    rebind: Rebind,
) -> Run:
    started = records[0].data
    line = LineDef.from_dict(doc["line"])
    fingerprint = line.fingerprint()
    if not (fingerprint == doc["line_fingerprint"] == started.get("line_sha256")):
        raise _Refused("the saved line definition is not the one the run started with")
    initial = doc["initial"]
    if not isinstance(initial, dict) or sha256_hex(initial) != started.get("initial_sha256"):
        raise _Refused("the saved initial data is not the data the run started with")
    try:  # ADR 0026: the saved inputs match run.started; never re-extracted
        check_restored_inputs(started, initial)
    except MagisterError as exc:
        raise _Refused(str(exc)) from None
    who = doc["triggered_by"]
    principal = Principal(
        who["id"], PrincipalKind(who["kind"]), Role(who["role"]) if who["role"] else None
    )
    if principal.id != records[0].actor:
        raise _Refused("the saved starter is not the one the run started with")
    model_simulated, people_simulated = doc["model_simulated"], doc["people_simulated"]
    if "model_simulated" in started:
        expected = (started.get("model_simulated"), started.get("people_simulated"))
    else:  # a full rehearsal states nothing more than the flag (ADR 0008)
        expected = (records[0].simulated, records[0].simulated)
    if (model_simulated, people_simulated) != expected:
        raise _Refused("the saved provenance is not the one the run started with")

    # Position: the saved head must be in the chain, where the state says.
    seq, head = doc["chain"]["seq"], doc["chain"]["head"]
    if not (isinstance(seq, int) and 1 <= seq <= len(records) and records[seq - 1].hash == head):
        raise _Refused("the saved run state does not match its audit chain (rolled back or forged)")
    known, after = records[:seq], records[seq:]
    executing = doc["executing"]
    if executing is not None:
        station = line.station(executing)
        if any(r.type == "station.started" and r.data.get("station") == executing for r in after):
            raise _Refused(
                f"station '{executing}' was executing when the engine stopped; it is not re-run",
                interrupted={
                    "station": executing,
                    "kind": station.kind.value,
                    "side_effect": station.side_effect.value,
                    "attempt": int(doc["executions"].get(executing, 0)) + 1,
                },
            )
    saves = save_station(line)
    if saves is not None and has_unknown_outcome(records):
        # ADR 0031, decision 6: an unconfirmed write followed by a restart is a crash during
        # the write. Read from the chain, whatever the saved state says.
        raise _Refused(
            f"the outcome of the write of '{saves.id}' is unknown; it is not repeated",
            interrupted={
                "station": saves.id,
                "kind": saves.kind.value,
                "side_effect": saves.side_effect.value,
                "attempt": int(doc["executions"].get(saves.id, 0)),
            },
        )
    orchestrations = _orchestrations(doc, line)
    after = _orchestration_after(doc, line, orchestrations, after, known)
    parallel = _parallel(doc, line, after, known)
    if parallel is not None and parallel.executing:
        # The crash came after the step was saved and before any branch started: at most its
        # `parallel.started` is in the chain, nothing was spent, the step is safe to run again
        # (ADR 0016, section 7). `_resume_restored` writes its `parallel.joined`.
        after = [
            r
            for r in after
            if not (r.type == "parallel.started" and r.data.get("group") == parallel.group)
        ]
    unexplained = sorted({r.type for r in after if r.type not in NEUTRAL_TYPES})
    if unexplained:
        raise _Refused(
            "the audit chain has records the saved run state does not reflect: "
            + ", ".join(unexplained)[:200]
        )

    artifacts = ArtifactStore()
    for item in doc["artifacts"]:
        artifact = Artifact(
            id=item["id"],
            station_id=item["station_id"],
            name=item["name"],
            version=int(item["version"]),
            content_hash=item["content_hash"],
            status=ArtifactStatus(item["status"]),
            produced_by=item["produced_by"],
            derived_from=tuple(item["derived_from"]),
            decided_by=item["decided_by"],
            edited_by=item["edited_by"],
            note=item["note"],
            _json=item["json"],
        )
        # raises on an unknown station; an evaluation's (`<station>:eval`) needs its station
        # to be evaluated (ADR 0027); an orchestration message's (`<master>:orch`) its master
        evaluated = evaluated_station(artifact.station_id)
        if evaluated is not None and line.station(evaluated).evaluate is None:
            raise _Refused(
                f"the saved artifact {artifact.id} evaluates a station with no evaluator"
            )
        owner = evaluated or master_of(artifact.station_id) or artifact.station_id
        if line.station(owner).orchestrates is None and master_of(artifact.station_id) is not None:
            raise _Refused(f"the saved artifact {artifact.id} names no master of the line")
        if not artifact.intact():
            raise _Refused(f"the saved artifact {artifact.id} does not match its hash")
        artifacts.insert(artifact)
    recorded = _chain_artifacts(known)
    saved = {a.id: a.content_hash for a in artifacts.all()}
    if saved != recorded:
        raise _Refused("the saved artifacts are not the ones the audit chain recorded")
    _check_orchestrations(orchestrations, saved, known)

    _check_money_and_andon(doc, known)
    status = RunStatus(doc["status"])
    if status in (RunStatus.COMPLETED, RunStatus.REJECTED, RunStatus.FAILED):
        raise _Refused("the saved run state says the run ended but its chain is open")
    gate = _gate(doc["pending_gate"])
    _check_gate(gate, status, doc, known)

    host_data = doc["host_data"]
    if not isinstance(host_data, dict):
        raise _Refused("the saved host data is invalid")
    binding = _bind(rebind, RestoredRun(run_id, line, dict(host_data), model_simulated))
    handlers = dict(binding.handlers)
    missing = sorted(h for h in line_handlers(line) if h not in handlers)
    if missing:
        raise _Refused(f"the host gave no handler for: {', '.join(missing)}"[:200])
    unsafe = sorted(h for h in concurrent_handlers(line) if not is_parallel_safe(handlers[h]))
    if unsafe:  # ADR 0016, rule 6: as at start
        raise _Refused(f"handlers not marked parallel-safe: {', '.join(unsafe)}"[:200])
    try:  # ADR 0031: the same conditions as at start, with what the host grants now
        connectors = grant(
            line,
            binding.connectors,
            demo=started.get("demo") is True,
            people_simulated=people_simulated,
            directory=engine._directory,
            audit_key=engine._audit_key,
        )
    except MagisterError as exc:
        raise _Refused(str(exc)[:300]) from None
    adapter = engine.effective_llm(binding.llm)
    if model_simulated != (adapter is None or declares_simulated(adapter)):
        raise _Refused("the host's model adapter does not match the run's model (ADR 0008)")
    # ADR 0023, Architect decision B: the stations must still route to the models the run
    # started with (a changed tier mapping would move its calls to another model or place).
    try:
        routing = model_routing_table(adapter, line)
    except MagisterError as exc:
        raise _Refused(f"the run's model routing cannot be resolved again: {exc}"[:300]) from exc
    if routing != (started.get("model_routing") or {}):
        raise _Refused(
            "the model routing differs from the one the run started with (ADR 0023): "
            "restore the models config's tiers, or start a new run"
        )
    calls = Counter(_call_key(r) for r in records if r.type == "llm.call")
    forward = getattr(adapter, "fast_forward", None)
    if callable(forward) and declares_simulated(adapter):
        forward(dict(calls))  # a stateful simulator continues where it was

    andon = doc["andon"]
    resume = doc["resume_status"]
    bounds = _bounds(doc, line)
    if (line.parallel_groups() or line.orchestrating()) and (bounds or None) != (
        started.get("station_bounds") or None
    ):
        raise _Refused("the saved station bounds are not the ones the run started with")
    if parallel is not None:
        group = line.parallel_group(int(doc["cursor"]))
        if group is None or group[0] != parallel.group or group[1] != int(doc["cursor"]):
            raise _Refused("the saved parallel step is not where the run's cursor is")
    return Run(
        id=run_id,
        line=line,
        triggered_by=principal,
        initial=initial,
        audit=AuditLog(
            run_id,
            engine._store,
            clock=engine._clock,
            simulated=records[0].simulated,
            key=engine._audit_key,
        ),
        artifacts=artifacts,
        status=status,
        cursor=int(doc["cursor"]),
        cost_usd=float(doc["cost_usd"]),
        budget_usd=None if doc["budget_usd"] is None else float(doc["budget_usd"]),
        andon=None
        if andon is None
        else AndonState(str(andon["reason"]), str(andon["by"]), andon["automatic"] is True),
        resume_status=None if resume is None else RunStatus(resume),
        pending_gate=gate,
        feedback={str(k): [str(n) for n in v] for k, v in doc["feedback"].items()},
        attempts={str(k): int(v) for k, v in doc["attempts"].items()},
        executions={str(k): int(v) for k, v in doc["executions"].items()},
        gate_seq=int(doc["gate_seq"]),
        line_fingerprint=fingerprint,
        handlers=handlers,
        llm=binding.llm,
        model_simulated=model_simulated,
        people_simulated=people_simulated,
        host_data=dict(host_data),
        parallel=parallel,
        station_bounds=bounds,
        evaluations=load_loops(doc["evaluations"], line),
        orchestrations=orchestrations,
        connectors=connectors,
        # Read from the chain, not the saved document: a demo run stays marked (ADR 0020).
        demo=started.get("demo") is True,
        simulated_decisions=sum(
            1 for r in known if r.type == "gate.decided" and r.data.get("simulated_person") is True
        ),
    )


def _since_step(known: Sequence[AuditRecord], group: str) -> list[AuditRecord]:
    """The saved part of the chain since the step's last `parallel.started`: a state saved
    while the step runs (after a branch finished) already holds the start of the others."""
    for i in range(len(known) - 1, -1, -1):
        r = known[i]
        if r.type == "parallel.started" and r.data.get("group") == group:
            return list(known[i + 1 :])
    return []


def _parallel(
    doc: Mapping[str, Any],
    line: LineDef,
    after: Sequence[AuditRecord],
    known: Sequence[AuditRecord] = (),
) -> ParallelState | None:
    """The saved parallel step (ADR 0016, section 7). Any member with a record after the saved
    position (a `station.started`, an `llm.call`, even a `station.finished` the saved state
    does not list) was interrupted: it is never run again, because the saved state does not
    hold its artifacts and its calls may have been billed, and the run ends, failed, with one
    `station.interrupted` per such member. So was a member the state lists as executing with a
    record in the saved chain since the step started: the state was saved mid-step, after a
    sibling finished, and that member had started (its calls may have been billed)."""
    item = doc.get("parallel")
    if item is None:
        return None
    if not isinstance(item, dict):
        raise _Refused("the saved parallel step is invalid")
    group = str(item["group"])
    found = [g for g in line.parallel_groups() if g[0] == group]
    if not found:
        raise _Refused("the saved parallel step names no group of the line")
    _, start, end = found[0]
    members = [s.id for s in line.stations[start : end + 1]]
    finished = [str(x) for x in item["finished"]]
    executing = [str(x) for x in item["executing"]]
    not_started = [str(x) for x in item["not_started"]]
    shares = {str(k): _usd(v) for k, v in item["shares_usd"].items()}
    if (
        not set(finished) <= set(members)
        or not set(executing) <= set(members)
        or not set(not_started) <= set(members)
        or set(finished) & set(executing)
        or not set(shares) <= set(executing)
        or any(v is None for v in shares.values())
    ):
        raise _Refused("the saved parallel step is invalid")
    actors = {m: {f"agent:{m}", f"tool:{m}"} for m in members}
    started = _since_step(known, group) if executing else []
    interrupted: list[dict[str, Any]] = []
    for sid in members:
        mine = [*after, *(started if sid in executing else [])]
        if any(r.data.get("station") == sid or r.actor in actors[sid] for r in mine):
            station = line.station(sid)
            executions = doc["executions"].get(sid, 0)
            interrupted.append(
                {
                    "station": sid,
                    "kind": station.kind.value,
                    "side_effect": station.side_effect.value,
                    "attempt": int(executions) + (1 if sid in executing else 0),
                    "parallel": group,
                }
            )
    if interrupted:
        names = ", ".join(i["station"] for i in interrupted)
        raise _Refused(
            f"parallel group '{group}' had {names} executing when the engine stopped; "
            "they are not re-run",
            interrupted=interrupted,
        )
    return ParallelState(
        group=group,
        finished=finished,
        executing=executing,
        not_started=not_started,
        shares_usd={k: v for k, v in shares.items() if v is not None},
    )


def _call_key(record: AuditRecord) -> str:
    """The simulator's script key of a recorded call: the station, or `<master>.<kind>` for a
    worker or the supervisor (ADR 0025, section 6)."""
    worker = record.data.get("worker")
    station = str(record.data.get("station"))
    if isinstance(worker, dict) and "kind" in worker:
        return f"{station}.{worker['kind']}"
    return station


_PHASES = frozenset(
    {
        "plan",
        "plan_gate",
        "wave",
        "supervise",
        "round_end",
        "results_gate",
        "next_round",
        "bundled",
        "done",
    }
)
_TASK_STATUSES = frozenset(
    {"planned", "finished", "question", "failed", "cancelled", "not_started"}
)


def _orchestrations(doc: Mapping[str, Any], line: LineDef) -> dict[str, OrchestrationState]:
    """The saved orchestrations (ADR 0025, format 3), checked against the line."""
    raw = doc.get("orchestrations") or {}
    if not isinstance(raw, dict):
        raise _Refused("the saved orchestrations are invalid")
    if len(canonical_json(raw)) > ORCHESTRATION_STATE_LIMIT * max(len(raw), 1):
        raise _Refused("the saved orchestrations are over their size limit")
    out: dict[str, OrchestrationState] = {}
    for sid, item in raw.items():
        st = line.station(str(sid))
        if st.orchestrates is None or not isinstance(item, dict):
            raise _Refused("the saved orchestration names no master of the line")
        state = OrchestrationState.from_json(item)
        if (
            state.station != st.id
            or state.phase not in _PHASES
            or any(t.status not in _TASK_STATUSES for t in state.tasks)
            or any(st.orchestrates.kind(t.kind) is None for t in state.tasks)
            or not set(state.executing) <= {t.id for t in state.tasks}
            or len(state.tasks) > st.orchestrates.max_tasks
        ):
            raise _Refused("the saved orchestration is invalid")
        out[st.id] = state
    return out


def _check_orchestrations(
    orchestrations: Mapping[str, OrchestrationState],
    artifacts: Mapping[str, str],
    known: Sequence[AuditRecord],
) -> None:
    """Review N5. Every artifact id the saved orchestration names exists in the run; its
    approvers (`distinct_approvers`, section 5) are rebuilt from the chain's decisions at its
    plan and results gates, never taken from the state (which carries no MAC without an audit
    key)."""
    for sid, state in orchestrations.items():
        named = [
            *state.inputs,
            *state.messages,
            *state.bundle,
            *(x for x in (state.plan, state.last_wave) if x is not None),
            *(v for v in state.verdicts.values() if v is not None),
            *(x for t in state.tasks for x in (t.plan, t.message, t.result) if x is not None),
        ]
        if not set(named) <= set(artifacts):
            raise _Refused(f"the saved orchestration of '{sid}' names artifacts the run lacks")
        approvers: list[str] = []
        for r in known:
            gate = str(r.data.get("gate", ""))
            if (
                r.type == "gate.decided"
                and r.data.get("decision") == "approve"
                and (gate.startswith(f"{sid}:plan:") or gate.startswith(f"{sid}:results:"))
                and r.actor not in approvers
            ):
                approvers.append(r.actor)
        state.approvers = approvers


def _orchestration_after(
    doc: Mapping[str, Any],
    line: LineDef,
    orchestrations: Mapping[str, OrchestrationState],
    after: list[AuditRecord],
    known: Sequence[AuditRecord] = (),
) -> list[AuditRecord]:
    """ADR 0025, section 6. A master, a supervisor or a worker with a record after the saved
    position was interrupted: never run again, one `station.interrupted` each, the run ends. A
    wave whose `orchestration.round_started` (and `parallel.started`) are the only records after
    the saved position is safe to run again: those records are explained here. A task the
    state lists as executing with a record in the saved chain since its wave started was
    interrupted too: the state was saved mid-wave, after a sibling finished (ADR 0025, section
    6: a worker never re-runs; its calls may have been billed)."""
    cursor = doc.get("cursor")
    masters = {s.id for s in line.orchestrating()}
    if not masters or not isinstance(cursor, int) or not 0 <= cursor < len(line.stations):
        return after
    st = line.stations[cursor]
    if st.id not in masters:
        return after
    state = orchestrations.get(st.id)
    interrupted: list[dict[str, Any]] = []
    seen: set[str] = set()
    running = set(state.executing) if state is not None else set()
    started = (
        [
            r
            for r in _since_step(known, f"{st.id}:r{state.round}")
            if isinstance(r.data.get("worker"), dict)
            and str(r.data["worker"].get("task")) in running
        ]
        if state is not None and running
        else []
    )
    for r in [*started, *after]:
        if r.type in NEUTRAL_TYPES or r.data.get("station") != st.id:
            continue
        if r.type in ("orchestration.round_started",) and state is not None and state.executing:
            continue
        worker = r.data.get("worker")
        if isinstance(worker, dict):
            key = f"{worker.get('kind')}/{worker.get('task')}"
            if key in seen:
                continue
            seen.add(key)
            kind = st.orchestrates.kind(str(worker.get("kind")))  # type: ignore[union-attr]
            interrupted.append(
                {
                    "station": st.id,
                    "kind": kind.station_kind.value if kind is not None else "agent",
                    "side_effect": "read",
                    "attempt": int(r.data.get("attempt", 1)) if r.type == "station.started" else 1,
                    "worker": {
                        "kind": str(worker.get("kind")),
                        "task": str(worker.get("task")),
                        "round": worker.get("round"),
                    },
                }
            )
        elif st.id not in seen:
            seen.add(st.id)
            interrupted.append(
                {
                    "station": st.id,
                    "kind": st.kind.value,
                    "side_effect": st.side_effect.value,
                    "attempt": int(doc["executions"].get(st.id, 0)) or 1,
                }
            )
    if interrupted:
        raise _Refused(
            f"the orchestration of '{st.id}' was running when the engine stopped; "
            "its master and workers are not re-run",
            interrupted=interrupted,
        )
    if state is not None and state.executing:
        group = f"{st.id}:r{state.round}"
        return [
            r
            for r in after
            if not (
                (r.type == "orchestration.round_started" and r.data.get("station") == st.id)
                or (r.type == "parallel.started" and r.data.get("group") == group)
            )
        ]
    return after


def _bounds(doc: Mapping[str, Any], line: LineDef) -> dict[str, dict[str, Any]] | None:
    """The saved per-station worst-case table, checked against the line and the chain's own
    record in `run.started` where the line has a parallel group."""
    item = doc.get("station_bounds")
    if item is None:
        return None
    try:
        return _station_bounds(line, item)
    except ValueError as exc:
        raise _Refused("the saved station bounds are invalid") from exc


def _check_money_and_andon(doc: Mapping[str, Any], known: Sequence[AuditRecord]) -> None:
    """The state may not claim less spend, another budget or another Andon than the chain
    records (ADR 0013, decision 10)."""
    cost = doc["cost_usd"]
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        raise _Refused("the saved cost is invalid")
    if float(cost) < _chain_cost(known) - 1e-6:  # rounding of the running total
        raise _Refused("the saved cost is lower than what the audit chain recorded")
    budget = known[0].data.get("budget_usd")
    andon: dict[str, Any] | None = None
    for r in known:
        if r.data.get("scope") == "global":
            continue  # the global Andon is not the run's own
        if r.type == "andon.pulled" and andon is None:  # a later pull keeps the first reason
            andon = {
                "reason": r.data.get("reason"),
                "by": r.actor,
                "automatic": r.data.get("automatic") is True,
            }
        elif r.type == "andon.released":
            andon = None
            budget = r.data.get("budget_usd")
    saved_budget = doc["budget_usd"]
    if (saved_budget is None) != (budget is None) or (
        budget is not None and round(float(saved_budget), 8) != round(float(budget), 8)
    ):
        raise _Refused("the saved budget is not the one the audit chain recorded")
    if doc["andon"] != andon:
        raise _Refused("the saved Andon is not the one the audit chain recorded")


def _gate(item: Any) -> GateRequest | None:
    if item is None:
        return None
    return GateRequest(
        id=str(item["id"]),
        gate_id=str(item["gate_id"]),
        artifact_ids=[str(a) for a in item["artifact_ids"]],
        content_sha256={str(k): str(v) for k, v in item["content_sha256"].items()},
        evaluation=[dict(e) for e in item["evaluation"]],
        evaluation_sha256={str(k): str(v) for k, v in item["evaluation_sha256"].items()},
        closure=[str(a) for a in item.get("closure", [])],
        writes=[dict(w) for w in item["writes"]],
    )


def _check_gate(
    gate: GateRequest | None,
    status: RunStatus,
    doc: Mapping[str, Any],
    known: Sequence[AuditRecord],
) -> None:
    waiting = status is RunStatus.AWAITING_GATE or (
        status is RunStatus.STOPPED and doc["resume_status"] == RunStatus.AWAITING_GATE.value
    )
    if waiting != (gate is not None):
        raise _Refused("the saved pending gate does not match the run's status")
    if gate is None:
        return
    requested = [r for r in known if r.type == "gate.requested"]
    last = requested[-1] if requested else None
    if (
        last is None
        or last.data.get("request") != gate.id
        or last.data.get("gate") != gate.gate_id
        or last.data.get("artifacts") != gate.artifact_ids
        or last.data.get("content_sha256") != gate.content_sha256
        or (last.data.get("evaluation") or []) != gate.evaluation
        or (last.data.get("evaluation_sha256") or {}) != gate.evaluation_sha256
        or (last.data.get("closure") or []) != gate.closure
        or (last.data.get("writes") or []) != gate.writes
        or any(r.type == "gate.decided" and r.data.get("request") == gate.id for r in known)
    ):
        raise _Refused("the saved pending gate is not the one the audit chain requested")


def _bind(rebind: Rebind, restored: RestoredRun) -> Any:
    try:
        return rebind(restored)
    except MagisterError as exc:
        raise _Refused(f"the host cannot resume this run: {exc}"[:300]) from exc
    except Exception as exc:
        raise _Refused(f"the host cannot resume this run ({type(exc).__name__})") from exc


def _resume_restored(engine: Engine, run: Run, records: Sequence[AuditRecord]) -> None:
    """Record the restore, then make sure nothing runs without a person: a run that was between
    stations (or stopped with no Andon left) gets an automatic Andon a manager must release."""
    with run.lock:
        run.audit.append(
            "run.restored",
            "magister",
            from_seq=len(records),
            from_head=records[-1].hash,
            status=run.status.value,
        )
        par = run.parallel
        if par is not None and par.executing:
            # Saved before the step started and no branch record followed (`_rebuild_from`
            # checked): nothing was spent, the step runs again (ADR 0016, section 7).
            mine = [
                r.type
                for r in records
                if r.type in ("parallel.started", "parallel.joined")
                and r.data.get("group") == par.group
            ]
            if mine and mine[-1] == "parallel.started":  # started, never joined
                run.audit.append(
                    "parallel.joined",
                    "magister",
                    group=par.group,
                    outcome="interrupted_before_start",
                    finished=[],
                    cancelled=[],
                    not_started=list(par.executing),
                )
            par.not_started, par.executing, par.shares_usd = list(par.executing), [], {}
        for sid, orch in run.orchestrations.items():
            if not orch.executing:
                continue
            group = f"{sid}:r{orch.round}"
            mine = [
                r.type
                for r in records
                if (r.type == "parallel.started" and r.data.get("group") == group)
                or (r.type == "parallel.joined" and r.data.get("group") == group)
            ]
            if mine and mine[-1] == "parallel.started":  # started, never joined
                run.audit.append(
                    "parallel.joined",
                    "magister",
                    group=group,
                    outcome="interrupted_before_start",
                    finished=[],
                    cancelled=[],
                    not_started=list(orch.executing),
                )
            for tid in orch.executing:
                task = orch.task(tid)
                if task.status == "planned":
                    task.status = "not_started"
            orch.executing, orch.shares_usd = [], {}
        engine._runs.append(run)
        idle_stop = run.status is RunStatus.STOPPED and run.andon is None
        if run.status is RunStatus.RUNNING or (idle_stop and engine.global_andon is None):
            engine._auto_andon(run, RESTART_REASON)
        if run.status is not RunStatus.STOPPED:
            engine._halt(run)
        engine._save(run)

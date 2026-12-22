"""How the engine saves an approved result through a connector (ADR 0031).

`prepare` renders what a `builtin.save` station would write and names it by hash: the gate shows
those bytes, the approval binds that hash, and `advance_save` renders again and writes only if
the run's chain holds that very approval. The engine runs the station itself, as it does a
master: no handler is looked up and no station code ever holds a connector.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import telemetry
from .artifacts import CONSUMABLE, Artifact, ArtifactStatus
from .audit import AuditRecord, sha256_hex, verify_records
from .connectors import (
    MAX_WRITE_BYTES,
    ApprovedWrite,
    Connector,
    ConnectorError,
    Receipt,
    idempotency_key,
    target_mac,
)
from .errors import AuditIntegrityError, LineDefinitionError, LineStopped, MagisterError
from .line import LineDef, StationDef
from .principals import Principal, PrincipalKind
from .save_spec import (
    UnsupportedShape,
    field_rules,
    file_name,
    file_prefix,
    made_with_ai,
    render_markdown,
)

if TYPE_CHECKING:
    from .engine import Engine, GateRequest, Run

MAX_ATTEMPTS = 3
FAILED, UNKNOWN = "connector_write_failed", "connector_write_unknown"  # Andon reasons
IDENTITY = "os_account"  # a folder is written with the server's own account


@dataclass(frozen=True)
class Prepared:
    """What would be written: the object the approval binds, its hash, and the bytes."""

    facts: dict[str, Any]
    data: bytes
    source: Artifact

    @property
    def write_sha256(self) -> str:
        return sha256_hex(self.facts)

    def record(self) -> dict[str, Any]:
        return {**self.facts, "write_sha256": self.write_sha256}


def save_station(line: LineDef) -> StationDef | None:
    """The line's connector station: at most one, always the last."""
    last = line.stations[-1]
    return last if last.save is not None else None


# ------------------------------------------------------------------------------ the start
def grant(
    line: LineDef,
    connectors: Mapping[str, Connector] | None,
    *,
    demo: bool,
    people_simulated: bool,
    directory: object,
    audit_key: bytes | None,
) -> dict[str, Connector]:
    """The connector this run may use, or LineDefinitionError (decision 3)."""
    st = save_station(line)
    if st is None:
        return {}
    assert st.save is not None  # noqa: S101
    why = None
    if demo:
        why = "a demo run never writes through a connector"
    elif people_simulated:
        why = "simulated people cannot approve a connector write"
    elif not directory:
        why = "it needs a directory of principals: an approval must come from an identified person"
    elif audit_key is None:
        why = "it needs an audit key: the approval is read from an authenticated chain"
    elif st.save.to not in (connectors or {}):
        why = f"the host grants this run no connector '{st.save.to}'"
    if why is not None:
        raise LineDefinitionError(f"refused: line '{line.name}' saves with '{st.id}': {why}")
    return {st.save.to: (connectors or {})[st.save.to]}


def started_facts(run: Run, audit_key: bytes | None) -> dict[str, Any]:
    """`run.started.connectors`, only on a line that uses one."""
    if not run.connectors or audit_key is None:
        return {}
    return {
        "connectors": [
            {"name": name, "kind": c.kind, "target_mac": target_mac(audit_key, c)}
            for name, c in sorted(run.connectors.items())
        ]
    }


# -------------------------------------------------------------------------- the preparation
def prepare(engine: Engine, run: Run, st: StationDef) -> Prepared:
    """Render the station's write from the artifact as it is now. ConnectorError with a code
    when there is nothing that could be written."""
    save, key = st.save, engine._audit_key
    assert save is not None and key is not None  # noqa: S101
    connector = run.connectors[save.to]
    source = next((a for a in run.artifacts.current(st.inputs[0]) if a.name == save.artifact), None)
    if source is None:
        raise ConnectorError("not_approved", "not_written")
    if not source.intact():
        raise ConnectorError("internal", "not_written")
    fields, required = field_rules(run.line, st)
    try:
        data = render_markdown(
            source.payload, fields=fields, required=required, ai=made_with_ai(run.line, st)
        )
    except UnsupportedShape:
        raise ConnectorError("unsupported_shape", "not_written") from None
    if len(data) > min(connector.max_write_bytes, MAX_WRITE_BYTES):
        raise ConnectorError("too_large", "not_written")
    digest = hashlib.sha256(data).hexdigest()
    facts = {
        "station": st.id,
        "connector": save.to,
        "target_mac": target_mac(key, connector),
        "name": file_name(file_prefix(run.line, st), digest),
        "format": save.format,
        "renderer": save.renderer,
        "content_sha256": digest,
        "bytes": len(data),
    }
    return Prepared(facts, data, source)


def gate_writes(engine: Engine, run: Run, gate: StationDef) -> list[dict[str, Any]]:
    """The writes this gate's approval would allow: those whose source it reviews, also when
    that source is not among the artifacts of this very request (after an edit)."""
    st = save_station(run.line)
    if st is None or st.inputs[0] not in gate.reviews:
        return []
    assert st.save is not None  # noqa: S101
    try:
        return [prepare(engine, run, st).record()]
    except ConnectorError as exc:
        return [{"station": st.id, "connector": st.save.to, "code": exc.code}]


# ------------------------------------------------------------------------------ the decision
def edited_the_source(run: Run, request: GateRequest, principal: Principal) -> bool:
    """Whether `principal` edited what one of the request's writes would save, in any version
    the current text came from: nobody is the only approver of their own words."""
    if not request.writes:
        return False
    st = save_station(run.line)
    assert st is not None  # noqa: S101
    return principal.id in _editors(run, st)


def _editors(run: Run, st: StationDef) -> set[str]:
    """Everyone who edited the current source or an earlier version it was edited from. An
    edit is recorded as derived from exactly the version it replaces."""
    assert st.save is not None  # noqa: S101
    found: set[str] = set()
    todo = [a for a in run.artifacts.current(st.inputs[0]) if a.name == st.save.artifact]
    while todo:
        artifact = todo.pop()
        if artifact.edited_by is None:
            continue
        found.add(artifact.edited_by)
        todo.extend(run.artifacts.get(aid) for aid in artifact.derived_from)
    return found


def check_seen_writes(
    request: GateRequest,
    *,
    approving: bool,
    seen_sha256: Mapping[str, str] | None,
    given: Mapping[str, str] | None,
) -> dict[str, str]:
    """An approval that leads to a write binds both the content and the write (decision 4).
    Returns what `gate.decided` records: empty unless it approves a write."""
    expected = {w["station"]: w["write_sha256"] for w in request.writes if "write_sha256" in w}
    if given is not None and dict(given) != expected and (given or approving):
        raise MagisterError(
            "seen_writes_sha256 is not the write this gate shows: read the page again"
        )
    if not request.writes or not approving:
        return {}
    for item in request.writes:
        if "code" in item:
            raise MagisterError(
                f"the file of '{item['station']}' cannot be prepared ({item['code']}): "
                "edit or reject"
            )
    if given is None:
        raise MagisterError("this approval saves a file: it needs seen_writes_sha256")
    if seen_sha256 is None:
        raise MagisterError("this approval saves a file: it needs seen_sha256")
    return expected


# --------------------------------------------------------------------------------- the write
def _approval(engine: Engine, run: Run, st: StationDef, records: Sequence[AuditRecord]) -> Any:
    """The last decision of the gate that reviews the source, if it is a person's approval."""
    gate = run.line.reviewing_gate(st.inputs[0])
    assert gate is not None  # noqa: S101
    decided = [r for r in records if r.type == "gate.decided" and r.data.get("gate") == gate.id]
    if not decided or decided[-1].data.get("decision") != "approve":
        return None
    who = (engine._directory or {}).get(decided[-1].actor)
    if who is None or who.kind is not PrincipalKind.HUMAN:
        return None
    if who.id == run.triggered_by.id or who.id in _editors(run, st):
        return None
    return decided[-1]


def _check_approved(
    engine: Engine, run: Run, st: StationDef, records: Sequence[AuditRecord]
) -> tuple[Prepared, str]:
    """Decision 4, step 4. The write as it would be now, and the request that approved it."""
    prepared = prepare(engine, run, st)
    decided = _approval(engine, run, st, records)
    if decided is None or prepared.source.status is not ArtifactStatus.APPROVED:
        raise ConnectorError("not_approved", "not_written")
    bound = (decided.data.get("seen_writes_sha256") or {}).get(st.id)
    if bound != prepared.write_sha256:
        request = decided.data.get("request")
        shown: dict[str, Any] = next(
            (
                w
                for r in records
                if r.type == "gate.requested" and r.data.get("request") == request
                for w in r.data.get("writes") or []
            ),
            {},
        )
        moved = shown.get("target_mac") != prepared.facts["target_mac"]
        raise ConnectorError("target_changed" if moved else "not_approved", "not_written")
    return prepared, str(decided.data.get("request"))


def advance_save(engine: Engine, run: Run, st: StationDef) -> bool:
    """Run the connector station; True when the run goes on, False when it rests or ends."""
    intent: dict[str, Any] | None = None
    called = False

    def remember(data: dict[str, Any]) -> None:
        nonlocal intent
        intent = data

    try:
        engine._save(run, executing=st.id)  # the marker first: ADR 0013
        with telemetry.tracer.start_as_current_span(
            f"magister.station {st.id}",
            record_exception=False,  # an exception's text may hold a path
            set_status_on_exception=False,
            attributes={"magister.run_id": run.id, "magister.station": st.id},
        ):
            error = _write(engine, run, st, remember)
        called = True
        if error is None:
            run.cursor += 1
            engine._save_quietly(run)
            return True
        failures = _failures(run.audit.records(), st.id)
        if failures < MAX_ATTEMPTS:
            engine._auto_andon(
                run,
                FAILED if error.certainty == "not_written" else UNKNOWN,
                station=st.id,
                code=error.code,
                attempt=run.executions[st.id],
            )
            engine._halt(run)
            return False
        kind, text = "ConnectorError", f"connector write failed: {error.code}"
    except LineStopped:
        engine._halt(run)
        return False
    except Exception as exc:  # a record or the state could not be written; never its text
        kind, text = type(exc).__name__, "connector write failed: internal"
        run.unreported = intent is not None
        if (
            intent is not None
            and not called
            and not engine._try_append(
                run, "connector.unresolved", "magister", **unresolved_facts(intent)
            )
        ):
            # Closing the chain now would hide the write for good. It stays open, and the marker
            # stays saved: the next restore reports the write and closes the chain.
            engine._end_unclosed(run, f"station '{st.id}' failed")
            return False
    # Until `run.ended` is in the chain. Not without an intent: nothing was written, and a run
    # that people saw fail must not come back.
    run.unreported = intent is not None
    engine._try_append(
        run, "station.failed", f"tool:{st.id}", station=st.id, error_type=kind, error=text
    )
    engine._finish_safely(run, f"station '{st.id}' failed")
    return False


def _write(engine: Engine, run: Run, st: StationDef, remember: Any) -> ConnectorError | None:
    """One attempt, in the order of decision 6. None: the file is there."""
    save, actor = st.save, f"tool:{st.id}"
    assert save is not None  # noqa: S101
    attempt = run.executions[st.id] = run.executions.get(st.id, 0) + 1
    consumed = [a.id for a in run.artifacts.current(st.inputs[0]) if a.status in CONSUMABLE]
    run.audit.append(
        "station.started",
        actor,
        station=st.id,
        kind=st.kind.value,
        side_effect=st.side_effect.value,
        attempt=attempt,
        consumed=consumed,
    )
    facts = {"station": st.id, "connector": save.to, "attempt": attempt}

    def outcome(name: str, code: str | None, key: str | None, started: float | None) -> None:
        elapsed = 0 if started is None else round((time.perf_counter() - started) * 1000)
        run.audit.append(
            "connector.called",
            actor,
            **facts,
            key=key,
            outcome=name,
            code=code,
            elapsed_ms=elapsed,
        )

    error: ConnectorError | None = None
    records, head = run.audit.snapshot()
    try:
        verify_records(records, key=engine._audit_key, expect_head=head)
        prepared, request = _check_approved(engine, run, st, records)
    except AuditIntegrityError:
        error = ConnectorError("not_approved", "not_written")
    except ConnectorError as exc:
        error = exc
    if error is not None:  # refused by the engine: no intent, the adapter was never asked
        outcome("not_written", error.code, None, None)
        return error
    if engine._stopped(run):
        raise LineStopped("the Andon was pulled before the write")
    name, digest = prepared.facts["name"], prepared.facts["content_sha256"]
    key = idempotency_key(save.to, name, digest)
    intent = {
        **facts,
        "name": name,
        "content_sha256": digest,
        "bytes": len(prepared.data),
        "write_sha256": prepared.write_sha256,
        "key": key,
        "gate_request": request,
        "identity": IDENTITY,
    }
    run.audit.append("connector.intent", actor, **intent)
    remember(intent)
    started = time.perf_counter()
    try:
        receipt = run.connectors[save.to].put(ApprovedWrite(name, prepared.data, digest, key))
        if not isinstance(receipt, Receipt):
            raise ConnectorError("internal", "unknown")
    except ConnectorError as exc:
        outcome(exc.certainty, exc.code, key, started)
        return exc
    except Exception:  # an adapter's bug: nobody knows what it did, and its text stays here
        outcome("unknown", "internal", key, started)
        return ConnectorError("internal", "unknown")
    outcome(receipt.outcome, None, key, started)
    artifact = run.artifacts.add(
        station_id=st.id,
        name="receipt",
        payload={
            "connector": save.to,
            "name": name,
            "content_sha256": digest,
            "bytes": len(prepared.data),
            "outcome": receipt.outcome,
            "key": key,
        },
        status=ArtifactStatus.RELEASED,
        produced_by=actor,
        derived_from=(prepared.source.id,),
    )
    run.audit.append(
        "artifact.released",
        actor,
        artifact=artifact.id,
        content_sha256=artifact.content_hash,
        derived_from=[prepared.source.id],
        ai_generated=False,
    )
    run.audit.append("station.finished", actor, station=st.id, artifacts=[artifact.id])
    return None


# ------------------------------------------------------------------ what the chain says later
def _failures(records: Sequence[AuditRecord], station: str) -> int:
    return sum(
        1
        for r in records
        if r.type == "connector.called"
        and r.data.get("station") == station
        and r.data.get("outcome") in ("not_written", "unknown")
    )


def unresolved_facts(intent: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("station", "connector", "key", "name", "content_sha256")
    return {k: intent.get(k) for k in keys}


def has_unknown_outcome(records: Sequence[AuditRecord]) -> bool:
    """A write whose outcome was never confirmed, and no later write that was. Such a run is
    not resumed after a restart (decision 6), even if a later attempt certainly failed: the
    first one may have left a file."""
    unknown = False
    for r in records:
        if r.type == "connector.called":
            outcome = r.data.get("outcome")
            unknown = outcome == "unknown" or (unknown and outcome == "not_written")
    return unknown


def unresolved_write(
    records: Sequence[AuditRecord], saved_seq: int | None = None
) -> dict[str, Any] | None:
    """The intent of a write that a person has to look for, when a run ends at restore: its
    outcome is unknown, or the saved state (at `saved_seq`) does not reflect it."""
    intent: dict[str, Any] | None = None
    unknown = False
    for r in records:
        if r.type == "connector.unresolved":
            return None  # already said
        if r.type == "connector.intent":
            intent = dict(r.data)
        elif r.type == "connector.called" and intent is not None:
            outcome = r.data.get("outcome")
            unknown = outcome == "unknown" or (unknown and outcome == "not_written")
            reflected = saved_seq is None or r.seq <= saved_seq
            if not unknown and (outcome == "not_written" or reflected):
                intent = None
    return None if intent is None else unresolved_facts(intent)


@dataclass(frozen=True)
class WriteStatus:
    """What the chain says about a run's file, for the run page."""

    # writing | saved | failed (certainly not written) | unknown | unresolved (ended by a restart)
    state: str
    station: str
    connector: str
    name: str | None
    content_sha256: str | None
    bytes: int | None
    code: str | None
    outcome: str | None


def write_status(records: Sequence[AuditRecord], *, live: bool = True) -> WriteStatus | None:
    """None when no write was attempted. Records may come from an earlier process: every value
    is read as untyped data. `live`: the run has not ended; a write with no outcome in a run
    that is over, with or without a closing record, is unresolved, never in progress."""
    facts: dict[str, Any] = {}
    state, code, outcome, unknown = None, None, None, False
    for r in records:
        if r.type == "gate.requested":
            writes = r.data.get("writes")
            first = writes[0] if isinstance(writes, list) and writes else None
            if isinstance(first, dict):
                facts = dict(first)
        elif r.type == "connector.intent":
            facts, state, code, outcome = dict(r.data), "writing", None, None
        elif r.type == "connector.called":
            outcome, code = r.data.get("outcome"), r.data.get("code")
            unknown = outcome == "unknown" or (unknown and outcome == "not_written")
            state = "unknown" if unknown else "failed" if outcome == "not_written" else "saved"
        elif r.type == "connector.unresolved":
            facts, state = {**facts, **r.data}, "unresolved"
    if state is None:
        return None
    if state == "writing" and not live:
        state = "unresolved"

    def text(value: Any) -> str | None:
        return value if isinstance(value, str) else None

    size = facts.get("bytes")
    return WriteStatus(
        state=state,
        station=text(facts.get("station")) or "?",
        connector=text(facts.get("connector")) or "?",
        name=text(facts.get("name")),
        content_sha256=text(facts.get("content_sha256")),
        bytes=size if isinstance(size, int) else None,
        code=text(code),
        outcome=text(outcome),
    )

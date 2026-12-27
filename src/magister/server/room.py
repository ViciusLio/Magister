"""The Control Room service: one engine hosting every run, plus read models for the API.

Authorisation lives in the engine. This module looks things up, calls the engine with the
authenticated principal and turns engine state and the audit chain into response models.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
import secrets
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..artifacts import CONSUMABLE, Artifact, ArtifactStatus
from ..audit import (
    SEALING_TYPES,
    AuditRecord,
    AuditStore,
    canonical_json,
    run_provenance,
    verify_records,
)
from ..budget import station_bounds
from ..connectors import ConnectorError
from ..connectors.config import OpenConnectors
from ..documents import InputRefused, available_formats, extract
from ..engine import (
    TERMINAL,
    AndonState,
    Decision,
    Engine,
    GateRequest,
    RestoredRun,
    Run,
    RunBinding,
    declares_simulated,
)
from ..errors import AuditIntegrityError, MagisterError, PermissionDenied
from ..evaluation import evaluated_station
from ..hooks import HookDispatcher
from ..hosting import LineSpec, RunBundle
from ..line import AI_KINDS, LineDef, SideEffect, StationKind
from ..llm import LLMAdapter
from ..principals import Permission, Principal
from ..saving import prepare, write_status
from ..simulation import SimulatedLLM
from ..state import RunStateStore
from .models import (
    AndonOut,
    ArtifactOut,
    CostRow,
    EvaluationAttemptOut,
    EvaluationOut,
    GateDetail,
    GateQueueItem,
    GateSummary,
    GateWriteOut,
    InitialOut,
    LineOut,
    ProviderOut,
    RecordOut,
    RunDetail,
    RunInputsOut,
    RunSummary,
    SideEffectOut,
    StationOut,
    UploadOut,
    VerifyOut,
    VerifyPage,
    WriteStatusOut,
)

log = logging.getLogger("magister.server")
_ROOM_RUN_ID = re.compile(r"([a-z][a-z0-9_]{0,40})-[0-9a-f]{12}")  # see _workspace
MAX_TIMELINE_PAGE = 1000
MAX_CONTEXT_CONTENT = 64 * 1024
REFUSAL_LOG_WINDOW_S = 60.0


class NotFound(MagisterError):
    """The run, gate or line does not exist (404)."""


class Busy(MagisterError):
    """The run is executing a station right now (409, retry shortly)."""


class TooMany(MagisterError):
    """A limit on active runs was reached (429)."""


class LineError(MagisterError):
    """An installed line failed to prepare a run (a bug in the pack): 500, not the caller's
    fault, and never reported as a malformed request."""


class ConfirmationRequired(MagisterError):
    """A run with a real model needs an explicit confirmation of its cost (400)."""


class EditTooLarge(MagisterError):
    """A gate edit larger than the server's max_edit_bytes (413, ADR 0026)."""


UPLOAD_TTL_S = 15 * 60  # an upload not used to start a run is forgotten after this
MAX_PENDING_UPLOAD_BYTES = 64 * 1024 * 1024  # raw bytes held for all people together
MAX_CONCURRENT_EXTRACTIONS = 2


@dataclass
class _Upload:
    """A file read and checked, waiting for the run it was sent for (ADR 0026)."""

    principal_id: str
    line_key: str
    entry: dict[str, Any]  # manifest and text, from magister.documents.extract
    raw: bytes
    expires: float


@dataclass(frozen=True)
class LiveBinding:
    """A line the server config opts in to a real model (ADR 0010). `adapter()` builds a fresh
    adapter for one run; adapters of one provider share its (persistent) spend ledger."""

    provider: str
    model: str
    budget_usd: float | None  # replaces the line's own run budget when set
    adapter: Callable[[], LLMAdapter]
    # ADR 0026, decision 3: uploaded files may be sent to this real model (accept_live_inputs)
    accept_inputs: bool = False


_RECORD_TYPES: dict[str, type | tuple[type, ...]] = {
    "seq": int,
    "ts": str,
    "run_id": str,
    "type": str,
    "actor": str,
    "data": dict,
    "simulated": bool,
    "prev_hash": str,
    "hash": str,
    "mac": str,
}


def well_formed(record: AuditRecord) -> bool:
    """Fields have the types the engine writes (a forged row may hold anything)."""
    for name, kind in _RECORD_TYPES.items():
        value = getattr(record, name)
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            return False
    return True


def _artifact_kind(run: Run, a: Artifact) -> StationKind:
    """The kind of station that produced `a`. A message of an orchestration (ADR 0025, station
    id `<master>:orch`) was written by the master (a tool), a worker (an agent) or the
    supervisor (an inspector), as its producer says."""
    ids = {s.id for s in run.line.stations}
    if a.station_id in ids:
        return run.line.station(a.station_id).kind
    master = a.station_id.split(":", 1)[0]
    orch = run.line.station(master).orchestrates if master in ids else None
    if not a.produced_by.startswith("agent:"):
        return StationKind.TOOL
    if orch is not None and a.produced_by.startswith(f"agent:{master}/{orch.supervisor}/"):
        return StationKind.INSPECTOR
    return StationKind.AGENT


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
        max_active_runs: int = 50,
        max_active_runs_per_principal: int = 10,
        live: Mapping[str, LiveBinding] | None = None,
        providers: Sequence[ProviderOut] = (),
        state_store: RunStateStore | None = None,
        demo_pace_ms: int = 0,
        max_edit_bytes: int = 64 * 1024,
        extraction_timeout_s: float = 20.0,
        connectors: OpenConnectors | None = None,
    ) -> None:
        # Every configured principal, as ADR 0006 says (the engine checks humans against it).
        directory = {p.id: p for p in principals}
        self.engine = Engine(
            {},
            audit_store=store,
            directory=directory,
            audit_key=audit_key,
            state_store=state_store,  # ADR 0013: live runs survive a restart
        )
        self.persistent = state_store is not None
        self.max_active_runs = max_active_runs
        self.max_active_runs_per_principal = max_active_runs_per_principal
        self._starting: dict[str, int] = {}
        self._history_cache: dict[str, tuple[int, str, RunSummary]] = {}
        self.lines = dict(lines)
        self.live = dict(live or {})
        self.connectors = connectors or OpenConnectors()  # ADR 0031
        self.providers = list(providers)
        for key in self.live:
            spec = self.lines.get(key)
            if spec is None or not spec.live_variant:
                raise MagisterError(f"live line '{key}' is not a hosted line with a live variant")
        for key, spec in self.lines.items():
            if key in self.live:
                log.warning(
                    "line %s is hosted with a real model (%s / %s): runs are billed",
                    key,
                    self.live[key].provider,
                    self.live[key].model,
                )
            elif spec.simulated is not True:
                log.warning(
                    "line %s is registered with a real model (LineSpec.simulated is not True); "
                    "the Control Room hosts simulated models only and will refuse to start it",
                    key,
                )
        self.store = store
        self._key = audit_key
        self.workspace_dir = workspace_dir
        self._runs: dict[str, Run] = {}
        self.demo_pace_ms = demo_pace_ms  # applied only in demo mode, to simulated models
        self._opening: dict[str, str] = {}  # run id -> line key, while engine.start runs
        self.demo = False  # set by magister serve --demo (demo.enable_demo): runs are marked
        self._run_line: dict[str, str] = {}
        self._run_model: dict[str, tuple[str, str]] = {}  # live runs: provider, model
        self._refusal_log: dict[tuple[str, str, str], list[float]] = {}
        self.max_edit_bytes = max_edit_bytes
        self.extraction_timeout_s = extraction_timeout_s
        self._uploads: dict[str, _Upload] = {}
        self._reserved: dict[str, tuple[str, int]] = {}  # upload id: (person, bytes)
        self._extracting = threading.BoundedSemaphore(MAX_CONCURRENT_EXTRACTIONS)
        self._started_at: dict[str, str] = {}
        self._lock = threading.Lock()
        self.hooks: HookDispatcher | None = None  # ADR 0029, set by create_app

    # ------------------------------------------------------------------- hooks
    def hook_line(self, run_id: str) -> tuple[str | None, str | None]:
        """The host's line key and title of a run, for a notification (ADR 0029, decision 4):
        read from the run id the Room gave it (`<line key>-<12 hex>`), never from the line."""
        m = _ROOM_RUN_ID.fullmatch(run_id)
        spec = self.lines.get(m.group(1)) if m else None
        return (m.group(1), spec.title) if m and spec is not None else (None, None)

    def notification_failed(self, run_id: str) -> bool:
        return self.hooks is not None and self.hooks.failure(run_id) is not None

    # ------------------------------------------------------------------- lookups
    def run(self, run_id: str) -> Run:
        run = self.find(run_id)
        if run is None:
            raise NotFound(f"no live run '{run_id}'")
        return run

    def find(self, run_id: str) -> Run | None:
        """The live run with this id, also one still starting (`engine.start` has not
        returned), or None: then the id is history, read from its chain. Every view that
        tells a live run from history asks here, so a starting run is never shown as ended."""
        with self._lock:
            run = self._runs.get(run_id)
            opening = run_id in self._opening
        if run is None and opening:
            run = next((r for r in self._opened() if r.id == run_id), None)
            # `engine.start` writes `run.started` a moment before it lists the run: in that
            # gap the chain exists and the run object does not yet. Wait for it (a few
            # statements, bounded) rather than show a starting run as interrupted history.
            deadline = time.monotonic() + 1.0
            while run is None and time.monotonic() < deadline:
                with self._lock:
                    if run_id not in self._opening:  # registered or refused meanwhile
                        return self._runs.get(run_id)
                time.sleep(0.002)
                run = next((r for r in self._opened() if r.id == run_id), None)
        return run

    def live_runs(self) -> list[Run]:
        with self._lock:
            runs = list(self._runs.values())
        return runs + [r for r in self._opened() if r not in runs]

    def _opened(self) -> list[Run]:
        """Runs whose `engine.start` has not returned yet (it runs the line until its first
        gate or stop): shown while they work, so a paced demo is seen as it happens."""
        with self._lock:
            ids = set(self._opening)
        if not ids:
            return []
        return [r for r in self.engine.runs() if r.id in ids]

    def _first_ts(self, run: Run) -> str:
        """When a run still starting began (its first record): known once it is registered."""
        first = run.audit.records()[:1]
        return first[0].ts if first else ""

    def _spec_for(self, run: Run) -> LineSpec | None:
        return self.lines.get(self._run_line.get(run.id, ""))

    # ------------------------------------------------------------------- actions
    def _reserve(self, principal: Principal) -> None:
        with self._lock:
            active = [r for r in self._runs.values() if r.status not in TERMINAL]
            starting = sum(self._starting.values())
            mine = sum(r.triggered_by.id == principal.id for r in active)
            mine += self._starting.get(principal.id, 0)
            if len(active) + starting >= self.max_active_runs:
                raise TooMany("too many active runs; finish or stop some first")
            if mine >= self.max_active_runs_per_principal:
                raise TooMany("you have too many active runs; finish or stop some first")
            self._starting[principal.id] = self._starting.get(principal.id, 0) + 1

    def _unreserve(self, principal: Principal) -> None:
        with self._lock:
            left = self._starting.get(principal.id, 1) - 1
            if left:
                self._starting[principal.id] = left
            else:
                self._starting.pop(principal.id, None)

    def max_upload_bytes(self) -> int:
        """The upload route's body cap: the largest max_input_bytes of a hosted line (0: no
        hosted line takes files)."""
        return max(
            (s.line.run_inputs.max_input_bytes for s in self.lines.values() if s.line.run_inputs),
            default=0,
        )

    def _expire_uploads(self) -> None:
        now = time.monotonic()
        with self._lock:
            for uid in [u for u, up in self._uploads.items() if up.expires <= now]:
                del self._uploads[uid]

    def upload(
        self, principal: Principal, line_key: str, *, name: str, media_type: str, raw: bytes
    ) -> UploadOut:
        """ADR 0026: read and check one file for a run of `line_key` that `principal` will
        start. Nothing is recorded: the run's chain records the file when the run starts."""
        spec = self.lines.get(line_key)
        if spec is None:
            raise NotFound(f"no line '{line_key}'")
        limits = spec.line.run_inputs
        if limits is None:
            raise InputRefused(f"line '{line_key}' takes no uploaded files")
        live = self.live.get(line_key)
        self.engine.check_can_start(principal, real_model=live is not None, line=line_key)
        if live is not None and not live.accept_inputs:
            raise InputRefused(
                f"line '{line_key}' uses a real model and this server does not send uploaded "
                "files to it (accept_live_inputs is off)"
            )
        if len(raw) > limits.max_input_bytes:
            raise InputRefused(f"the file is larger than {limits.max_input_bytes} bytes")
        self._expire_uploads()
        upload_id = "up-" + secrets.token_urlsafe(24)
        # The quota is reserved under the lock when checked, and held while the file waits
        # for an extraction slot, so a burst of uploads cannot overshoot it (security review).
        with self._lock:
            held = [(u.principal_id, len(u.raw)) for u in self._uploads.values()]
            held += list(self._reserved.values())
            mine = sum(1 for pid, _ in held if pid == principal.id)
            total = sum(size for _, size in held)
            if mine >= 2 * limits.max_files or total + len(raw) > MAX_PENDING_UPLOAD_BYTES:
                raise TooMany("too many uploaded files waiting; start a run or wait a while")
            self._reserved[upload_id] = (principal.id, len(raw))
        try:
            if not self._extracting.acquire(timeout=self.extraction_timeout_s):
                raise Busy("the server is reading other files; try again in a moment")
            try:
                entry = extract(
                    raw,
                    name=name,
                    media_type=media_type,
                    limits=limits,
                    supplied_by=principal.id,
                    timeout_s=self.extraction_timeout_s,
                )
            finally:
                self._extracting.release()
            with self._lock:
                self._uploads[upload_id] = _Upload(
                    principal.id, line_key, entry, raw, time.monotonic() + UPLOAD_TTL_S
                )
        finally:
            with self._lock:
                self._reserved.pop(upload_id, None)
        return UploadOut(
            upload_id=upload_id,
            name=entry["name"],
            size=entry["size"],
            format=entry["format"],
            media_type=entry["media_type"],
            raw_sha256=entry["raw_sha256"],
            text_sha256=entry["text_sha256"],
            text_bytes=len(entry["text"].encode("utf-8")),
            pages=entry.get("pages"),
            sheets=entry.get("sheets"),
            cells=entry.get("cells"),
            flags=list(entry.get("flags", [])),
            expires_in_s=UPLOAD_TTL_S,
        )

    def _take_uploads(
        self, principal: Principal, line_key: str, spec: LineSpec, ids: Sequence[str] | None
    ) -> list[_Upload] | None:
        """The uploads named at start, each used once, checked against the line's limits
        before anything is prepared. None: the line takes no files and none were given."""
        limits = spec.line.run_inputs
        if limits is None:
            if ids:
                raise InputRefused(f"line '{line_key}' takes no uploaded files")
            return None
        if ids and len(set(ids)) != len(ids):
            raise InputRefused("the same upload is named twice")
        self._expire_uploads()
        taken: list[_Upload] = []
        with self._lock:
            for uid in ids or []:
                up = self._uploads.get(uid)
                if up is None or up.principal_id != principal.id or up.line_key != line_key:
                    raise NotFound("no such upload (expired, used, or sent by someone else)")
                taken.append(up)
            for uid in ids or []:
                del self._uploads[uid]  # single use, even if the start is refused below
        limits.check_counts(len(taken))
        total = sum(len(u.entry["text"].encode("utf-8")) for u in taken)
        if total > limits.max_extracted_bytes:
            raise InputRefused(
                f"the files' text ({total} bytes) is larger than this line's "
                f"max_extracted_bytes ({limits.max_extracted_bytes})"
            )
        return taken

    @staticmethod
    def _save_raw(workspace: Path, uploads: list[_Upload] | None) -> list[dict[str, Any]] | None:
        """Raw files go to the run's workspace (`inputs/<raw_sha256>`), never to the chain or
        the initial data; the extracted entries go to the engine."""
        if uploads is None:
            return None
        folder = workspace / "inputs"
        folder.mkdir(exist_ok=True)
        for up in uploads:
            (folder / up.entry["raw_sha256"]).write_bytes(up.raw)
        return [dict(up.entry) for up in uploads]

    def start_run(
        self,
        principal: Principal,
        line_key: str,
        *,
        confirm_live: bool = False,
        uploads: Sequence[str] | None = None,
        confirm_live_inputs: bool = False,
    ) -> Run:
        spec = self.lines.get(line_key)
        if spec is None:
            raise NotFound(f"no line '{line_key}'")
        live = self.live.get(line_key)
        try:
            # Who may start is the engine's rule; ask it before preparing anything. A live line
            # needs a manager or an architect, and a refusal is audited (ADR 0010).
            self.engine.check_can_start(principal, real_model=live is not None, line=line_key)
            if live is not None and confirm_live is not True:
                raise ConfirmationRequired(
                    f"line '{line_key}' uses a real model ({live.provider} / {live.model}) and "
                    "is billed: confirm with confirm_live: true"
                )
            if live is not None and uploads:
                if not live.accept_inputs:
                    raise InputRefused(
                        f"line '{line_key}' uses a real model and this server does not send "
                        "uploaded files to it (accept_live_inputs is off)"
                    )
                if confirm_live_inputs is not True:
                    raise ConfirmationRequired(
                        f"line '{line_key}' would send the uploaded files to a real model "
                        f"({live.provider} / {live.model}): confirm with confirm_live_inputs: true"
                    )
            taken = self._take_uploads(principal, line_key, spec, uploads)
            self._reserve(principal)
        except MagisterError as exc:
            self._log_refusal(principal, line_key, exc)
            raise
        try:
            if live is not None:
                return self._start_live(principal, line_key, spec, live, taken)
            return self._start(principal, line_key, spec, taken)
        finally:
            self._unreserve(principal)

    def _log_refusal(self, principal: Principal, line_key: str, exc: MagisterError) -> None:
        """One log line per principal, line and kind of refusal per minute, with the number
        of identical refusals not logged (the audit coalesces the same way)."""
        key = (principal.id, line_key, type(exc).__name__)
        now = time.monotonic()
        with self._lock:
            seen = self._refusal_log.get(key)
            if seen is not None and now - seen[0] < REFUSAL_LOG_WINDOW_S:
                seen[1] += 1
                return
            skipped = seen[1] if seen is not None else 0
            self._refusal_log[key] = [now, 0]
        log.warning(
            "start refused for %s on %s: %s (%d identical refusals not logged)",
            principal.id,
            line_key,
            exc,
            skipped,
        )

    def close(self) -> None:
        """At shutdown: write the refusal counts still pending to the audit chains."""
        self.engine.flush_denials()

    def _workspace(self, line_key: str) -> tuple[str, Path]:
        run_id = f"{line_key}-{uuid.uuid4().hex[:12]}"
        workspace = self.workspace_dir / run_id
        workspace.mkdir(parents=True, exist_ok=False)
        return run_id, workspace

    def _register(self, run: Run, line_key: str) -> None:
        first = self.store.records(run.id)[:1]
        with self._lock:
            self._opening.pop(run.id, None)
            self._runs[run.id] = run
            self._run_line[run.id] = line_key
            self._started_at[run.id] = first[0].ts if first else ""

    def _start_live(
        self,
        principal: Principal,
        line_key: str,
        spec: LineSpec,
        live: LiveBinding,
        uploads: list[_Upload] | None = None,
    ) -> Run:
        """A run with the real model the server config chose for this line (ADR 0010)."""
        run_id, workspace = self._workspace(line_key)
        try:
            adapter = live.adapter()
            if declares_simulated(adapter) or spec.build_live is None:
                raise MagisterError(f"line '{line_key}': the live adapter is not a real model")
            bundle = _build(line_key, lambda: spec.build_live(workspace, adapter))  # type: ignore[misc]
            if bundle.llm is not adapter:
                raise MagisterError(
                    f"line '{line_key}': its live variant must use the model adapter the Control "
                    "Room built for it (provider, key and spend ledger are the server's choice)"
                )
            line = spec.line
            inputs = self._save_raw(workspace, uploads)
            if live.budget_usd is not None:
                line = LineDef.from_dict({**line.model_dump(), "budget_usd": live.budget_usd})
            run = self.engine.start(  # checks the starter again, and the spend bound
                line,
                triggered_by=principal,
                initial=bundle.initial,
                run_id=run_id,
                handlers=bundle.handlers,
                llm=adapter,
                people_simulated=False,  # real people decide here (ADR 0008)
                demo=self.demo,
                host_data=_host_data(line_key, live, spec),
                run_inputs=inputs,
                connectors=self.connectors.for_line(line_key),
                # ADR 0016, question 9: the per-station table, in the run budget's terms
                station_bounds=station_bounds(
                    line,
                    adapter,
                    prompt_bytes=spec.live_prompt_bytes,
                    asks_per_run=spec.live_asks_per_run,
                    json_repairs=spec.live_json_repairs,
                    station_prompt_bytes=spec.live_station_prompt_bytes,
                    station_json_repairs=spec.live_station_json_repairs,
                ),
            )
        except Exception:
            if not self.store.records(run_id):  # refused before anything was recorded
                shutil.rmtree(workspace, ignore_errors=True)
            raise
        with self._lock:
            self._run_model[run.id] = (live.provider, live.model)
        self._register(run, line_key)
        return run

    def _start(
        self,
        principal: Principal,
        line_key: str,
        spec: LineSpec,
        uploads: list[_Upload] | None = None,
    ) -> Run:
        run_id, workspace = self._workspace(line_key)
        try:
            # ADR 0007 section 8 and ADR 0008: hosted lines stay simulated-only until who may
            # start a paid run is decided (ADR 0006, open question 1).
            if spec.simulated is not True:
                raise MagisterError(
                    f"line '{line_key}' is registered with a real model (LineSpec.simulated is "
                    "not True); the Control Room hosts simulated models only"
                )
            bundle = _build(line_key, lambda: spec.build(workspace))
            adapter = self.engine.effective_llm(bundle.llm)
            if adapter is not None and not declares_simulated(adapter):
                raise MagisterError(
                    f"line '{line_key}' is registered as simulated but its model adapter is not "
                    "(it does not declare simulated = True); the Control Room hosts simulated "
                    "models only"
                )
            self._pace(bundle.llm)
            inputs = self._save_raw(workspace, uploads)
            with self._lock:
                self._opening[run_id] = line_key
                self._run_line[run_id] = line_key
            run = self.engine.start(  # the engine decides who may start
                spec.line,
                triggered_by=principal,
                initial=bundle.initial,
                run_id=run_id,
                handlers=bundle.handlers,
                llm=bundle.llm,
                people_simulated=False,  # real people decide here (ADR 0008)
                demo=self.demo,
                host_data=_host_data(line_key, None, spec),
                run_inputs=inputs,
                connectors=self.connectors.for_line(line_key),
            )
        except Exception:
            with self._lock:
                if self._opening.pop(run_id, None) is not None:
                    self._run_line.pop(run_id, None)
            if not self.store.records(run_id):  # refused before anything was recorded
                shutil.rmtree(workspace, ignore_errors=True)
            raise
        self._register(run, line_key)
        return run

    # ----------------------------------------------------------------- restore
    def restore(self) -> None:
        """Bring back the runs an earlier process saved (ADR 0013). Runs that cannot be resumed
        are ended by the engine, with the reason in their chain, and show as history."""
        report = self.engine.restore(self._rebind)
        for run in self.engine.runs():
            host = run.host_data
            self._register(run, str(host.get("line", "")))
            if host.get("live") is True:
                with self._lock:
                    self._run_model[run.id] = (str(host["provider"]), str(host["model"]))
        log.warning(
            "restored %d run(s), ended %d at restart; global Andon %s",
            len(report.restored),
            len(report.ended),
            "PULLED" if report.global_andon else "not pulled",
        )
        for run_id, reason in report.ended.items():
            log.warning("run %s ended at restart: %s", run_id, reason)

    def _rebind(self, restored: RestoredRun) -> RunBinding:
        """Handlers and model for a restored run, from the line as installed now. Refuses
        (and the engine ends the run) if anything the run depended on has changed."""
        host = restored.host_data
        key = host.get("line")
        if not isinstance(key, str) or key not in self.lines:
            raise MagisterError("its line is not hosted by this server any more")
        spec = self.lines[key]
        installed = {**spec.line.model_dump(mode="json"), "budget_usd": None}
        saved = {**restored.line.model_dump(mode="json"), "budget_usd": None}
        if installed != saved:  # the budget may differ (live_lines budget_usd), nothing else
            raise MagisterError(f"line '{key}' changed since the run started")
        if spec.resume is None:
            raise MagisterError(f"line '{key}' cannot resume runs after a restart")
        workspace = self.workspace_dir / restored.run_id  # the run's own folder, by its id
        if not workspace.is_dir():
            raise MagisterError("the run's workspace folder is gone")
        if host.get("live") is True:
            live = self.live.get(key)
            if live is None or (live.provider, live.model) != (
                host.get("provider"),
                host.get("model"),
            ):
                raise MagisterError(f"line '{key}' is no longer hosted with the same real model")
            adapter = live.adapter()
            resume = spec.resume
            bundle = _build(key, lambda: resume(workspace, adapter))
            if bundle.llm is not adapter or declares_simulated(adapter):
                raise MagisterError(f"line '{key}': resume must use the host's model adapter")
        else:
            if spec.simulated is not True:
                raise MagisterError(f"line '{key}' is not hosted with a simulated model")
            resume = spec.resume
            bundle = _build(key, lambda: resume(workspace, None))
            self._pace(bundle.llm)
        return RunBinding(
            handlers=bundle.handlers, llm=bundle.llm, connectors=self.connectors.for_line(key)
        )

    def _pace(self, llm: object) -> None:
        """Demo pacing (`demo_pace_ms`): only in demo mode, only for the simulator."""
        if self.demo and self.demo_pace_ms > 0 and isinstance(llm, SimulatedLLM):
            llm.pace_ms = self.demo_pace_ms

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
        seen_context_sha256: Mapping[str, str] | None = None,
        unseen_context: list[str] | None = None,
        simulated_person: Mapping[str, str] | None = None,
        seen_evaluation_sha256: Mapping[str, str] | None = None,
        unopened: list[str] | None = None,
        opened: list[str] | None = None,
        seen_writes_sha256: Mapping[str, str] | None = None,
    ) -> Run:
        run = self.run(run_id)
        parsed: dict[str, Any] | None = None
        if replacements is not None:
            for text in replacements.values():  # ADR 0026: bounded before it is parsed
                if len(text.encode("utf-8")) > self.max_edit_bytes:
                    raise EditTooLarge(
                        f"an edited artifact is larger than {self.max_edit_bytes} bytes"
                    )
            parsed = {aid: parse_json_text(text) for aid, text in replacements.items()}
        self._check_input_coverage(run, request_id, seen_context_sha256, unseen_context)
        return self.engine.decide(
            run,
            request_id,
            principal=principal,
            decision=Decision(decision),
            note=note,
            replacements=parsed,
            seen_sha256=dict(seen_sha256),
            seen_context_sha256=dict(seen_context_sha256) if seen_context_sha256 else None,
            unseen_context=list(unseen_context) if unseen_context else None,
            seen_evaluation_sha256=dict(seen_evaluation_sha256)
            if seen_evaluation_sha256 is not None
            else None,
            # An empty list says everything was opened; None says nothing is known to be. Without
            # an evaluation there is nothing to open, and an empty list stays harmless.
            unopened=list(unopened)
            if unopened or (unopened is not None and seen_evaluation_sha256 is not None)
            else None,
            simulated_person=simulated_person,
            opened=list(opened) if opened is not None else None,
            seen_writes_sha256=dict(seen_writes_sha256) if seen_writes_sha256 is not None else None,
        )

    def input_carriers(self, run: Run) -> list[str]:
        """The supplied documents the pending gate of `run` shows (ADR 0026)."""
        request = run.pending_gate
        return [] if request is None else self._input_carriers(run, request)

    @staticmethod
    def _input_carriers(run: Run, request: Any) -> list[str]:
        """ADR 0026, decision 7: the intake station's artifacts this gate shows as context
        (parents of what it reviews, or read by the side effects after it)."""
        limits = run.line.run_inputs
        intake = limits.intake_station if limits else None
        if intake is None:
            return []
        ids: list[str] = []
        for aid in request.artifact_ids:
            for parent in run.artifacts.get(aid).derived_from:
                if parent not in ids and parent not in request.artifact_ids:
                    ids.append(parent)
        for effect in ControlRoom._side_effects(run, request.gate_id):
            ids.extend(a for a in effect.reads if a not in ids and a not in request.artifact_ids)
        # An orchestration's closure is part of the request, shown, never "unseen" (ADR 0025,
        # section 5): a document inside it is under review, not context.
        closure = set(request.closure)
        return [a for a in ids if a not in closure and run.artifacts.get(a).station_id == intake]

    def _check_input_coverage(
        self,
        run: Run,
        request_id: str,
        seen: Mapping[str, str] | None,
        unseen: Sequence[str] | None,
    ) -> None:
        """A decision at a gate that shows a supplied document must say, for each, whether
        the page showed it in full (seen_context_sha256) or not (unseen_context): never
        neither, never both. The page's claim is recorded, not the person's reading."""
        request = run.pending_gate
        if request is None or request.id != request_id:
            return  # the engine refuses it with its own message
        seen_ids, unseen_ids = set(seen or {}), set(unseen or [])
        for aid in self._input_carriers(run, request):
            if (aid in seen_ids) == (aid in unseen_ids):
                raise MagisterError(
                    f"the supplied document {aid} must be listed either as shown in full "
                    "(seen_context_sha256) or as not read in full (unseen_context)"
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

    def models(self, principal: Principal) -> list[ProviderOut]:
        """Configured providers (names, models, whether a key is present) for those who may
        start a run with a real model. Never a key, a key variable or a URL (ADR 0010)."""
        if not principal.has(Permission.START_LIVE_RUN):
            log.warning("models view refused for %s", principal.id)
            raise PermissionDenied("only a manager or an architect can see the configured models")
        return [p.model_copy() for p in self.providers]

    # ---------------------------------------------------------------- read models
    @staticmethod
    def _run_inputs_out(line: LineDef, live: LiveBinding | None) -> RunInputsOut | None:
        limits = line.run_inputs
        if limits is None:
            return None
        readable = available_formats()
        return RunInputsOut(
            min_files=limits.min_files,
            max_files=limits.max_files,
            max_input_bytes=limits.max_input_bytes,
            max_extracted_bytes=limits.max_extracted_bytes,
            max_pdf_pages=limits.max_pdf_pages,
            max_sheets=limits.max_sheets,
            max_cells=limits.max_cells,
            formats=[f for f in limits.formats if f in readable],
            hidden_content=limits.hidden_content,
            live_inputs_accepted=live is None or live.accept_inputs,
        )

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
        live = self.live.get(spec.name)
        if live is not None and live.budget_usd is not None:
            line = LineDef.from_dict({**line.model_dump(), "budget_usd": live.budget_usd})
        return LineOut(
            name=spec.name,
            title=spec.title,
            description=spec.description,
            simulated=False,  # the people are real
            model_simulated=spec.simulated,
            people_simulated=False,
            model_provider=live.provider if live else None,
            model_name=live.model if live else None,
            line_name=line.name,
            version=str(line.version),
            fingerprint=line.fingerprint(),
            budget_usd=line.budget_usd,
            run_inputs=self._run_inputs_out(line, live),
            separation_of_duties=line.separation_of_duties,
            stations=stations,
        )

    def summary(self, run: Run) -> RunSummary:
        spec = self._spec_for(run)
        gate = run.pending_gate
        with self._lock:
            model = self._run_model.get(run.id)
        return RunSummary(
            id=run.id,
            line=spec.name if spec else run.line.name,
            line_title=spec.title if spec else run.line.name,
            live=True,
            status=run.status.value,
            simulated=run.model_simulated and run.people_simulated,
            model_simulated=run.model_simulated,
            people_simulated=run.people_simulated,
            demo=run.demo,
            simulated_decisions=run.simulated_decisions,
            notification_failed=self.notification_failed(run.id),
            provenance_declared=True,
            model_provider=model[0] if model else None,
            model_name=model[1] if model else None,
            triggered_by=run.triggered_by.id,
            started_at=self._started_at.get(run.id) or self._first_ts(run) or None,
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

    def _unreadable(self, run_id: str, why: str) -> RunSummary:
        """A persisted chain that does not verify: show nothing read from it but its id."""
        return RunSummary(
            id=run_id,
            line="?",
            line_title="?",
            live=False,
            status="unreadable",
            simulated=False,  # nothing is claimed about an unverified chain
            model_simulated=False,
            people_simulated=False,
            provenance_declared=False,
            model_provider=None,
            model_name=None,
            triggered_by="?",
            started_at=None,
            cost_usd=0.0,
            budget_usd=None,
            andon=None,
            pending_gate=None,
            end_reason=f"the audit chain does not verify: {why}",
        )

    def _history_summary(self, run_id: str, records: list[AuditRecord]) -> RunSummary:
        """A run of an earlier process: only its persisted audit chain is left. Fields are
        shown only after the chain verifies with the key (a forged row shows as unreadable)."""
        if not records:
            return self._unreadable(run_id, "no records")
        key = (len(records), records[-1].hash)
        cached = self._history_cache.get(run_id)
        if cached is not None and cached[:2] == key:
            return cached[2]
        if not all(well_formed(r) for r in records):
            summary = self._unreadable(run_id, "malformed record")
        else:
            try:
                verify_records(records, key=self._key)
            except AuditIntegrityError as exc:
                summary = self._unreadable(run_id, str(exc))
            else:
                summary = self._history_fields(run_id, records)
        self._history_cache[run_id] = (*key, summary)
        return summary

    def _history_fields(self, run_id: str, records: list[AuditRecord]) -> RunSummary:
        first, last = records[0], records[-1]
        sealed = last.type in SEALING_TYPES
        provenance = run_provenance(records)
        cost = (
            _num(last.data.get("cost_usd"))
            if sealed
            else sum(
                _num(r.data.get("cost_usd") if r.type == "llm.call" else r.data.get("charged_usd"))
                for r in records
                if r.type in ("llm.call", "llm.call_failed")
            )
        )
        real_call = next(
            (
                r
                for r in records
                if r.type in ("llm.call", "llm.call_failed")
                and _str(r.data.get("provider")) not in ("", "simulated", "unknown")
            ),
            None,
        )
        return RunSummary(
            id=run_id,
            line=_str(first.data.get("line"), "?"),
            line_title=_str(first.data.get("line"), "?"),
            live=False,
            status=_str(last.data.get("status"), "ended") if sealed else "interrupted",
            # A chain that does not state its provenance (written before ADR 0008, or a demo
            # rehearsal) is never shown as a rehearsal here: its people may have been real.
            simulated=provenance.rehearsal and provenance.declared,
            model_simulated=provenance.model_simulated,
            people_simulated=provenance.people_simulated and provenance.declared,
            provenance_declared=provenance.declared,
            demo=first.data.get("demo") is True,
            simulated_decisions=sum(
                1
                for r in records
                if r.type == "gate.decided" and r.data.get("simulated_person") is True
            ),
            model_provider=_str(real_call.data.get("provider")) or None if real_call else None,
            model_name=_str(real_call.data.get("model")) or None if real_call else None,
            triggered_by=first.actor,
            started_at=first.ts,
            cost_usd=round(cost, 8),
            budget_usd=_num(first.data.get("budget_usd")) or None,
            andon=None,
            pending_gate=None,
            end_reason=(_str(last.data.get("reason")) or None)
            if sealed
            else (
                "the server restarted and no saved state could resume this run"
                if self.persistent
                else "the server restarted: run state was in memory and is lost"
            ),
        )

    def _records(self, run_id: str) -> list[AuditRecord] | None:
        """Records of a chain, or None if they cannot even be read."""
        try:
            records = self.store.records(run_id)
        except (ValueError, TypeError, KeyError):
            return None
        return records if all(well_formed(r) for r in records) else None

    def is_control(self, run_id: str) -> bool:
        return run_id.startswith("control-")

    def summaries(self) -> list[RunSummary]:
        live = self.live_runs()
        out = [self.summary(r) for r in live]
        live_ids = {r.id for r in live}
        for run_id in self.store.run_ids():
            if run_id in live_ids or self.is_control(run_id):
                continue
            with self._lock:
                opening = run_id in self._opening
            if opening:  # its chain began before the engine listed it: never history
                run = self.find(run_id)
                if run is not None:
                    out.append(self.summary(run))
                    continue
            records = self._records(run_id)
            if records is None:
                out.append(self._unreadable(run_id, "unreadable record"))
            elif records:
                out.append(self._history_summary(run_id, records))
        out.sort(key=lambda s: s.started_at or "", reverse=True)
        return out

    def detail(
        self,
        run_id: str,
        *,
        offset: int = 0,
        limit: int = 500,
        types: tuple[str, ...] = (),
    ) -> RunDetail:
        """Summary, costs and one page of the timeline, oldest first, optionally filtered by
        record type prefixes (e.g. `gate.`, `andon.`)."""
        run = self.find(run_id)
        records = self._records(run_id)
        if records is None:
            raise MagisterError("the audit chain of this run is unreadable; verify it")
        if run is None and not records:
            raise NotFound(f"no run '{run_id}'")
        base = self.summary(run) if run is not None else self._history_summary(run_id, records)
        if base.status == "unreadable":
            records = []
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
        selected = [r for r in records if not types or r.type.startswith(types)]
        limit = max(1, min(limit, MAX_TIMELINE_PAGE))
        offset = max(0, offset)
        page = selected[offset : offset + limit]
        timeline = [
            RecordOut(
                seq=r.seq, ts=r.ts, type=r.type, actor=r.actor, simulated=r.simulated, data=r.data
            )
            for r in page
        ]
        following = offset + len(page)
        return RunDetail(
            **base.model_dump(),
            costs=list(costs.values()),
            write=self._write_out(records, live=run is not None and run.status not in TERMINAL),
            timeline=timeline,
            timeline_total=len(selected),
            timeline_offset=offset,
            timeline_next=following if following < len(selected) else None,
        )

    def _write_out(self, records: list[AuditRecord], *, live: bool) -> WriteStatusOut | None:
        status = write_status(records, live=live)
        if status is None:
            return None
        return WriteStatusOut.model_validate(
            {**asdict(status), "label": self.connectors.label(status.connector)}
        )

    def _gate_writes(self, run: Run, request: GateRequest) -> list[GateWriteOut]:
        """The files an approval would save, rendered again now. Shown only if they are still
        exactly what the gate's record lists; otherwise a code, and no approval."""
        out: list[GateWriteOut] = []
        for item in request.writes:
            shown = GateWriteOut(
                station=item["station"],
                connector=item["connector"],
                label=self.connectors.label(item["connector"]),
                code=item.get("code"),
            )
            if shown.code is None:
                try:
                    now = prepare(self.engine, run, run.line.station(shown.station))
                except ConnectorError as exc:
                    shown.code = exc.code
                else:
                    if now.record() == item:
                        shown.write, shown.write_sha256 = now.facts, now.write_sha256
                        shown.content = now.data.decode("utf-8")
                    else:
                        moved = now.facts["target_mac"] != item.get("target_mac")
                        shown.code = "target_changed" if moved else "not_approved"
            out.append(shown)
        return out

    def _artifact_out(
        self, run: Run, a: Artifact, *, full: bool, any_kind: bool = False
    ) -> ArtifactOut:
        """`full`: always with content (under review). Otherwise content up to 64 KiB for AI
        output, and with `any_kind` also for tool output (what side effects will act on)."""
        evaluated = evaluated_station(a.station_id)  # an evaluation's verdict (ADR 0027)
        kind = None if evaluated is not None else _artifact_kind(run, a)
        ai = kind in AI_KINDS and a.edited_by is None
        limits = run.line.run_inputs
        run_input = limits is not None and limits.intake_station == a.station_id
        any_kind = any_kind or run_input  # ADR 0026: the supplied document is shown
        text = canonical_json(a.payload).decode("utf-8")
        raw = text.encode("utf-8")
        intact = hashlib.sha256(raw).hexdigest() == a.content_hash
        show = full or ((ai or any_kind) and len(raw) <= MAX_CONTEXT_CONTENT)  # bytes
        bindable = a.status in CONSUMABLE and a in run.artifacts.current(a.station_id)
        return ArtifactOut(
            id=a.id,
            station_id=a.station_id,
            station_kind=(kind or run.line.station(str(evaluated)).kind).value,
            name=a.name,
            version=a.version,
            status=a.status.value,
            produced_by=a.produced_by,
            ai_generated=ai,
            # Inspector verdicts, AI output no gate reviews and an automatic evaluator's verdict
            # inform people; they decide nothing.
            advisory=evaluated is not None
            or (ai and (kind is StationKind.INSPECTOR or a.status is ArtifactStatus.RELEASED)),
            edited_by=a.edited_by,
            decided_by=a.decided_by,
            derived_from=list(a.derived_from),
            content_sha256=a.content_hash,
            intact=intact,
            bindable=bindable,
            content=text if show else None,
            run_input=run_input,
        )

    @staticmethod
    def _side_effects(run: Run, gate_id: str) -> list[SideEffectOut]:
        """The write/external stations after this gate and before the next one, with what they
        will read as it exists now (ADR 0009). Inputs from stations placed after the gate run
        after the approval, so they are listed as pending, and what *they* read is followed
        transitively: a station between the gate and the side effect cannot carry data past
        the page unseen."""
        line = run.line
        at = line.index_of(gate_id)
        out: list[SideEffectOut] = []
        for st in line.stations[at + 1 :]:
            if st.kind is StationKind.GATE:
                break
            if st.side_effect is SideEffect.READ:
                continue
            reads: list[str] = []
            pending: list[str] = []
            todo = list(st.inputs)
            visited: set[str] = set()
            while todo:
                sid = todo.pop(0)
                if sid in visited:
                    continue
                visited.add(sid)
                if line.index_of(sid) > at:
                    pending.append(sid)
                    todo.extend(line.station(sid).inputs)
                else:
                    reads.extend(a.id for a in run.artifacts.current(sid) if a.id not in reads)
            out.append(
                SideEffectOut(
                    station_id=st.id, side_effect=st.side_effect.value, reads=reads, pending=pending
                )
            )
        return out

    @staticmethod
    def _initial_out(run: Run) -> InitialOut:
        raw = canonical_json(run.initial)
        return InitialOut(
            sha256=hashlib.sha256(raw).hexdigest(),
            content=raw.decode("utf-8") if len(raw) <= MAX_CONTEXT_CONTENT else None,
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
            spec = self._spec_for(run)
            if request.gate_id in {s.id for s in run.line.stations}:
                gate = run.line.station(request.gate_id)
                reviews, on_reject = list(gate.reviews), gate.on_reject
                effects = self._side_effects(run, gate.id)
            else:
                # An internal gate of an orchestration (ADR 0025): a plan or a wave's results,
                # `<master>:plan:<round>:<attempt>` or `<master>:results:<round>`. It reviews
                # the master's message; nothing writes or calls out before the end gate.
                master = request.gate_id.split(":", 1)[0]
                reviews, on_reject, effects = [master], master, []
            acts_on: list[str] = []
            for effect in effects:
                for aid in effect.reads:
                    if aid not in acts_on and aid not in request.artifact_ids:
                        acts_on.append(aid)
            context_ids = [
                aid
                for aid in context_ids
                if aid not in acts_on and aid not in request.evaluation_sha256
            ]
            return GateDetail(
                run_id=run.id,
                line=spec.name if spec else run.line.name,
                line_title=spec.title if spec else run.line.name,
                triggered_by=run.triggered_by.id,
                request_id=request.id,
                gate_id=request.gate_id,
                reviews=reviews,
                on_reject=on_reject,
                artifacts=[self._artifact_out(run, a, full=True) for a in reviewed],
                context=[
                    self._artifact_out(run, run.artifacts.get(aid), full=False)
                    for aid in context_ids
                ],
                side_effects=effects,
                initial=self._initial_out(run),
                acts_on=[
                    self._artifact_out(run, run.artifacts.get(aid), full=False, any_kind=True)
                    for aid in acts_on
                ],
                evaluation=self._evaluation_out(run, request),
                evaluation_sha256=dict(request.evaluation_sha256),
                closure=list(request.closure or []),
                writes=self._gate_writes(run, request),
            )
        finally:
            run.lock.release()

    def _evaluation_out(self, run: Run, request: GateRequest) -> list[EvaluationOut]:
        """Every attempt of each reviewed station's automatic evaluation, in full, with a diff
        of each attempt against the one before (ADR 0027, decision 7)."""
        out: list[EvaluationOut] = []
        for loop in request.evaluation:
            attempts: list[EvaluationAttemptOut] = []
            before: dict[str, Artifact] = {}
            for item in loop["attempts"]:
                arts = [run.artifacts.get(aid) for aid in item["artifacts"]]
                diff = _attempt_diff(before, arts) if before else None
                attempts.append(
                    EvaluationAttemptOut(
                        auto_attempt=int(item["auto_attempt"]),
                        outcome=str(item["outcome"]),
                        failing=[str(c) for c in item["failing"]],
                        # The attempt under review above; not one a person has since edited.
                        under_review=set(item["artifacts"]) <= set(request.artifact_ids),
                        artifacts=[self._artifact_out(run, a, full=True) for a in arts],
                        verdict=self._artifact_out(
                            run, run.artifacts.get(item["evaluation"]), full=True
                        ),
                        diff=diff,
                    )
                )
                before = {a.name: a for a in arts}
            out.append(
                EvaluationOut(
                    station=str(loop["station"]),
                    ended=loop["ended"],
                    attempts=attempts,
                    items_removed=loop.get("items_removed"),
                )
            )
        return out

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
                    model_simulated=summary.model_simulated,
                    people_simulated=summary.people_simulated,
                    demo=summary.demo,
                    notification_failed=summary.notification_failed,
                )
            )
        return items

    def global_andon(self) -> AndonOut | None:
        return _andon(self.engine.global_andon)

    def verify(self, run_id: str) -> VerifyOut:
        """Recompute the chain from the database, with the key and, for live runs, the head
        this process holds in memory (so a truncated or rewritten chain is caught). Records
        and head are read together under the log's append lock: no false alarm while a run is
        being written to."""
        run = self.find(run_id)
        control = self.engine.control_log() if run_id == self.engine.control_chain_id else None
        log_ = run.audit if run is not None else control
        records: list[AuditRecord] = []
        head: str | None = None
        error: str | None = None
        try:
            if log_ is not None:
                records, expected = log_.snapshot()
            else:
                records, expected = self.store.records(run_id), None
                if not records:
                    raise NotFound(f"no run '{run_id}'")
            if not all(well_formed(r) for r in records):
                raise TypeError("malformed record")
            head = verify_records(
                records,
                key=self._key,
                expect_head=expected,
                require_sealed=run is not None and run.status in TERMINAL,
            )
        except AuditIntegrityError as exc:
            error = str(exc)
        except (ValueError, TypeError, KeyError) as exc:  # not even a valid record
            error = f"unreadable audit record ({type(exc).__name__})"
        return VerifyOut(
            run_id=run_id,
            ok=error is None,
            records=len(records),
            head=head,
            error=error,
            anchored=log_ is not None,
            sealed=bool(records) and records[-1].type in SEALING_TYPES,
            keyed=True,
        )

    def verify_page(self, offset: int, limit: int) -> VerifyPage:
        run_ids = self.store.run_ids()
        offset = max(0, offset)
        page = run_ids[offset : offset + max(1, min(limit, 500))]
        following = offset + len(page)
        return VerifyPage(
            items=[self.verify(run_id) for run_id in page],
            total=len(run_ids),
            next_offset=following if following < len(run_ids) else None,
        )


MAX_DIFF_CHARS = 64 * 1024


def _attempt_diff(before: Mapping[str, Artifact], after: Sequence[Artifact]) -> str:
    """A unified diff of each artifact against the one of the same name in the attempt before:
    what a retry changed, and what it removed (ADR 0027, "passing by deleting")."""
    chunks: list[str] = []
    for a in after:
        old = before.get(a.name)
        old_text = _pretty(old.payload) if old is not None else ""
        lines = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            _pretty(a.payload).splitlines(keepends=True),
            fromfile=old.id if old is not None else "(none)",
            tofile=a.id,
        )
        chunks.append("".join(lines))
    text = "".join(chunks)
    return text if len(text) <= MAX_DIFF_CHARS else text[:MAX_DIFF_CHARS] + "\n[diff truncated]\n"


def _pretty(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _host_data(line_key: str, live: LiveBinding | None, spec: LineSpec) -> dict[str, Any]:
    """What the room needs to re-bind a run after a restart (ADR 0013). No secrets: the
    provider is a name from the models config, the workspace is the run id's folder. A YAML
    line adds its own facts (ADR 0028: built-ins version, file hashes) under `line_files`."""
    data: dict[str, Any] = {"line": line_key, "live": live is not None}
    if spec.host_data:
        data["line_files"] = dict(spec.host_data)
    if live is not None:
        data.update(provider=live.provider, model=live.model)
    return data


def _build(line_key: str, build: Callable[[], Any]) -> Any:
    try:
        bundle = build()
    except MagisterError:
        raise
    except Exception as exc:
        kind = type(exc).__name__
        log.error("line %s failed to prepare a run (%s)", line_key, kind)
        raise LineError(f"line '{line_key}' failed to prepare a run ({kind})") from None
    if not isinstance(bundle, RunBundle):
        raise LineError(f"line '{line_key}' did not return a RunBundle")
    return bundle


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

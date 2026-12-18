"""Assemble the engine for the weekly status demo and drive one run with a persona."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import TextIO

from magister import (
    AuditIntegrityError,
    AuditRecord,
    Engine,
    LineDef,
    Run,
    RunStatus,
    SimClock,
    SqliteAuditStore,
    verify_records,
)
from magister.engine import TERMINAL
from magister.llm import LLMAdapter
from magister.simulation import ScriptEntry

from .console import Timeline
from .generator import DEFAULT_SEED, GroundTruth, generate
from .handlers import make_handlers
from .loader import load_export
from .personas import ARCHITECT, MANAGER, PERSONAS, Persona, Verdict, make_persona
from .sim import build_llm

EXIT_STOPPED = 3  # the Andon stopped the run (budget, provider cap or a person)
MARKER = ".magister-demo"
EXPECTED: dict[str, RunStatus] = {
    "careful": RunStatus.COMPLETED,  # rejects the ungrounded first draft, approves the revision
    "rubberstamp": RunStatus.FAILED,  # approves everything: grounding_check stops the line
    "absent": RunStatus.AWAITING_GATE,  # nobody decides; no auto-approval
}
LINE_FILE = "weekly_status.line.yaml"
INITIAL = {"inbox_dir": "inbox", "outbox_dir": "outbox"}
_OWNED = ("inbox", "outbox")
_TOP = frozenset({MARKER, "inbox", "outbox", "audit.db", "audit.db-journal"})


def load_line() -> LineDef:
    return LineDef.from_yaml(files("magister_pm").joinpath(LINE_FILE).read_text(encoding="utf-8"))


class ObservedAuditStore:
    """Delegates to a real store and tells a listener about every appended record."""

    def __init__(self, inner: SqliteAuditStore, listener: Callable[[AuditRecord], None]) -> None:
        self._inner = inner
        self._listener = listener

    def append(self, record: AuditRecord) -> None:
        self._inner.append(record)
        self._listener(record)

    def records(self, run_id: str) -> list[AuditRecord]:
        return self._inner.records(run_id)

    def run_ids(self) -> list[str]:
        return self._inner.run_ids()


@dataclass(frozen=True)
class Workspace:
    root: Path

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def outbox(self) -> Path:
        return self.root / "outbox"

    @property
    def audit_db(self) -> Path:
        return self.root / "audit.db"

    def prepare(self) -> None:
        """Use a new or empty folder, or one a previous demo created (marker file, nothing but
        regular files in the entries the demo writes). Symbolic links are never followed."""
        root = self.root
        if root.is_symlink():
            raise ValueError(f"{root} is a symbolic link; give the real folder")
        if root.exists():
            if not root.is_dir():
                raise ValueError(f"{root} exists and is not a folder")
            entries = sorted(root.iterdir())
            if entries:
                self._check_owned(entries)
                self._clear()
        root.mkdir(parents=True, exist_ok=True)
        (root / MARKER).write_text("created by `magister demo pm`\n", encoding="utf-8")

    def _check_owned(self, entries: list[Path]) -> None:
        if not (self.root / MARKER).is_file():
            raise ValueError(f"{self.root} is not empty; choose an empty or new folder")
        bad = [e.name for e in entries if e.is_symlink() or e.name not in _TOP]
        for name in _OWNED:
            folder = self.root / name
            if folder.is_dir() and not folder.is_symlink():
                bad += [
                    f"{name}/{i.name}"
                    for i in folder.iterdir()
                    if i.is_symlink() or not i.is_file()
                ]
            elif folder.exists():
                bad.append(name)
        if bad:
            shown = ", ".join(repr(b[:60]) for b in bad[:5])
            raise ValueError(f"{self.root} holds entries this demo did not create: {shown}")

    def _clear(self) -> None:
        for name in _OWNED:
            folder = self.root / name
            if folder.is_dir():
                for item in folder.iterdir():
                    item.unlink()
                folder.rmdir()
        for name in ("audit.db", "audit.db-journal"):
            (self.root / name).unlink(missing_ok=True)


@dataclass
class Narrative:
    after_seq: int
    who: str
    text: str


@dataclass
class ScenarioResult:
    run: Run
    persona: str
    validator: str
    seed: int
    workspace: Workspace
    truth: GroundTruth
    records: list[AuditRecord]
    audit_ok: bool
    audit_head: str
    audit_error: str
    narrative: list[Narrative] = field(default_factory=list)
    live: bool = False  # a real model answered; the planted story is not guaranteed

    @property
    def status(self) -> RunStatus:
        return self.run.status

    @property
    def expected(self) -> RunStatus:
        return EXPECTED[self.persona]

    @property
    def published(self) -> bool:
        out = self.workspace.outbox
        return out.is_dir() and any(out.glob("weekly_status_*.md"))

    @property
    def exit_code(self) -> int:
        """0 as expected / published; 1 failed, rejected or the audit chain failed; 3 the Andon
        stopped the run (budget, provider cap or a person). 2 (the live model could not be set
        up) comes from the command, before any run. Simulated runs: 0 when the persona's story
        ended as scripted, refusals included."""
        if not self.audit_ok:
            return 1
        if self.status is RunStatus.STOPPED:
            return EXIT_STOPPED
        if self.live:  # a real model need not follow the script
            return 0 if self.status in (RunStatus.COMPLETED, RunStatus.AWAITING_GATE) else 1
        return 0 if self.status is self.expected else 1


def stage_inbox(source: Path, dest: Path) -> GroundTruth:
    """Copy the export files (and nothing else) from `source`, after validating them."""
    export = load_export(source)  # refuses an inconsistent export before anything is copied
    dest.mkdir(parents=True, exist_ok=True)
    for name in sorted(export.sources):
        shutil.copyfile(source / name, dest / name)
    return GroundTruth(seed=0, tickets=len(export.tickets), blocked_planted=())


def run_scenario(
    out_dir: Path,
    *,
    persona: str = "careful",
    seed: int = DEFAULT_SEED,
    out: TextIO | None = None,
    script: Mapping[str, Sequence[ScriptEntry]] | None = None,
    fmt: str = "json",
    inbox: Path | None = None,
    llm: LLMAdapter | None = None,
    json_repairs: int = 0,
    budget_usd: float | None = None,
) -> ScenarioResult:
    """Generate the project, run the line with a model and simulated people, verify the audit.

    With `llm` (a real adapter, `--live`) the same personas decide at the gates but the answers
    come from that model: the planted story is not guaranteed. The chain is then not flagged
    `simulated` (ADR 0008): `model_simulated: false`, `people_simulated: true`."""
    if persona not in PERSONAS:
        raise ValueError(f"unknown persona '{persona}'")
    ws = Workspace(out_dir)
    ws.prepare()
    timeline = Timeline(out)
    narrative: list[Narrative] = []
    last_seq = [-1]

    def on_record(rec: AuditRecord) -> None:
        last_seq[0] = rec.seq
        timeline.record(rec)

    def say(who: str, text: str) -> None:
        narrative.append(Narrative(last_seq[0], who, text))
        timeline.say(who, text)

    if inbox is not None:
        if llm is None:
            raise ValueError(
                "--inbox needs --live: the simulated model is scripted for the demo project"
            )
        truth = stage_inbox(inbox, ws.inbox)
        timeline.banner(f"Weekly project status | persona {persona} | your export")
        say("loader", f"{truth.tickets} tickets read from {inbox}")
    else:
        truth = generate(ws.inbox, seed=seed, fmt=fmt)
        timeline.banner(f"Weekly project status | persona {persona} | seed {seed}")
        say("generator", f"{truth.tickets} tickets of a synthetic project in {ws.inbox}")
    model: LLMAdapter = (
        llm
        if llm is not None
        else build_llm(ws.inbox, {k: list(v) for k, v in script.items()} if script else None)
    )
    line = load_line()
    if budget_usd is not None:
        if budget_usd <= 0:
            raise ValueError("the budget must be positive")
        line = LineDef.from_dict({**line.model_dump(), "budget_usd": budget_usd})
    reviewer = make_persona(persona)
    sqlite = SqliteAuditStore(ws.audit_db)
    try:
        engine = Engine(
            make_handlers(ws.root, json_repairs=json_repairs),
            llm=model,
            audit_store=ObservedAuditStore(sqlite, on_record),
            clock=SimClock(),
            people_simulated=True,
            directory={
                p.id: p for p in (ARCHITECT, MANAGER, *(c.principal for c in PERSONAS.values()))
            },
        )
        run = engine.start(
            line,
            triggered_by=ARCHITECT,
            initial=dict(INITIAL),
            run_id=f"pm-{persona}{'-live' if llm is not None else ''}-seed{seed}",
        )
        _drive(engine, run, reviewer, say, live=llm is not None)
        if run.status is RunStatus.AWAITING_GATE:
            assert run.pending_gate is not None  # noqa: S101
            say("magister", f"run waits at {run.pending_gate.gate_id}: gates never auto-approve")
        if run.status is RunStatus.FAILED:
            failed = [r.data for r in sqlite.records(run.id) if r.type == "station.failed"]
            if failed:
                say("magister", f"{failed[-1].get('station')} refused: {failed[-1].get('error')}")
        records = sqlite.records(run.id)
    finally:
        sqlite.close()

    ok, head, error = True, "", ""
    fresh = SqliteAuditStore(ws.audit_db)
    try:
        head = verify_records(
            fresh.records(run.id), expect_head=run.audit.head, require_sealed=run.status in TERMINAL
        )
    except AuditIntegrityError as exc:
        ok, error = False, str(exc)
    finally:
        fresh.close()
    verdict = f"OK, {len(records)} records, head {head[:16]}" if ok else f"FAILED: {error}"
    say("audit", f"chain verification {verdict}")
    return ScenarioResult(
        run=run,
        persona=persona,
        validator=reviewer.principal.id,
        seed=seed,
        workspace=ws,
        truth=truth,
        records=records,
        audit_ok=ok,
        audit_head=head,
        audit_error=error,
        narrative=narrative,
        live=llm is not None,
    )


def _drive(
    engine: Engine, run: Run, reviewer: Persona, say: Callable[[str, str], None], *, live: bool
) -> None:
    """Act as the people around the line until the run ends or waits for someone absent. With a
    real model the simulated manager never grants extra budget: that is real money."""
    for _ in range(20):
        if run.status is RunStatus.STOPPED:
            andon = run.andon
            if live and andon is not None and andon.reason == "budget_exceeded":
                say(
                    MANAGER.id,
                    f"budget stop on a live run (spent ${run.cost_usd:.4f} of "
                    f"${run.budget_usd or 0:.4f}): real money, so the simulated manager does not "
                    "grant more. Re-run with a larger --budget-usd if intended.",
                )
            return
        if run.status is not RunStatus.AWAITING_GATE or run.pending_gate is None:
            return
        request = run.pending_gate
        verdict: Verdict | None = reviewer.review(run)
        if verdict is None:
            return
        say(reviewer.principal.id, verdict.reasoning)
        engine.decide(
            run,
            request.id,
            principal=reviewer.principal,
            decision=verdict.decision,
            note=verdict.note,
            seen_sha256=verdict.seen_sha256,
            seen_context_sha256=verdict.seen_context_sha256 or None,
        )


def describe_outcome(result: ScenarioResult) -> str:
    run = result.run
    if result.live:
        return (
            f"Live run with a real model: {run.status.value} "
            f"({run.end_reason or 'no end reason yet'}). A real model does not follow the planted "
            "story, so the outcome is not compared with the simulated one."
        )
    if result.persona == "careful" and run.status is RunStatus.COMPLETED:
        return (
            "The first draft claimed green, quoted a wrong overdue count and cited a ticket that "
            "does not exist; the RAID log had items without evidence. The project manager read "
            "the grounding preview and rejected; the revision was grounded, approved, summarised "
            "for stakeholders and published."
        )
    if result.persona == "rubberstamp" and run.status is RunStatus.FAILED and not result.published:
        return (
            "Both gates were approved without reading, but grounding_check recomputed every "
            "number and ticket key from the export and stopped the line. Nothing was published."
        )
    if result.persona == "absent" and run.status is RunStatus.AWAITING_GATE:
        return (
            "Nobody decided at gate_report, so the run is waiting there. Gates never auto-approve."
        )
    return f"Unexpected outcome: {run.status.value} ({run.end_reason or 'no reason recorded'})."

"""Assemble the engine for the retail demo and drive one run with a persona and the manager."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any, TextIO

import yaml
from magister import (
    AuditIntegrityError,
    AuditRecord,
    Engine,
    LineDef,
    Run,
    RunStatus,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    When,
    verify_records,
)
from magister.engine import TERMINAL
from magister.llm import LLMAdapter, LLMResponse
from magister.simulation import ScriptEntry
from opentelemetry import trace

from .console import Timeline
from .generator import GroundTruth, generate
from .handlers import make_handlers
from .personas import ARCHITECT, MANAGER, PERSONAS, Persona, Verdict, make_persona

tracer = trace.get_tracer("magister_data")

MARKER = ".magister-demo"
EXPECTED: dict[str, RunStatus] = {
    "careful": RunStatus.COMPLETED,  # the rules gate catches the planted error, the agent revises
    "hasty": RunStatus.REJECTED,  # the inspector flags it, the validator stops publication
    "rubberstamp": RunStatus.FAILED,  # approves everything: reconcile makes catalogue refuse
    "absent": RunStatus.AWAITING_GATE,  # nobody decides at the first gate; no auto-approval
}
SPIKE_STATION = "generate_tests"
SPIKE_FACTOR = 40.0
EXTRA_BUDGET_USD = 0.05


def load_line() -> LineDef:
    text = files("magister_data").joinpath("retail_sales.line.yaml").read_text(encoding="utf-8")
    return LineDef.from_yaml(text)


def _entry(raw: object) -> ScriptEntry:
    """A script entry: text; `when_prompt_contains` (every fragment must be in the prompt);
    or `when_prompt_contains_any` (any one fragment is enough: one alternative per fragment,
    for example the same reviewer's note written in English or Italian)."""
    if isinstance(raw, str):
        return raw
    keys = set(raw) if isinstance(raw, dict) else set()
    if isinstance(raw, dict) and {"when_prompt_contains", "answer"} <= keys <= {
        "when_prompt_contains",
        "answer",
        "section",
    }:
        return When(raw["answer"], raw["when_prompt_contains"], section=raw.get("section"))
    if isinstance(raw, dict) and {"when_prompt_contains_any", "answer"} <= keys <= {
        "when_prompt_contains_any",
        "answer",
        "section",
    }:
        fragments = raw["when_prompt_contains_any"]
        if not isinstance(fragments, list) or not fragments:
            raise ValueError("when_prompt_contains_any needs a non-empty list of fragments")
        return tuple(When(raw["answer"], [f], section=raw.get("section")) for f in fragments)
    raise ValueError(f"invalid script entry: {raw!r}")


def load_script() -> dict[str, list[ScriptEntry]]:
    text = files("magister_data").joinpath("sim_script.yaml").read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    return {str(k): [_entry(a) for a in v] for k, v in data.items()}


class CostSpike:
    """Chaos injection: the first call of one station costs `factor` times the normal price."""

    provider = "simulated"
    simulated = True

    def __init__(self, inner: SimulatedLLM, *, station: str, factor: float) -> None:
        self._inner = inner
        self._station = station
        self._factor = factor
        self.fired = False

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self._complete(self._inner, system, prompt, station_id)

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        """A station that names a model (ADR 0023) keeps the spike: same switch, same price."""
        return _RoutedSpike(self, self._inner.routed(model=model, max_tokens=max_tokens))

    def _complete(
        self, target: LLMAdapter, system: str, prompt: str, station_id: str
    ) -> LLMResponse:
        if self.fired or station_id != self._station:
            return target.complete(system=system, prompt=prompt, station_id=station_id)
        self.fired = True
        self._inner.cost_multiplier = self._factor
        try:
            return target.complete(system=system, prompt=prompt, station_id=station_id)
        finally:
            self._inner.cost_multiplier = 1.0


class _RoutedSpike:
    provider = "simulated"
    simulated = True

    def __init__(self, spike: CostSpike, target: LLMAdapter) -> None:
        self._spike = spike
        self._target = target

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self._spike._complete(self._target, system, prompt, station_id)


class ObservedAuditStore:
    """Delegates to a real store and tells listeners about every appended record."""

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


EXIT_STOPPED = 3  # the Andon stopped the run (budget, provider cap or a person)


@dataclass(frozen=True)
class Workspace:
    root: Path

    @property
    def incoming(self) -> Path:
        return self.root / "incoming"

    @property
    def staging(self) -> Path:
        return self.root / "staging"

    @property
    def published(self) -> Path:
        return self.root / "published"

    @property
    def audit_db(self) -> Path:
        return self.root / "audit.db"

    @property
    def report(self) -> Path:
        return self.root / "report.html"

    def prepare(self) -> None:
        """Use a new or empty folder, or one a previous demo run created.

        A previous run's folder is reused only if it carries the marker file and holds nothing
        but the entries this demo writes; symbolic links are never followed or deleted.
        """
        root = self.root
        if root.is_symlink():
            raise ValueError(f"{root} is a symbolic link; give the real folder")
        if root.exists():
            if not root.is_dir():
                raise ValueError(f"{root} exists and is not a folder")
            entries = sorted(root.iterdir())
            links = [e.name for e in entries if e.is_symlink()]
            if links:
                raise ValueError(f"{root} contains symbolic links ({', '.join(links)}); refusing")
            if entries:
                self._check_owned(entries)
                self._clear()
        root.mkdir(parents=True, exist_ok=True)
        (root / MARKER).write_text("created by `magister demo data`\n", encoding="utf-8")

    def _check_owned(self, entries: list[Path]) -> None:
        if not (self.root / MARKER).is_file():
            raise ValueError(f"{self.root} is not empty; choose an empty or new folder")
        unexpected = [e.name for e in entries if e.name not in _TOP_LEVEL]
        for name, pattern in _OWNED_FOLDERS.items():
            folder = self.root / name
            if not folder.exists():
                continue
            if not folder.is_dir():
                unexpected.append(name)
                continue
            for item in folder.iterdir():
                if item.is_symlink() or not item.is_file() or not pattern.match(item.name):
                    unexpected.append(f"{name}/{item.name}")
        for name in ("audit.db", "audit.db-journal", "report.html", MARKER):
            path = self.root / name
            if path.exists() and not path.is_file():
                unexpected.append(name)
        if unexpected:
            shown = ", ".join(repr(u[:60]) for u in unexpected[:5])
            raise ValueError(f"{self.root} holds entries this demo did not create: {shown}")

    def _clear(self) -> None:
        for name in _OWNED_FOLDERS:
            folder = self.root / name
            if folder.is_dir():
                for item in folder.iterdir():
                    item.unlink()
                folder.rmdir()
        for name in ("audit.db", "audit.db-journal", "report.html"):
            (self.root / name).unlink(missing_ok=True)


_TOP_LEVEL = frozenset(
    {MARKER, "incoming", "staging", "published", "audit.db", "audit.db-journal", "report.html"}
)
_TEMP = r"\.(sales_clean\.csv|catalogue\.json)\.[A-Za-z0-9_]+"  # leftovers of atomic writes
_OWNED_FOLDERS = {
    "incoming": re.compile(r"^[a-z]+_\d{4}-\d{2}-\d{2}\.csv$"),
    "staging": re.compile(rf"^(sales_clean\.csv|{_TEMP})$"),
    "published": re.compile(rf"^(sales_clean\.csv|catalogue\.json|{_TEMP})$"),
}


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
    chaos: bool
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
    def as_expected(self) -> bool:
        return self.status is self.expected

    @property
    def published(self) -> bool:
        return (self.workspace.published / "catalogue.json").is_file()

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
        return 0 if self.as_expected else 1


def run_scenario(
    out_dir: Path,
    *,
    persona: str = "careful",
    chaos: bool = False,
    seed: int = 7,
    out: TextIO | None = None,
    script: Mapping[str, Sequence[ScriptEntry]] | None = None,
    prepare_incoming: Callable[[Path], None] | None = None,
    llm: LLMAdapter | None = None,
    json_repairs: int = 0,
    budget_usd: float | None = None,
) -> ScenarioResult:
    """Generate the data, run the line with a simulated model and humans, verify the audit.

    With `llm` (a real adapter, `--live`), the same personas decide at the gates, but the
    answers come from that model: the planted story is not guaranteed. The chain is then not
    flagged `simulated` (ADR 0008): its `run.started` says `model_simulated: false` and
    `people_simulated: true`. `budget_usd` replaces the line's budget (real models need more
    than the simulator's cents)."""
    if llm is not None and chaos:
        raise ValueError(
            "--chaos injects a simulated cost spike; it cannot be used with a real model"
        )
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

    with tracer.start_as_current_span(
        "magister_data.demo",
        attributes={"magister.persona": persona, "magister.chaos": chaos, "magister.seed": seed},
    ):
        truth = generate(ws.incoming, seed=seed)
        if prepare_incoming is not None:  # tests use it to plant hostile data
            prepare_incoming(ws.incoming)
        timeline.banner(
            f"Retail sales consolidation | persona {persona} | chaos {'on' if chaos else 'off'} "
            f"| seed {seed}"
        )
        say("generator", f"{len(truth.files)} exports from 3 branches in {ws.incoming}")
        sim = SimulatedLLM(dict(script) if script is not None else load_script())
        spike = CostSpike(sim, station=SPIKE_STATION, factor=SPIKE_FACTOR) if chaos else None
        model: LLMAdapter = llm if llm is not None else (spike if spike is not None else sim)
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
                people_simulated=True,  # personas; the model fact follows the adapter (ADR 0008)
                directory={
                    p.id: p for p in (ARCHITECT, MANAGER, *(c.principal for c in PERSONAS.values()))
                },
            )
            run = engine.start(
                line,
                triggered_by=ARCHITECT,
                initial={
                    "incoming_dir": ws.incoming.name,
                    "staging_dir": ws.staging.name,
                    "publish_dir": ws.published.name,
                },
                run_id=f"retail-{persona}{'-chaos' if chaos else ''}"
                f"{'-live' if llm is not None else ''}-seed{seed}",
            )
            _drive(engine, run, reviewer, say, live=llm is not None)
            if run.status is RunStatus.AWAITING_GATE:
                assert run.pending_gate is not None  # noqa: S101
                say(
                    "magister",
                    f"run waits at {run.pending_gate.gate_id}: gates never auto-approve "
                    f"({reviewer.principal.id} did not decide)",
                )
            if spike is not None and not spike.fired:
                say("chaos", f"cost spike armed for {SPIKE_STATION}, but the run never got there")
            records = sqlite.records(run.id)
        finally:
            sqlite.close()

        # Verify from disk, as `magister audit verify --db` does, plus the in-process head.
        ok, head, error = True, "", ""
        fresh = SqliteAuditStore(ws.audit_db)
        try:
            head = verify_records(
                fresh.records(run.id),
                expect_head=run.audit.head,
                require_sealed=run.status in TERMINAL,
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
        chaos=chaos,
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
    engine: Engine,
    run: Run,
    reviewer: Persona,
    say: Callable[[str, str], None],
    *,
    live: bool = False,
) -> None:
    """Act as the people around the line until the run ends or waits for someone absent.

    With a real model the simulated manager never grants extra budget: that is real money,
    so a budget stop stays stopped until a real person decides."""
    for _ in range(20):  # a safety bound; a normal story needs a handful of steps
        if run.status is RunStatus.STOPPED:
            andon = run.andon
            if andon is None or andon.reason != "budget_exceeded":
                return
            if live:
                say(
                    MANAGER.id,
                    f"budget stop on a live run (spent ${run.cost_usd:.4f} of "
                    f"${run.budget_usd or 0:.4f}): real money, so the simulated manager does "
                    "not grant more. Re-run with a larger --budget-usd if intended.",
                )
                return
            say(
                MANAGER.id,
                f"checks the cost spike (spent ${run.cost_usd:.4f} of ${run.budget_usd or 0:.4f}): "
                "a one-off pricing anomaly, not a runaway agent",
            )
            engine.release_andon(
                run,
                MANAGER,
                "cost spike reviewed: one-off anomaly, extra budget granted",
                extra_budget_usd=EXTRA_BUDGET_USD,
            )
            continue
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
            seen_sha256=verdict.seen_sha256,  # hashes of what the persona actually read
        )


def describe_outcome(result: ScenarioResult) -> str:
    run = result.run
    if result.live:
        return (
            f"Live run with a real model: {run.status.value} "
            f"({run.end_reason or 'no end reason yet'}). Real models do not follow the planted "
            "story, so the outcome is not compared with the simulated one."
        )
    if result.persona == "careful" and run.status is RunStatus.COMPLETED:
        return (
            "The rules gate caught the planted error (refunds dropped); the agent revised the "
            "rules, reconcile and the inspector passed and the dataset was published."
        )
    if result.persona == "hasty" and run.status is RunStatus.REJECTED:
        return (
            "The rules gate approved the faulty rules; the advisory inspector flagged the "
            "revenue mismatch and the validator rejected publication at gate_publish. Had they "
            "approved, reconcile (a deterministic check against the pack's known export "
            "schemas) would still have blocked catalogue."
        )
    if result.persona == "rubberstamp" and run.status is RunStatus.FAILED and not result.published:
        return (
            "Both gates were approved without reading, but reconcile, a deterministic check "
            "against the pack's known export schemas, found mismatches and catalogue refused "
            "to publish."
        )
    if result.persona == "absent" and run.status is RunStatus.AWAITING_GATE:
        return (
            "Nobody decided at the first gate (gate_profile), so the run is waiting there. "
            "Gates never auto-approve."
        )
    return f"Unexpected outcome: {run.status.value} ({run.end_reason or 'no reason recorded'})."


def facts(result: ScenarioResult) -> dict[str, Any]:
    """Key numbers for the summary and the report."""
    andon = [r for r in result.records if r.type in ("andon.pulled", "andon.released")]
    return {
        "status": result.status.value,
        "expected": result.expected.value,
        "cost_usd": result.run.cost_usd,
        "budget_usd": result.run.budget_usd,
        "llm_calls": sum(r.type == "llm.call" for r in result.records),
        "gate_decisions": sum(r.type == "gate.decided" for r in result.records),
        "andon_events": len(andon),
        "published": result.published,
        "truth_net_revenue": f"{result.truth.net_revenue:.2f}",
        "truth_refunds": result.truth.refunds,
        "truth_duplicates": result.truth.duplicates,
    }

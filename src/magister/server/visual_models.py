"""Response models of the visual views (overview, run story, audit viewer, costs, compare).

Read-only views built from what the engine already records: the audit chain, the run state
and the spend in `llm.call` records. Nothing here changes a run.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from .models import AndonOut, RunSummary, VerifyOut


class Narration(BaseModel):
    """One audit record told in plain language. `text` is in the requested language;
    `tone` is a hint for the page (info, ai, human, ok, warn, bad, system), never the
    only carrier of meaning (the text says it)."""

    seq: int
    ts: str
    type: str
    actor: str
    station: str | None
    tone: str
    text: str


class StationState(BaseModel):
    id: str
    kind: str  # agent, tool, inspector, gate
    side_effect: str  # read, write, external
    inputs: list[str]
    reviews: list[str]
    on_reject: str | None
    max_retries: int | None
    # pending, running, done, waiting, approved, rejected, failed, stopped
    state: str
    attempts: int
    calls: int
    tokens: int
    cost_usd: float
    current: bool


class GateRound(BaseModel):
    request: str
    requested_seq: int
    requested_at: str
    artifacts: list[str]
    decision: str | None  # approve, reject, edit, or None while waiting
    by: str | None
    note: str | None  # None when the reader may not see free text
    decided_at: str | None
    refusals: list[str]  # principal ids refused at this round
    simulated: bool = False  # decided by a simulated demo person (ADR 0020)


class GateHistory(BaseModel):
    gate: str
    max_retries: int | None
    on_reject: str | None
    rounds: list[GateRound]


class BurnPoint(BaseModel):
    seq: int
    ts: str
    cost_usd: float  # cumulative


class RunStory(BaseModel):
    run: RunSummary
    version: str  # changes whenever the story changes (records, status)
    stations: list[StationState]
    stations_from: str  # "line" (the definition) or "audit" (rebuilt from the records)
    gates: list[GateHistory]
    narration: list[Narration]
    current: str | None
    waiting_since: str | None
    burn: list[BurnPoint]
    payloads_visible: bool
    lang: str


class GateWaiting(BaseModel):
    run_id: str
    line_title: str
    gate_id: str
    since: str | None
    age_seconds: float | None


class StatusCount(BaseModel):
    status: str
    count: int


class RunVerification(BaseModel):
    run_id: str
    line_title: str
    status: str
    model_simulated: bool
    people_simulated: bool
    provenance_declared: bool
    model_provider: str | None
    model_name: str | None
    verify: VerifyOut | None  # None: not verified on this page (older than the newest N)
    demo: bool = False
    simulated_decisions: int = 0  # gate.decided records with simulated_person (ADR 0020)


class Overview(BaseModel):
    lines: list[str]
    line_titles: list[str]
    runs_total: int
    by_status: list[StatusCount]
    gates_waiting: list[GateWaiting]
    global_andon: AndonOut | None
    runs_stopped: list[str]
    spend_today_usd: float
    budget_today_usd: float | None
    runs_today: int
    model_runs_simulated: int
    model_runs_live: int
    provenance_undeclared: int
    verification: list[RunVerification]
    verified_newest: int
    now: str


class AuditEntry(BaseModel):
    seq: int
    ts: str
    type: str
    actor: str
    simulated: bool
    prev_hash: str
    hash: str
    data: dict[str, Any] | None  # None: withheld for the reader's role
    text: str


class AuditView(BaseModel):
    run_id: str
    verify: VerifyOut
    payloads_visible: bool
    types: list[str]  # every record type in the chain, for the filter
    total: int
    offset: int
    next_offset: int | None
    entries: list[AuditEntry]
    demo: bool = False  # the run started on a server in demo mode


class CostItem(BaseModel):
    key: str
    calls: int
    tokens: int
    cost_usd: float


class RunCost(BaseModel):
    run_id: str
    line_title: str
    status: str
    model_simulated: bool
    cost_usd: float
    budget_usd: float | None
    demo: bool = False
    # Present only with the FinOps module (PR #23): None otherwise.
    first_pass_rate: float | None = None
    rework_usd: float | None = None
    reconciles: bool | None = None


class CostsView(BaseModel):
    runs: list[RunCost]
    stations: list[CostItem]
    models: list[CostItem]
    total_usd: float
    burn_run: str | None
    burn: list[BurnPoint]
    burn_budget_usd: float | None
    finops: bool  # the FinOps module is installed: extra metrics are filled


class Divergence(BaseModel):
    step: int | None  # index in the step sequence where the runs first differ
    a_step: str | None
    b_step: str | None
    a_outcome: str
    b_outcome: str
    a_stopped_by: str | None
    b_stopped_by: str | None
    # gate, check (a deterministic tool), agent, andon, integrity, other; None if not stopped
    a_stopped_kind: str | None = None
    b_stopped_kind: str | None = None


class CompareView(BaseModel):
    a: RunStory
    b: RunStory
    same_line: bool
    divergence: Divergence


# ------------------------------------------------------------------ guided demo
class UseCaseCard(BaseModel):
    """A pack's use case in plain language (`magister_usecase.yaml`, docs/packs.md)."""

    pack: str
    lines: list[str]  # line keys the card describes
    hosted: list[str]  # those this Control Room hosts
    demo: str | None  # a command-line demo, for lines the Control Room does not host
    docs_url: str
    title: str
    problem: str
    agents: str
    humans: str
    simulated: str
    watch: str
    # Per-station hints for tips and the coach, in the requested language (English if missing)
    hints: dict[str, str] = {}
    # Suggested rejection notes per gate (what a simulated script waits for), same language rule
    notes: dict[str, str] = {}
    # The line's story: what the person decides at each gate, and what "done" looks like
    gates: dict[str, str] = {}
    done: str | None = None
    # One plain sentence per station: what it does (the factory floor)
    roles: dict[str, str] = {}


class UseCases(BaseModel):
    cards: list[UseCaseCard]
    lines_without_card: list[str]


class CoachItem(BaseModel):
    kind: str  # now, next, tip, why, warn, pack
    text: str
    concept: str | None  # a concept the page explains (gate, sod, andon, ...)


class Coach(BaseModel):
    run_id: str
    status: str
    line: str
    current: str | None
    version: str
    items: list[CoachItem]
    # A failed run's reason in plain words, and the station's own text (people only)
    reason: str | None = None
    reason_raw: str | None = None
    # At a gate whose work under review is a failing check report: said before approving
    check_warning: str | None = None
    # The "what is happening" panel. `step`: running, gate_you (this viewer can decide),
    # gate_other (someone else must: this viewer started the run or edited the work),
    # gate_watch (this viewer's role does not decide), gate_nobody, stopped, global_andon,
    # completed, failed, rejected, ended, interrupted, unreadable. `attention`: the step needs
    # this viewer (the page opens the panel by itself). `actor`: whose move it is: you,
    # others, nobody, machine (no person needed now) or None (the run is over). `actors`:
    # who may act, as "id (role)" (people only). `failed_station`: the station whose
    # `station.failed` ended the run. Presentation only: the engine still decides.
    step: str = ""
    attention: bool = False
    actor: str | None = None
    actors: list[str] = []
    failed_station: str | None = None


class ScenarioStep(BaseModel):
    id: str
    text: str
    done: bool
    auto: bool  # ticked from the audit chain; False: the presenter ticks it
    hint: str | None


class Scenario(BaseModel):
    id: str
    title: str
    about: str
    steps: list[ScenarioStep]
    done: bool
    run_id: str | None


class Scenarios(BaseModel):
    run_id: str | None
    items: list[Scenario]
    # The scenario to open when the presenter has not picked one: in demo mode with one person
    # signed in, "alone" (a simulated second person decides)
    suggested: str | None = None


class DemoStatus(BaseModel):
    demo: bool  # the server was started with --demo (loopback only)


class Persona(BaseModel):
    id: str
    role: str
    can: list[str]  # permission names
    token: str | None  # only with --demo-tokens, to people on loopback


class DemoPersonas(BaseModel):
    personas: list[Persona]
    tokens_shown: bool
    port: int | None


# ------------------------------------------------------------- the factory floor
class FloorModel(BaseModel):
    provider: str | None
    model: str | None
    tier: str  # the line's choice for the station (ADR 0023): a tier such as small, or default


class FloorArtifact(BaseModel):
    id: str
    sha256: str | None


class FloorStation(BaseModel):
    """One station of a run drawn as a work place: who works there, with which model, what it
    received and produced, what it cost and where it stands. Built from the audit records and
    the line definition only."""

    id: str
    kind: str  # agent, inspector, tool, gate
    side_effect: str
    role: str  # one plain sentence: the pack's own, or one per kind
    state: str  # the story's state (pending, running, done, waiting, ...)
    # idle, queued, working, done, deciding, refused, cancelled, stopped
    floor_state: str
    current: bool
    attempts: int
    model: FloorModel | None  # AI stations only
    inputs: list[str]  # stations it reads (the line definition)
    received: list[str]  # artifact ids it consumed at its latest attempt
    produced: list[FloorArtifact]  # artifacts of its latest attempt, with their hash
    calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    decided_by: str | None = None  # gates: who decided the latest round (people only)
    decision: str | None = None
    group: str | None = None  # its parallel group (ADR 0016); None: it works on its own
    # Why the engine stopped this branch (`station.cancelled`): sibling_failed:<id> or andon.
    cancelled: str | None = None


class FloorHandoff(BaseModel):
    source: str
    target: str
    artifacts: list[str]  # what was handed over (the source's latest artifacts)


class FloorGroup(BaseModel):
    """A parallel group of the run (ADR 0016), from `parallel.started` and `parallel.joined`."""

    group: str
    stations: list[str]  # in line order
    max_parallel: int | None = None
    outcome: str | None = None  # completed, failed, stopped, interrupted_before_start; None: open
    failed: str | None = None  # the branch that failed or was refused, when there is one


class FloorTask(BaseModel):
    """One worker task of an orchestration (ADR 0025), from the records that carry `worker`."""

    task: str  # t<n>, or r<round> for the supervisor
    kind: str  # the worker kind
    round: int
    supervisor: bool = False
    # queued, working, done, question, refused, cancelled; stopped: the run ended first
    state: str
    model: str | None = None  # the model that answered its latest call
    calls: int = 0
    cost_usd: float = 0.0


class FloorWave(BaseModel):
    """One round's wave of workers, from `parallel.started` (group `<master>:r<round>`)."""

    round: int
    group: str
    tasks: list[FloorTask]
    outcome: str | None = None  # from `parallel.joined`; None: still running
    supervisor: FloorTask | None = None
    verdict: str | None = None  # written, missing (the supervisor failed), None: not yet


class FloorOrchestration(BaseModel):
    """A master and its workers (ADR 0025): the round and task counters against their bounds,
    and every wave of the latest orchestration (an end-gate send-back starts a new one)."""

    station: str
    orchestration: int  # 1, then 2 after an end-gate send-back
    round: int
    max_rounds: int | None = None
    tasks: int = 0
    max_tasks: int | None = None
    max_workers: int | None = None
    messages: int = 0  # message.sent records of this orchestration
    refused: str | None = None  # the code of `orchestration.refused`, when a plan was refused
    waves: list[FloorWave] = []


class Floor(BaseModel):
    run_id: str
    line: str
    line_title: str
    status: str
    current: str | None
    version: str
    stations: list[FloorStation]
    handoffs: list[FloorHandoff]
    # Rows of the floor in line order: one station each, or the stations of one parallel group
    # side by side (they work at the same time).
    lanes: list[list[str]] = []
    groups: list[FloorGroup] = []
    agents_working: int = 0  # AI agents and inspectors at work now in this run
    orchestrations: list[FloorOrchestration] = []  # masters and their waves (ADR 0025)


class FloorWorker(BaseModel):
    run_id: str
    line: str
    line_title: str
    station: str
    kind: str
    floor_state: str  # working (an AI or a tool at work) or deciding (a gate waiting for a person)
    model: FloorModel | None
    group: str | None = None


class FloorNow(BaseModel):
    """Everyone at work right now, across runs. Stations of one run work one after another;
    several runs work at the same time."""

    active_runs: int
    agents_working: int
    tools_working: int
    gates_waiting: int
    workers: list[FloorWorker]

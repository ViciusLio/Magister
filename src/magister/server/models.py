"""Typed request and response bodies of the v1 API."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

# Stripped before the length check, so "   " is refused instead of being recorded as "".
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

_HEX64 = r"^[0-9a-f]{64}$"
_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,199}$"
UPLOAD_ID = r"^up-[A-Za-z0-9_-]{20,40}$"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ----------------------------------------------------------------------------- requests
class LoginIn(_In):
    token: str = Field(min_length=1, max_length=512)


class StartRunIn(_In):
    line: str = Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")
    # Required for a line with a real model (ADR 0010): the run is billed. Strict: only the
    # JSON value true confirms (not 1, 1.0 or "true").
    confirm_live: StrictBool | None = None
    # ADR 0026: files sent before to POST /uploads, by their single-use upload ids.
    uploads: list[Annotated[str, StringConstraints(pattern=UPLOAD_ID)]] | None = Field(
        default=None, max_length=3
    )
    # ADR 0026, decision 3: needed, besides confirm_live, to send uploaded files to a real
    # model. Strict: only the JSON value true confirms.
    confirm_live_inputs: StrictBool | None = None


class DecisionIn(_In):
    decision: Literal["approve", "reject", "edit"]
    note: str = Field(default="", max_length=4000)
    # The hashes the page computed over the exact artifact text it displayed.
    seen_sha256: dict[str, str] = Field(min_length=1, max_length=100)
    # ADR 0009: hashes of other artifacts the page displayed in full (what the side-effect
    # steps after the gate will read, and context). Optional; checked and recorded if given.
    seen_context_sha256: dict[str, str] | None = Field(default=None, max_length=200)
    # Ids the page listed without showing their content (too large): recorded as not seen.
    unseen_context: list[str] | None = Field(default=None, max_length=200)
    # ADR 0027: the hashes of every returned attempt and verdict the page showed; required
    # when the gate carries an automatic evaluation. `unopened`: those never opened.
    seen_evaluation_sha256: dict[str, str] | None = Field(default=None, max_length=400)
    unopened: list[str] | None = Field(default=None, max_length=400)
    # ADR 0025: at an end gate with a closure, the artifacts the person opened; the others are
    # recorded as `unopened`. Omitted: none is known to be opened.
    opened: list[str] | None = Field(default=None, max_length=300)
    # ADR 0031: the `write_sha256` of each file the page showed. Required to approve at a gate
    # that leads to a connector write.
    seen_writes_sha256: dict[str, str] | None = Field(default=None, max_length=10)
    # Edits: the replacement of each artifact as JSON text, parsed by the server.
    replacements: dict[str, str] | None = Field(default=None, max_length=100)


class AndonIn(_In):
    reason: Reason
    confirm: Literal[True]


class ReleaseIn(AndonIn):
    extra_budget_usd: float | None = Field(default=None, gt=0, le=1_000_000, allow_inf_nan=False)


# ---------------------------------------------------------------------------- responses
class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorOut(BaseModel):
    error: ErrorBody


class PrincipalOut(BaseModel):
    id: str
    kind: str
    role: str | None


class SessionOut(BaseModel):
    principal: PrincipalOut
    permissions: list[str]
    auth: Literal["session", "bearer"]
    csrf_token: str | None = None
    run_state_persisted: bool = False  # live runs survive a restart (ADR 0013)


class StationOut(BaseModel):
    id: str
    kind: str
    handler: str | None
    inputs: list[str]
    side_effect: str
    reviews: list[str]
    on_reject: str | None
    max_retries: int | None


class LineOut(BaseModel):
    name: str
    title: str
    description: str
    # ADR 0008: `simulated` is true only for a full rehearsal (model and people simulated). In
    # the Control Room the people are real, so it is false for every hosted line.
    simulated: bool
    model_simulated: bool
    people_simulated: bool
    # Live lines (ADR 0010): the provider and model the server config chose. Never a key.
    model_provider: str | None
    model_name: str | None
    line_name: str
    version: str
    fingerprint: str
    budget_usd: float | None
    separation_of_duties: bool
    stations: list[StationOut]
    run_inputs: RunInputsOut | None = None  # ADR 0026: the line takes uploaded files


class RunInputsOut(BaseModel):
    """What a line accepts as run inputs (ADR 0026): its limits and the formats this server
    can read (the binary ones need the documents extra)."""

    min_files: int
    max_files: int
    max_input_bytes: int
    max_extracted_bytes: int
    max_pdf_pages: int
    max_sheets: int
    max_cells: int
    formats: list[str]
    hidden_content: str
    # Live line: the server sends uploaded files to the real model (accept_live_inputs).
    live_inputs_accepted: bool


class UploadOut(BaseModel):
    """An uploaded file, read and checked; start a run with its id (single use)."""

    upload_id: str
    name: str
    size: int
    format: str
    media_type: str
    raw_sha256: str
    text_sha256: str
    text_bytes: int
    pages: int | None = None
    sheets: int | None = None
    cells: int | None = None
    flags: list[str]
    expires_in_s: int


class AndonOut(BaseModel):
    reason: str
    by: str
    automatic: bool


class GateSummary(BaseModel):
    request_id: str
    gate_id: str
    artifact_ids: list[str]


class RunSummary(BaseModel):
    id: str
    line: str
    line_title: str
    live: bool  # False: only the persisted audit chain is left (earlier process)
    status: str
    simulated: bool  # full rehearsal: model and people simulated (ADR 0008)
    model_simulated: bool
    people_simulated: bool
    # False: read from the legacy flag (a full rehearsal, or a chain written before ADR 0008)
    provenance_declared: bool
    model_provider: str | None  # a real model's provider (live runs), else None
    model_name: str | None
    triggered_by: str
    started_at: str | None
    cost_usd: float
    budget_usd: float | None
    andon: AndonOut | None
    pending_gate: GateSummary | None
    end_reason: str | None
    # Started on a server in demo mode: a demonstration, never evidence (ADR 0020)
    demo: bool = False
    # Gate decisions a demo server took for a simulated person (ADR 0020)
    simulated_decisions: int = 0
    # A notification about this run could not be delivered (ADR 0029): the people a gate
    # waits for may not have been told.
    notification_failed: bool = False


class CostRow(BaseModel):
    station: str
    model: str
    calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float


class RecordOut(BaseModel):
    seq: int
    ts: str
    type: str
    actor: str
    simulated: bool
    data: dict[str, Any]


class WriteStatusOut(BaseModel):
    """What the run's chain says about the file it saves through a connector (ADR 0031)."""

    state: Literal["writing", "saved", "failed", "unknown", "unresolved"]
    station: str
    connector: str
    label: str | None  # the host's name for the destination; the path is never shown
    name: str | None
    content_sha256: str | None
    bytes: int | None
    code: str | None
    outcome: str | None


class RunDetail(RunSummary):
    costs: list[CostRow]
    write: WriteStatusOut | None = None  # None: this run attempted no connector write
    timeline: list[RecordOut]  # one page, oldest first
    timeline_total: int  # records matching the filter
    timeline_offset: int
    timeline_next: int | None  # offset of the next page, if any


class ArtifactOut(BaseModel):
    id: str
    station_id: str
    station_kind: str
    name: str
    version: int
    status: str
    produced_by: str
    ai_generated: bool
    advisory: bool
    edited_by: str | None
    decided_by: str | None
    derived_from: list[str]
    content_sha256: str
    intact: bool
    # Current and approved or released: a decision may bind it (seen_context_sha256). A
    # superseded or rejected parent is shown for context only (ADR 0009).
    bindable: bool
    # Canonical JSON text exactly as hashed; None for context artifacts not shown in full.
    content: str | None
    # ADR 0026: the document a person supplied, as the intake station released it. A decision
    # must list it as seen (shown in full) or unseen ("not read in full").
    run_input: bool = False


class SideEffectOut(BaseModel):
    """A `write`/`external` station after the gate, before the next one (ADR 0009)."""

    station_id: str
    side_effect: str
    reads: list[str]  # artifact ids it will read, as they exist now
    pending: list[str]  # input stations that run after the approval: nobody has seen them


class InitialOut(BaseModel):
    """The run's initial data, which every station can read (ADR 0009)."""

    sha256: str  # SHA-256 of the canonical JSON, as in run.started `initial_sha256`
    content: str | None  # None when larger than the limit (then not bound)


class EvaluationAttemptOut(BaseModel):
    """One attempt of an automatic evaluation loop (ADR 0027): the station's artifacts, the
    check's verdict (advisory: it approves nothing) and a diff against the attempt before."""

    auto_attempt: int
    outcome: str  # pass | fail | error
    failing: list[str]
    under_review: bool  # the last attempt: the artifacts under review above
    artifacts: list[ArtifactOut]
    verdict: ArtifactOut
    diff: str | None  # unified diff of each artifact against the attempt before; None first


class EvaluationOut(BaseModel):
    station: str
    ended: str | None  # passed | exhausted | no_improvement | evaluator_error | too_large_to_retry
    attempts: list[EvaluationAttemptOut]
    items_removed: int | None = None  # findings the loop removed (from `items`)


class GateWriteOut(BaseModel):
    """A file this gate's approval would save (ADR 0031): the exact text, and the object whose
    canonical JSON has the hash `write_sha256`. With a `code` it cannot be prepared: an
    approval is refused, an edit or a rejection is not."""

    station: str
    connector: str
    label: str | None
    code: str | None = None
    write: dict[str, str | int] | None = None
    write_sha256: str | None = None
    content: str | None = None


class GateDetail(BaseModel):
    run_id: str
    line: str
    line_title: str
    triggered_by: str
    request_id: str
    gate_id: str
    reviews: list[str]
    on_reject: str | None
    artifacts: list[ArtifactOut]
    context: list[ArtifactOut]
    side_effects: list[SideEffectOut]
    acts_on: list[ArtifactOut]  # read by side_effects, not under review; full content if small
    # ADR 0025: the orchestration messages under review at an end gate (shown collapsed; the
    # ones the person opens are sent back as `opened`)
    closure: list[str] = []
    initial: InitialOut  # every station, the side effects included, can read it
    # ADR 0027: every attempt and verdict of the reviewed stations' automatic evaluation, and
    # the hashes a decision must bind (`seen_evaluation_sha256`). Empty without `evaluate`.
    evaluation: list[EvaluationOut] = Field(default_factory=list)
    evaluation_sha256: dict[str, str] = Field(default_factory=dict)
    writes: list[GateWriteOut] = Field(default_factory=list)  # ADR 0031


class GateQueueItem(BaseModel):
    run_id: str
    line: str
    line_title: str
    triggered_by: str
    request_id: str
    gate_id: str
    artifacts: int
    simulated: bool
    model_simulated: bool
    people_simulated: bool
    demo: bool = False
    notification_failed: bool = False  # ADR 0029: the people may not have been told


class VerifyOut(BaseModel):
    run_id: str
    ok: bool
    records: int
    head: str | None
    error: str | None
    anchored: bool  # compared with the head held in memory by this process
    sealed: bool
    keyed: bool


class VerifyPage(BaseModel):
    items: list[VerifyOut]
    total: int
    next_offset: int | None


class AndonStateOut(BaseModel):
    global_andon: AndonOut | None
    runs: list[RunSummary]
    control_chain: str | None  # the engine's chain for global Andon events and refusals


class ProviderOut(BaseModel):
    """A configured model provider (ADR 0010). Names and booleans only: no key, no key
    variable, no URL."""

    provider: str
    model: str | None
    key_present: bool


class HealthOut(BaseModel):
    status: Literal["ok"]


SHA256_PATTERN = _HEX64
ID_PATTERN = _ID

"""Orchestrated lines (ADR 0025): the data a master and its workers exchange, and the checks the
engine makes on it. The engine runs the rounds (`magister.orchestrator`); this module holds what
is pure: the state of an orchestration, the views handlers get, plan and result validation, the
bundle's references and the `derived_from` closure the end gate shows.

A master returns, each round, either a plan::

    {"plan": [{"kind": "coder", "instructions": "...", "attach": ["<artifact id>"],
               "reply_to": "t3"}]}           # reply_to: optional, answers a worker's question

or its final bundle, whose payloads reference worker artifacts by id and hash (`ref`)::

    {"done": {"bundle": {"patch": ref(result_id, sha256), ...}}}

A worker returns a structured result: ``{"status": "done" | "question", "summary": "...", ...}``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from .artifacts import CONSUMABLE, Artifact, ArtifactStore
from .audit import canonical_json
from .errors import MagisterError
from .line import AI_KINDS, OrchestrationDef, PlanGate, StationDef, StationKind

__all__ = [
    "MESSAGE_SUFFIX",
    "ORCHESTRATION_STATE_LIMIT",
    "SUMMARY_LIMIT",
    "MasterView",
    "OrchestrationState",
    "PlanRefused",
    "TaskState",
    "TaskView",
    "WorkerResultInvalid",
    "bundle_refs",
    "check_plan",
    "check_result",
    "closure",
    "master_of",
    "message_station",
    "ref",
]

MESSAGE_SUFFIX = ":orch"  # station id of an orchestration's messages: `<master>:orch`
SUMMARY_LIMIT = 1_000  # a result's `summary` (characters), section 3
ORCHESTRATION_STATE_LIMIT = 256 * 1024  # the orchestration's part of the saved state, section 6
RESULT_STATUSES = ("done", "question")
_TASK_FIELDS = frozenset({"kind", "instructions", "attach", "reply_to"})


class PlanRefused(MagisterError):
    """A plan beyond the bounds (ADR 0025, section 4): refused, never trimmed."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class WorkerResultInvalid(MagisterError):
    """A worker's message breaks the envelope or its byte bound: a worker failure."""


def message_station(master_id: str) -> str:
    return f"{master_id}{MESSAGE_SUFFIX}"


def master_of(station_id: str) -> str | None:
    """The master whose messages live under `station_id`, or None for a line station."""
    if station_id.endswith(MESSAGE_SUFFIX):
        return station_id[: -len(MESSAGE_SUFFIX)]
    return None


def ref(artifact_id: str, sha256: str) -> dict[str, str]:
    """A reference from a bundle to a worker artifact, by id and content hash (section 5)."""
    return {"artifact": artifact_id, "sha256": sha256}


def nbytes(value: Any) -> int:
    """Size of a value as canonical JSON, the measure of every byte bound."""
    return len(canonical_json(value))


# ------------------------------------------------------------------------------ state
@dataclass
class TaskState:
    id: str  # t1, t2, ... within one orchestration
    kind: str
    round: int
    instructions: str
    attach: list[str] = field(default_factory=list)
    reply_to: str | None = None
    plan: str | None = None  # the approved plan artifact that dispatched it (its wave)
    message: str | None = None  # the task's artifact id, once dispatched
    # planned | finished | question | failed | cancelled | not_started
    status: str = "planned"
    result: str | None = None  # the result (or question) artifact id
    executions: int = 0
    error_type: str | None = None


@dataclass
class OrchestrationState:
    """Where an orchestration is (saved with the run's state, ADR 0013). Message contents are
    never here: they are artifacts, referenced by id."""

    station: str
    # plan | plan_gate | wave | supervise | results_gate | next_round | done
    phase: str = "plan"
    round: int = 1
    attempt: int = 1  # plans submitted in this round, the current one included
    final: bool = False  # rounds ran out: the master must now return its bundle
    started: int = 1  # orchestrations of this station in the run (an end-gate send-back)
    inputs: list[str] = field(default_factory=list)  # the master's consumed inputs
    tasks: list[TaskState] = field(default_factory=list)
    plan: str | None = None  # the current round's plan artifact
    last_wave: str | None = None  # the plan whose wave ran last (its results shown in full)
    verdicts: dict[str, str | None] = field(default_factory=dict)  # round -> verdict or None
    messages: list[str] = field(default_factory=list)  # every message artifact, in order
    feedback: list[str] = field(default_factory=list)  # notes of internal gate rejections
    first_kinds: list[str] | None = None  # plan_gate first_round: kinds of the first plan
    approvers: list[str] = field(default_factory=list)  # kept across send-backs
    executing: list[str] = field(default_factory=list)  # task ids of the wave in flight
    shares_usd: dict[str, float] = field(default_factory=dict)
    bundle: list[str] = field(default_factory=list)

    def round_tasks(self, rnd: int | None = None) -> list[TaskState]:
        r = self.round if rnd is None else rnd
        return [t for t in self.tasks if t.round == r]

    def task(self, task_id: str) -> TaskState:
        for t in self.tasks:
            if t.id == task_id:
                return t
        raise KeyError(task_id)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> OrchestrationState:
        raw = dict(data)
        tasks = [TaskState(**dict(t)) for t in raw.pop("tasks")]
        state = cls(**raw, tasks=tasks)
        state.verdicts = {str(k): v for k, v in state.verdicts.items()}
        return state


# ------------------------------------------------------------------------------ views
@dataclass(frozen=True)
class TaskView:
    """What a worker (or the supervisor) gets in `ctx.task`: its task and nothing else."""

    id: str
    kind: str
    round: int
    instructions: str
    attach: tuple[str, ...]
    reply_to: str | None = None


@dataclass(frozen=True)
class MasterView:
    """What the master sees in `ctx.orchestration` (section 3): the engine's digest of earlier
    tasks, the full results of the last wave only, the supervisor's verdicts, the notes of
    rejected plans, and what the bounds still allow. Worker text is untrusted data: a tool
    master reads structured fields only. A result a person rejected at a results gate has
    the status `rejected` and no summary, result, hash or payload."""

    round: int
    attempt: int
    final: bool
    max_rounds: int
    tasks_left: int
    kinds_left: Mapping[str, int]
    max_workers: int
    digest: tuple[Mapping[str, Any], ...]
    last_wave: tuple[Mapping[str, Any], ...]
    verdicts: Mapping[str, Any]
    feedback: tuple[str, ...]
    open_questions: tuple[str, ...]
    readable: tuple[str, ...]  # the artifact ids a task may attach


# ------------------------------------------------------------------------- validation
def kinds_used(state: OrchestrationState) -> dict[str, int]:
    used: dict[str, int] = {}
    for t in state.tasks:
        used[t.kind] = used.get(t.kind, 0) + 1
    return used


def check_plan(
    orch: OrchestrationDef,
    state: OrchestrationState,
    plan: object,
    *,
    readable: Iterable[str],
    artifacts: ArtifactStore,
) -> list[dict[str, Any]]:
    """The plan's tasks, normalised, or PlanRefused: every bound of section 4, checked on the
    master's plan and again on a person's edit of it (section 5)."""
    if state.final:
        raise PlanRefused("rounds_exhausted", f"max_rounds ({orch.max_rounds}) reached")
    if not isinstance(plan, list) or not plan:
        raise PlanRefused("invalid_plan", "a plan is a non-empty list of tasks")
    if len(plan) > orch.max_workers:
        raise PlanRefused(
            "too_many_workers", f"{len(plan)} tasks in one wave, max_workers is {orch.max_workers}"
        )
    used_total = len(state.tasks)
    if used_total + len(plan) > orch.max_tasks:
        raise PlanRefused(
            "too_many_tasks",
            f"{used_total} tasks so far + {len(plan)} planned, max_tasks is {orch.max_tasks}",
        )
    allowed = set(readable)
    used = kinds_used(state)
    replied = {t.reply_to for t in state.tasks if t.reply_to}
    questions = {t.id for t in state.tasks if t.status == "question"}
    out: list[dict[str, Any]] = []
    for n, task in enumerate(plan, 1):
        if not isinstance(task, Mapping) or not set(task) <= _TASK_FIELDS or "kind" not in task:
            raise PlanRefused("invalid_task", f"task {n} must have kind, instructions, attach")
        kind = task["kind"]
        if not isinstance(kind, str):
            raise PlanRefused("invalid_task", f"task {n}: kind must be text")
        if kind == orch.supervisor:
            raise PlanRefused("supervisor_dispatched", f"task {n} names the supervisor '{kind}'")
        if orch.kind(kind) is None:
            raise PlanRefused("unknown_kind", f"task {n} names unknown kind '{kind[:40]}'")
        if (
            orch.plan_gate is PlanGate.FIRST_ROUND
            and state.first_kinds is not None
            and kind not in state.first_kinds
        ):
            raise PlanRefused(
                "new_kind_after_first_round",
                f"task {n}: '{kind}' was not in the first approved plan (plan_gate first_round)",
            )
        used[kind] = used.get(kind, 0) + 1
        if used[kind] > orch.effective_cap(kind):
            raise PlanRefused(
                "kind_cap", f"kind '{kind}' over its cap of {orch.effective_cap(kind)} tasks"
            )
        instructions = task.get("instructions", "")
        if not isinstance(instructions, str):
            raise PlanRefused("invalid_task", f"task {n}: instructions must be text")
        if len(instructions.encode("utf-8", "replace")) > orch.max_task_bytes:
            raise PlanRefused(
                "task_too_large",
                f"task {n}: instructions over max_task_bytes {orch.max_task_bytes}",
            )
        attach = task.get("attach", [])
        if not isinstance(attach, list) or not all(isinstance(a, str) for a in attach):
            raise PlanRefused("invalid_task", f"task {n}: attach must be a list of artifact ids")
        reply_to = task.get("reply_to")
        if reply_to is not None:
            if not isinstance(reply_to, str) or reply_to not in questions:
                raise PlanRefused("invalid_reply", f"task {n} replies to no open question")
            if reply_to in replied:
                raise PlanRefused("invalid_reply", f"task {n}: '{reply_to}' was already answered")
            replied.add(reply_to)
            asked = state.task(reply_to).result
            if asked is not None and asked not in attach:
                attach = [*attach, asked]  # the question goes with its reply
        attach = list(dict.fromkeys(attach))
        size = 0
        for aid in attach:
            if aid not in allowed:
                raise PlanRefused(
                    "unreadable_attachment",
                    f"task {n} attaches '{aid[:80]}', not readable by the master",
                )
            a = artifacts.get(aid)
            if not a.intact() or a.status not in CONSUMABLE:
                raise PlanRefused("unreadable_attachment", f"task {n} attaches {aid}, not readable")
            size += len(a._json.encode("utf-8"))
        if size > orch.max_attachment_bytes:
            raise PlanRefused(
                "attachments_too_large",
                f"task {n}: attachments of {size} bytes, max_attachment_bytes is "
                f"{orch.max_attachment_bytes}",
            )
        out.append(
            {"kind": kind, "instructions": instructions, "attach": attach, "reply_to": reply_to}
        )
    return out


def check_result(
    payload: object, max_result_bytes: int, *, verdict: bool = False
) -> dict[str, Any]:
    """The envelope of a worker's message (section 3, injection contract): a mapping with
    `status` (done or question; a verdict is always done) and a `summary` of at most 1,000
    characters, the whole at most `max_result_bytes`. Too large is a failure, never cut. The
    kind's own fields are validated by its handler against its schema."""
    if not isinstance(payload, Mapping):
        raise WorkerResultInvalid("a worker's result must be a mapping")
    status = payload.get("status")
    allowed = ("done",) if verdict else RESULT_STATUSES
    if status not in allowed:
        raise WorkerResultInvalid(f"a worker's result needs status {' or '.join(allowed)}")
    summary = payload.get("summary")
    if not isinstance(summary, str) or len(summary) > SUMMARY_LIMIT:
        raise WorkerResultInvalid(
            f"a worker's result needs a summary of at most {SUMMARY_LIMIT} characters"
        )
    data = dict(payload)
    try:
        size = nbytes(data)
    except (TypeError, ValueError) as exc:
        raise WorkerResultInvalid("a worker's result must be JSON") from exc
    if size > max_result_bytes:
        raise WorkerResultInvalid(
            f"a worker's result of {size} bytes is over max_result_bytes ({max_result_bytes})"
        )
    return data


def bundle_refs(payload: Any) -> list[tuple[str, str]]:
    """Every `ref(...)` in a bundle payload, in document order."""
    found: list[tuple[str, str]] = []

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            if (
                set(value) == {"artifact", "sha256"}
                and isinstance(value["artifact"], str)
                and isinstance(value["sha256"], str)
            ):
                found.append((value["artifact"], value["sha256"]))
                return
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(payload)
    return found


def closure(artifacts: ArtifactStore, start: Sequence[str]) -> list[str]:
    """Every orchestration message in the `derived_from` closure of `start` (section 5), in
    creation order: the whole graph is walked, every path."""
    seen: set[str] = set()
    stack = list(start)
    while stack:
        aid = stack.pop()
        if aid in seen:
            continue
        seen.add(aid)
        try:
            stack.extend(artifacts.get(aid).derived_from)
        except KeyError:
            continue
    order = {a.id: i for i, a in enumerate(artifacts.all())}
    return sorted(
        (a for a in seen if a in order and master_of(artifacts.get(a).station_id) is not None),
        key=order.__getitem__,
    )


def kind_station(master: StationDef, kind: str) -> StationDef:
    """A worker kind as a station definition, for `ctx.station` (it has no position)."""
    orch = master.orchestrates
    w = orch.kind(kind) if orch is not None else None
    if w is None:
        raise KeyError(kind)
    return StationDef(
        id=w.kind,
        kind=w.station_kind,
        handler=w.handler,
        side_effect=w.side_effect,
        model=w.model,
        max_tokens=w.max_tokens,
    )


def is_ai_kind(master: StationDef, kind: str) -> bool:
    orch = master.orchestrates
    w = orch.kind(kind) if orch is not None else None
    return w is not None and w.station_kind in AI_KINDS


def actor(master: str, kind: StationKind, kind_name: str, task: str) -> str:
    """A worker's principal: the station, the kind, the task (section 3)."""
    prefix = "tool" if kind is StationKind.TOOL else "agent"
    return f"{prefix}:{master}/{kind_name}/{task}"


def payload_size(artifact: Artifact) -> int:
    return len(artifact._json.encode("utf-8"))

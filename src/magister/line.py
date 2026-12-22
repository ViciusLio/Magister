"""Declarative production lines (YAML) with load-time safety checks."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .audit import sha256_hex
from .documents.limits import RunInputs
from .errors import LineDefinitionError
from .prompt_spec import (
    PromptDef,
    check_line,
    check_station,
    describe_line_errors,
    inline_prompt_files,
)
from .save_spec import SaveDef, check_save_line, check_save_station


class StationKind(str, Enum):
    AGENT = "agent"
    TOOL = "tool"
    INSPECTOR = "inspector"
    GATE = "gate"


AI_KINDS = frozenset({StationKind.AGENT, StationKind.INSPECTOR})


class SideEffect(str, Enum):
    READ = "read"
    WRITE = "write"
    EXTERNAL = "external"


# A model reference (ADR 0023): a tier name mapped in the models config (`small`), or
# `provider/model` naming a configured provider and one of its models (`groq/llama-3.1-8b`).
# Only the syntax is checked here: the line knows no models config. Whether the name exists is
# checked when a live host binds the line to its models config, before any run starts.
MODEL_REF_PATTERN = r"^[a-z][a-z0-9_-]{0,31}(/[\x21-\x7e]{1,200})?$"
MAX_TOKENS_LIMIT = 200_000  # same bound as `max_tokens` in the models config
_MODEL_FIELDS = ("model", "max_tokens")
# Fields left out of the fingerprint when unset, so lines written before them keep their
# `line_sha256` and every recorded chain keeps verifying (ADR 0023, ADR 0016).
_OPTIONAL_FIELDS = (
    *_MODEL_FIELDS,
    "parallel",
    "max_parallel",
    "orchestrates",
    "run_inputs",
    "prompt",
    "evaluate",
    "save",
)
PARALLEL_GROUP_PATTERN = r"^[a-z][a-z0-9_]{0,39}$"
STATION_ID_PATTERN = r"^[a-z][a-z0-9_]*$"

# ADR 0025, rule 1 and question 15: engine limits of an orchestration.
MAX_WORKERS_LIMIT = 8
MAX_ROUNDS_LIMIT = 6
MAX_TASKS_LIMIT = 24
MAX_PLAN_ATTEMPTS_LIMIT = 3
MAX_MESSAGE_BYTES_LIMIT = 200_000


class PlanGate(str, Enum):
    EVERY_ROUND = "every_round"
    FIRST_ROUND = "first_round"


class WorkerFailure(str, Enum):
    FAIL_RUN = "fail_run"
    REPORT_TO_MASTER = "report_to_master"


class WorkerKindDef(BaseModel):
    """A declared worker kind of an orchestration (ADR 0025, section 1): like a station without
    a position. AI kinds choose a model like an AI station (ADR 0023)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = Field(pattern=STATION_ID_PATTERN, max_length=40)
    station_kind: StationKind
    handler: str = Field(min_length=1)
    side_effect: SideEffect = SideEffect.READ
    model: str | None = Field(default=None, pattern=MODEL_REF_PATTERN)
    max_tokens: int | None = Field(default=None, ge=1, le=MAX_TOKENS_LIMIT)
    # The kind's own cap; its effective cap is min(this, the orchestration's max_tasks).
    max_tasks: int | None = Field(default=None, ge=1, le=MAX_TASKS_LIMIT)
    # Rule 8: refused at start when the named kinds resolve to the same model (or provider).
    different_model_from: tuple[str, ...] = ()
    different_provider_from: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> WorkerKindDef:
        if self.station_kind is StationKind.GATE:
            raise ValueError(f"worker kind '{self.kind}' cannot be a gate")
        if self.station_kind is StationKind.TOOL and "side_effect" not in self.model_fields_set:
            raise ValueError(f"tool worker kind '{self.kind}' must declare its side_effect")
        if self.side_effect is not SideEffect.READ:
            # Rule 4: anything that writes or calls out happens after the end gate.
            raise ValueError(
                f"worker kind '{self.kind}' must have side_effect read: writes and external "
                "calls belong to stations after the end gate"
            )
        if self.station_kind not in AI_KINDS and (
            self.model is not None or self.max_tokens is not None
        ):
            raise ValueError(f"only AI worker kinds can choose a model ('{self.kind}')")
        return self


class OrchestrationDef(BaseModel):
    """The `orchestrates:` block of a master station (ADR 0025, section 2). Every bound is
    required: there is no unbounded orchestration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_workers: int = Field(ge=1, le=MAX_WORKERS_LIMIT)
    max_rounds: int = Field(ge=1, le=MAX_ROUNDS_LIMIT)
    max_tasks: int = Field(ge=1, le=MAX_TASKS_LIMIT)
    max_plan_attempts: int = Field(ge=1, le=MAX_PLAN_ATTEMPTS_LIMIT)
    max_task_bytes: int = Field(ge=1, le=MAX_MESSAGE_BYTES_LIMIT)
    max_attachment_bytes: int = Field(ge=1, le=MAX_MESSAGE_BYTES_LIMIT)
    max_result_bytes: int = Field(ge=1, le=MAX_MESSAGE_BYTES_LIMIT)
    # The master's inputs and the run's initial data together, as canonical JSON: a per-run
    # input bound, so the master's largest request is known before the run (ADR 0025,
    # section 4). Optional for a tool master (it calls no model); a larger input fails the run.
    max_input_bytes: int | None = Field(default=None, ge=1, le=MAX_MESSAGE_BYTES_LIMIT)
    plan_gate: PlanGate = PlanGate.EVERY_ROUND
    results_gate: bool = False
    on_worker_failure: WorkerFailure = WorkerFailure.FAIL_RUN
    supervisor: str | None = None
    distinct_approvers: bool = False
    workers: tuple[WorkerKindDef, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> OrchestrationDef:
        names = [w.kind for w in self.workers]
        if len(set(names)) != len(names):
            raise ValueError("worker kind names must be unique")
        if self.supervisor is not None:
            sup = self.kind(self.supervisor)
            if sup is None:
                raise ValueError(f"supervisor '{self.supervisor}' is not a declared worker kind")
            if sup.station_kind is not StationKind.INSPECTOR:
                raise ValueError(f"supervisor kind '{self.supervisor}' must be an inspector")
        if not self.dispatchable():
            raise ValueError(
                "an orchestration needs at least one worker kind besides the supervisor"
            )
        for w in self.workers:
            for other in (*w.different_model_from, *w.different_provider_from):
                apart = self.kind(other)
                if other == w.kind or apart is None:
                    raise ValueError(
                        f"worker kind '{w.kind}' must be kept apart from another declared kind, "
                        f"not '{other}'"
                    )
                if apart.station_kind not in AI_KINDS or w.station_kind not in AI_KINDS:
                    raise ValueError(
                        f"different_model_from / different_provider_from need AI kinds "
                        f"('{w.kind}', '{other}')"
                    )
        return self

    def kind(self, name: str) -> WorkerKindDef | None:
        return next((w for w in self.workers if w.kind == name), None)

    def dispatchable(self) -> list[WorkerKindDef]:
        """The kinds a plan may name: every kind but the supervisor (section 1)."""
        return [w for w in self.workers if w.kind != self.supervisor]

    def effective_cap(self, name: str) -> int:
        """Rule 5: min(kind max_tasks, total max_tasks)."""
        w = self.kind(name)
        own = w.max_tasks if w is not None and w.max_tasks is not None else self.max_tasks
        return min(own, self.max_tasks)


# ADR 0027: engine limits of an automatic evaluation.
MAX_AUTO_RETRIES_LIMIT = 3
MAX_ATTEMPT_BYTES_LIMIT = 200_000  # bytes of canonical JSON, a bound of its own (not tokens)
EVALUATION_SUFFIX = ":eval"  # station id of an evaluation artifact: `<station>:eval`


class EvaluateDef(BaseModel):
    """The `evaluate:` block of an AI station (ADR 0027): before its gate, the engine checks
    each attempt and may run the station again with the check's notes, within these bounds.
    Phase 1: a deterministic `check` (a registered handler, no model). The AI judge is phase 2:
    a `judge` key is refused until it exists."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_auto_retries: int = Field(ge=1, le=MAX_AUTO_RETRIES_LIMIT)
    max_attempt_bytes: int = Field(ge=1, le=MAX_ATTEMPT_BYTES_LIMIT)
    check: str = Field(min_length=1)
    # Optional `<artifact name>.<key>` of a list in the station's output (the dd reviewers:
    # `review.findings`): a retry with fewer items is flagged (`items_removed`, decision 4).
    items: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")


class StationDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: StationKind
    handler: str | None = None
    inputs: tuple[str, ...] = ()
    side_effect: SideEffect = SideEffect.READ
    reviews: tuple[str, ...] = ()  # gates only
    on_reject: str = "end"  # gates only: "end" or the id of the station to retry from
    max_retries: int = Field(default=2, ge=0)  # gates only
    # AI stations only (ADR 0023): which model and how many output tokens. None: the line's
    # default, then whatever the host chose (the CLI provider, the server's live binding).
    model: str | None = Field(default=None, pattern=MODEL_REF_PATTERN)
    max_tokens: int | None = Field(default=None, ge=1, le=MAX_TOKENS_LIMIT)
    # ADR 0016: consecutive stations naming the same group run at the same time, in one run.
    parallel: str | None = Field(default=None, pattern=PARALLEL_GROUP_PATTERN)
    # ADR 0025: this station is the master of an orchestration of worker agents.
    orchestrates: OrchestrationDef | None = None
    # ADR 0028: instructions, data and answer schema of a `builtin.prompt_agent` station.
    # Left out of the fingerprint when unset.
    prompt: PromptDef | None = None

    # ADR 0027: an automatic evaluator before this station's gate.
    evaluate: EvaluateDef | None = None
    # ADR 0031: what a `builtin.save` station writes, and through which of the host's
    # connectors. Left out of the fingerprint when unset.
    save: SaveDef | None = None

    @model_validator(mode="after")
    def _check_kind(self) -> StationDef:
        if self.evaluate is not None and self.orchestrates is not None:
            # ADR 0027, decision 8: not in this version.
            raise ValueError(f"a master cannot be evaluated ('{self.id}')")
        if self.evaluate is not None and self.kind not in AI_KINDS:
            # ADR 0027, rule 1: a tool is deterministic; its own code can check itself.
            raise ValueError(f"only AI stations (agent, inspector) can be evaluated ('{self.id}')")
        if self.orchestrates is not None:
            if self.kind is not StationKind.TOOL:
                # ADR 0025, question 11: a deterministic tool master first; an AI master is
                # phase 2b, with its own bounds (the use case's tighter settings).
                raise ValueError(
                    f"station '{self.id}' orchestrates workers: the master must be a tool "
                    "(an AI master is not supported yet)"
                )
            if self.side_effect is not SideEffect.READ:
                raise ValueError(f"master '{self.id}' must have side_effect read")
            if self.parallel is not None:
                raise ValueError(f"master '{self.id}' cannot be in a parallel group")
            o = self.orchestrates
            if o.plan_gate is PlanGate.FIRST_ROUND and not (
                self.kind is StationKind.TOOL or o.results_gate
            ):  # rule 6 (always true for a tool master; kept for the AI master of phase 2b)
                raise ValueError(
                    f"master '{self.id}': plan_gate first_round needs a tool master or "
                    "results_gate: true"
                )
        if self.parallel is not None:
            # ADR 0016 rules 2 and 4: gates stay sequential barriers, and a member never leaves
            # a half-done effect on the world when a sibling fails.
            if self.kind is StationKind.GATE:
                raise ValueError(f"gate '{self.id}' cannot be in a parallel group")
            if self.side_effect is not SideEffect.READ:
                raise ValueError(
                    f"station '{self.id}' ({self.side_effect.value}) cannot be in a parallel "
                    "group: only stations with side_effect read can run in parallel"
                )
        if self.kind not in AI_KINDS and (self.model is not None or self.max_tokens is not None):
            raise ValueError(
                f"only AI stations (agent, inspector) can choose a model ('{self.id}')"
            )
        if self.kind is StationKind.GATE:
            if self.handler or self.inputs:
                raise ValueError(f"gate '{self.id}' cannot have a handler or inputs")
            if not self.reviews:
                raise ValueError(f"gate '{self.id}' must review at least one station")
            if self.side_effect is not SideEffect.READ:
                raise ValueError(f"gate '{self.id}' cannot have side effects")
        else:
            if not self.handler:
                raise ValueError(f"station '{self.id}' needs a handler")
            if self.kind is StationKind.TOOL and "side_effect" not in self.model_fields_set:
                raise ValueError(f"tool '{self.id}' must declare its side_effect explicitly")
            if self.kind in AI_KINDS and self.side_effect is not SideEffect.READ:
                raise ValueError(
                    f"AI station '{self.id}' cannot have side effects; "
                    "route its output through a gate to a tool instead"
                )
            if self.reviews:
                raise ValueError(f"only gates can review ('{self.id}')")
        check_station(self)
        check_save_station(self)
        return self


class LineDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str | int = 1
    separation_of_duties: bool = True
    budget_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # Defaults for the AI stations that do not choose (ADR 0023).
    model: str | None = Field(default=None, pattern=MODEL_REF_PATTERN)
    max_tokens: int | None = Field(default=None, ge=1, le=MAX_TOKENS_LIMIT)
    # ADR 0016, rule 7: how many members of a parallel group run at once (unset: the
    # engine's setting, 4 by default). Left out of the fingerprint when unset.
    max_parallel: int | None = Field(default=None, ge=1, le=64)
    # ADR 0026: files the person who starts a run may supply, and their limits. Left out of
    # the fingerprint when unset.
    run_inputs: RunInputs | None = None
    stations: tuple[StationDef, ...] = Field(min_length=1)

    # ------------------------------------------------------------------ lookup
    def index_of(self, station_id: str) -> int:
        for i, s in enumerate(self.stations):
            if s.id == station_id:
                return i
        raise KeyError(station_id)

    def station(self, station_id: str) -> StationDef:
        return self.stations[self.index_of(station_id)]

    def station_model(self, station_id: str) -> tuple[str | None, int | None]:
        """The model reference and max output tokens an AI station asks for (ADR 0023):
        the station's own, else the line's default. (None, None): the host's choice, as
        before per-station models existed."""
        st = self.station(station_id)
        if st.kind not in AI_KINDS:
            return None, None
        model = st.model if st.model is not None else self.model
        max_tokens = st.max_tokens if st.max_tokens is not None else self.max_tokens
        return model, max_tokens

    def kind_model(self, station_id: str, kind: str) -> tuple[str | None, int | None]:
        """The model reference and max output tokens of worker kind `kind` of the master
        `station_id` (ADR 0025: routing is kind-aware), else the line's default."""
        orch = self.station(station_id).orchestrates
        w = orch.kind(kind) if orch is not None else None
        if w is None:
            raise KeyError(f"{station_id}.{kind}")
        if w.station_kind not in AI_KINDS:
            return None, None
        model = w.model if w.model is not None else self.model
        max_tokens = w.max_tokens if w.max_tokens is not None else self.max_tokens
        return model, max_tokens

    def orchestrating(self) -> list[StationDef]:
        """The master stations of the line (ADR 0025), in line order."""
        return [s for s in self.stations if s.orchestrates is not None]

    def ai_kinds(self) -> list[tuple[str, str]]:
        """(master id, kind) for every AI worker kind of the line, in line order."""
        return [
            (s.id, w.kind)
            for s in self.orchestrating()
            for w in s.orchestrates.workers  # type: ignore[union-attr]
            if w.station_kind in AI_KINDS
        ]

    def counts_as_ai(self, station_id: str) -> bool:
        """An AI station, or a master whose bundle carries what AI workers wrote (rule 2)."""
        st = self.station(station_id)
        return st.kind in AI_KINDS or st.orchestrates is not None

    def referenced_models(self) -> list[str]:
        """Every model reference the line's AI stations and worker kinds resolve to, sorted,
        no duplicates."""
        refs = {self.station_model(s.id)[0] for s in self.stations if s.kind in AI_KINDS}
        refs |= {self.kind_model(sid, kind)[0] for sid, kind in self.ai_kinds()}
        return sorted(r for r in refs if r is not None)

    def parallel_group(self, index: int) -> tuple[str, int, int] | None:
        """The parallel group (ADR 0016) of the station at `index`: its name and the indices of
        its first and last member (inclusive). None for a station that is in no group."""
        name = self.stations[index].parallel
        if name is None:
            return None
        start = index
        while start > 0 and self.stations[start - 1].parallel == name:
            start -= 1
        end = index
        while end + 1 < len(self.stations) and self.stations[end + 1].parallel == name:
            end += 1
        return name, start, end

    def parallel_groups(self) -> list[tuple[str, int, int]]:
        """Every parallel group of the line, in line order."""
        groups: list[tuple[str, int, int]] = []
        i = 0
        while i < len(self.stations):
            group = self.parallel_group(i)
            if group is None:
                i += 1
                continue
            groups.append(group)
            i = group[2] + 1
        return groups

    def reviewing_gate(self, station_id: str) -> StationDef | None:
        for s in self.stations:
            if s.kind is StationKind.GATE and station_id in s.reviews:
                return s
        return None

    # -------------------------------------------------------------- validation
    @model_validator(mode="after")
    def _check_graph(self) -> LineDef:
        ids = [s.id for s in self.stations]
        if len(set(ids)) != len(ids):
            raise ValueError("station ids must be unique")
        if self.run_inputs is not None:
            # Required (security review, item 4): without it no gate would know which
            # artifact carries the supplied documents, and none would need coverage.
            intake = self.run_inputs.intake_station
            if intake is None:
                raise ValueError("run_inputs needs intake_station, the tool that reads the files")
            if intake not in ids:
                raise ValueError(f"run_inputs.intake_station: unknown station '{intake}'")
            station = self.station(intake)
            if station.kind is not StationKind.TOOL or station.side_effect is not SideEffect.READ:
                raise ValueError(
                    f"run_inputs.intake_station '{intake}' must be a tool with side_effect: read"
                )
        index = {sid: i for i, sid in enumerate(ids)}
        kinds = {s.id: s.kind for s in self.stations}

        def earlier_non_gate(ref: str, owner: str, what: str) -> None:
            if ref not in index:
                raise ValueError(f"'{owner}' {what} unknown station '{ref}'")
            if index[ref] >= index[owner]:
                raise ValueError(f"'{owner}' {what} '{ref}', which does not run before it")
            if kinds[ref] is StationKind.GATE:
                raise ValueError(f"'{owner}' {what} gate '{ref}'")

        reviewed: dict[str, str] = {}
        for s in self.stations:
            if s.kind is StationKind.GATE:
                for r in s.reviews:
                    earlier_non_gate(r, s.id, "reviews")
                    if r in reviewed:
                        raise ValueError(f"station '{r}' is reviewed by two gates")
                    reviewed[r] = s.id
                if s.on_reject != "end":
                    earlier_non_gate(s.on_reject, s.id, "sends rejections to")
                    for between in self.stations[index[s.on_reject] : index[s.id]]:
                        if between.side_effect is not SideEffect.READ:
                            raise ValueError(
                                f"gate '{s.id}' would re-run '{between.id}' "
                                f"({between.side_effect.value}) after a rejection"
                            )
            else:
                for inp in s.inputs:
                    earlier_non_gate(inp, s.id, "reads from")

        self._check_parallel_groups(index)
        check_line(self)
        # Reviewed artifacts stay `proposed` until their gate approves them, and nothing may
        # read proposed artifacts: a reader placed before that gate could never run.
        for s in self.stations:
            for inp in s.inputs:
                gate_id = reviewed.get(inp)
                if gate_id is not None and index[gate_id] > index[s.id]:
                    raise ValueError(
                        f"'{s.id}' reads '{inp}' before gate '{gate_id}' has approved it"
                    )

        self._check_side_effects()
        check_save_line(self)
        for s in self.stations:
            if s.evaluate is not None and s.id not in reviewed:
                # ADR 0027, rule 2: the evaluator filters work on its way to a person.
                raise ValueError(
                    f"station '{s.id}' is evaluated but no gate reviews it: an automatic "
                    "evaluator never stands in for a person"
                )
        for m in self.orchestrating():
            # ADR 0025, section 5: the end gate is required, after the master.
            if self.reviewing_gate(m.id) is None:
                raise ValueError(
                    f"master '{m.id}' needs an end gate: a gate after it must review it "
                    "(ADR 0025, section 5)"
                )
        return self

    def _check_parallel_groups(self, index: dict[str, int]) -> None:
        """ADR 0016, rules 1, 3 and 5 (rules 2 and 4 are checked per station)."""
        groups = self.parallel_groups()
        names = [g[0] for g in groups]
        for name in names:
            if names.count(name) > 1:
                raise ValueError(
                    f"parallel group '{name}' is not contiguous: its members must be consecutive"
                )
        for name, start, end in groups:
            if end == start:
                raise ValueError(f"parallel group '{name}' needs at least two stations")
            members = {s.id for s in self.stations[start : end + 1]}
            for s in self.stations[start : end + 1]:
                inside = sorted(set(s.inputs) & members)
                if inside:
                    raise ValueError(
                        f"'{s.id}' reads '{inside[0]}' of its own parallel group '{name}': "
                        "members of a group run at the same time and cannot read each other"
                    )
            first = self.stations[start].id
            for g in self.stations:
                if (
                    g.kind is StationKind.GATE
                    and g.on_reject in members
                    and g.on_reject != first
                    and index[g.on_reject] > start
                ):
                    raise ValueError(
                        f"gate '{g.id}' sends rejections to '{g.on_reject}', inside parallel "
                        f"group '{name}': send them to its first member '{first}' (the whole "
                        "group runs again)"
                    )

    def _ancestors(self, station_id: str) -> set[str]:
        seen: set[str] = set()
        stack = list(self.station(station_id).inputs)
        while stack:
            sid = stack.pop()
            if sid in seen:
                continue
            seen.add(sid)
            stack.extend(self.station(sid).inputs)
        return seen

    def _check_side_effects(self) -> None:
        """No AI output may reach a write/external station without a human gate in between. A
        master counts as AI whatever its kind (ADR 0025, rule 2)."""
        for s in self.stations:
            if s.kind is StationKind.GATE or s.side_effect is SideEffect.READ:
                continue
            for anc in self._ancestors(s.id):
                if not self.counts_as_ai(anc):
                    continue
                gate = self.reviewing_gate(anc)
                if gate is None or self.index_of(gate.id) >= self.index_of(s.id):
                    raise ValueError(
                        f"station '{s.id}' ({s.side_effect.value}) depends on AI output of "
                        f"'{anc}' that no earlier gate reviews"
                    )

    def fingerprint(self) -> str:
        """Hash of the whole definition; the engine re-checks it while a run is live.

        The per-station model fields (ADR 0023) and the parallel group (ADR 0016) count when
        set, so choosing another model or running stations together makes another line; when
        unset they are left out, so every line written before them keeps the fingerprint (and
        the audit chains) it always had."""
        data = self.model_dump(mode="json")
        for holder in (data, *data["stations"]):  # an orchestrates block counts when set
            for key in _OPTIONAL_FIELDS:
                if holder.get(key) is None:
                    holder.pop(key, None)
        for station, holder in zip(self.stations, data["stations"], strict=True):
            if station.prompt is not None:  # ADR 0028: unset keys inside the block too
                holder["prompt"] = station.prompt.fingerprint_data()
        return sha256_hex(data)

    # ----------------------------------------------------------------- loaders
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LineDef:
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise LineDefinitionError(describe_line_errors(exc.errors(), data)) from exc

    @classmethod
    def from_yaml(cls, text: str, *, base_dir: str | Path | None = None) -> LineDef:
        """`base_dir`: the folder prompt files (`instructions_file`) are read from (ADR 0028);
        without it a line naming one is refused."""
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise LineDefinitionError(f"invalid YAML: {exc}") from exc
        if not isinstance(data, dict):
            raise LineDefinitionError("a line definition must be a YAML mapping")
        if base_dir is not None:
            try:
                data = inline_prompt_files(data, Path(base_dir))
            except ValueError as exc:
                raise LineDefinitionError(str(exc)) from None
        return cls.from_dict(data)


def load_line(path: str | Path) -> LineDef:
    path = Path(path)
    return LineDef.from_yaml(path.read_text(encoding="utf-8"), base_dir=path.parent)

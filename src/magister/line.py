"""Declarative production lines (YAML) with load-time safety checks."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .audit import sha256_hex
from .errors import LineDefinitionError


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

    @model_validator(mode="after")
    def _check_kind(self) -> StationDef:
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
        return self


class LineDef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str | int = 1
    separation_of_duties: bool = True
    budget_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    stations: tuple[StationDef, ...] = Field(min_length=1)

    # ------------------------------------------------------------------ lookup
    def index_of(self, station_id: str) -> int:
        for i, s in enumerate(self.stations):
            if s.id == station_id:
                return i
        raise KeyError(station_id)

    def station(self, station_id: str) -> StationDef:
        return self.stations[self.index_of(station_id)]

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
        return self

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
        """No AI output may reach a write/external station without a human gate in between."""
        for s in self.stations:
            if s.kind is StationKind.GATE or s.side_effect is SideEffect.READ:
                continue
            for anc in self._ancestors(s.id):
                if self.station(anc).kind not in AI_KINDS:
                    continue
                gate = self.reviewing_gate(anc)
                if gate is None or self.index_of(gate.id) >= self.index_of(s.id):
                    raise ValueError(
                        f"station '{s.id}' ({s.side_effect.value}) depends on AI output of "
                        f"'{anc}' that no earlier gate reviews"
                    )

    def fingerprint(self) -> str:
        """Hash of the whole definition; the engine re-checks it while a run is live."""
        return sha256_hex(self.model_dump(mode="json"))

    # ----------------------------------------------------------------- loaders
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LineDef:
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise LineDefinitionError(str(exc)) from exc

    @classmethod
    def from_yaml(cls, text: str) -> LineDef:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise LineDefinitionError(f"invalid YAML: {exc}") from exc
        if not isinstance(data, dict):
            raise LineDefinitionError("a line definition must be a YAML mapping")
        return cls.from_dict(data)


def load_line(path: str | Path) -> LineDef:
    return LineDef.from_yaml(Path(path).read_text(encoding="utf-8"))

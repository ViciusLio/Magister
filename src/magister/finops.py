"""FinOps: efficiency (what was spent) and effectiveness (what people accepted), read from
audit chains. Offline and read-only: it never changes a run, a budget or a model choice.

Every number comes from verified audit records (`llm.call`, `llm.call_failed`,
`station.*`, `artifact.*`, `gate.decided`, `andon.*`, the closing record). A run whose
chain does not verify contributes no numbers: it is listed as untrustworthy instead.
Definitions are in docs/finops.md; this module is domain-agnostic (it reads station and line
names, never what they mean).
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .audit import (
    SEALING_TYPES,
    SIMULATED_PROVIDER,
    AuditRecord,
    AuditStore,
    SqliteAuditStore,
    run_provenance,
    verify_records,
)
from .errors import AuditIntegrityError

DIMENSIONS = ("run", "line", "station", "provider", "model")
# Versions of the JSON outputs. Bump the number on any change that removes or renames a key
# or changes a meaning; adding a key keeps it (docs/finops.md, "JSON output").
REPORT_FORMAT = "magister.finops.report/1"
RECOMMENDATIONS_FORMAT = "magister.finops.recommendations/1"
FORMATS = ("table", "json", "csv")
_EPS = 1e-6  # tolerance (USD) when the per-call sum is reconciled with the closing record


# --------------------------------------------------------------------------- spend


@dataclass
class Spend:
    """Model spend and usage. `usd` includes `failed_usd` (charges of failed calls)."""

    usd: float = 0.0
    calls: int = 0
    failed_calls: int = 0
    failed_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0  # sum over successful calls
    unknown_price_calls: int = 0
    unknown_price_usd: float = 0.0

    def add_call(self, data: Mapping[str, Any]) -> None:
        usd = _num(data.get("cost_usd"))
        self.usd += usd
        self.calls += 1
        self.tokens_in += _int(data.get("tokens_in"))
        self.tokens_out += _int(data.get("tokens_out"))
        self.latency_ms += _int(data.get("latency_ms"))
        # `cost_basis` is written only when the price was not known (engine._optional_fields)
        if data.get("cost_basis", "priced") != "priced" or data.get("cost_known") is False:
            self.unknown_price_calls += 1
            self.unknown_price_usd += usd

    def add_failed(self, usd: float) -> None:
        self.usd += usd
        self.failed_calls += 1
        self.failed_usd += usd

    def merge(self, other: Spend) -> None:
        self.usd += other.usd
        self.calls += other.calls
        self.failed_calls += other.failed_calls
        self.failed_usd += other.failed_usd
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.latency_ms += other.latency_ms
        self.unknown_price_calls += other.unknown_price_calls
        self.unknown_price_usd += other.unknown_price_usd

    @property
    def avg_latency_ms(self) -> float | None:
        return self.latency_ms / self.calls if self.calls else None

    @property
    def unknown_price_share(self) -> float | None:
        return self.unknown_price_usd / self.usd if self.usd > 0 else None

    @property
    def usd_per_mtok(self) -> float | None:
        """Blended observed price: successful-call spend per million tokens (in + out)."""
        tokens = self.tokens_in + self.tokens_out
        return (self.usd - self.failed_usd) / tokens * 1e6 if tokens else None


def _num(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value) if math.isfinite(value) else 0.0


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _strs(value: object) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


# --------------------------------------------------------------- per-run analysis


@dataclass
class _Attempt:
    station: str
    number: int
    spend: Spend = field(default_factory=Spend)
    models: dict[tuple[str, str], Spend] = field(default_factory=dict)
    rejections_at_start: int = 0  # gate rejections in the run when this attempt started
    first_decision: str | None = None
    rejected: bool = False
    redone_after_rejection: bool = False
    produced: bool = False

    @property
    def rework(self) -> bool:
        return self.rejected or self.redone_after_rejection

    @property
    def no_output(self) -> bool:
        return not self.produced and not self.rework


@dataclass
class _Artifact:
    station: str
    attempt: _Attempt | None
    ai_generated: bool
    status: str  # proposed | released | approved | rejected | superseded
    consumed: bool = False


@dataclass
class Outcome:
    """Effectiveness counters for a scope (a run, a line, a station, a model)."""

    attempts: int = 0
    reviewed_attempts: int = 0
    first_pass_attempts: int = 0
    approvals: int = 0
    rejections: int = 0
    edits: int = 0
    accepted_artifacts: int = 0  # all accepted artifacts, tool output included
    accepted_ai_artifacts: int = 0
    rework_usd: float = 0.0
    no_output_usd: float = 0.0

    def merge(self, other: Outcome) -> None:
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))

    @property
    def first_pass_rate(self) -> float | None:
        return self.first_pass_attempts / self.reviewed_attempts if self.reviewed_attempts else None


@dataclass
class StationStats:
    line: str
    station: str
    spend: Spend = field(default_factory=Spend)
    outcome: Outcome = field(default_factory=Outcome)
    models: dict[tuple[str, str], Spend] = field(default_factory=dict)  # (provider, model)
    model_rework_usd: dict[tuple[str, str], float] = field(default_factory=dict)
    model_no_output_usd: dict[tuple[str, str], float] = field(default_factory=dict)


@dataclass
class RunStats:
    """One run. When `trusted` is False only identity and `integrity_error` are meaningful."""

    run_id: str
    source: str
    trusted: bool
    integrity_error: str | None = None
    line: str = ""
    started_at: str = ""
    sealed: bool = False
    status: str = "open"
    provenance: str = ""
    model_simulated: bool = True
    budget_usd: float | None = None
    closing_cost_usd: float | None = None
    andon_reasons: list[str] = field(default_factory=list)
    spend: Spend = field(default_factory=Spend)
    outcome: Outcome = field(default_factory=Outcome)
    stations: dict[str, StationStats] = field(default_factory=dict)

    @property
    def budget_utilisation(self) -> float | None:
        if self.budget_usd is None or self.budget_usd <= 0:
            return None
        return self.spend.usd / self.budget_usd

    @property
    def reconciles(self) -> bool | None:
        """Per-call sum equals the cost in the closing record (None while the run is open)."""
        if self.closing_cost_usd is None:
            return None
        return abs(self.closing_cost_usd - self.spend.usd) <= _EPS


def analyse_run(
    records: Sequence[AuditRecord], *, source: str = "", key: bytes | None = None
) -> RunStats | None:
    """Verify one chain and compute its numbers. Returns None for the engine's control chain
    (global Andon, refused starts), which has no spend. Never raises on record contents."""
    run_id = records[0].run_id if records else "?"
    try:
        verify_records(records, key=key)
    except AuditIntegrityError as exc:
        return RunStats(run_id=run_id, source=source, trusted=False, integrity_error=str(exc))
    except Exception as exc:  # a forged row may hold anything
        return RunStats(
            run_id=run_id,
            source=source,
            trusted=False,
            integrity_error=f"unreadable audit record ({type(exc).__name__})",
        )
    first = records[0].data if isinstance(records[0].data, dict) else {}
    if first.get("control") is True:
        return None
    try:
        return _analyse_verified(records, first, source)
    except Exception as exc:  # consistent but odd contents (a chain forged without the key)
        return RunStats(
            run_id=run_id,
            source=source,
            trusted=False,
            integrity_error=f"unexpected record contents ({type(exc).__name__})",
        )


def _analyse_verified(
    records: Sequence[AuditRecord], first: Mapping[str, Any], source: str
) -> RunStats:
    run_id = records[0].run_id
    provenance = run_provenance(records)
    stats = RunStats(
        run_id=run_id,
        source=source,
        trusted=True,
        line=str(first.get("line", "?")),
        started_at=records[0].ts,
        provenance=provenance.label(),
        model_simulated=provenance.model_simulated,
        budget_usd=_budget(first.get("budget_usd")),
    )
    attempts: list[_Attempt] = []
    current: dict[str, _Attempt] = {}
    artifacts: dict[str, _Artifact] = {}
    previous: AuditRecord | None = None
    rejections = 0
    for rec in records:
        data = rec.data if isinstance(rec.data, dict) else {}
        station = data.get("station")
        kind = rec.type
        if kind == "station.started" and isinstance(station, str):
            if station in current and rejections > current[station].rejections_at_start:
                current[station].redone_after_rejection = True
            attempt = _Attempt(
                station, _int(data.get("attempt")) or 1, rejections_at_start=rejections
            )
            attempts.append(attempt)
            current[station] = attempt
            for aid in _strs(data.get("consumed")):
                if aid in artifacts:
                    artifacts[aid].consumed = True
        elif kind == "llm.call" and isinstance(station, str):
            attempt = _attempt_for(current, attempts, station)
            key_ = (str(data.get("provider", "?")), str(data.get("model", "?")))
            attempt.spend.add_call(data)
            attempt.models.setdefault(key_, Spend()).add_call(data)
        elif kind == "llm.call_failed" and isinstance(station, str):
            attempt = _attempt_for(current, attempts, station)
            usd = _num(data.get("charged_usd"))
            key_ = (str(data.get("provider", "?")), "(failed call)")
            attempt.spend.add_failed(usd)
            attempt.models.setdefault(key_, Spend()).add_failed(usd)
        elif kind == "station.failed" and isinstance(station, str) and "charged_usd" in data:
            usd = _num(data.get("charged_usd"))
            if not _same_charge(previous, station, usd):
                # the billed call has no record of its own (its audit write failed)
                attempt = _attempt_for(current, attempts, station)
                attempt.spend.add_failed(usd)
                attempt.models.setdefault(("?", "(failed call)"), Spend()).add_failed(usd)
        elif kind in ("artifact.proposed", "artifact.released"):
            new_id = data.get("artifact")
            actor = str(rec.actor)
            producer = actor.split(":", 1)[1] if ":" in actor else actor
            if producer in current:
                current[producer].produced = True
            if isinstance(new_id, str):
                artifacts[new_id] = _Artifact(
                    station=producer,
                    attempt=current.get(producer),
                    ai_generated=data.get("ai_generated") is True,
                    status="released" if kind == "artifact.released" else "proposed",
                )
        elif kind == "artifact.edited":
            edited, replaces = data.get("artifact"), data.get("replaces")
            if isinstance(edited, str) and isinstance(replaces, str) and replaces in artifacts:
                old = artifacts[replaces]
                artifacts[edited] = _Artifact(
                    old.station, old.attempt, old.ai_generated, "proposed"
                )
        elif kind == "gate.decided":
            _apply_decision(data, artifacts)
            rejections += data.get("decision") == "reject"
        elif kind == "andon.pulled":
            stats.andon_reasons.append(str(data.get("reason", "?")))
        elif kind == "andon.released":
            new_budget = _budget(data.get("budget_usd"))
            if new_budget is not None:
                stats.budget_usd = new_budget
        elif kind in SEALING_TYPES:
            stats.sealed = True
            stats.status = str(data.get("status", "?"))
            stats.closing_cost_usd = _num(data.get("cost_usd"))
        previous = rec

    completed = stats.status == "completed"
    for attempt in attempts:
        st = stats.stations.setdefault(attempt.station, StationStats(stats.line, attempt.station))
        st.spend.merge(attempt.spend)
        st.outcome.attempts += 1
        if attempt.first_decision is not None:
            st.outcome.reviewed_attempts += 1
            if attempt.first_decision == "approve":
                st.outcome.first_pass_attempts += 1
        if attempt.rework:
            st.outcome.rework_usd += attempt.spend.usd
        elif attempt.no_output:
            st.outcome.no_output_usd += attempt.spend.usd
        for model, spend in attempt.models.items():
            st.models.setdefault(model, Spend()).merge(spend)
            if attempt.rework:
                st.model_rework_usd[model] = st.model_rework_usd.get(model, 0.0) + spend.usd
            elif attempt.no_output:
                st.model_no_output_usd[model] = st.model_no_output_usd.get(model, 0.0) + spend.usd
    for art in artifacts.values():
        if art.status in ("approved", "released") and (art.consumed or completed):
            st = stats.stations.setdefault(art.station, StationStats(stats.line, art.station))
            st.outcome.accepted_artifacts += 1
            if art.ai_generated:
                st.outcome.accepted_ai_artifacts += 1
    _station_decisions(stats, records, artifacts)
    for st in stats.stations.values():
        stats.spend.merge(st.spend)
        stats.outcome.merge(st.outcome)
    return stats


def _budget(value: object) -> float | None:
    usd = _num(value)
    return usd if usd > 0 else None


def _attempt_for(current: dict[str, _Attempt], attempts: list[_Attempt], station: str) -> _Attempt:
    if station not in current:  # a call outside a started station: keep the spend anyway
        current[station] = _Attempt(station, 0)
        attempts.append(current[station])
    return current[station]


def _same_charge(previous: AuditRecord | None, station: str, usd: float) -> bool:
    """`station.failed.charged_usd` repeats the charge of the `llm.call_failed` just before
    it (engine: the error is recorded, then re-raised). Count it once."""
    if previous is None or previous.type != "llm.call_failed":
        return False
    data = previous.data if isinstance(previous.data, dict) else {}
    return data.get("station") == station and abs(_num(data.get("charged_usd")) - usd) <= _EPS


def _apply_decision(data: Mapping[str, Any], artifacts: dict[str, _Artifact]) -> None:
    decision = str(data.get("decision", ""))
    reviewed = _strs(data.get("artifacts"))
    resulting = set(_strs(data.get("resulting")))
    for aid in reviewed:
        art = artifacts.get(aid)
        if art is None:
            continue
        if art.attempt is not None and art.attempt.first_decision is None:
            art.attempt.first_decision = decision
        if decision == "reject":
            art.status = "rejected"
            if art.attempt is not None:
                art.attempt.rejected = True
        elif aid in resulting:
            art.status = "approved"
        elif decision == "edit":
            art.status = "superseded"  # replaced by the edited artifact, which returns to the gate


def _station_decisions(
    stats: RunStats, records: Sequence[AuditRecord], artifacts: dict[str, _Artifact]
) -> None:
    """Count each gate decision once per station whose artifacts it decided on."""
    for rec in records:
        if rec.type != "gate.decided" or not isinstance(rec.data, dict):
            continue
        decision = str(rec.data.get("decision", ""))
        stations = {
            artifacts[a].station for a in _strs(rec.data.get("artifacts")) if a in artifacts
        }
        for name in stations:
            st = stats.stations.setdefault(name, StationStats(stats.line, name))
            if decision == "approve":
                st.outcome.approvals += 1
            elif decision == "reject":
                st.outcome.rejections += 1
            elif decision == "edit":
                st.outcome.edits += 1


# ------------------------------------------------------------------------ report


@dataclass
class Row:
    """One line of a report, for any dimension. Metrics a dimension cannot attribute are None."""

    dimension: str
    key: str
    runs: int
    spend: Spend
    outcome: Outcome | None
    budget_usd: float | None = None
    simulated: str = "simulated"  # simulated | live | mixed

    def as_dict(self) -> dict[str, Any]:
        s, o = self.spend, self.outcome
        decided = o if self.dimension not in ("provider", "model") else None
        accepted = decided.accepted_ai_artifacts if decided is not None else None
        out: dict[str, Any] = {
            self.dimension: self.key,
            "runs": self.runs,
            "model_spend": self.simulated,
            "spend_usd": round(s.usd, 8),
            "calls": s.calls,
            "failed_calls": s.failed_calls,
            "failed_charged_usd": round(s.failed_usd, 8),
            "tokens_in": s.tokens_in,
            "tokens_out": s.tokens_out,
            "avg_latency_ms": _r(s.avg_latency_ms, 1),
            "usd_per_mtok": _r(s.usd_per_mtok, 4),
            "unknown_price_share": _r(s.unknown_price_share, 4),
            "approvals": decided.approvals if decided else None,
            "rejections": decided.rejections if decided else None,
            "edits": decided.edits if decided else None,
            "first_pass_rate": _r(decided.first_pass_rate, 4) if decided else None,
            "accepted_ai_artifacts": accepted,
            "cost_per_accepted_usd": _r(s.usd / accepted, 8) if accepted else None,
            "rework_usd": round(o.rework_usd, 8) if o else None,
            "rework_share": _r(o.rework_usd / s.usd, 4) if o and s.usd > 0 else None,
            "no_output_usd": round(o.no_output_usd, 8) if o else None,
            "budget_usd": _r(self.budget_usd, 8),
            "budget_utilisation": _r(s.usd / self.budget_usd, 4) if self.budget_usd else None,
        }
        return out


def _r(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


@dataclass
class Report:
    runs: list[RunStats]

    @property
    def trusted(self) -> list[RunStats]:
        return [r for r in self.runs if r.trusted]

    @property
    def untrusted(self) -> list[RunStats]:
        return [r for r in self.runs if not r.trusted]

    @property
    def unreconciled(self) -> list[RunStats]:
        return [r for r in self.trusted if r.reconciles is False]

    def rows(self, dimension: str) -> list[Row]:
        if dimension not in DIMENSIONS:
            raise ValueError(f"unknown dimension {dimension!r}; one of {', '.join(DIMENSIONS)}")
        groups: dict[str, Row] = {}
        sims: dict[str, set[bool]] = {}
        seen_runs: dict[str, set[tuple[str, str]]] = {}

        def row(key: str, run: RunStats, with_outcome: bool, sim: bool) -> Row:
            r = groups.setdefault(
                key, Row(dimension, key, 0, Spend(), Outcome() if with_outcome else None)
            )
            sims.setdefault(key, set()).add(sim)
            ids = seen_runs.setdefault(key, set())
            if (run.source, run.run_id) not in ids:
                ids.add((run.source, run.run_id))
                r.runs += 1
            return r

        for run in self.trusted:
            if dimension in ("run", "line"):
                key = run.run_id if dimension == "run" else run.line
                r = row(key, run, True, run.model_simulated)
                r.spend.merge(run.spend)
                assert r.outcome is not None  # noqa: S101
                r.outcome.merge(run.outcome)
                if run.budget_usd is not None:
                    r.budget_usd = (r.budget_usd or 0.0) + run.budget_usd
            elif dimension == "station":
                for st in run.stations.values():
                    r = row(f"{run.line}/{st.station}", run, True, run.model_simulated)
                    r.spend.merge(st.spend)
                    assert r.outcome is not None  # noqa: S101
                    r.outcome.merge(st.outcome)
            else:
                for st in run.stations.values():
                    for (provider, model), spend in st.models.items():
                        key = provider if dimension == "provider" else f"{provider}/{model}"
                        r = row(key, run, True, provider == SIMULATED_PROVIDER)
                        r.spend.merge(spend)
                        assert r.outcome is not None  # noqa: S101
                        r.outcome.rework_usd += st.model_rework_usd.get((provider, model), 0.0)
                        r.outcome.no_output_usd += st.model_no_output_usd.get(
                            (provider, model), 0.0
                        )
        for key, r in groups.items():
            flags = sims[key]
            r.simulated = "mixed" if len(flags) > 1 else ("simulated" if True in flags else "live")
        return sorted(groups.values(), key=lambda x: (-x.spend.usd, x.key))

    def totals(self) -> Row:
        total = Row("scope", "all trusted runs", 0, Spend(), Outcome())
        sims = {r.model_simulated for r in self.trusted}
        budget = 0.0
        for run in self.trusted:
            total.runs += 1
            total.spend.merge(run.spend)
            assert total.outcome is not None  # noqa: S101
            total.outcome.merge(run.outcome)
            budget += run.budget_usd or 0.0
        total.budget_usd = budget or None
        total.simulated = "mixed" if len(sims) > 1 else ("simulated" if True in sims else "live")
        return total


# ------------------------------------------------------------------------ loading


def parse_since(text: str) -> datetime:
    """A date (YYYY-MM-DD, midnight UTC) or an ISO 8601 date-time (UTC when no offset)."""
    try:
        if len(text) == 10:
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"not a date: {text!r} (use YYYY-MM-DD or ISO 8601)") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _started_after(run: RunStats, since: datetime) -> bool:
    try:
        ts = datetime.fromisoformat(run.started_at)
    except ValueError:
        return True  # cannot tell: keep it, never hide spend
    return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)) >= since


def load_report(
    sources: Iterable[AuditStore | str | Path],
    *,
    run: str | None = None,
    line: str | None = None,
    since: datetime | None = None,
    key: bytes | None = None,
) -> Report:
    """Read every run of the given audit stores into a Report. Reads only.

    A source is any `AuditStore` (the caller keeps it open and closes it) or the path of a
    SQLite audit database, which is opened and closed here. Filters by line and date apply to
    verified runs only: a run whose chain is broken is always reported, because its line and
    start time cannot be trusted either."""
    runs: list[RunStats] = []
    for n, source in enumerate(sources):
        if isinstance(source, str | Path):
            store = _open_sqlite(source)
            try:
                runs.extend(_read_store(store, str(source), run, line, since, key))
            finally:
                store.close()
        else:
            label = str(getattr(source, "source", "") or f"{type(source).__name__}#{n}")
            runs.extend(_read_store(source, label, run, line, since, key))
    return Report(runs)


def _open_sqlite(path: str | Path) -> SqliteAuditStore:
    """Open an existing SQLite audit database; never create one by mistake."""
    if not Path(path).is_file():
        raise FileNotFoundError(f"no audit database at {path}")
    return SqliteAuditStore(path)


def _read_store(
    store: AuditStore,
    label: str,
    run: str | None,
    line: str | None,
    since: datetime | None,
    key: bytes | None,
) -> list[RunStats]:
    runs: list[RunStats] = []
    for run_id in store.run_ids():
        if run is not None and run_id != run:
            continue
        try:
            records = store.records(run_id)
        except Exception as exc:
            runs.append(
                RunStats(
                    run_id=run_id,
                    source=label,
                    trusted=False,
                    integrity_error=f"unreadable audit record ({type(exc).__name__})",
                )
            )
            continue
        stats = analyse_run(records, source=label, key=key)
        if stats is None:
            continue
        if stats.trusted and line is not None and stats.line != line:
            continue
        if stats.trusted and since is not None and not _started_after(stats, since):
            continue
        runs.append(stats)
    return runs


# ----------------------------------------------------------------- recommendations


@dataclass(frozen=True)
class Thresholds:
    """When a signal becomes a recommendation. Defaults are starting points for a manager to
    tune with their own prices and volumes, not facts about models."""

    min_reviews: int = 5  # reviewed attempts before a station's approval rate counts
    first_pass_rate: float = 0.9  # "approved first time at a high rate"
    expensive_usd_per_mtok: float = 2.0  # observed blended price that counts as expensive
    rework_share: float = 0.25  # share of a station's spend on rejected or redone attempts
    min_runs: int = 3  # runs of a line with a budget before budget advice counts
    budget_low_use: float = 0.25  # highest run used less than this share of its budget
    budget_high_use: float = 0.9  # a run used more than this share of its budget
    failed_share: float = 0.1  # share of a provider's spend charged on failed calls


@dataclass(frozen=True)
class Recommendation:
    rule: str
    subject: str
    advice: str
    evidence: dict[str, Any]
    sufficient: bool  # enough evidence by the thresholds; otherwise a signal to watch
    simulated: bool  # based on simulated spend: rehearse the reasoning, do not act on it
    patch: dict[str, Any] | None = None  # a line-file change to try, never applied (ADR 0023)

    def as_dict(self) -> dict[str, Any]:
        out = {
            "rule": self.rule,
            "subject": self.subject,
            "advice": self.advice,
            "evidence": self.evidence,
            "sufficient_evidence": self.sufficient,
            "simulated_spend": self.simulated,
            "decided_by": "a human (Magister applies nothing)",
        }
        if self.patch is not None:  # only on rules that have one: other items keep their shape
            out["patch"] = self.patch
        return out


_STATION_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")  # always used with fullmatch
CHEAPER_TIER = "small"  # the tier `cheaper_model_candidate` proposes (docs/models.md)


def model_patch(subject: str, tier: str = CHEAPER_TIER) -> dict[str, Any] | None:
    """The line-file change behind `cheaper_model_candidate`: a hypothesis to verify with a
    shadow run on past inputs, written for a human to apply by hand (ADR 0023). None when the
    recorded names cannot be written into a line file as they are."""
    raw_line, _, station = subject.rpartition("/")
    if not _STATION_ID.fullmatch(station) or not _STATION_ID.fullmatch(tier):
        return None
    line = "".join(ch if ch.isprintable() else "?" for ch in raw_line)[:80]
    yaml_text = (
        "# Hypothesis from `magister costs recommend` (cheaper_model_candidate): NOT applied.\n"
        f"# Verify first: shadow-run '{station}' on the '{tier}' tier with past inputs and\n"
        "# compare its approval with the current model (docs/finops.md). If it holds, edit\n"
        f"# line '{line}' by hand. If the station already uses '{tier}', try a smaller tier.\n"
        "stations:\n"
        f"  - id: {station}\n"
        f"    model: {tier}\n"
    )
    return {
        "status": "hypothesis",
        "verify_with": "a shadow run on past inputs, comparing first-pass approval",
        "applied": False,
        "line": line,
        "station": station,
        "set": {"model": tier},
        "yaml": yaml_text,
    }


def recommend(report: Report, thresholds: Thresholds | None = None) -> list[Recommendation]:
    """Rule-based advice. Every item carries the numbers it rests on; nothing is applied."""
    t = thresholds or Thresholds()
    out: list[Recommendation] = []
    for row in report.rows("station"):
        o, s = row.outcome, row.spend
        assert o is not None  # noqa: S101
        sim = row.simulated != "live"
        price = s.usd_per_mtok
        rate = o.first_pass_rate
        if (
            s.calls
            and rate is not None
            and rate >= t.first_pass_rate
            and price is not None
            and price >= t.expensive_usd_per_mtok
        ):
            out.append(
                Recommendation(
                    rule="cheaper_model_candidate",
                    subject=row.key,
                    advice=(
                        "Output is approved first time at a high rate on a model that costs "
                        "more than the threshold. Candidate for a cheaper model: try it on a "
                        "golden set of past inputs and compare approval before switching."
                    ),
                    evidence={
                        "first_pass_rate": round(rate, 4),
                        "reviewed_attempts": o.reviewed_attempts,
                        "usd_per_mtok": round(price, 4),
                        "threshold_usd_per_mtok": t.expensive_usd_per_mtok,
                        "spend_usd": round(s.usd, 8),
                        "min_reviews": t.min_reviews,
                    },
                    sufficient=o.reviewed_attempts >= t.min_reviews,
                    simulated=sim,
                    patch=model_patch(row.key),
                )
            )
        if s.usd > 0 and o.rework_usd / s.usd >= t.rework_share:
            out.append(
                Recommendation(
                    rule="high_rework",
                    subject=row.key,
                    advice=(
                        "A large share of this station's spend went on attempts a gate rejected "
                        "or that were redone. Read the rejection notes and fix the prompt or the "
                        "spec before buying a bigger model."
                    ),
                    evidence={
                        "rework_usd": round(o.rework_usd, 8),
                        "spend_usd": round(s.usd, 8),
                        "rework_share": round(o.rework_usd / s.usd, 4),
                        "threshold": t.rework_share,
                        "rejections": o.rejections,
                        "edits": o.edits,
                        "attempts": o.attempts,
                        "reviewed_attempts": o.reviewed_attempts,
                        "min_reviews": t.min_reviews,
                    },
                    sufficient=o.reviewed_attempts >= t.min_reviews,
                    simulated=sim,
                )
            )
        if s.usd > 0 and o.no_output_usd / s.usd >= t.rework_share:
            out.append(
                Recommendation(
                    rule="spend_without_output",
                    subject=row.key,
                    advice=(
                        "A large share of this station's spend went on attempts that produced "
                        "nothing (the Andon stopped them or they failed). Look at the Andon "
                        "reasons and failures of these runs before changing models or budgets."
                    ),
                    evidence={
                        "no_output_usd": round(o.no_output_usd, 8),
                        "spend_usd": round(s.usd, 8),
                        "no_output_share": round(o.no_output_usd / s.usd, 4),
                        "threshold": t.rework_share,
                        "attempts": o.attempts,
                    },
                    sufficient=True,  # a fact about money already spent, not a prediction
                    simulated=sim,
                )
            )
    out.extend(_budget_advice(report, t))
    for row in report.rows("provider"):
        s = row.spend
        sim = row.simulated != "live"
        if s.unknown_price_calls:
            out.append(
                Recommendation(
                    rule="unknown_prices",
                    subject=row.key,
                    advice=(
                        "Calls to this provider were charged an assumed price or the per-call "
                        "cap, not a known price. Add the model's prices to the models config "
                        "so spend reflects the invoice."
                    ),
                    evidence={
                        "unknown_price_calls": s.unknown_price_calls,
                        "calls": s.calls,
                        "unknown_price_usd": round(s.unknown_price_usd, 8),
                        "unknown_price_share": _r(s.unknown_price_share, 4),
                    },
                    sufficient=True,
                    simulated=sim,
                )
            )
        if s.usd > 0 and s.failed_usd / s.usd >= t.failed_share:
            out.append(
                Recommendation(
                    rule="failed_call_charges",
                    subject=row.key,
                    advice=(
                        "A notable share of spend was charged for calls that did not come back "
                        "clean (timeouts, 5xx, unusable answers). Check timeouts, max_tokens and "
                        "the provider's status before raising budgets."
                    ),
                    evidence={
                        "failed_calls": s.failed_calls,
                        "failed_charged_usd": round(s.failed_usd, 8),
                        "spend_usd": round(s.usd, 8),
                        "threshold": t.failed_share,
                    },
                    sufficient=True,
                    simulated=sim,
                )
            )
    return out


def _budget_advice(report: Report, t: Thresholds) -> list[Recommendation]:
    out: list[Recommendation] = []
    by_line: dict[str, list[RunStats]] = {}
    for run in report.trusted:
        if run.budget_usd is not None:
            by_line.setdefault(run.line, []).append(run)
    for line, runs in sorted(by_line.items()):
        uses = [r.budget_utilisation or 0.0 for r in runs]
        sim = any(r.model_simulated for r in runs)
        stops = sum(1 for r in runs if "budget_exceeded" in r.andon_reasons)
        tight = [r for r, u in zip(runs, uses, strict=True) if u >= t.budget_high_use]
        evidence = {
            "runs_with_budget": len(runs),
            "max_utilisation": round(max(uses), 4),
            "min_utilisation": round(min(uses), 4),
            "max_spend_usd": round(max(r.spend.usd for r in runs), 8),
            "budget_stops": stops,
            "min_runs": t.min_runs,
        }
        if stops or tight:
            out.append(
                Recommendation(
                    rule="budget_tight",
                    subject=line,
                    advice=(
                        "Runs reach or exceed their budget. Find out why first (a cost spike, "
                        "rework, a larger input); raise the line's budget only if the spend is "
                        "the expected cost of the work."
                    ),
                    evidence={**evidence, "runs_at_or_above_threshold": len(tight)},
                    sufficient=bool(stops) or len(runs) >= t.min_runs,
                    simulated=sim,
                )
            )
        elif max(uses) < t.budget_low_use:
            out.append(
                Recommendation(
                    rule="budget_far_above_spend",
                    subject=line,
                    advice=(
                        "Every run used a small share of its budget. A budget closer to real "
                        "spend stops a runaway run sooner; keep headroom for retries and larger "
                        "inputs."
                    ),
                    evidence={**evidence, "threshold": t.budget_low_use},
                    sufficient=len(runs) >= t.min_runs,
                    simulated=sim,
                )
            )
    return out


# ------------------------------------------------------------------------ output


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".") if value else "0"
    return str(value)


TABLE_COLUMNS = (
    "runs",
    "model_spend",
    "spend_usd",
    "calls",
    "failed_calls",
    "tokens_in",
    "tokens_out",
    "avg_latency_ms",
    "rejections",
    "edits",
    "first_pass_rate",
    "accepted_ai_artifacts",
    "cost_per_accepted_usd",
    "rework_usd",
    "rework_share",
    "no_output_usd",
    "budget_utilisation",
    "unknown_price_share",
)


def integrity_lines(report: Report) -> list[str]:
    lines: list[str] = []
    for run in report.untrusted:
        lines.append(
            f"UNTRUSTED  {run.run_id} ({run.source}): {run.integrity_error}. "
            "No numbers from this run are shown or counted."
        )
    for run in report.unreconciled:
        lines.append(
            f"MISMATCH   {run.run_id}: closing record says ${run.closing_cost_usd:.8f}, "
            f"per-call records sum to ${run.spend.usd:.8f}."
        )
    for run in report.trusted:
        if not run.sealed:
            lines.append(f"OPEN       {run.run_id}: not sealed (live or cut off); numbers so far.")
    return lines


def render_table(report: Report, dimension: str) -> str:
    rows = [r.as_dict() for r in report.rows(dimension)]
    out = io.StringIO()
    trusted = report.trusted
    out.write(f"Magister costs by {dimension}: {len(trusted)} verified run(s)")
    if report.untrusted:
        out.write(f", {len(report.untrusted)} UNTRUSTED (chain does not verify)")
    out.write("\n")
    for text in integrity_lines(report):
        out.write(text + "\n")
    if any(r.model_simulated for r in trusted):
        out.write("Note: simulated runs have simulated costs; they show the method, not prices.\n")
    if not rows:
        out.write("no verified runs in scope\n")
        return out.getvalue()
    columns = (dimension, *[c for c in TABLE_COLUMNS if any(r.get(c) is not None for r in rows)])
    cells = [[_fmt(r.get(c)) for c in columns] for r in rows]
    total = report.totals().as_dict()
    cells.append([_fmt("TOTAL" if c == dimension else total.get(c)) for c in columns])
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(columns)]
    out.write("  ".join(c.ljust(w) for c, w in zip(columns, widths, strict=True)).rstrip() + "\n")
    for i, row in enumerate(cells):
        if i == len(cells) - 1:
            out.write("  ".join("-" * w for w in widths) + "\n")
        out.write("  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)).rstrip() + "\n")
    return out.getvalue()


def render_json(report: Report, dimension: str) -> str:
    payload = {
        "format": REPORT_FORMAT,
        "dimension": dimension,
        "verified_runs": len(report.trusted),
        "trustworthy": not report.untrusted and not report.unreconciled,
        "untrusted_runs": [
            {"run": r.run_id, "source": r.source, "error": r.integrity_error}
            for r in report.untrusted
        ],
        "unreconciled_runs": [r.run_id for r in report.unreconciled],
        "open_runs": [r.run_id for r in report.trusted if not r.sealed],
        "simulated_spend": any(r.model_simulated for r in report.trusted),
        "rows": [r.as_dict() for r in report.rows(dimension)],
        "totals": report.totals().as_dict(),
    }
    return json.dumps(payload, indent=2, sort_keys=False) + "\n"


def render_csv(report: Report, dimension: str) -> str:
    """Rows of verified runs only; untrusted runs appear as rows with only their error."""
    rows = [r.as_dict() for r in report.rows(dimension)]
    columns = [dimension, *Row(dimension, "", 0, Spend(), Outcome()).as_dict().keys()]
    columns = list(dict.fromkeys(columns))
    columns.append("integrity_error")
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    for run in report.untrusted:
        writer.writerow({dimension: run.run_id, "integrity_error": run.integrity_error})
    return out.getvalue()


def render_recommendations(
    report: Report, items: Sequence[Recommendation], fmt: str = "table"
) -> str:
    if fmt == "json":
        return (
            json.dumps(
                {
                    "format": RECOMMENDATIONS_FORMAT,
                    "verified_runs": len(report.trusted),
                    "trustworthy": not report.untrusted and not report.unreconciled,
                    "untrusted_runs": [r.run_id for r in report.untrusted],
                    "recommendations": [i.as_dict() for i in items],
                },
                indent=2,
            )
            + "\n"
        )
    if fmt == "csv":
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["rule", "subject", "sufficient_evidence", "simulated_spend", "evidence"])
        for i in items:
            writer.writerow([i.rule, i.subject, i.sufficient, i.simulated, json.dumps(i.evidence)])
        return out.getvalue()
    out = io.StringIO()
    out.write(f"Magister cost recommendations from {len(report.trusted)} verified run(s)\n")
    for text in integrity_lines(report):
        out.write(text + "\n")
    out.write("Nothing here is applied automatically: a human decides.\n")
    acted = [i for i in items if i.sufficient]
    watch = [i for i in items if not i.sufficient]
    if not items:
        out.write("\nNo rule fired.\n")
    for title, group in (("Recommendations", acted), ("Signals with too little evidence", watch)):
        if not group:
            continue
        out.write(f"\n{title}\n{'-' * len(title)}\n")
        for i in group:
            tag = " [simulated spend]" if i.simulated else ""
            out.write(f"* {i.rule}: {i.subject}{tag}\n  {i.advice}\n")
            numbers = ", ".join(f"{k}={_fmt(v)}" for k, v in i.evidence.items())
            out.write(f"  evidence: {numbers}\n")
            if i.patch is not None:
                out.write("  line patch to try (a hypothesis, not applied):\n")
                for text in str(i.patch["yaml"]).splitlines():
                    out.write(f"    {text}\n")
    return out.getvalue()


def render(report: Report, dimension: str, fmt: str) -> str:
    if fmt == "json":
        return render_json(report, dimension)
    if fmt == "csv":
        return render_csv(report, dimension)
    if fmt == "table":
        return render_table(report, dimension)
    raise ValueError(f"unknown format {fmt!r}; one of {', '.join(FORMATS)}")

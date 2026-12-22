"""Vital signs of a line, read from verified audit chains (ADR 0032, docs/vitals.md).

Four signs: how runs end, which runs are open and where they rest, how long work waits at a
gate, and which stops and connector writes need someone. Read-only and offline: nothing is
stored, no run changes, no telemetry is emitted.

The signs describe the line, never a person. No output holds a principal id or free text (error
texts, reasons, notes); a gate decided by few people has no numbers unless asked for. `measure`
builds the values, `render_text` and `render_json` are two views of them.
"""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

from .anchoring import ALERT_LINE
from .audit import SEALING_TYPES, AuditRecord, AuditStore, run_provenance, verify_records
from .audit_reader import AuditDatabaseError
from .errors import AuditIntegrityError
from .saving import write_status

FORMAT = "magister.vitals/1"  # adding a key keeps the number
GROUPS = ("real", "mixed", "rehearsal")
FORMATS = ("text", "json")
MIN_WAITS = 5  # decided requests before a median is shown
MIN_PEOPLE = 3  # different people deciding at a gate before its numbers are shown

_STATION_OVER = ("station.finished", "station.failed", "station.cancelled", "station.interrupted")
_FAILURES = ("station.failed", "station.interrupted", "gate.violation", "orchestration.refused")
_STATUSES = ("completed", "failed", "rejected", "other", "open")
_WRITES = {
    "saved": "saved",
    "failed": "not_written",
    "unknown": "unknown",
    "unresolved": "unresolved",
    "writing": "in_progress",
}


# ------------------------------------------------------------------- one run, as facts


@dataclass
class _Request:
    gate: str
    asked: datetime | None
    again: bool
    decided: datetime | None = None
    actor: str | None = None  # used only by the small-group rule; never leaves this module


@dataclass
class _Stop:
    cause: str
    start: datetime | None
    end: datetime | None = None
    state: str = "still_stopped"  # or "released", "ended_while_stopped"


@dataclass
class _Run:
    id: str
    line: str
    version: tuple[str, str]
    group: str | None  # None: the chain contradicts itself about what was simulated
    people_simulated: bool  # as its engine's control chain says: which global Andon can stop it
    started: datetime | None
    last: datetime | None
    status: str | None = None  # None: no closing record
    failed_at: str | None = None
    after_approval: bool = False
    rejected_at: str | None = None
    requests: list[_Request] = field(default_factory=list)
    stops: list[_Stop] = field(default_factory=list)
    under_global: bool = False  # its chain says a global Andon stopped it, and nothing after
    stations: list[str] = field(default_factory=list)  # started, not over
    write: str | None = None


def _clean(value: object) -> str:
    """An id for the output: printable, short, and "?" when it is not a text."""
    if not isinstance(value, str) or not value:
        return "?"
    return "".join(c if c.isprintable() else "?" for c in value)[:80]


def _code(value: object) -> str:
    """An engine code (`budget_exceeded`). Anything else could be free text."""
    ok = isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value)
    return str(value) if ok else "other"


def _when(ts: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    if not 1970 <= parsed.year <= 9000:  # far enough from the limits to change time zone
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _gate(gate: object) -> tuple[str, str]:
    """The gate as shown, and what makes two requests "the same gate again": an orchestration
    writes `<master>:plan:<round>:<attempt>` and `<master>:results:<round>`."""
    text = gate if isinstance(gate, str) else "?"
    parts = text.split(":")
    if len(parts) >= 3 and parts[1] in ("plan", "results"):
        return _clean(":".join(parts[:2])), ":".join(parts[:3])
    return _clean(text), text


def _group(records: Sequence[AuditRecord], first: Mapping[str, Any]) -> str | None:
    provenance = run_provenance(records)
    if not provenance.consistent:
        return None
    # A demo run is labelled "people real", though a script may decide in it (ADR 0020).
    scripted = first.get("demo") is True or any(
        r.type == "gate.decided" and r.data.get("simulated_person") is True for r in records
    )
    people = provenance.people_simulated or scripted
    if provenance.model_simulated and people:
        return "rehearsal"
    return "mixed" if provenance.model_simulated or people else "real"


def _read_run(records: Sequence[AuditRecord]) -> _Run:
    """The facts of one verified chain."""
    first, last = records[0].data, records[-1]
    run = _Run(
        id=_clean(records[0].run_id),
        line=_clean(first.get("line")),
        version=(str(first.get("line_version")), str(first.get("line_sha256"))),
        group=_group(records, first),
        people_simulated=run_provenance(records).people_simulated,
        started=_when(records[0].ts),
        last=_when(last.ts),
    )
    asked: set[str] = set()
    pending: dict[str, _Request] = {}
    stop: _Stop | None = None
    approved, failure, rejected = False, None, None
    for r in records:
        kind, data, ts = r.type, r.data, _when(r.ts)
        if kind in ("station.started", "gate.requested", "gate.decided"):
            failure = None  # the run went on: an earlier failure did not end it
        if kind in ("station.started", "gate.requested"):
            run.under_global = False
        if kind == "line.tampered":
            failure = "a check of the line file"
        elif kind in _FAILURES:
            failure = _clean(data.get("station"))
        if kind == "station.started":
            run.stations.append(_clean(data.get("station")))
        elif kind in _STATION_OVER and _clean(data.get("station")) in run.stations:
            run.stations.remove(_clean(data.get("station")))
        elif kind == "gate.requested":
            shown, same = _gate(data.get("gate"))
            request = _Request(shown, ts, same in asked)
            asked.add(same)
            run.requests.append(request)
            pending[str(data.get("request"))] = request
        elif kind == "gate.decided":
            decided = pending.pop(str(data.get("request")), None)
            if decided is not None:
                decided.decided, decided.actor = ts, r.actor
            approved = approved or data.get("decision") == "approve"
            if data.get("decision") == "reject":
                rejected = _gate(data.get("gate"))[0]
        elif kind == "run.halted" and stop is None:  # started under a global Andon
            run.under_global = True
        elif kind in ("andon.pulled", "andon.released") and data.get("scope") == "global":
            run.under_global = kind == "andon.pulled"
        elif kind == "andon.pulled" and stop is None:  # later pulls are the same stop
            automatic = data.get("automatic") is True
            stop = _Stop(_code(data.get("reason")) if automatic else "person", ts)
            run.stops.append(stop)
        elif kind == "andon.released" and stop is not None:
            stop.end, stop.state, stop = ts, "released", None
    status = write_status(records, live=last.type not in SEALING_TYPES)
    run.write = _WRITES[status.state] if status is not None else None
    if last.type in SEALING_TYPES:
        text = last.data.get("status")
        run.status = text if text in _STATUSES[:3] else "other"
        if stop is not None:
            stop.end, stop.state = run.last, "ended_while_stopped"
        if run.status == "failed":
            run.failed_at, run.after_approval = failure, approved
        elif run.status == "rejected":
            run.rejected_at = rejected or "?"
    return run


# ------------------------------------------------------------------------ the database


def _why(exc: Exception) -> str:
    """Why a chain is not trusted, without what its records say: an altered type or position
    could hold any text."""
    if not isinstance(exc, AuditIntegrityError):
        return "unreadable record"
    if "another run" in str(exc):
        return "a record belongs to another run"
    return re.sub(r" \(.*\)", "", str(exc), flags=re.DOTALL)  # "record 2 (<type>) was altered"


# A global Andon record: time, chain, position, pulled, cause, with simulated people
_GlobalEvent = tuple[datetime, str, int, bool, str, bool]


@dataclass
class _Database:
    runs: list[_Run] = field(default_factory=list)
    unverified: list[dict[str, str]] = field(default_factory=list)
    events: list[_GlobalEvent] = field(default_factory=list)
    control_broken: bool = False


def _read(store: AuditStore, key: bytes | None) -> _Database:
    db = _Database()
    for run_id in store.run_ids():
        try:
            records = store.records(run_id)
            verify_records(records, key=key)
            first = records[0].data
            if first.get("control") is True:
                db.events += _global_events(records)
            elif first.get("line") != ALERT_LINE:
                db.runs.append(_read_run(records))
        except AuditDatabaseError:  # the file, not this chain
            raise
        except Exception as exc:  # altered, or contents no engine writes: no number from it
            db.unverified.append({"run": _clean(run_id), "reason": _why(exc)})
            if str(run_id).startswith("control-"):  # the engine's own name for these chains
                db.control_broken = True
    db.events.sort(key=lambda e: e[:3])
    return db


def _global_events(records: Sequence[AuditRecord]) -> list[_GlobalEvent]:
    events = []
    for r in records:
        if r.type in ("andon.pulled", "andon.released") and r.data.get("scope") == "global":
            ts = _when(r.ts)
            if ts is None:  # its place among the other chains is not known
                raise ValueError("no time")
            cause = _code(r.data.get("reason")) if r.data.get("automatic") is True else "person"
            events.append((ts, r.run_id, r.seq, r.type == "andon.pulled", cause, r.simulated))
    return events


# -------------------------------------------------------------------------- the signs


Interval = tuple[datetime, datetime]


def _seconds(start: datetime | None, end: datetime | None) -> int | None:
    return None if start is None or end is None else round((end - start).total_seconds())


def _global_andon(
    db: _Database, people_simulated: bool, now: datetime, timed: bool
) -> tuple[dict[str, Any], list[Interval]]:
    """The state now, and the time spent under a global Andon, of the engines with real people
    or of those with simulated people: neither can stop the runs of the other."""
    intervals: list[Interval] = []
    since, cause = None, None
    for ts, _, _, pulled, why, _ in (e for e in db.events if e[5] == people_simulated):
        if pulled and since is None:
            since, cause = ts, why
        elif not pulled and since is not None:
            intervals.append((since, ts))
            since = cause = None
    if since is not None:
        intervals.append((since, now))
    state = "unknown" if db.control_broken else "pulled" if since is not None else "none"
    pulled_now = state == "pulled"
    return {
        "people_simulated": people_simulated,
        "state": state,
        "cause": cause if pulled_now else None,
        "for_s": _seconds(since, now) if pulled_now and timed else None,
    }, intervals


def _ends(runs: Sequence[_Run], name_gates: bool) -> dict[str, Any]:
    statuses = Counter(r.status or "open" for r in runs)
    failed = [r for r in runs if r.status == "failed"]
    places = Counter(r.failed_at for r in failed)
    late = Counter(r.failed_at for r in failed if r.after_approval)
    rejected = Counter(r.rejected_at for r in runs if r.status == "rejected")
    return {
        **{s: statuses[s] for s in _STATUSES},
        # station null: the chain has no record of what stopped the run
        "failed_at": [
            {"station": s, "runs": n, "after_an_approval": late[s]} for s, n in places.most_common()
        ],
        "rejected_at": [{"gate": g, "runs": n} for g, n in rejected.most_common()]
        if name_gates
        else None,
        "withheld": None if name_gates else "small_group",
    }


def _open_run(run: _Run, andon: str, now: datetime, timed: bool) -> dict[str, Any]:
    rests, cause, at = "no_station", None, list[str]()
    own = next((s for s in run.stops if s.state == "still_stopped"), None)
    waiting = [q.gate for q in run.requests if q.actor is None]
    if own is not None or (run.under_global and andon == "pulled"):
        rests, cause = "stopped", own.cause if own is not None else "global_andon"
    elif run.under_global and andon == "unknown":
        rests = "unknown"
    elif waiting:
        rests, at = "gate", waiting[-1:]
    elif run.stations:
        rests, at = "station", sorted(run.stations)
    age = _seconds(run.last, now) if timed else None
    return {"run": run.id, "rests": rests, "at": at, "cause": cause, "last_record_s": age}


def _touches_weekend(start: datetime, end: datetime) -> bool:
    days = (end.date() - start.date()).days
    return any((start.date() + timedelta(d)).weekday() >= 5 for d in range(min(days, 6) + 1))


def _small(decided: Sequence[_Request]) -> bool:
    """The numbers of this gate would be about a person (ADR 0032, section 4)."""
    people = Counter(q.actor for q in decided)
    return bool(people) and (
        len(people) < MIN_PEOPLE or 2 * max(people.values()) > sum(people.values())
    )


def _gate_waits(
    gate: str,
    runs: Sequence[_Run],
    andon: Mapping[bool, tuple[dict[str, Any], list[Interval]]],
    now: datetime,
    tz: tzinfo | None,
    show_small: bool,
    timed: bool,
) -> dict[str, Any]:
    mine = [(r, q) for r in runs for q in r.requests if q.gate == gate]
    decided = [q for _, q in mine if q.actor is not None]
    out: dict[str, Any] = {
        "gate": gate,
        "open": sum(q.actor is None and r.status is None for r, q in mine),
        "withheld": None,
        **dict.fromkeys(("decided", "asked_again", "median_s", "shortest_s", "longest_s")),
        **dict.fromkeys(("later_day", "weekend", "during_andon", "without_time")),
    }
    waits: list[tuple[Interval, bool]] = []
    for r, q in mine:
        if q.actor is None or q.asked is None or q.decided is None or q.decided < q.asked:
            continue
        own = [(s.start, s.end or now) for s in r.stops if s.start is not None]
        stops = [*own, *andon[r.people_simulated][1]]
        stopped = any(a < q.decided and b > q.asked for a, b in stops)
        waits.append(((q.asked, q.decided), stopped))
    if _small(decided) and not show_small:
        out["withheld"] = "small_group"
    elif (len(waits) if timed else len(decided)) < MIN_WAITS:
        out["withheld"] = "too_few"
    else:
        out["decided"] = len(decided)
        out["asked_again"] = sum(q.again for _, q in mine)
        if not timed:
            out["withheld"] = "rehearsal"  # only the times: its clock is not the real one
            return out
        lengths = [(b - a).total_seconds() for (a, b), _ in waits]
        local = [(a.astimezone(tz), b.astimezone(tz)) for (a, b), _ in waits]
        out |= {
            "median_s": round(statistics.median(lengths)),
            "shortest_s": round(min(lengths)),
            "longest_s": round(max(lengths)),
            "later_day": sum(a.date() != b.date() for a, b in local),
            "weekend": sum(_touches_weekend(a, b) for a, b in local),
            "during_andon": sum(stopped for _, stopped in waits),
            "without_time": len(decided) - len(waits),
        }
    return out


def _stops(runs: Sequence[_Run], timed: bool) -> list[dict[str, Any]]:
    by_cause: dict[str, list[_Stop]] = {}
    for r in runs:
        for s in r.stops:
            by_cause.setdefault(s.cause, []).append(s)
    out = []
    for cause, stops in sorted(by_cause.items(), key=lambda i: (-len(i[1]), i[0])):
        lengths = [n for s in stops if (n := _seconds(s.start, s.end)) is not None and n >= 0]
        out.append(
            {
                "cause": cause,
                "stops": len(stops),
                "longest_s": max(lengths) if lengths and timed else None,
                "still_stopped": sum(s.state == "still_stopped" for s in stops),
                "ended_while_stopped": sum(s.state == "ended_while_stopped" for s in stops),
            }
        )
    return out


def measure(
    store: AuditStore,
    *,
    line: str | None = None,
    since: datetime | None = None,
    runs: str = "real",
    key: bytes | None = None,
    include_small_groups: bool = False,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any] | None:
    """The vital signs of the lines in an audit database, or None when it holds no such run.

    `since` leaves out ended runs that started earlier, never an open one. `tz` (default: this
    machine's) decides what a later day and a weekend are."""
    if runs not in GROUPS:
        raise ValueError(f"runs must be one of {', '.join(GROUPS)}")
    now = now or datetime.now(timezone.utc)
    timed = runs != "rehearsal"
    db = _read(store, key)
    scope = [
        r
        for r in db.runs
        if (line is None or r.line == _clean(line))
        and (since is None or r.status is None or r.started is None or r.started >= since)
    ]
    if not scope and not db.unverified:
        return None
    andon = {p: _global_andon(db, p, now, timed) for p in (False, True)}
    shown = [r for r in scope if r.group == runs]
    by_line: dict[str, list[_Run]] = {}
    for r in shown:
        by_line.setdefault(r.line, []).append(r)
    lines = []
    for name, group in sorted(by_line.items()):
        gates = [
            _gate_waits(g, group, andon, now, tz, include_small_groups, timed)
            for g in dict.fromkeys(q.gate for r in group for q in r.requests)
        ]
        lines.append(
            {
                "line": name,
                "runs": len(group),
                "versions": len({r.version for r in group}),
                "ends": _ends(group, all(g["withheld"] != "small_group" for g in gates)),
                "open_runs": [
                    _open_run(r, andon[r.people_simulated][0]["state"], now, timed)
                    for r in group
                    if r.status is None
                ],
                "gates": gates,
                "stops": _stops(group, timed),
                "writes": {
                    **{s: sum(r.write == s for r in group) for s in _WRITES.values()},
                    "look_for_the_file": [
                        r.id for r in group if r.write in ("unknown", "unresolved")
                    ],
                },
            }
        )
    zone = now.astimezone(tz).strftime("%z")
    return {
        "format": FORMAT,
        "runs": runs,
        "counts": {g: sum(r.group == g for r in scope) for g in GROUPS},
        "since": since.isoformat() if since else None,
        "time_zone": f"UTC{zone[:3]}:{zone[3:5]}",
        "signatures_checked": key is not None,
        "include_small_groups": include_small_groups,
        "global_andon": [andon[p][0] for p in sorted({r.people_simulated for r in shown})],
        "unverified": db.unverified,
        "inconsistent": [r.id for r in scope if r.group is None],
        "lines": lines,
    }


# -------------------------------------------------------------------------- the output

_ANDON = {"none": "none", "unknown": "unknown, because a control chain does not verify"}
_WITHHELD = {
    "small_group": "not shown: too few people decide here",
    "too_few": f"not shown: fewer than {MIN_WAITS} decided requests",
}


def render_json(vitals: Mapping[str, Any]) -> str:
    return json.dumps(vitals, indent=2) + "\n"


def _time(seconds: int | None) -> str:
    if seconds is None:
        return "?"
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f} hours"
    return f"{seconds / 86400:.1f} days"


def _cause(cause: str) -> str:
    return {"person": "by a person", "global_andon": "global Andon"}.get(cause, cause)


def _counts(values: Mapping[str, Any], names: Iterable[str]) -> str:
    return "   ".join(f"{n.replace('_', ' ')} {values[n]}" for n in names if values[n])


def _ends_text(ends: Mapping[str, Any]) -> list[str]:
    out = [_counts(ends, _STATUSES)]
    for f in ends["failed_at"]:
        place = f"at {f['station']}" if f["station"] else "with no stop record"
        late = f", {f['after_an_approval']} after an approval" if f["after_an_approval"] else ""
        out.append(f"failed {place}: {f['runs']}{late}")
    if ends["rejected_at"] is not None:
        out += [f"rejected at {g['gate']}: {g['runs']}" for g in ends["rejected_at"]]
    elif ends["rejected"]:
        out.append("rejected: gate not named, too few people decide on this line")
    return out


def _open_text(run: Mapping[str, Any], timed: bool) -> str:
    at = ", ".join(run["at"])
    rests = {
        "stopped": f"stopped ({_cause(run['cause'] or '')})",
        "unknown": "stopped, unless the global Andon was released",
        "gate": f"waiting at gate {at}",
        "station": f"inside {at}",
        "no_station": "not inside a station: not started, or between two",
    }[run["rests"]]
    age = f"   last record {_time(run['last_record_s'])} ago" if timed else ""
    return f"{run['run']}  {rests}{age}"


def _gate_text(gate: Mapping[str, Any]) -> list[str]:
    waiting = f"{gate['open']} open"
    if gate["decided"] is None:
        return [f"{gate['gate']}  {waiting}; {_WITHHELD[gate['withheld']]}"]
    first = f"{gate['gate']}  {gate['decided']} decided, {waiting}"
    first += f", asked again {gate['asked_again']}"
    if gate["withheld"]:
        return [first]
    out = [
        first,
        f"  median {_time(gate['median_s'])}, shortest {_time(gate['shortest_s'])}, "
        f"longest {_time(gate['longest_s'])}",
        f"  ended on a later day {gate['later_day']}, touched a weekend {gate['weekend']}, "
        f"during an Andon {gate['during_andon']}",
    ]
    if gate["without_time"]:
        out.append(f"  left out, no usable time: {gate['without_time']}")
    return out


def _stop_text(stop: Mapping[str, Any], timed: bool) -> str:
    facts = [f"longest {_time(stop['longest_s'])}"] if stop["longest_s"] is not None else []
    facts += [
        f"{stop[k]} {k.replace('_', ' ')}"
        for k in ("still_stopped", "ended_while_stopped")
        if stop[k]
    ]
    return f"{_cause(stop['cause'])}  {stop['stops']}" + (f" ({', '.join(facts)})" if facts else "")


def _section(title: str, rows: Sequence[str]) -> list[str]:
    return [f"{title if n == 0 else '':<15}{row}".rstrip() for n, row in enumerate(rows)]


def _line_text(line: Mapping[str, Any], timed: bool) -> list[str]:
    writes = line["writes"]
    saved = [_counts(writes, _WRITES.values()) or "none"]
    if writes["look_for_the_file"]:
        saved.append(f"look for the file of: {', '.join(writes['look_for_the_file'])}")
    return [
        "",
        f"{line['line']}: runs {line['runs']}, versions of the line {line['versions']}",
        *_section("1 Ends", _ends_text(line["ends"])),
        *_section("2 Open runs", [_open_text(r, timed) for r in line["open_runs"]] or ["none"]),
        *_section("3 Gate waits", [t for g in line["gates"] for t in _gate_text(g)] or ["none"]),
        *_section("4 Stops", [_stop_text(s, timed) for s in line["stops"]] or ["none"]),
        *_section("  Writes", saved),
    ]


def render_text(vitals: Mapping[str, Any]) -> str:
    shown, counts = vitals["runs"], vitals["counts"]
    timed = shown != "rehearsal"
    others = ", ".join(f"{g} {counts[g]}" for g in GROUPS if g != shown)
    out = [f"Vital signs of the line, not of people. Runs shown: {shown} {counts[shown]}"]
    out.append(f"Runs not shown: {others}.")
    if vitals["since"]:
        out.append(f"Runs started since {vitals['since']}, and every open run.")
    if vitals["unverified"]:
        out.append(f"NOT VERIFIED, no number is read from them: {len(vitals['unverified'])}")
        out += [f"  {u['run']}: {u['reason']}" for u in vitals["unverified"]]
    if vitals["inconsistent"]:
        out.append("In no group, they contradict themselves about what was simulated:")
        out += [f"  {run}" for run in vitals["inconsistent"]]
    for andon in vitals["global_andon"]:
        state = _ANDON.get(andon["state"]) or f"pulled ({_cause(andon['cause'])})"
        if andon["for_s"] is not None:
            state += f", for {_time(andon['for_s'])}"
        whose = " (simulated people)" if andon["people_simulated"] else ""
        out.append(f"Global Andon{whose}: {state}.")
    if not vitals["signatures_checked"]:
        out.append("Signatures not checked (no --key-file).")
    if timed:
        out.append(f"Times are elapsed, nights and weekends included ({vitals['time_zone']}).")
    else:
        out.append("No times: a rehearsal's clock is not a real one.")
    if vitals["include_small_groups"]:
        out.append(
            "WARNING: gates decided by few people are included. Their numbers describe those "
            "people: a legal check comes first (docs/vitals.md)."
        )
    for line in vitals["lines"]:
        out += _line_text(line, timed)
    if vitals["lines"]:
        out += ["", "Cost, rework and decisions by station: magister costs report"]
    return "\n".join(out) + "\n"

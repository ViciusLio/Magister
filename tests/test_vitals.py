# ruff: noqa: S603
"""`magister vitals` (ADR 0032): each test names the acceptance criterion it covers (section 6).

The arithmetic is checked on chains written by hand with exact times; the Andon rules on chains
written by the real engine."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from magister import Engine, LineDef, SimClock, SqliteAuditStore
from magister.anchoring import ALERT_LINE
from magister.audit import AuditLog, AuditRecord, MemoryAuditStore
from magister.cli import main
from magister.engine import RunStatus
from magister.vitals import measure, render_json, render_text

from .conftest import BOB, TOY_LINE, draft, publish
from .test_provenance import FIXTURE_KEY, LiveStandIn
from .test_run_state import Site, World, _only, _start

DATA = Path(__file__).parent / "data"
ENTRY = "import sys; from magister.cli import main; sys.exit(main())"
UTC = timezone.utc
MONDAY = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
NOW = MONDAY + timedelta(days=30)
Event = tuple[float, str, str, dict[str, Any]]  # minutes after the start, type, actor, data


def chain(
    store: Any,
    run_id: str,
    events: list[Event],
    *,
    start: datetime = MONDAY,
    line: str = "demo",
    model: bool = False,
    people: bool = False,
    **first: Any,
) -> None:
    """One chain. By default a real run: live model, real people."""
    times = iter([start, *(start + timedelta(minutes=e[0]) for e in events)])
    both = model and people
    log = AuditLog(run_id, store, clock=lambda: next(times), simulated=both)
    facts = {} if both else {"model_simulated": model, "people_simulated": people}
    log.append("run.started", "starter", line=line, line_version="1", **facts, **first)
    for _, kind, actor, data in events:
        log.append(kind, actor, **data)


def ask(at: float, n: int = 1, gate: str = "review") -> Event:
    return (at, "gate.requested", "magister", {"gate": gate, "request": f"q{n}"})


def decide(
    at: float, who: str, n: int = 1, gate: str = "review", decision: str = "approve", **more: Any
) -> Event:
    data = {"gate": gate, "request": f"q{n}", "decision": decision, **more}
    return (at, "gate.decided", who, data)


def station(at: float, name: str = "draft", what: str = "started") -> Event:
    return (at, f"station.{what}", name, {"station": name})


def end(at: float, status: str = "completed") -> Event:
    kind = "run.completed" if status == "completed" else "run.ended"
    return (at, kind, "magister", {"status": status, "reason": "free text"})


def decided_by(store: Any, deciders: list[str], *, minutes: float = 60, **kw: Any) -> None:
    """One completed run per decision, all at gate `review`."""
    for n, who in enumerate(deciders):
        chain(store, f"r{n}", [ask(0), decide(minutes * (n + 1), who), end(999)], **kw)


def one(store: Any, **kw: Any) -> dict[str, Any]:
    signs = measure(store, now=NOW, tz=UTC, **kw)
    assert signs is not None and len(signs["lines"]) == 1
    line: dict[str, Any] = signs["lines"][0]
    return line


def gate_of(store: Any, **kw: Any) -> dict[str, Any]:
    (gate,) = one(store, **kw)["gates"]
    assert isinstance(gate, dict)
    return gate


def fixture_store(name: str) -> MemoryAuditStore:
    store = MemoryAuditStore()
    for text in (DATA / name).read_text(encoding="utf-8").splitlines():
        store.append(AuditRecord.from_json(text))
    return store


def alter(path: Path, run_id: str, seq: int, old: str, new: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("DROP TRIGGER audit_no_update")
    done = conn.execute(
        "UPDATE audit SET record = replace(record, ?, ?) WHERE run_id = ? AND seq = ?"
        " AND instr(record, ?)",
        (old, new, run_id, seq, old),
    )
    assert done.rowcount == 1
    conn.commit()
    conn.close()


# ------------------------------------------------------------ 1 and 2: the file is only read


@pytest.mark.parametrize("name", ["plain", "a#b", "a%20b", "a b", "a?b"])
def test_nothing_on_disk_changes(tmp_path: Path, name: str) -> None:
    if os.name == "nt" and "?" in name:
        pytest.skip("not a possible name on Windows")
    folder = tmp_path / name
    folder.mkdir()
    store = SqliteAuditStore(folder / f"{name}.db")
    chain(store, "r1", [station(1), end(2)])
    store.close()
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    for fmt in ("text", "json"):
        assert main(["vitals", "--db", str(folder / f"{name}.db"), "--format", fmt]) == 0
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("kind", ["missing", "foreign", "text"])
def test_a_file_that_is_not_an_audit_database_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    db = tmp_path / "x.db"
    if kind == "foreign":
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE t (x)")
        conn.close()
    elif kind == "text":
        db.write_text("hello, not a database at all", encoding="utf-8")
    before = db.read_bytes() if db.exists() else None
    assert main(["vitals", "--db", str(db)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("error: ") and err.count("\n") == 1
    assert (db.read_bytes() if db.exists() else None) == before


def test_reading_while_another_process_writes(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    SqliteAuditStore(db).close()
    writer = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from magister import SqliteAuditStore\n"
            "from magister.audit import AuditLog\n"
            "store, until, n = SqliteAuditStore(sys.argv[1]), time.monotonic() + 10, 0\n"
            "while time.monotonic() < until:\n"
            "    log = AuditLog(f'r{n}', store)\n"
            "    log.append('run.started', 'a', line='demo', model_simulated=False,\n"
            "               people_simulated=False)\n"
            "    log.append('run.completed', 'magister', status='completed')\n"
            "    n += 1\n"
            "    time.sleep(0.02)\n",
            str(db),
        ],
        stderr=subprocess.PIPE,
        text=True,
    )
    codes = set()
    while writer.poll() is None:
        codes.add(main(["vitals", "--db", str(db)]))
        time.sleep(0.05)
    assert writer.returncode == 0, writer.stderr.read() if writer.stderr else ""
    assert codes <= {0, 1} and 0 in codes  # 1: "no runs found", before the first run
    assert main(["vitals", "--db", str(db)]) == 0


# ------------------------------------------------------------------------- 3: how runs end


def test_ends_of_the_recorded_persona_runs() -> None:
    signs = measure(fixture_store("finops_persona_chains.jsonl"), runs="rehearsal", now=NOW)
    assert signs is not None
    ends = {line["line"]: line["ends"] for line in signs["lines"]}
    retail = ends["retail_sales_consolidation"]
    assert (retail["completed"], retail["failed"], retail["rejected"]) == (1, 1, 1)
    assert retail["failed_at"] == [{"station": "catalogue", "runs": 1, "after_an_approval": 1}]
    assert retail["rejected_at"] == [{"gate": "gate_publish", "runs": 1}]  # three people decided
    assert ends["change_request_to_spec"]["withheld"] == "small_group"  # only two did


def test_a_failure_before_any_approval_is_not_after_one() -> None:
    store = MemoryAuditStore()
    chain(store, "r1", [station(1), station(2, what="failed"), end(3, "failed")])
    refused = [ask(1), decide(2, "ann", decision="edit"), station(3), station(4, what="failed")]
    chain(store, "r2", [*refused, end(5, "failed")])
    assert one(store)["ends"]["failed_at"] == [
        {"station": "draft", "runs": 2, "after_an_approval": 0}
    ]


def test_a_handled_failure_is_not_where_the_run_stopped() -> None:
    """The run went on after a worker failed, and ended later for a reason not in the chain."""
    failed = station(2, "worker", "failed")
    store = MemoryAuditStore()
    chain(store, "r1", [station(1, "worker"), failed, station(3), end(4, "failed")])
    chain(store, "r2", [ask(1), failed, decide(3, "ann"), end(4, "failed")])
    chain(store, "r3", [station(1, "worker"), failed, ask(3), end(4, "failed")])
    expected = [{"station": None, "runs": 3, "after_an_approval": 1}]
    assert one(store)["ends"]["failed_at"] == expected


def test_a_failed_restore_after_a_rejection_has_no_stop_record() -> None:  # criterion 11
    store = MemoryAuditStore()
    rejected = [station(1), station(2, what="failed"), ask(3), decide(4, "ann", decision="reject")]
    chain(store, "r1", [*rejected, end(5, "failed")])
    ends = one(store, include_small_groups=True)["ends"]
    assert (ends["failed"], ends["rejected"], ends["rejected_at"]) == (1, 0, [])
    assert ends["failed_at"][0]["station"] is None
    signs = measure(store, now=NOW)
    assert signs is not None and "failed with no stop record: 1" in render_text(signs)


# --------------------------------------------------------------- 4: chains that do not verify


@pytest.mark.parametrize("extra", [[], ["--line", "other"], ["--since", "2030-01-01"]])
def test_an_altered_run_gives_no_number_and_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    for run_id in ("good", "bad"):
        chain(store, run_id, [station(1), end(2)])
    store.close()
    assert main(["vitals", "--db", str(db), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["lines"][0]["ends"]["completed"] == 2
    alter(db, "bad", 1, "draft", "drift")
    assert main(["vitals", "--db", str(db), "--format", "json", *extra]) == 2
    signs = json.loads(capsys.readouterr().out)
    assert signs["unverified"] == [{"run": "bad", "reason": "record 1 was altered"}]
    assert signs["counts"]["real"] == (0 if extra else 1)
    assert [line["ends"]["completed"] for line in signs["lines"]] == ([] if extra else [1])


def test_a_chain_with_contents_no_engine_writes_is_listed(tmp_path: Path) -> None:
    store = MemoryAuditStore()
    chain(store, "r1", [(1, "connector.intent", "x", {}), end(2)])
    log = AuditLog("control-odd", store)
    log.append("run.started", "a", line="demo", control=True)
    log._clock = lambda: datetime(1, 1, 1, tzinfo=UTC)  # no usable place among the others
    log.append("andon.pulled", "a", scope="global")
    signs = measure(store, now=NOW)
    assert signs is not None
    assert signs["unverified"] == [{"run": "control-odd", "reason": "unreadable record"}]
    assert signs["global_andon"][0]["state"] == "unknown"


def test_a_wrong_signature_is_not_trusted(tmp_path: Path) -> None:
    store = fixture_store("pre_adr0008_chains.jsonl")
    right = measure(store, runs="mixed", key=FIXTURE_KEY, now=NOW)
    wrong = measure(store, runs="mixed", key=b"other", now=NOW)
    assert right is not None and wrong is not None
    assert right["unverified"] == [] and right["signatures_checked"]
    assert [u["reason"] for u in wrong["unverified"]] == ["record 0 has no valid signature"] * 2
    assert wrong["lines"] == []


# --------------------------------------------------------------------- 5: the Andon, by engine


class Floor:
    """An engine whose runs count as real (a stand-in for a live model, real people)."""

    def __init__(self) -> None:
        self.store = MemoryAuditStore()
        self.engine = Engine(
            {"draft": draft, "publish": publish},
            llm=LiveStandIn(),
            audit_store=self.store,
            clock=SimClock(),
        )

    def start(self) -> Any:
        return self.engine.start(
            LineDef.from_yaml(TOY_LINE),
            triggered_by=BOB,
            initial={"topic": "x"},
            people_simulated=False,
        )

    def signs(self) -> dict[str, Any]:
        signs = measure(self.store, now=NOW)
        assert signs is not None and signs["counts"] == {"real": 1, "mixed": 0, "rehearsal": 0}
        return signs

    def rests(self) -> tuple[str, str | None]:
        (row,) = self.signs()["lines"][0]["open_runs"]
        return row["rests"], row["cause"]


@pytest.fixture
def floor() -> Iterator[Floor]:
    yield Floor()


def test_a_run_release_under_a_global_andon_leaves_the_run_stopped(floor: Floor) -> None:
    run = floor.start()
    assert floor.rests() == ("gate", None)
    floor.engine.pull_andon(run, BOB, "looks odd")
    assert floor.rests() == ("stopped", "person")
    floor.engine.pull_global_andon(BOB, "incident")
    floor.engine.release_andon(run, BOB, "checked")
    assert run.status is RunStatus.STOPPED
    assert floor.rests() == ("stopped", "global_andon")
    assert floor.signs()["global_andon"][0]["state"] == "pulled"
    (stop,) = floor.signs()["lines"][0]["stops"]
    assert (stop["stops"], stop["still_stopped"], stop["ended_while_stopped"]) == (1, 0, 0)
    floor.engine.release_global_andon(BOB, "over")
    assert _status_of(run) is RunStatus.AWAITING_GATE
    assert floor.rests() == ("gate", None)
    assert floor.signs()["global_andon"][0]["state"] == "none"


def _status_of(run: Any) -> Any:
    return run.status


def test_a_run_started_under_a_global_andon_is_stopped(floor: Floor) -> None:
    floor.engine.pull_global_andon(BOB, "incident")
    run = floor.start()
    types = [r.type for r in floor.store.records(run.id)]
    assert types == ["run.started", "run.halted"]  # no pull in the run's own chain
    assert floor.rests() == ("stopped", "global_andon")
    assert floor.signs()["lines"][0]["stops"] == []  # printed once, in the header


def test_after_both_releases_the_run_goes_on(floor: Floor) -> None:
    run = floor.start()
    floor.engine.pull_global_andon(BOB, "incident")
    assert "andon.pulled" in [r.type for r in floor.store.records(run.id)]
    assert floor.signs()["lines"][0]["stops"] == []  # a global pull is not a stop of the run
    floor.engine.pull_andon(run, BOB, "this one too")
    floor.engine.release_global_andon(BOB, "over")
    assert floor.rests() == ("stopped", "person")
    floor.engine.release_andon(run, BOB, "checked")
    assert floor.rests() == ("gate", None)


def test_a_run_closed_at_restart_while_stopped(site: Site, line: LineDef) -> None:
    first, store, _ = site.engine()
    run = _start(first, line, World())
    first.pull_andon(run, BOB, "looks odd")

    def lost(_: Any) -> Any:
        raise ValueError("the host no longer knows this run")

    second, _, _ = site.engine()
    second.restore(lost)
    assert [r.type for r in store.records(run.id)][-1] == "run.ended"
    signs = measure(store, runs="rehearsal" if run.model_simulated else "real", now=NOW)
    mixed = measure(store, runs="mixed", now=NOW)
    shown = next(s for s in (mixed, signs) if s is not None and s["lines"])["lines"][0]
    assert shown["open_runs"] == [] and shown["ends"]["failed"] == 1
    assert shown["ends"]["failed_at"][0]["station"] is None
    (stop,) = shown["stops"]
    assert (stop["cause"], stop["still_stopped"], stop["ended_while_stopped"]) == ("person", 0, 1)


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path / "magister.db")
    yield s
    for close in s.closers:
        close()


def test_a_run_restored_after_a_crash_is_stopped_by_the_restart(site: Site, line: LineDef) -> None:
    first, store, _ = site.engine()
    run = _start(first, line, World())
    first.pull_andon(run, BOB, "x")
    second, _, _ = site.engine()
    second.restore(World().rebind)
    assert _only(second).status is RunStatus.STOPPED
    signs = measure(store, runs="mixed", now=NOW)
    assert signs is not None
    assert signs["lines"][0]["open_runs"][0]["rests"] == "stopped"


@pytest.mark.parametrize("seq", [0, 1])
def test_an_altered_control_chain_makes_the_global_andon_unknown(tmp_path: Path, seq: int) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    engine = Engine(
        {"draft": draft, "publish": publish}, llm=LiveStandIn(), audit_store=store, clock=SimClock()
    )
    engine.pull_global_andon(BOB, "incident")
    engine.start(
        LineDef.from_yaml(TOY_LINE),
        triggered_by=BOB,
        initial={"topic": "x"},
        people_simulated=False,
    )
    control = next(i for i in store.run_ids() if i.startswith("control-"))
    # seq 0: even its own word that it is a control chain is gone
    alter(db, control, seq, *(("control", "contrel") if seq == 0 else ("incident", "nothing")))
    signs = measure(store, now=NOW)
    store.close()
    assert signs is not None
    (andon,) = signs["global_andon"]
    assert (andon["state"], andon["cause"], andon["for_s"]) == ("unknown", None, None)
    assert [u["run"] for u in signs["unverified"]] == [control]
    assert signs["lines"][0]["open_runs"][0]["rests"] == "unknown"  # not "stopped", not "running"
    assert main(["vitals", "--db", str(db)]) == 2


def test_a_run_that_went_on_is_not_stopped_by_a_later_global_andon() -> None:
    """Its process died before the global pull: the run's chain never says it was stopped."""
    store = MemoryAuditStore()
    pulled: Event = (1, "andon.pulled", "bob", {"scope": "run", "automatic": False, "reason": "x"})
    chain(store, "r1", [pulled, (2, "andon.released", "bob", {}), station(3)])
    later: Event = (9, "andon.pulled", "bob", {"scope": "global", "reason": "x"})
    chain(store, "control-1", [later], control=True)
    (row,) = one(store)["open_runs"]
    assert (row["rests"], row["at"]) == ("station", ["draft"])


def global_pull(at: float = 1, what: str = "pulled") -> Event:
    return (at, f"andon.{what}", "bob", {"scope": "global", "reason": "x"})


def own_stop_released() -> list[Event]:
    """A run at its gate whose own Andon was pulled and released: it waits for a person."""
    pulled = {"scope": "run", "automatic": False, "reason": "x"}
    halted: Event = (3, "run.halted", "m", {"reason": "x"})
    released: Event = (4, "andon.released", "bob", {"reason": "ok"})
    return [ask(1), (2, "andon.pulled", "bob", pulled), halted, released]


def test_a_rehearsals_global_andon_says_nothing_about_real_runs() -> None:
    """Review of 2026-12-22: a stale simulated pull stopped every later real run."""
    store = MemoryAuditStore()
    long_ago = MONDAY - timedelta(days=340)
    chain(
        store, "control-1", [global_pull()], start=long_ago, control=True, model=True, people=True
    )
    decided_by(store, list("abcab"))
    chain(store, "open", own_stop_released())
    signs = measure(store, now=NOW)
    assert signs is not None
    (andon,) = signs["global_andon"]
    assert (andon["people_simulated"], andon["state"], andon["for_s"]) == (False, "none", None)
    (row,) = signs["lines"][0]["open_runs"]
    assert (row["rests"], row["at"]) == ("gate", ["review"])
    assert signs["lines"][0]["gates"][0]["during_andon"] == 0


def test_a_real_global_andon_says_nothing_about_scripted_people() -> None:
    store = MemoryAuditStore()
    chain(store, "control-1", [global_pull()], control=True)
    halted: list[Event] = [(1, "run.halted", "m", {"reason": "x"})]
    chain(store, "scripted", halted, model=True, people=True)
    chain(store, "demo", halted, model=True, demo=True)  # same engine as the real people
    signs = measure(store, runs="rehearsal", now=NOW)
    assert signs is not None
    rests = {r["run"]: r["rests"] for r in signs["lines"][0]["open_runs"]}
    assert rests == {"scripted": "no_station", "demo": "stopped"}
    states = {a["people_simulated"]: a["state"] for a in signs["global_andon"]}
    assert states == {False: "pulled", True: "none"}


def test_a_run_release_ends_the_stop_of_a_run_no_global_andon_reached() -> None:
    """A real engine that is gone left a global pull; this run's chain never recorded it."""
    store = MemoryAuditStore()
    chain(store, "control-1", [global_pull()], start=MONDAY - timedelta(days=9), control=True)
    chain(store, "open", own_stop_released())
    (row,) = one(store)["open_runs"]
    assert (row["rests"], row["at"]) == ("gate", ["review"])


def test_a_run_a_global_release_reached_is_not_stopped_by_a_later_pull() -> None:
    """The later pull is another engine's: this run's chain never says it was stopped again."""
    store = MemoryAuditStore()
    chain(store, "released", [ask(1), global_pull(2), global_pull(3, "released")])
    own = {"scope": "run", "automatic": False, "reason": "x"}
    both: list[Event] = [global_pull(1), (2, "andon.pulled", "bob", own)]
    freed: Event = (3, "andon.released", "bob", {"reason": "ok"})
    chain(store, "went-on", [*both, freed, station(4)])  # its global release is not recorded
    chain(store, "still", [*both, freed])
    chain(store, "own", [(1, "andon.pulled", "bob", own), global_pull(2, "released")])
    chain(store, "control-1", [global_pull(60)], control=True)
    rests = {r["run"]: (r["rests"], r["cause"]) for r in one(store)["open_runs"]}
    assert rests == {
        "released": ("gate", None),
        "went-on": ("station", None),
        "still": ("stopped", "global_andon"),
        "own": ("stopped", "person"),
    }


def test_a_stop_lasts_from_the_first_pull_of_any_control_chain() -> None:
    store = MemoryAuditStore()
    chain(store, "control-1", [global_pull(0)], start=NOW - timedelta(hours=9), control=True)
    chain(store, "control-2", [global_pull(0)], start=NOW - timedelta(hours=2), control=True)
    chain(store, "r1", [end(1)])
    signs = measure(store, now=NOW)
    assert signs is not None and signs["global_andon"][0]["for_s"] == 9 * 3600


def test_an_older_control_chain_still_counts() -> None:
    """The newest control chain says nothing about the Andon: the older one holds the pull."""
    store = MemoryAuditStore()
    chain(store, "control-1", [global_pull()], control=True)
    restored: Event = (1, "engine.restored", "magister", {"global_andon": True})
    chain(store, "control-2", [restored], start=MONDAY + timedelta(days=1), control=True)
    chain(store, "r1", [(1, "run.halted", "m", {"reason": "x"})])
    signs = measure(store, now=NOW)
    assert signs is not None and signs["global_andon"][0]["state"] == "pulled"
    assert signs["lines"][0]["open_runs"][0]["rests"] == "stopped"


def test_the_length_of_a_stop() -> None:
    def pull(at: float, reason: str = "budget_exceeded", scope: str = "run") -> Event:
        data = {"scope": scope, "automatic": reason != "?", "reason": reason}
        return (at, "andon.pulled", "magister", data)

    release: Event = (150, "andon.released", "ann", {"reason": "more budget"})
    ignored: Event = (90, "andon.released", "ann", {"reason": "x", "scope": "global"})
    store = MemoryAuditStore()
    chain(store, "a", [pull(30), pull(60, "?"), ignored, release, station(151), end(160)])
    chain(store, "b", [pull(30), end(40, "failed")])
    chain(store, "c", [pull(30)])
    assert one(store)["stops"] == [
        {
            "cause": "budget_exceeded",
            "stops": 3,
            "longest_s": 120 * 60,
            "still_stopped": 1,
            "ended_while_stopped": 1,
        }
    ]


def test_global_andon_records_of_several_control_chains_are_read_in_time_order() -> None:
    def control(store: Any, run_id: str, start: datetime, *kinds: str) -> None:
        events: list[Event] = [
            (n + 1.0, f"andon.{k}", "bob", {"scope": "global", "reason": "x"})
            for n, k in enumerate(kinds)
        ]
        chain(store, run_id, events, start=start, control=True)

    store = MemoryAuditStore()  # the later chain has the smaller id
    control(store, "control-z", MONDAY, "pulled")
    control(store, "control-a", MONDAY + timedelta(hours=1), "released")
    chain(store, "r1", [end(1)])
    signs = measure(store, now=NOW)
    assert signs is not None and signs["global_andon"][0]["state"] == "none"
    control(store, "control-b", NOW - timedelta(hours=5, minutes=1), "pulled", "pulled")
    signs = measure(store, now=NOW)
    assert signs is not None
    (andon,) = signs["global_andon"]
    assert (andon["state"], andon["cause"], andon["for_s"]) == ("pulled", "person", 5 * 3600)
    assert signs["counts"]["real"] == 1  # a control chain is not a run


# ------------------------------------------------------------- 6: what is open, what is a run


def test_open_runs_say_where_they_rest_and_since_when() -> None:
    store = MemoryAuditStore()
    chain(store, "a", [])
    chain(store, "b", [station(1)])
    chain(store, "c", [station(1), station(2, what="finished")])
    chain(store, "d", [station(1), station(2, what="finished"), ask(3)])
    rows = {r["run"]: (r["rests"], r["at"]) for r in one(store)["open_runs"]}
    assert rows == {
        "a": ("no_station", []),
        "b": ("station", ["draft"]),
        "c": ("no_station", []),
        "d": ("gate", ["review"]),
    }
    ages = {r["run"]: r["last_record_s"] for r in one(store)["open_runs"]}
    assert ages["d"] == 30 * 86400 - 180  # from the last record, not from the start


def test_an_open_run_older_than_since_is_still_listed() -> None:
    store = MemoryAuditStore()
    chain(store, "old-open", [ask(1)])
    chain(store, "old-ended", [end(1)])
    chain(store, "new", [end(1)], start=NOW - timedelta(days=1))
    line = one(store, since=NOW - timedelta(days=2))
    assert line["ends"]["completed"] == 1 and line["ends"]["open"] == 1
    assert [r["run"] for r in line["open_runs"]] == ["old-open"]


def test_an_anchoring_alert_is_not_a_run() -> None:
    store = MemoryAuditStore()
    chain(store, "alert", [(1, "anchor.failed", "magister", {})], line=ALERT_LINE)
    assert measure(store, now=NOW) is None


def test_a_new_round_of_an_orchestration_is_not_asked_again() -> None:
    def rounds(gates: list[str]) -> dict[str, int]:
        store = MemoryAuditStore()
        events: list[Event] = []
        for n, g in enumerate(gates):
            events += [ask(n * 10, n, g), decide(n * 10 + 5, f"p{n % 3}", n, g)]
        chain(store, "r1", [*events, end(999)])
        return {g["gate"]: g["asked_again"] for g in one(store)["gates"]}

    plans = [f"master:plan:{n}:1" for n in range(1, 6)]
    assert rounds(plans) == {"master:plan": 0}
    assert rounds([*plans, "master:plan:5:2"]) == {"master:plan": 1}
    results = [f"master:results:{n}" for n in range(1, 6)]
    assert rounds(results) == {"master:results": 0}
    assert rounds(["review"] * 5) == {"review": 4}


# -------------------------------------------------------------- 7: real and simulated never mix


@pytest.mark.parametrize(
    ("facts", "script", "group"),
    [
        ({}, False, "real"),
        ({"model": True}, False, "mixed"),
        ({"people": True}, False, "mixed"),
        ({"model": True, "people": True}, False, "rehearsal"),
        ({"model": True, "demo": True}, False, "rehearsal"),
        ({"model": True}, True, "rehearsal"),
        ({"demo": True}, False, "mixed"),
    ],
)
def test_every_run_is_in_one_group(facts: dict[str, Any], script: bool, group: str) -> None:
    store = MemoryAuditStore()
    more: dict[str, Any] = {"simulated_person": True} if script else {}
    chain(store, "r1", [ask(1), decide(2, "ann", **more), end(3)], **facts)
    for shown in ("real", "mixed", "rehearsal"):
        signs = measure(store, runs=shown, now=NOW)
        assert signs is not None and signs["counts"][group] == 1
        assert sum(signs["counts"].values()) == 1
        assert len(signs["lines"]) == (1 if shown == group else 0)


def test_only_runs_of_other_groups_is_exit_0_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    chain(store, "r1", [end(1)], model=True, people=True)
    store.close()
    assert main(["vitals", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "shown: real 0" in out and "rehearsal 1." in out and "completed" not in out
    assert main(["vitals", "--db", str(db), "--line", "nothing"]) == 1
    assert "no runs found" in capsys.readouterr().err


def test_a_rehearsal_shows_no_time() -> None:
    store = MemoryAuditStore()
    decided_by(store, ["a", "b", "c", "a", "b"], model=True, people=True)
    pulled = {"scope": "run", "automatic": True, "reason": "budget_exceeded"}
    released: Event = (9, "andon.released", "a", {})
    chain(
        store,
        "s",
        [(1, "andon.pulled", "m", pulled), released, station(10)],
        model=True,
        people=True,
    )
    signs = measure(store, runs="rehearsal", now=NOW)
    assert signs is not None
    line = signs["lines"][0]
    assert line["gates"][0]["decided"] == 5 and line["gates"][0]["withheld"] == "rehearsal"
    times = re.findall(r'"\w+_s": (\S+?),?\n', render_json(signs))
    assert times and set(times) == {"null"}
    assert not re.search(r"\d (s|min|hours|days)\b", render_text(signs))


def test_chains_older_than_adr_0008() -> None:
    store = fixture_store("pre_adr0008_chains.jsonl")
    for shown, count in (("real", 0), ("mixed", 1), ("rehearsal", 1)):
        signs = measure(store, runs=shown, now=NOW)
        assert signs is not None
        assert signs["counts"] == {"real": 0, "mixed": 1, "rehearsal": 1}
        assert sum(line["runs"] for line in signs["lines"]) == count
    # which is which: only the old live run called a real provider
    only = MemoryAuditStore()
    for r in store.records("old-live"):
        only.append(r)
    signs = measure(only, now=NOW)
    assert signs is not None and signs["counts"]["mixed"] == 1


def test_an_inconsistent_chain_is_listed_and_in_no_group() -> None:
    store = MemoryAuditStore()
    log = AuditLog("odd", store, simulated=True)
    log.append("run.started", "a", line="demo", model_simulated=False, people_simulated=False)
    signs = measure(store, now=NOW)
    assert signs is not None
    assert signs["inconsistent"] == ["odd"] and signs["lines"] == []
    assert set(signs["counts"].values()) == {0}
    assert "odd" in render_text(signs)


# ------------------------------------------------------------------------- 8: withholding


NUMBERS = ("decided", "asked_again", "median_s", "shortest_s", "longest_s", "later_day", "weekend")


@pytest.mark.parametrize(
    ("people", "withheld"),
    [
        ("abca", "too_few"),  # 4 requests
        ("ababab", "small_group"),  # 2 people
        ("abcaaa", "small_group"),  # 3 people, one decided 4 of 6
        ("aabbc", None),  # shared 2, 2 and 1
        ("aaabbc", None),  # exactly half is not more than half
        ("ab", "small_group"),  # the stricter reason wins
    ],
)
def test_when_a_gate_is_withheld(people: str, withheld: str | None) -> None:
    store = MemoryAuditStore()
    decided_by(store, list(people))
    gate = gate_of(store)
    assert gate["withheld"] == withheld
    assert all((gate[n] is None) == (withheld is not None) for n in NUMBERS)
    if withheld == "small_group" and len(people) >= 5:
        shown = gate_of(store, include_small_groups=True)
        assert shown["withheld"] is None and shown["decided"] == len(people)


def test_no_gate_is_named_for_a_rejection_when_one_is_withheld() -> None:
    store = MemoryAuditStore()
    decided_by(store, ["a", "b", "c", "a", "b"])
    chain(store, "x", [ask(1), decide(2, "c", decision="reject"), end(3, "rejected")])
    assert one(store)["ends"]["rejected_at"] == [{"gate": "review", "runs": 1}]
    # one more gate, decided by one person: naming the first would leave the other by subtraction
    chain(store, "y", [ask(1, gate="release"), decide(2, "c", gate="release"), end(3)])
    ends = one(store)["ends"]
    assert (ends["rejected"], ends["rejected_at"], ends["withheld"]) == (1, None, "small_group")
    signs = measure(store, now=NOW)
    assert signs is not None and "rejected: gate not named" in render_text(signs)


def test_small_groups_are_shown_only_when_asked_and_with_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    decided_by(store, ["a"] * 5)
    store.close()
    assert main(["vitals", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "too few people decide here" in out and "median" not in out and "WARNING" not in out
    assert main(["vitals", "--db", str(db), "--include-small-groups"]) == 0
    out = capsys.readouterr().out
    assert "median" in out and "WARNING" in out and "legal check" in out


# -------------------------------------------------------------------------------- 9: waits


def test_the_numbers_of_a_gate() -> None:
    store = MemoryAuditStore()
    decided_by(store, list("abcab"))  # 60, 120, 180, 240 and 300 minutes, on one Monday
    chain(store, "open", [ask(1)])
    chain(store, "closed", [ask(1), end(2, "failed")])  # never decided, and no longer open
    gate = gate_of(store)
    assert (gate["median_s"], gate["shortest_s"], gate["longest_s"]) == (10800, 3600, 18000)
    assert (gate["later_day"], gate["weekend"], gate["during_andon"]) == (0, 0, 0)
    assert (gate["decided"], gate["open"], gate["without_time"]) == (5, 1, 0)


def test_a_later_day_and_a_weekend_depend_on_the_time_zone() -> None:
    store = MemoryAuditStore()
    friday = datetime(2026, 12, 11, 22, 30, tzinfo=UTC)  # 23:30 in UTC+1
    decided_by(store, list("abcab"), minutes=12, start=friday)
    for hours, expected in ((1, (3, 3)), (-5, (0, 0)), (2, (0, 5))):
        signs = measure(store, now=NOW, tz=timezone(timedelta(hours=hours)))
        assert signs is not None
        gate = signs["lines"][0]["gates"][0]
        assert (gate["later_day"], gate["weekend"]) == expected, hours
        assert signs["time_zone"] == f"UTC{hours:+03d}:00"


def test_a_long_wait_touches_the_weekend_inside_it() -> None:
    store = MemoryAuditStore()
    decided_by(store, list("abcab"), minutes=7 * 24 * 60)  # Monday to a later Monday
    assert gate_of(store)["weekend"] == 5


def test_a_negative_wait_is_left_out_and_counted() -> None:
    store = MemoryAuditStore()
    decided_by(store, list("abcab"))
    chain(store, "back", [ask(60), decide(30, "c"), end(61)])
    gate = gate_of(store)
    assert (gate["decided"], gate["without_time"], gate["shortest_s"]) == (6, 1, 3600)
    signs = measure(store, now=NOW)
    assert signs is not None and "no usable time: 1" in render_text(signs)


def test_waits_during_an_andon_stay_and_are_counted() -> None:
    store = MemoryAuditStore()
    decided_by(store, list("abcab"))
    pulled: Event = (70, "andon.pulled", "bob", {"scope": "global", "reason": "x"})
    released: Event = (80, "andon.released", "bob", {"scope": "global", "reason": "x"})
    chain(store, "control-1", [pulled, released], control=True)
    own: Event = (10, "andon.pulled", "m", {"scope": "run", "automatic": True, "reason": "late"})
    chain(store, "s", [ask(0), own, (20, "andon.released", "b", {}), decide(30, "c"), end(40)])
    gate = gate_of(store)
    assert (gate["decided"], gate["during_andon"]) == (6, 5)  # not the 60-minute one


# ------------------------------------------------------------------------ sign 4: the writes


def test_the_last_write_of_each_run_counts() -> None:
    def write(at: float, outcome: str | None) -> Event:
        if outcome is None:
            return (at, "connector.intent", "m", {"station": "save", "connector": "out"})
        return (at, "connector.called", "m", {"outcome": outcome, "code": "x"})

    store = MemoryAuditStore()
    chain(store, "a", [write(1, None), write(2, "not_written"), write(3, None), write(4, "saved")])
    chain(store, "b", [write(1, None), write(2, "unknown"), end(3)])
    chain(store, "c", [write(1, None), end(3, "failed")])
    chain(store, "d", [write(1, None)])
    chain(store, "e", [write(1, None), write(2, "not_written")])
    chain(store, "f", [end(1)])
    assert one(store)["writes"] == {
        "saved": 1,
        "not_written": 1,
        "unknown": 1,
        "unresolved": 1,
        "in_progress": 1,
        "look_for_the_file": ["b", "c"],
    }


# --------------------------------------------------------------- 10: nothing personal gets out


@pytest.mark.parametrize("mark", ["SECRET\x1b[31m\n", "Mario is ill", "mario is ill", "SECRET"])
def test_no_name_and_no_free_text_in_any_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mark: str
) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    for n in range(6):
        who = f"{mark}{n % 3}"
        pull = {"scope": "run", "automatic": n % 2 == 0, "reason": mark}
        events: list[Event] = [
            ask(1),
            decide(2, who, note=mark, decision="reject" if n == 5 else "approve", behaviour=mark),
            (3, "station.failed", who, {"station": "x\x1b\n", "error": mark, "error_type": mark}),
            (4, "andon.pulled", who, pull),
            (5, "run.halted", who, {"reason": mark}),
            (6, "connector.called", who, {"outcome": "unknown", "code": mark, "name": mark}),
        ]
        if n != 4:
            data = {"status": ("failed", "rejected", mark)[n % 3], "reason": mark}
            events.append((7, "run.ended", who, data))
        chain(store, f"r{n}", events, triggered=mark, initial=mark)
    pulled: Event = (
        1,
        "andon.pulled",
        mark,
        {"scope": "global", "automatic": True, "reason": mark},
    )
    chain(store, "control-1", [pulled], control=True)
    chain(store, "altered", [end(1)])
    for r in store.records("altered"):  # a type that is not one, put in after the fact
        store._conn.execute("DROP TRIGGER IF EXISTS audit_no_update")
        store._conn.execute(
            "UPDATE audit SET record = ? WHERE run_id = 'altered' AND seq = ?",
            (replace(r, type=f"({mark})" if r.seq else r.type).to_json(), r.seq),
        )
    store._conn.commit()
    store.close()
    for extra in ([], ["--include-small-groups"], ["--runs", "mixed"], ["--runs", "rehearsal"]):
        for fmt in ("text", "json"):
            assert main(["vitals", "--db", str(db), "--format", fmt, *extra]) == 2
            out, err = capsys.readouterr()
            assert not re.search("secret|mario|is ill", out + err, re.I) and "starter" not in out
            assert "\x1b" not in out and "\\u001b" not in out
            assert "record 1 was altered" in out


def test_text_and_json_hold_the_same_values() -> None:
    store = MemoryAuditStore()
    decided_by(store, list("abcab"))
    chain(store, "few", [ask(1, gate="release"), decide(2, "a", gate="release"), end(3)])
    chain(store, "f", [station(1), station(2, what="failed"), end(3, "failed")])
    chain(store, "o", [ask(1)])
    signs = measure(store, now=NOW, tz=UTC)
    assert signs is not None
    assert json.loads(render_json(signs)) == signs
    assert render_text(json.loads(render_json(signs))) == render_text(signs)
    assert render_text(signs) == (
        "Vital signs of the line, not of people. Runs shown: real 8\n"
        "Runs not shown: mixed 0, rehearsal 0.\n"
        "Global Andon: none.\n"
        "Signatures not checked (no --key-file).\n"
        "Times are elapsed, nights and weekends included (UTC+00:00).\n"
        "\n"
        "demo: runs 8, versions of the line 1\n"
        "1 Ends         completed 6   failed 1   open 1\n"
        "               failed at draft: 1\n"
        "2 Open runs    o  waiting at gate review   last record 30.0 days ago\n"
        "3 Gate waits   release  0 open; not shown: too few people decide here\n"
        "               review  5 decided, 1 open, asked again 0\n"
        "                 median 3.0 hours, shortest 60 min, longest 5.0 hours\n"
        "                 ended on a later day 0, touched a weekend 0, during an Andon 0\n"
        "4 Stops        none\n"
        "  Writes       none\n"
        "\n"
        "Cost, rework and decisions by station: magister costs report\n"
    )


def test_an_id_the_console_cannot_show_does_not_stop_the_command(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    chain(store, "r1", [end(1)], line="\u6708\u6b21")
    store.close()
    done = subprocess.run(
        [sys.executable, "-c", ENTRY, "vitals", "--db", str(db)],
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0 and b"??: runs 1" in done.stdout, done.stderr


def test_the_help_says_what_the_command_is_not(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["vitals", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "do not judge people" in text and "legal check" in text

"""FinOps report and recommendations (docs/finops.md).

Recorded chains: tests/data/finops_demo_chains.jsonl holds three runs written by
`magister demo data` (simulated model and people): `careful`, `hasty` and `careful --chaos`.
The expected numbers below were worked out by hand from those records."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from magister import Engine, LineDef, SimClock, SimulatedLLM
from magister.audit import AuditLog, AuditRecord, SqliteAuditStore
from magister.cli import main
from magister.finops import (
    Report,
    Thresholds,
    analyse_run,
    load_report,
    parse_since,
    recommend,
    render,
    render_recommendations,
)

from .conftest import ALICE, BOB, ERIN, draft, publish

FIXTURE = Path(__file__).parent / "data" / "finops_demo_chains.jsonl"
CAREFUL, HASTY, CHAOS = "retail-careful-seed7", "retail-hasty-seed7", "retail-careful-chaos-seed7"
LINE = "retail_sales_consolidation"


def _recorded() -> dict[str, list[AuditRecord]]:
    runs: dict[str, list[AuditRecord]] = {}
    for text in FIXTURE.read_text(encoding="utf-8").splitlines():
        rec = AuditRecord.from_json(text)
        runs.setdefault(rec.run_id, []).append(rec)
    return runs


def _db(tmp_path: Path, runs: dict[str, list[AuditRecord]], name: str = "audit.db") -> Path:
    path = tmp_path / name
    store = SqliteAuditStore(path)
    for records in runs.values():
        for rec in records:
            store.append(rec)
    store.close()
    return path


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    return _db(tmp_path, _recorded())


# ------------------------------------------------------------------ recorded chains


def test_careful_run_numbers() -> None:
    stats = analyse_run(_recorded()[CAREFUL])
    assert stats is not None and stats.trusted and stats.sealed
    assert stats.status == "completed" and stats.line == LINE
    assert stats.spend.usd == pytest.approx(0.01098)
    assert stats.spend.calls == 5
    assert stats.reconciles is True  # per-call sum == closing record
    assert stats.budget_usd == 0.03
    assert stats.budget_utilisation == pytest.approx(0.01098 / 0.03)
    o = stats.outcome
    # profile approve, rules v1 reject, rules v2 approve, verdict approve
    assert (o.approvals, o.rejections, o.edits) == (3, 1, 0)
    assert (o.reviewed_attempts, o.first_pass_attempts) == (4, 3)
    # profile, rules v2, test suite (released, consumed), verdict (run completed)
    assert o.accepted_ai_artifacts == 4
    assert o.accepted_artifacts == 8  # everything but the rejected rules v1
    assert o.rework_usd == pytest.approx(0.00311)  # the rejected first rules attempt
    assert o.no_output_usd == 0
    rules = stats.stations["propose_rules"]
    assert rules.outcome.attempts == 2 and rules.outcome.rework_usd == pytest.approx(0.00311)
    assert stats.stations["ingest"].spend.calls == 0
    assert stats.provenance.startswith("rehearsal")


def test_chaos_run_separates_stopped_spend_from_rework() -> None:
    stats = analyse_run(_recorded()[CHAOS])
    assert stats is not None and stats.trusted
    assert stats.spend.usd == pytest.approx(0.05858) and stats.reconciles
    assert stats.andon_reasons == ["budget_exceeded"]
    assert stats.budget_usd == pytest.approx(0.10595)  # raised when the manager released it
    tests = stats.stations["generate_tests"].outcome
    assert tests.no_output_usd == pytest.approx(0.0476)  # the spike, stopped by the Andon
    assert tests.rework_usd == 0  # no gate rejected it: not rework
    assert stats.outcome.rework_usd == pytest.approx(0.00311)


def test_report_rows_by_every_dimension(demo_db: Path) -> None:
    report = load_report([demo_db])
    assert len(report.trusted) == 3 and not report.untrusted and not report.unreconciled
    total = report.totals()
    assert total.spend.usd == pytest.approx(0.01098 + 0.00727 + 0.05858)
    runs = {r.key: r for r in report.rows("run")}
    assert set(runs) == {CAREFUL, HASTY, CHAOS}
    line = report.rows("line")
    assert len(line) == 1 and line[0].runs == 3
    assert line[0].spend.usd == pytest.approx(total.spend.usd)
    stations = {r.key: r for r in report.rows("station")}
    assert stations[f"{LINE}/propose_rules"].runs == 3
    model = report.rows("model")
    assert [r.key for r in model] == ["simulated/sim-1"]
    assert model[0].as_dict()["rejections"] is None  # decisions belong to stations, not models
    assert model[0].outcome is not None and total.outcome is not None
    assert model[0].outcome.rework_usd == pytest.approx(total.outcome.rework_usd)
    assert report.rows("provider")[0].simulated == "simulated"
    with pytest.raises(ValueError):
        report.rows("team")


def test_cost_per_accepted_artifact(demo_db: Path) -> None:
    row = {r.key: r for r in load_report([demo_db]).rows("run")}[CAREFUL].as_dict()
    assert row["accepted_ai_artifacts"] == 4
    assert row["cost_per_accepted_usd"] == pytest.approx(0.01098 / 4)
    assert row["first_pass_rate"] == 0.75


def test_filters(demo_db: Path) -> None:
    assert [r.run_id for r in load_report([demo_db], run=HASTY).runs] == [HASTY]
    assert load_report([demo_db], line="other").runs == []
    assert len(load_report([demo_db], since=parse_since("2026-01-01")).runs) == 3
    assert load_report([demo_db], since=parse_since("2999-01-01T00:00:00")).runs == []
    with pytest.raises(ValueError):
        parse_since("yesterday")
    with pytest.raises(FileNotFoundError):
        load_report([demo_db.parent / "missing.db"])


# ------------------------------------------------------------------ broken chains


def _tamper(path: Path, run_id: str, seq: int, **changes: Any) -> None:
    """What an attacker with write access does: drop the append-only trigger and edit."""
    conn = sqlite3.connect(path)
    conn.execute("DROP TRIGGER audit_no_update")
    text = conn.execute(
        "SELECT record FROM audit WHERE run_id = ? AND seq = ?", (run_id, seq)
    ).fetchone()[0]
    record = json.loads(text)
    record["data"].update(changes)
    conn.execute(
        "UPDATE audit SET record = ? WHERE run_id = ? AND seq = ?",
        (json.dumps(record), run_id, seq),
    )
    conn.commit()
    conn.close()


def test_tampered_chain_contributes_no_numbers(demo_db: Path, capsys: Any) -> None:
    calls = [r for r in _recorded()[CAREFUL] if r.type == "llm.call"]
    _tamper(demo_db, CAREFUL, calls[0].seq, cost_usd=0.000001)  # hide spend
    report = load_report([demo_db])
    assert [r.run_id for r in report.untrusted] == [CAREFUL]
    assert "altered" in (report.untrusted[0].integrity_error or "")
    assert report.totals().spend.usd == pytest.approx(0.00727 + 0.05858)  # careful left out
    assert report.untrusted[0].spend.usd == 0
    table = render(report, "run", "table")
    assert "UNTRUSTED" in table and CAREFUL in table and "No numbers" in table
    payload = json.loads(render(report, "run", "json"))
    assert payload["trustworthy"] is False
    assert CAREFUL not in {row["run"] for row in payload["rows"]}
    csv_text = render(report, "run", "csv")
    assert "altered" in csv_text.splitlines()[-1]
    assert main(["costs", "report", "--db", str(demo_db)]) == 2
    assert "UNTRUSTED" in capsys.readouterr().out
    assert main(["costs", "recommend", "--db", str(demo_db)]) == 2


def test_broken_chain_ignores_line_filter(demo_db: Path) -> None:
    _tamper(demo_db, HASTY, 0, line="something_else")
    report = load_report([demo_db], line="unrelated")
    assert [r.run_id for r in report.runs] == [HASTY]  # its line cannot be trusted either


def test_truncated_chain_is_reported_open(tmp_path: Path) -> None:
    runs = _recorded()
    runs = {CAREFUL: runs[CAREFUL][:-1]}  # closing record cut off
    report = load_report([_db(tmp_path, runs)])
    run = report.trusted[0]
    assert not run.sealed and run.reconciles is None
    assert "OPEN" in render(report, "run", "table")


def test_wrong_hmac_key_is_untrusted(demo_db: Path) -> None:
    report = load_report([demo_db], key=b"not the key")  # demo chains are not signed
    assert len(report.untrusted) == 3 and not report.trusted


# ------------------------------------------------------------------ engine chains


def test_edit_and_final_rejection(line: LineDef, llm: SimulatedLLM) -> None:
    store = SqliteAuditStore(":memory:")
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=llm,
        audit_store=store,
        clock=SimClock(),
        simulated=True,
    )
    run = engine.start(line, triggered_by=BOB, initial={"topic": "x"}, run_id="edit-run")
    assert run.pending_gate is not None
    aid = run.pending_gate.artifact_ids[0]
    engine.decide(
        run,
        run.pending_gate.id,
        principal=ALICE,
        decision="edit",
        replacements={aid: {"text": "fixed by alice"}},
    )
    assert run.pending_gate is not None
    engine.decide(run, run.pending_gate.id, principal=ERIN, decision="approve")
    stats = analyse_run(store.records("edit-run"))
    assert stats is not None and stats.status == "completed"
    d = stats.stations["draft"].outcome
    assert (d.edits, d.approvals, d.rejections) == (1, 1, 0)
    assert d.reviewed_attempts == 1 and d.first_pass_attempts == 0  # an edit is not a pass
    # the toy station proposes two artifacts: one approved as is, one replaced by the edit
    assert d.accepted_ai_artifacts == 2
    assert d.rework_usd == 0

    run2 = engine.start(line, triggered_by=BOB, initial={"topic": "y"}, run_id="reject-run")
    for _ in range(2):  # max_retries: 1, so the second rejection ends the run
        assert run2.pending_gate is not None
        engine.decide(
            run2, run2.pending_gate.id, principal=ALICE, decision="reject", note="not good"
        )
    stats2 = analyse_run(store.records("reject-run"))
    assert stats2 is not None and stats2.status == "rejected"
    assert stats2.outcome.accepted_ai_artifacts == 0
    assert stats2.outcome.rework_usd == pytest.approx(stats2.spend.usd)  # all of it
    assert stats2.reconciles


def _manual(run_id: str, *items: tuple[str, str, dict[str, Any]]) -> list[AuditRecord]:
    store = SqliteAuditStore(":memory:")
    log = AuditLog(run_id, store)
    log.append("run.started", "bob", line="manual", budget_usd=1.0)
    for type_, actor, data in items:
        log.append(type_, actor, **data)
    return store.records(run_id)


def test_failed_charges_counted_once_and_unknown_prices() -> None:
    call = {
        "station": "s",
        "provider": "acme",
        "model": "m1",
        "tokens_in": 10,
        "tokens_out": 10,
        "cost_usd": 0.2,
        "latency_ms": 50,
        "cost_basis": "cap",
        "cost_known": False,
    }
    records = _manual(
        "r1",
        ("station.started", "agent:s", {"station": "s", "attempt": 1, "consumed": []}),
        ("llm.call", "agent:s", call),
        ("llm.call_failed", "agent:s", {"station": "s", "provider": "acme", "charged_usd": 0.1}),
        ("station.failed", "agent:s", {"station": "s", "charged_usd": 0.1}),  # same charge
        ("run.ended", "magister", {"status": "failed", "cost_usd": 0.3}),
    )
    stats = analyse_run(records)
    assert stats is not None and stats.reconciles
    assert stats.spend.usd == pytest.approx(0.3)
    assert stats.spend.failed_calls == 1 and stats.spend.failed_usd == pytest.approx(0.1)
    assert stats.spend.unknown_price_calls == 1
    assert stats.spend.unknown_price_share == pytest.approx(0.2 / 0.3)
    assert stats.outcome.no_output_usd == pytest.approx(0.3)

    lost = _manual(  # the billed call's own record could not be written
        "r2",
        ("station.started", "agent:s", {"station": "s", "attempt": 1, "consumed": []}),
        ("station.failed", "agent:s", {"station": "s", "charged_usd": 0.05}),
        ("run.ended", "magister", {"status": "failed", "cost_usd": 0.05}),
    )
    stats2 = analyse_run(lost)
    assert stats2 is not None and stats2.spend.usd == pytest.approx(0.05) and stats2.reconciles

    items = recommend(Report([stats]))
    rules = {i.rule for i in items}
    assert {"unknown_prices", "failed_call_charges", "spend_without_output"} <= rules


def test_mismatch_with_closing_record(tmp_path: Path) -> None:
    records = _manual(
        "r3",
        (
            "llm.call",
            "agent:s",
            {
                "station": "s",
                "provider": "p",
                "model": "m",
                "tokens_in": 1,
                "tokens_out": 1,
                "cost_usd": 0.1,
                "latency_ms": 1,
            },
        ),
        ("run.completed", "magister", {"status": "completed", "cost_usd": 0.5}),
    )
    db = _db(tmp_path, {"r3": records})
    report = load_report([db])
    assert [r.run_id for r in report.unreconciled] == ["r3"]
    assert "MISMATCH" in render(report, "run", "table")
    assert main(["costs", "report", "--db", str(db)]) == 2


def test_control_chain_is_skipped(tmp_path: Path) -> None:
    store = SqliteAuditStore(":memory:")
    log = AuditLog("control", store)
    log.append("run.started", "magister", line="__control__", control=True)
    assert analyse_run(store.records("control")) is None


# ------------------------------------------------------------------ recommendations


def test_recommendations_on_demo_chains(demo_db: Path) -> None:
    report = load_report([demo_db])
    items = {(i.rule, i.subject): i for i in recommend(report)}
    rework = items[("high_rework", f"{LINE}/propose_rules")]
    assert rework.sufficient and rework.simulated
    assert rework.evidence["rework_share"] == pytest.approx(0.00622 / 0.01673, abs=1e-4)
    assert items[("budget_tight", LINE)].evidence["budget_stops"] == 1
    assert items[("spend_without_output", f"{LINE}/generate_tests")].sufficient
    cheap = items[("cheaper_model_candidate", f"{LINE}/profile")]
    assert not cheap.sufficient  # 3 reviews < 5: a signal, not a recommendation
    assert cheap.as_dict()["decided_by"].startswith("a human")
    loose = {(i.rule, i.subject): i for i in recommend(report, Thresholds(min_reviews=3))}
    assert loose[("cheaper_model_candidate", f"{LINE}/profile")].sufficient
    strict = recommend(report, Thresholds(expensive_usd_per_mtok=1000.0))
    assert "cheaper_model_candidate" not in {i.rule for i in strict}
    text = render_recommendations(report, recommend(report))
    assert "a human decides" in text and "too little evidence" in text
    assert "evidence:" in text and "[simulated spend]" in text


def test_budget_far_above_spend() -> None:
    runs = []
    for n in range(3):
        records = _manual(
            f"b{n}",
            (
                "llm.call",
                "agent:s",
                {
                    "station": "s",
                    "provider": "p",
                    "model": "m",
                    "tokens_in": 1,
                    "tokens_out": 1,
                    "cost_usd": 0.01,
                    "latency_ms": 1,
                },
            ),
            ("run.completed", "magister", {"status": "completed", "cost_usd": 0.01}),
        )
        stats = analyse_run(records)
        assert stats is not None
        runs.append(stats)
    items = recommend(Report(runs))
    far = [i for i in items if i.rule == "budget_far_above_spend"]
    assert len(far) == 1 and far[0].sufficient and not far[0].simulated
    assert far[0].evidence["max_utilisation"] == pytest.approx(0.01)


# ------------------------------------------------------------------ CLI


def test_cli_formats(demo_db: Path, capsys: Any) -> None:
    assert main(["costs", "report", "--db", str(demo_db), "--by", "line"]) == 0
    out = capsys.readouterr().out
    assert LINE in out and "TOTAL" in out and "simulated costs" in out
    assert (
        main(
            [
                "costs",
                "report",
                "--db",
                str(demo_db),
                "--format",
                "json",
                "--run",
                CAREFUL,
                "--by",
                "run",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["trustworthy"] is True and payload["rows"][0]["run"] == CAREFUL
    assert main(["costs", "report", "--db", str(demo_db), "--format", "csv"]) == 0
    assert capsys.readouterr().out.startswith("station,runs,model_spend,spend_usd")
    assert (
        main(["costs", "recommend", "--db", str(demo_db), "--format", "json", "--min-reviews", "3"])
        == 0
    )
    recs = json.loads(capsys.readouterr().out)["recommendations"]
    assert any(r["rule"] == "cheaper_model_candidate" for r in recs)
    assert main(["costs", "recommend", "--db", str(demo_db), "--format", "csv"]) == 0
    assert capsys.readouterr().out.startswith("rule,subject")


def test_cli_errors(demo_db: Path, tmp_path: Path, capsys: Any) -> None:
    assert main(["costs", "report", "--db", str(tmp_path / "none.db")]) == 1
    assert main(["costs", "report", "--db", str(demo_db), "--since", "soon"]) == 1
    assert main(["costs", "report", "--db", str(demo_db), "--run", "nope"]) == 1
    err = capsys.readouterr().err
    assert "no audit database" in err and "not a date" in err and "no runs found" in err


def test_two_databases_from_two_demo_runs(tmp_path: Path) -> None:
    runs = _recorded()
    a = _db(tmp_path, {CAREFUL: runs[CAREFUL]}, "a.db")
    b = _db(tmp_path, {HASTY: runs[HASTY]}, "b.db")
    report = load_report([a, b])
    assert {r.run_id for r in report.trusted} == {CAREFUL, HASTY}
    assert {r.source for r in report.trusted} == {str(a), str(b)}


def test_odd_contents_in_a_consistent_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without an HMAC key anyone can write a chain that verifies; odd values must not crash
    # the report, and are never counted as money.
    records = _manual(
        "odd",
        ("station.started", "agent:s", {"station": "s", "attempt": 1, "consumed": "x"}),
        ("llm.call", "agent:s", {"station": "s", "cost_usd": "lots", "tokens_in": None}),
        ("gate.decided", "alice", {"decision": ["reject"], "artifacts": {"a": 1}}),
    )
    stats = analyse_run(records)
    assert stats is not None and stats.trusted
    assert stats.spend.usd == 0 and stats.spend.calls == 1

    def boom(*_: Any) -> None:
        raise TypeError("unexpected")

    monkeypatch.setattr("magister.finops._apply_decision", boom)
    bad = analyse_run(records)
    assert bad is not None and not bad.trusted
    assert bad.integrity_error == "unexpected record contents (TypeError)"


def test_json_outputs_are_versioned(demo_db: Path) -> None:
    report = load_report([demo_db])
    assert json.loads(render(report, "run", "json"))["format"] == "magister.finops.report/1"
    recs = json.loads(render_recommendations(report, recommend(report), "json"))
    assert recs["format"] == "magister.finops.recommendations/1"


def test_load_report_accepts_store_objects(tmp_path: Path) -> None:
    from magister.audit import MemoryAuditStore

    memory = MemoryAuditStore()
    for rec in _recorded()[CAREFUL]:
        memory.append(rec)
    sqlite_store = SqliteAuditStore(_db(tmp_path, {HASTY: _recorded()[HASTY]}))
    try:
        report = load_report([memory, sqlite_store])
        assert {r.run_id for r in report.trusted} == {CAREFUL, HASTY}
        assert {r.source for r in report.trusted} == {"MemoryAuditStore#0", "SqliteAuditStore#1"}
        assert sqlite_store.run_ids() == [HASTY]  # the caller's store is left open
    finally:
        sqlite_store.close()

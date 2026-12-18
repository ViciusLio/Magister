"""ADR 0008: the record flag `simulated` means a full rehearsal; `run.started` states whether the
model and the people were simulated whenever the flag is false; old chains still verify."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from magister import (
    AuditRecord,
    Engine,
    LineDef,
    MemoryAuditStore,
    RunStatus,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    verify_records,
)
from magister.audit import run_provenance
from magister.cli import main
from magister.llm import LLMResponse

from .conftest import ALICE, BOB, TOY_LINE, draft, publish

FIXTURE = Path(__file__).parent / "data" / "pre_adr0008_chains.jsonl"
FIXTURE_KEY = b"k" * 32
TOPIC = {"topic": "x"}  # the HMAC key the fixture was written with (tests only)


class LiveStandIn:
    """A BudgetAware adapter that does not declare `simulated`: what a real provider is."""

    provider = "openai"

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.01

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        return self.complete(system=system, prompt=prompt, station_id=station_id)

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return LLMResponse("live draft", "openai", "gpt-x", "gpt-x-1", 10, 5, 0.004, 3)


def start(model: Any, **kwargs: Any) -> Any:
    engine = Engine({"draft": draft, "publish": publish}, llm=model, clock=SimClock())
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=BOB, initial=TOPIC, **kwargs)
    assert run.status is RunStatus.AWAITING_GATE
    return run


def sim() -> SimulatedLLM:
    return SimulatedLLM({"draft": ["a draft"]})


@pytest.mark.parametrize(
    ("model", "people", "flag", "fields"),
    [
        (sim, True, True, None),  # demo data: full rehearsal, nothing added
        (LiveStandIn, True, False, (False, True)),  # demo data --live
        (sim, False, False, (True, False)),  # Control Room
        (LiveStandIn, False, False, (False, False)),  # production
    ],
)
def test_each_combination_is_labelled_truthfully(
    model: Any, people: bool, flag: bool, fields: tuple[bool, bool] | None
) -> None:
    run = start(model(), people_simulated=people)
    records = run.audit.records()
    assert all(r.simulated is flag for r in records)
    first = records[0].data
    if fields is None:
        assert "model_simulated" not in first and "people_simulated" not in first
    else:
        assert (first["model_simulated"], first["people_simulated"]) == fields
    assert (run.model_simulated, run.people_simulated) == (model is sim, people)
    prov = run_provenance(records)
    assert (prov.model_simulated, prov.people_simulated) == (model is sim, people)
    assert prov.declared is (fields is not None)
    run.audit.verify()


def test_the_model_follows_the_adapter_not_the_keyword() -> None:
    """The old keyword `simulated=True` means the people; a live model is never a simulation."""
    run = start(LiveStandIn(), simulated=True)
    first = run.audit.records()[0]
    assert first.simulated is False
    assert first.data["model_simulated"] is False and first.data["people_simulated"] is True


def test_people_simulated_and_the_old_keyword_must_be_booleans_and_agree() -> None:
    """Review finding 8: no truthy strings or numbers, no contradicting keywords."""
    engine = Engine({"draft": draft, "publish": publish}, llm=sim(), people_simulated=True)
    line = LineDef.from_yaml(TOY_LINE)
    assert engine.start(line, triggered_by=BOB, initial=TOPIC).audit.records()[0].simulated
    run = engine.start(line, triggered_by=BOB, initial=TOPIC, people_simulated=False)
    assert run.audit.records()[0].data["people_simulated"] is False
    odds: list[Any] = ["no", "false", 1, 0, [], 2.5]
    for odd in odds:
        with pytest.raises(TypeError):
            engine.start(line, triggered_by=BOB, initial=TOPIC, people_simulated=odd)
        with pytest.raises(TypeError):
            Engine({}, simulated=odd)
    with pytest.raises(ValueError, match="disagree"):
        engine.start(line, triggered_by=BOB, simulated=True, people_simulated=False)
    with pytest.raises(ValueError, match="disagree"):
        Engine({}, simulated=False, people_simulated=True)


def test_the_control_chain_follows_the_people() -> None:
    real = Engine({}, people_simulated=False).control_log().records()[0]
    rehearsal = Engine({}, simulated=True).control_log().records()[0]
    assert real.simulated is False and rehearsal.simulated is True


def _fixture_records() -> dict[str, list[AuditRecord]]:
    chains: dict[str, list[AuditRecord]] = {}
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        rec = AuditRecord.from_json(line)
        chains.setdefault(rec.run_id, []).append(rec)
    return chains


def test_chains_written_before_adr_0008_still_verify_and_read_as_legacy(tmp_path: Path) -> None:
    """The fixture was written by the code on main before ADR 0008 (a Control Room style run,
    simulated model and real people, and a --live style run), both flagged `simulated: true`."""
    chains = _fixture_records()
    assert set(chains) == {"old-control-room", "old-live"}
    for records in chains.values():
        assert all(r.simulated for r in records)
        assert "model_simulated" not in records[0].data
        verify_records(records, key=FIXTURE_KEY, require_sealed=True)
    old_room = run_provenance(chains["old-control-room"])
    assert (old_room.model_simulated, old_room.people_simulated, old_room.declared) == (
        True,
        True,  # not recoverable from the chain: ADR 0008 says to assume real people
        False,
    )
    old_live = run_provenance(chains["old-live"])
    assert old_live.model_simulated is False  # an llm.call names a real provider
    assert old_live.label() == "model live, people simulated (flag only)"

    # Also from an SQLite database, through the CLI.
    db = tmp_path / "old.db"
    store = SqliteAuditStore(db)
    for records in chains.values():
        for r in records:
            store.append(r)
    store.close()
    key_file = tmp_path / "key"
    key_file.write_bytes(FIXTURE_KEY)
    assert main(["audit", "verify", "--db", str(db), "--key-file", str(key_file)]) == 0


def test_tampering_with_the_new_fields_breaks_the_chain() -> None:
    run = start(sim(), people_simulated=False)
    records = run.audit.records()
    forged = json.loads(records[0].to_json())
    forged["data"]["people_simulated"] = True
    tampered = [AuditRecord(**forged), *records[1:]]
    with pytest.raises(Exception, match="altered"):
        verify_records(tampered)


def test_cli_verify_prints_the_provenance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "a.db"
    store = SqliteAuditStore(db)
    engine = Engine(
        {"draft": draft, "publish": publish}, llm=sim(), clock=SimClock(), audit_store=store
    )
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=BOB, initial=TOPIC, run_id="room")
    request = run.pending_gate
    assert request is not None
    engine.decide(run, request.id, principal=ALICE, decision="approve")
    assert run.status is RunStatus.COMPLETED
    store.close()
    assert main(["audit", "verify", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK    room") and "model simulated, people real" in out


def test_run_provenance_needs_records() -> None:
    from magister.errors import AuditIntegrityError

    with pytest.raises(AuditIntegrityError):
        run_provenance([])
    assert MemoryAuditStore().run_ids() == []

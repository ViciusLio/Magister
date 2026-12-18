"""ADR 0010 section 2 with real adapters: the provider cap holds across processes when the
ledger is an SQLite file, crashes are charged as worst case, and the CLI takes `--ledger`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import magister.live.ledger as ledger_module
from magister.cli import main
from magister.live import ModelRegistry
from magister.live.adapters import BudgetExceededError
from magister.live.config import load_models_config
from magister.live.ledger import SqliteLedgerStore

from .conftest import KEY, FakeProvider, openai_ok, write_config

CAP = "    budget_usd: 0.01\n"


def _registry(tmp_path: Path, fake: FakeProvider, env: Any, ledger: Path) -> ModelRegistry:
    config = load_models_config(write_config(tmp_path / "m.yaml", fake, CAP))
    return ModelRegistry(config, env, ledger=ledger)


def test_spend_survives_a_restart_and_the_cap_still_holds(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    db = tmp_path / "ledger.db"
    reg = _registry(tmp_path, fake, env, db)
    adapter = reg.adapter("fakeai", sleep=lambda s: None)
    # worst case of one attempt: (bytes + 64) * 1/1M + 100 * 10/1M, about 0.0011
    fake.replies = [openai_ok(tokens_in=100, tokens_out=50) for _ in range(5)]
    for _ in range(5):
        adapter.complete(system="s", prompt="p", station_id="x")
    spent = reg.ledger("fakeai").spent_usd
    assert spent == pytest.approx(5 * (100 * 1.0 + 50 * 10.0) / 1_000_000)
    reg.close()

    again = _registry(tmp_path, fake, env, db)  # a new process: the spend is still there
    assert again.ledger("fakeai").spent_usd == pytest.approx(spent)
    adapter = again.adapter("fakeai", sleep=lambda s: None)
    fake.replies = [openai_ok(tokens_in=100, tokens_out=100) for _ in range(20)]
    with pytest.raises(BudgetExceededError):
        for _ in range(20):
            adapter.complete(system="s", prompt="p", station_id="x")
    assert again.ledger("fakeai").spent_usd <= 0.01 + 1e-9
    again.close()


@pytest.mark.skipif(
    getattr(ledger_module, "fcntl", None) is None,
    reason="crash recovery needs POSIX advisory locks (fcntl); not available on Windows, where "
    "the reservation stays counted instead (tests/test_spend_ledger.py::test_without_fcntl_*)",
)
def test_a_call_in_flight_at_a_crash_is_charged_on_recovery(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    db = tmp_path / "ledger.db"
    reg = _registry(tmp_path, fake, env, db)
    adapter = reg.adapter("fakeai")
    worst = adapter.estimate_max_cost_usd(system="s", prompt="p")
    reg.ledger("fakeai").reserve_attempt(worst)  # what an attempt holds while it is sent
    reg.close()  # the process dies before the attempt settles
    recovered = SqliteLedgerStore(db)
    assert recovered.spent("fakeai") == pytest.approx(worst)
    recovered.close()


def test_without_fcntl_a_call_in_flight_at_a_crash_stays_counted(
    tmp_path: Path, fake: FakeProvider, env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Windows behaviour: no recovery, but the open reservation keeps counting (never
    under-counts), so the cap still holds after the crash."""
    monkeypatch.setattr(ledger_module, "fcntl", None)
    db = tmp_path / "ledger.db"
    reg = _registry(tmp_path, fake, env, db)
    worst = reg.adapter("fakeai").estimate_max_cost_usd(system="s", prompt="p")
    reg.ledger("fakeai").reserve_attempt(worst)
    reg.close()  # the process dies before the attempt settles
    reopened = SqliteLedgerStore(db)
    assert reopened.recovered == []
    assert reopened.spent("fakeai") + reopened.reserved("fakeai") == pytest.approx(worst)
    reopened.close()


def test_cli_models_check_and_list_take_a_ledger(
    tmp_path: Path,
    fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    cfg = write_config(tmp_path / "m.yaml", fake, CAP)
    db = tmp_path / "ledger.db"
    fake.replies = [openai_ok(tokens_in=10, tokens_out=2)]
    assert main(["models", "--models", str(cfg), "--ledger", str(db), "check",
                 "--provider", "fakeai"]) == 0  # fmt: skip
    assert main(["models", "--models", str(cfg), "--ledger", str(db), "list"]) == 0
    out = capsys.readouterr().out
    assert "spent $0.000030" in out and KEY not in out
    store = SqliteLedgerStore(db)
    assert store.spent("fakeai") == pytest.approx(0.00003)
    store.close()
    assert KEY.encode() not in db.read_bytes()

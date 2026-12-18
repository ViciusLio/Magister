"""ADR 0008 test 1: the audit chains of `magister demo data` (full rehearsals) are byte-identical
to those written before ADR 0008. The heads in `BEFORE_ADR_0023` were produced by the code on
main at 837e26b; a head covers every byte of every record of the chain.

ADR 0023 gave two stations of the line their own model tier (`small`, `max_tokens: 512`): that
is another line (another fingerprint, `sim-1:small` in their `llm.call` records, a
`model_routing` table in `run.started`), so its chains
have new heads (`GOLDEN`). The same line without those fields must still give the old bytes:
the per-station model fields change nothing for a line that does not use them.

The first real-provider test (docs/real-provider-test.md) gave every AI station its own
`max_tokens` (profile 2048, propose_rules 4096, generate_tests 2048, inspect 1024): another
line fingerprint again, so `GOLDEN` was renewed; `BEFORE_ADR_0023` did not change."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from magister.audit import run_provenance
from magister.line import LineDef

from magister_data import scenario
from magister_data.scenario import run_scenario

BEFORE_ADR_0023 = {
    ("careful", False): (42, "2793137138357b7ac706d5566325cb0746ff76c671d0d86bc24d7ed26aa00490"),
    ("hasty", False): (33, "cf6a25b1ab7db08c66779308b8fc78f9ec8bf2f3ad06efe2cf26ca0e5f3dec3d"),
    ("absent", False): (9, "8004100c27950c0b9cb6bee50eb04a2291c34d5360c44b0acba2293782b7592d"),
    ("careful", True): (47, "64deba2b697044de9b65a6cbb7d564c6fbff9c4babed76ea06fc6c5ac9597ae1"),
    ("hasty", True): (38, "e69f45aff4296b564d3531747c7c476197a60a52151de1f18322e94602b49f87"),
    ("rubberstamp", False): (
        35,
        "4e8d302f991e86b3969fb46c4d32ce2350e6357e44faef3e4f3baaf81447ef63",
    ),
}

GOLDEN = {
    ("careful", False): (42, "6fb0873b9ac974f684f937a9f1150c8c66f50880c668a29bd1490496036814a4"),
    ("hasty", False): (33, "22b2f6f7f7168fea1541f259a3c562750374166ed916317e374eca3a7ffa0c37"),
    ("absent", False): (9, "209341caa2207ad725fa2cf7c04375f5d10032f7e1e3d080793d62787aa96920"),
    ("careful", True): (47, "a16b5f3a03426187a2943c3e6e50aac3dce8c60d26891b1e5dc71bf11d079bca"),
    ("hasty", True): (38, "83cc4943c46982e0f72ce59fb8923bcd248eacb92c90e9af5df87c2fb359f44b"),
    ("rubberstamp", False): (
        35,
        "dd493488cfa4f1b63d9087fc555b35b56f056f3c10a9a69101d7b35dae7fe3e0",
    ),
}


_LOAD_LINE = scenario.load_line


def _without_station_models() -> LineDef:
    line = _LOAD_LINE()
    data = line.model_dump()
    data["stations"] = [
        {k: v for k, v in st.items() if k not in ("model", "max_tokens")} for st in data["stations"]
    ]
    return LineDef.from_dict(data)


@pytest.mark.parametrize(("persona", "chaos"), sorted(BEFORE_ADR_0023))
def test_the_line_without_station_models_keeps_its_old_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, persona: str, chaos: bool
) -> None:
    monkeypatch.setattr(scenario, "load_line", _without_station_models)
    result = run_scenario(tmp_path / "out", persona=persona, chaos=chaos, out=io.StringIO())
    assert result.audit_ok
    assert (len(result.records), result.audit_head) == BEFORE_ADR_0023[(persona, chaos)]


def test_the_small_tier_shows_in_the_records(tmp_path: Path) -> None:
    result = run_scenario(tmp_path / "out", persona="careful", out=io.StringIO())
    models = {(r.data["station"], r.data["model"]) for r in result.records if r.type == "llm.call"}
    assert models == {
        ("profile", "sim-1"),
        ("propose_rules", "sim-1"),
        ("generate_tests", "sim-1:small"),
        ("inspect", "sim-1:small"),
    }


@pytest.mark.parametrize(("persona", "chaos"), sorted(GOLDEN))
def test_rehearsal_chains_keep_their_bytes(tmp_path: Path, persona: str, chaos: bool) -> None:
    result = run_scenario(tmp_path / "out", persona=persona, chaos=chaos, out=io.StringIO())
    assert result.audit_ok
    assert (len(result.records), result.audit_head) == GOLDEN[(persona, chaos)]
    assert all(r.simulated for r in result.records)
    assert "model_simulated" not in result.records[0].data
    provenance = run_provenance(result.records)
    assert provenance.rehearsal and not provenance.declared

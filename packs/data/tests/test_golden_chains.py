"""ADR 0008 test 1: the audit chains of `magister demo data` (full rehearsals) are byte-identical
to those written before ADR 0008. The heads below were produced by the code on main at 837e26b;
a head covers every byte of every record of the chain."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from magister.audit import run_provenance

from magister_data.scenario import run_scenario

GOLDEN = {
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


@pytest.mark.parametrize(("persona", "chaos"), sorted(GOLDEN))
def test_rehearsal_chains_keep_their_bytes(tmp_path: Path, persona: str, chaos: bool) -> None:
    result = run_scenario(tmp_path / "out", persona=persona, chaos=chaos, out=io.StringIO())
    assert result.audit_ok
    assert (len(result.records), result.audit_head) == GOLDEN[(persona, chaos)]
    assert all(r.simulated for r in result.records)
    assert "model_simulated" not in result.records[0].data
    provenance = run_provenance(result.records)
    assert provenance.rehearsal and not provenance.declared

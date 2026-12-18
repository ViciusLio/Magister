"""Scripted (simulated) models wait for a note that says one thing; people write it in their
own language. Dress-rehearsal blocker (17/12): an Italian note at gate_rules failed the run."""

from __future__ import annotations

from typing import Any

import pytest

from magister.hosting import discover_lines

from .conftest import MakeServer, Server, bearer

IT_NOTE = "R5 scarta le righe negative, ma sono resi: tienile."


@pytest.fixture
def retail(make_server: MakeServer) -> Server:
    pytest.importorskip("magister_data")
    found, _ = discover_lines()
    return make_server(lines={"retail_sales": found["retail_sales"]})


def _run(server: Server, rid: str) -> dict[str, Any]:
    body: dict[str, Any] = server.client.get(f"/api/v1/runs/{rid}", headers=bearer("anna")).json()
    return body


def _to_rules(server: Server) -> str:
    rid: str = server.start("retail_sales", who="anna")["id"]
    assert server.decide(rid, "vera", "approve", note="ok").status_code == 200
    assert server.gate(rid)["gate_id"] == "gate_rules"
    return rid


@pytest.mark.parametrize(
    "note",
    [
        IT_NOTE,
        "R5 scarta le righe negative, ma sono resi: tienili e segnalali come resi.",  # suggested
        "R5 drops the negative rows, but they are refunds: keep them and flag them as refunds.",
        "Le righe negative sono rimborsi.",
    ],
)
def test_a_note_in_either_language_reworks_r5_and_the_run_completes(
    retail: Server, note: str
) -> None:
    rid = _to_rules(retail)
    res = retail.decide(rid, "vera", "reject", note=note)
    assert res.status_code == 200, res.text
    assert retail.gate(rid)["gate_id"] == "gate_rules"  # the agent revised the rules
    revised = str(retail.gate(rid)["artifacts"])
    assert "flag_refunds" in revised
    assert retail.decide(rid, "vera", "approve", note="ok").status_code == 200
    assert retail.decide(rid, "vera", "approve", note="ok").json()["status"] == "completed"


def test_the_cards_carry_a_suggested_note_per_gate(retail: Server) -> None:
    for lang, word in (("en", "refunds"), ("it", "sono resi")):
        cards = retail.client.get(
            "/api/v1/visual/usecases", params={"lang": lang}, headers=bearer("anna")
        ).json()["cards"]
        data = next(c for c in cards if c["pack"] == "data")
        assert word in data["notes"]["gate_rules"]
        assert "inglese" not in str(data["hints"])  # no more "write it in English"


def test_a_note_the_script_does_not_know_is_said_in_plain_words(retail: Server) -> None:
    rid = _to_rules(retail)
    retail.decide(rid, "vera", "reject", note="Non mi convince.")
    assert _run(retail, rid)["status"] == "failed"
    for lang, words in (("en", "only scripted answers"), ("it", "solo risposte scritte")):
        coach = retail.client.get(
            f"/api/v1/visual/runs/{rid}/coach", params={"lang": lang}, headers=bearer("anna")
        ).json()
        assert words in (coach["reason"] or "")
        assert "has no entry matching" in (coach["reason_raw"] or "")  # behind the toggle

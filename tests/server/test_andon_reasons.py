"""Agents never see Andon reasons (the Architect's decision of 2026-12-17, ADR 0020): not in
the Control Room API, not in the visual views. People with a role read them as before."""

from __future__ import annotations

import pytest

from .conftest import Server, bearer

RUN_REASON = "RUN-ANDON-REASON-supplier-called"
GLOBAL_REASON = "GLOBAL-ANDON-REASON-fire-drill"
RELEASE_REASON = "RELEASE-REASON-supplier-confirmed"


def _stop(server: Server) -> tuple[str, str]:
    stopped = server.start()["id"]
    res = server.client.post(
        f"/api/v1/runs/{stopped}/andon",
        json={"reason": RUN_REASON, "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 200, res.text
    released = server.start()["id"]
    for path, body in (
        (f"/api/v1/runs/{released}/andon", {"reason": RUN_REASON, "confirm": True}),
        (f"/api/v1/runs/{released}/andon/release", {"reason": RELEASE_REASON, "confirm": True}),
    ):
        res = server.client.post(path, json=body, headers=bearer("marco"))
        assert res.status_code == 200, res.text
    res = server.client.post(
        "/api/v1/andon", json={"reason": GLOBAL_REASON, "confirm": True}, headers=bearer("marco")
    )
    assert res.status_code == 200, res.text
    return stopped, released


def _paths(stopped: str, released: str) -> list[str]:
    return [
        "/api/v1/runs",
        "/api/v1/andon",
        f"/api/v1/runs/{stopped}",
        f"/api/v1/runs/{released}",
        f"/api/v1/runs/{stopped}?types=andon.,run.",
    ]


@pytest.mark.parametrize("who", ["bot", "ci"])
def test_the_control_room_api_withholds_andon_reasons_from_agents(server: Server, who: str) -> None:
    stopped, released = _stop(server)
    for path in _paths(stopped, released):
        res = server.client.get(path, headers=bearer(who))
        assert res.status_code == 200, (path, res.text)
        for secret in (RUN_REASON, GLOBAL_REASON, RELEASE_REASON):
            assert secret not in res.text, (path, secret)
    # The structure stays: the run is stopped, by whom, and the records are all there.
    detail = server.client.get(f"/api/v1/runs/{stopped}", headers=bearer(who)).json()
    assert detail["status"] == "stopped" and detail["andon"]["by"] == "marco"
    assert detail["andon"]["reason"] == "" and detail["end_reason"] is None
    pulled = [r for r in detail["timeline"] if r["type"] == "andon.pulled"]
    assert pulled and all("reason" not in r["data"] for r in pulled)
    state = server.client.get("/api/v1/andon", headers=bearer(who)).json()
    assert state["global_andon"]["by"] == "marco" and state["global_andon"]["reason"] == ""


@pytest.mark.parametrize("who", ["anna", "vera", "hugo", "marco"])
def test_people_with_a_role_still_read_andon_reasons(server: Server, who: str) -> None:
    stopped, released = _stop(server)
    detail = server.client.get(f"/api/v1/runs/{stopped}", headers=bearer(who)).json()
    assert detail["andon"]["reason"] == RUN_REASON
    assert any(r["data"].get("reason") == RUN_REASON for r in detail["timeline"])
    state = server.client.get("/api/v1/andon", headers=bearer(who)).json()
    assert state["global_andon"]["reason"] == GLOBAL_REASON
    text = server.client.get(f"/api/v1/runs/{released}", headers=bearer(who)).text
    assert RELEASE_REASON in text

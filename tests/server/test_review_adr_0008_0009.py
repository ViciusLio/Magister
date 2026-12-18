"""Regression tests for the second-model review of ADRs 0008 and 0009 (2026-12-04): Control Room
and real-browser findings. Engine findings are in tests/test_review_adr_0008_0009.py."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister import AuditRecord, LineDef, SimulatedLLM, SqliteAuditStore, StationContext
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMResponse

from .conftest import TOKENS, TOY, MakeServer, bearer, toy_lines
from .test_frontend import _browser, _serve

FIXTURE = Path(__file__).parent.parent / "data" / "pre_adr0008_chains.jsonl"
H = {name: bearer(name) for name in TOKENS}


def _edit(server_url: str, rid: str) -> dict[str, Any]:
    import httpx

    gate = httpx.get(f"{server_url}/api/v1/runs/{rid}/gate", headers=H["vera"]).json()
    res = httpx.post(
        f"{server_url}/api/v1/runs/{rid}/gates/{gate['request_id']}/decision",
        headers=H["vera"],
        json={
            "decision": "edit",
            "note": "fixed by vera",
            "seen_sha256": {a["id"]: a["content_sha256"] for a in gate["artifacts"]},
            "replacements": {"draft.text.v1": json.dumps("edited by vera")},
        },
    )
    assert res.status_code == 200, res.text
    after: dict[str, Any] = httpx.get(
        f"{server_url}/api/v1/runs/{rid}/gate", headers=H["hugo"]
    ).json()
    return after


@pytest.fixture
def live(tmp_path: Path) -> Iterator[str]:
    yield from _serve(tmp_path, toy_lines())


# ------------------------------------------------------------------ finding 1 (HIGH)
def test_f1_after_an_edit_a_second_person_can_approve_or_reject_from_the_page(live: str) -> None:
    import httpx

    runs = [
        httpx.post(f"{live}/api/v1/runs", json={"line": "toy"}, headers=H["marco"]).json()["id"]
        for _ in range(2)
    ]
    for rid in runs:
        gate = _edit(live, rid)
        assert [a["id"] for a in gate["artifacts"]] == ["draft.text.v2"]
        parent = next(a for a in gate["context"] if a["id"] == "draft.text.v1")
        assert parent["status"] == "superseded" and parent["bindable"] is False
        assert all(a["bindable"] for a in gate["acts_on"])
    pw, browser = _browser()
    posts: list[dict[str, Any]] = []
    try:
        page = browser.new_page(viewport={"width": 380, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda r: (
                posts.append(json.loads(r.post_data or "{}"))
                if r.method == "POST" and "/decision" in r.url
                else None
            ),
        )
        page.goto(live + "/")
        page.fill("#token", TOKENS["hugo"])
        page.click("button[type=submit]")
        page.wait_for_selector("#tabs:not([hidden])")
        for rid, button in ((runs[0], 0), (runs[1], 1)):  # approve, then reject
            page.goto(f"{live}/#/gates/{rid}")
            page.wait_for_selector(".decision")
            buttons = page.locator(".decision-actions button")
            assert not any(buttons.nth(i).is_disabled() for i in range(3))
            assert "shown for context only" in (page.text_content("main") or "")  # collapsed
            page.fill("#note", "second person decides")
            buttons.nth(button).click()
            page.wait_for_selector(".timeline")
        assert errors == []
    finally:
        browser.close()
        pw.stop()
    assert all("draft.text.v1" not in p.get("seen_context_sha256", {}) for p in posts)
    first = httpx.get(f"{live}/api/v1/runs/{runs[0]}", headers=H["marco"]).json()
    second = httpx.get(f"{live}/api/v1/runs/{runs[1]}", headers=H["marco"]).json()
    assert first["status"] == "completed"
    assert second["status"] == "awaiting_gate"  # rejected, routed back to draft, gate reopened
    decided = [r for r in second["timeline"] if r["type"] == "gate.decided"]
    assert [(d["actor"], d["data"]["decision"]) for d in decided] == [
        ("vera", "edit"),
        ("hugo", "reject"),
    ]


# ------------------------------------------------------------------ finding 2
def test_f2_an_undeclared_history_chain_gets_a_flag_only_chip(tmp_path: Path) -> None:
    store = SqliteAuditStore(tmp_path / "audit.db")
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        store.append(AuditRecord.from_json(line))
    store.close()
    served = _serve(tmp_path, toy_lines())
    url = next(served)
    try:
        pw, browser = _browser()
        try:
            page = browser.new_page(viewport={"width": 380, "height": 900})
            page.goto(url + "/")
            page.fill("#token", TOKENS["marco"])
            page.click("button[type=submit]")
            page.wait_for_selector("#tabs:not([hidden])")
            page.goto(f"{url}/#/runs/old-control-room")
            page.wait_for_selector(".timeline")
            chips = page.locator(".chip").all_inner_texts()
            assert any("flag only" in c and "people may be real" in c for c in chips), chips
            assert not any(c.startswith("simulated (model and people)") for c in chips), chips
        finally:
            browser.close()
            pw.stop()
    finally:
        next(served, None)


# ------------------------------------------------------------------ findings 5 and 6
PASS_THROUGH = """
name: pass
version: 1
budget_usd: 1.0
stations:
  - {id: fetch, kind: tool, handler: fetch, side_effect: read}
  - {id: bigdata, kind: tool, handler: bigdata, side_effect: read}
  - {id: draft, kind: agent, handler: draft, inputs: [fetch]}
  - {id: review, kind: gate, reviews: [draft], on_reject: end}
  - {id: prep, kind: tool, handler: prep, inputs: [bigdata], side_effect: read}
  - {id: publish, kind: tool, handler: publish, inputs: [prep, draft], side_effect: write}
"""


def _pass_spec() -> LineSpec:
    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            return {"text": ctx.llm.complete(system="s", prompt="p").text}

        return RunBundle(
            handlers={
                "fetch": lambda c: {"rows": 1},
                # 40 000 characters, 80 000 bytes: over the 64 KiB limit only in bytes
                "bigdata": lambda c: {"target": "s3://prod/ALL", "blob": "é" * 40000},
                "draft": draft,
                "prep": lambda c: {"payload": c.inputs["bigdata"]},
                "publish": lambda c: {"ok": True},
            },
            llm=SimulatedLLM({"draft": ["hello"]}),
            initial={"target": "prod"},
        )

    return LineSpec(
        name="pass", title="Pass", description="d", line=LineDef.from_yaml(PASS_THROUGH),
        simulated=True, build=build,
    )  # fmt: skip


def test_f5_f6_pass_through_inputs_initial_data_bytes_and_unseen(make_server: MakeServer) -> None:
    server = make_server(lines={"pass": _pass_spec()})
    rid = server.start("pass")["id"]
    gate = server.gate(rid, "vera")
    effect = gate["side_effects"][0]
    assert effect["station_id"] == "publish" and effect["pending"] == ["prep"]
    acts_on = {a["id"]: a for a in gate["acts_on"]}
    # what prep hands to publish is on the page (followed through the pending station)
    assert {"bigdata.target.v1", "bigdata.blob.v1"} <= set(acts_on)
    assert acts_on["bigdata.blob.v1"]["content"] is None  # 80 000 bytes > 64 KiB
    assert acts_on["bigdata.target.v1"]["content"] is not None
    assert json.loads(gate["initial"]["content"]) == {"target": "prod"}
    seen = {"bigdata.target.v1": acts_on["bigdata.target.v1"]["content_sha256"]}
    seen["@initial"] = gate["initial"]["sha256"]
    res = server.decide(
        rid, "vera", "approve", seen_context_sha256=seen, unseen_context=["bigdata.blob.v1"]
    )
    assert res.status_code == 200, res.text
    decided = next(r for r in server.records(rid) if r["type"] == "gate.decided")
    assert decided["data"]["seen_context_sha256"] == seen
    assert decided["data"]["unseen_context"] == ["bigdata.blob.v1"]


def test_f6_large_and_damaged_artifacts_on_the_page(tmp_path: Path) -> None:
    import httpx

    served = _serve(tmp_path, {"pass": _pass_spec()})
    url = next(served)
    try:
        rid = httpx.post(f"{url}/api/v1/runs", json={"line": "pass"}, headers=H["marco"])
        rid = rid.json()["id"]
        pw, browser = _browser()
        posts: list[dict[str, Any]] = []
        try:
            page = browser.new_page(viewport={"width": 380, "height": 900})
            page.on(
                "request",
                lambda r: (
                    posts.append(json.loads(r.post_data or "{}"))
                    if r.method == "POST" and "/decision" in r.url
                    else None
                ),
            )
            page.goto(url + "/")
            page.fill("#token", TOKENS["vera"])
            page.click("button[type=submit]")
            page.wait_for_selector("#tabs:not([hidden])")

            def damage(route: Any) -> None:  # the large, unshown artifact reported as altered
                response = route.fetch()
                body = response.json()
                for a in body["acts_on"]:
                    if a["content"] is None:
                        a["intact"] = False
                route.fulfill(response=response, body=json.dumps(body))

            page.route("**/gate", damage)
            page.goto(f"{url}/#/gates/{rid}")
            page.wait_for_selector(".decision")
            buttons = page.locator(".decision-actions button")
            assert all(buttons.nth(i).is_disabled() for i in range(3))
            page.unroute("**/gate")
            page.goto(f"{url}/#/gates")
            page.goto(f"{url}/#/gates/{rid}")
            page.wait_for_selector(".decision")
            alerts = page.locator("main [role=alert]").all_inner_texts()
            assert any("too large to show here" in a for a in alerts), alerts
            assert "null" not in page.locator("article.artifact").first.inner_text().split()
            page.click(".decision-actions button.primary >> nth=0")
            page.wait_for_selector(".timeline")
        finally:
            browser.close()
            pw.stop()
        assert posts[-1]["unseen_context"] == ["bigdata.blob.v1"]
        assert "bigdata.blob.v1" not in posts[-1]["seen_context_sha256"]
        assert "@initial" in posts[-1]["seen_context_sha256"]
    finally:
        next(served, None)


# ------------------------------------------------------------------ findings 9 and 10
class _Real:
    provider = "realco"

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.01

    def remaining_budget_usd(self) -> float | None:
        return 5.0

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        raise AssertionError("must not be called")

    def complete_bounded(self, **kw: Any) -> LLMResponse:
        raise AssertionError("must not be called")


def _spec(name: str, llm: Any, declared: bool) -> LineSpec:
    def build(workspace: Path) -> RunBundle:
        return RunBundle(
            handlers={"draft": lambda c: {"t": 1}, "publish": lambda c: {"ok": 1}},
            llm=llm,
            initial={},
        )

    return LineSpec(
        name=name, title=name, description="d", line=LineDef.from_yaml(TOY),
        simulated=declared, build=build,
    )  # fmt: skip


def test_f9_f10_the_room_checks_the_effective_adapter_and_explains_mismatches(
    make_server: MakeServer,
) -> None:
    server = make_server(
        lines={
            "nollm": _spec("nollm", None, True),
            "declared_live": _spec("declared_live", SimulatedLLM({}), False),
            "lying_spec": _spec("lying_spec", _Real(), True),
        }
    )

    def start(line: str) -> Any:
        return server.client.post("/api/v1/runs", json={"line": line}, headers=H["marco"])

    res = start("declared_live")
    assert res.status_code == 409 and "LineSpec.simulated is not True" in res.text
    res = start("lying_spec")
    assert res.status_code == 409 and "registered as simulated but its model adapter" in res.text
    room = server.client.app.state.magister.room  # type: ignore[attr-defined]
    room.engine._llm = _Real()  # an engine-level real adapter, bundle.llm is None
    res = start("nollm")
    assert res.status_code == 409 and "registered as simulated but its model adapter" in res.text
    assert server.store.run_ids() == []

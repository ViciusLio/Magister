"""The gate page of an evaluated station (ADR 0027, phase 1): every attempt, the check's verdict
and a diff, and a decision that must bind what the page showed."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import httpx

from magister import LineDef, SimulatedLLM, StationContext
from magister.evaluation import EvaluationContext
from magister.hosting import LineSpec, RunBundle

from .conftest import TOKENS, MakeServer, Server
from .test_frontend import _browser, _serve, _sign_in

EVALUATED = """
name: evaluated_toy
version: 1
budget_usd: 1.0
stations:
  - id: draft
    kind: agent
    handler: draft
    evaluate: {max_auto_retries: 2, max_attempt_bytes: 4000, check: no_typo}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 2}
"""


def _spec() -> LineSpec:
    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            reply = ctx.llm.complete(system="You draft.", prompt="draft something")
            return {"text": reply.text}

        def no_typo(ctx: EvaluationContext) -> list[dict[str, str]]:
            text = str(ctx.attempt["text"])
            return [{"code": "typo", "detail": "'teh' is a typo"}] if "teh" in text else []

        # A check takes an EvaluationContext, not a StationContext: `Any` for the mapping.
        handlers: dict[str, Any] = {"draft": draft, "no_typo": no_typo}
        return RunBundle(
            handlers=handlers,
            llm=SimulatedLLM({"draft": ["teh first draft", "the first draft"]}),
            initial={},
        )

    return LineSpec(
        name="evaluated_toy",
        title="Evaluated toy",
        description="A toy line with an automatic check.",
        line=LineDef.from_yaml(EVALUATED),
        simulated=True,
        build=build,
    )


def _server(make_server: MakeServer) -> Server:
    return make_server(lines={"evaluated_toy": _spec()})


def test_the_gate_shows_every_attempt_its_verdict_and_a_diff(make_server: MakeServer) -> None:
    server = _server(make_server)
    run = server.start("evaluated_toy")
    gate = server.gate(run["id"])
    [loop] = gate["evaluation"]
    assert loop["station"] == "draft" and loop["ended"] == "passed"
    first, second = loop["attempts"]
    assert (first["auto_attempt"], first["outcome"], first["failing"]) == (1, "fail", ["typo"])
    assert first["under_review"] is False and first["diff"] is None
    assert (second["outcome"], second["under_review"]) == ("pass", True)
    assert "-" in second["diff"] and "teh first draft" in second["diff"]
    # The page must bind the verdicts and the returned attempt, not only what is under review.
    assert first["verdict"]["id"] in gate["evaluation_sha256"]
    assert first["artifacts"][0]["id"] in gate["evaluation_sha256"]


def test_a_decision_that_does_not_bind_the_evaluation_is_refused(
    make_server: MakeServer,
) -> None:
    server = _server(make_server)
    run_id = server.start("evaluated_toy")["id"]
    assert server.decide(run_id, "vera", "approve").status_code >= 400
    seen = server.gate(run_id)["evaluation_sha256"]
    wrong = {k: "0" * 64 for k in seen}
    assert server.decide(run_id, "vera", "approve", seen_evaluation_sha256=wrong).status_code >= 400
    res = server.decide(run_id, "vera", "approve", seen_evaluation_sha256=seen)
    assert res.status_code == 200, res.text
    decided = [r for r in server.records(run_id) if r["type"] == "gate.decided"]
    assert decided[-1]["data"]["seen_evaluation_sha256"] == seen


def test_what_the_person_opened_is_recorded_as_sent(make_server: MakeServer) -> None:
    """An empty `unopened` says everything was opened; an omitted one says nothing was."""
    server = _server(make_server)

    def recorded(**sent: Any) -> list[str] | None:
        run_id = server.start("evaluated_toy")["id"]
        seen = server.gate(run_id)["evaluation_sha256"]
        res = server.decide(run_id, "vera", "approve", seen_evaluation_sha256=seen, **sent)
        assert res.status_code == 200, res.text
        [decided] = [r for r in server.records(run_id) if r["type"] == "gate.decided"]
        unopened: list[str] | None = decided["data"].get("unopened")
        return unopened

    everything = ["draft.text.v1", "draft:eval.verdict.v1", "draft:eval.verdict.v2"]
    assert recorded(unopened=[]) is None  # nothing was left unopened
    assert recorded(unopened=["draft.text.v1"]) == ["draft.text.v1"]
    assert recorded() == recorded(unopened=None) == everything


def test_an_empty_unopened_is_harmless_at_a_gate_without_an_evaluation(
    make_server: MakeServer,
) -> None:
    spec = _spec()
    text = EVALUATED.replace(
        "    evaluate: {max_auto_retries: 2, max_attempt_bytes: 4000, check: no_typo}\n", ""
    ).replace("evaluated_toy", "plain_toy")
    plain = dataclasses.replace(spec, name="plain_toy", line=LineDef.from_yaml(text))
    server = make_server(lines={"plain_toy": plain})
    run_id = server.start("plain_toy")["id"]
    assert server.decide(run_id, "vera", "approve", unopened=[]).status_code == 200


def test_the_page_records_what_was_opened_in_a_real_browser(tmp_path: Path) -> None:
    """From the click to the chain: every attempt opened, then only the first one."""
    served = _serve(tmp_path, {"evaluated_toy": _spec()})
    live = next(served)
    try:
        pw, browser = _browser()
        try:
            marco = {"Authorization": f"Bearer {TOKENS['marco']}"}
            page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
            page.goto(live + "/")
            page.evaluate("localStorage.setItem('magister.intro.seen', '1')")
            _sign_in(page, "vera")
            page.wait_for_selector("#tabs:not([hidden])")

            def recorded(opened: int) -> Any:
                body = {"line": "evaluated_toy"}
                rid = httpx.post(f"{live}/api/v1/runs", json=body, headers=marco).json()["id"]
                page.goto(f"{live}/#/gates/{rid}")
                page.wait_for_selector(".decision")
                attempts = page.locator("details.eval-attempt")
                assert attempts.count() == 2
                for n in range(opened):
                    attempts.nth(n).locator("summary").first.click()
                    page.wait_for_function(
                        "n => document.querySelectorAll('details.eval-attempt')[n].open", arg=n
                    )
                page.click(".decision-actions button.primary >> nth=0")
                page.wait_for_selector(".timeline")
                detail = httpx.get(f"{live}/api/v1/runs/{rid}", headers=marco).json()
                [decided] = [r for r in detail["timeline"] if r["type"] == "gate.decided"]
                return decided["data"].get("unopened")

            assert recorded(2) is None
            assert recorded(1) == ["draft:eval.verdict.v2"]
        finally:
            browser.close()
            pw.stop()
    finally:
        next(served, None)


def test_after_an_edit_the_second_person_sees_the_loop_and_binds_it(
    make_server: MakeServer,
) -> None:
    """Review item 2: the edited attempt is shown as an attempt (no longer under review)."""
    server = _server(make_server)
    run_id = server.start("evaluated_toy")["id"]
    first = server.gate(run_id)
    res = server.decide(
        run_id,
        "vera",
        "edit",
        replacements={"draft.text.v2": '"the edited draft"'},  # JSON text
        seen_evaluation_sha256=first["evaluation_sha256"],
        unopened=[],
    )
    assert res.status_code == 200, res.text
    second = server.gate(run_id, "hugo")
    [loop] = second["evaluation"]
    assert loop["ended"] == "passed" and len(loop["attempts"]) == 2
    assert [a["under_review"] for a in loop["attempts"]] == [False, False]
    assert "draft.text.v2" in second["evaluation_sha256"]
    res = server.decide(
        run_id, "hugo", "approve", seen_evaluation_sha256=second["evaluation_sha256"]
    )
    assert res.status_code == 200, res.text
    decided = [r for r in server.records(run_id) if r["type"] == "gate.decided"]
    assert decided[-1]["data"]["unopened"] == sorted(second["evaluation_sha256"])

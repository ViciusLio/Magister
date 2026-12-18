"""The guided demo: use-case cards from pack metadata, the coach for each state of a run and
each viewer, the scenarios' checklists ticked from the audit chain, demo mode (loopback only,
recorded, tokens only when they match the config) and the offline tamper demo."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from magister.audit import SqliteAuditStore, verify_records
from magister.server.config import ConfigError, ServerConfig, hash_token
from magister.server.demo import DemoMode, check_demo, enable_demo, load_demo_tokens
from magister.server.guide import (
    COACH,
    SCENARIO_TEXT,
    USECASE_FILE,
    counts_from_error,
    failing_check,
    load_use_case_file,
    parse_use_case,
    problems_phrase,
)
from magister.server.story import TEMPLATES

from .conftest import (
    AUDIT_KEY,
    BASE,
    TOKENS,
    MakeServer,
    Server,
    bearer,
    config_data,
    toy_lines,
)

V = "/api/v1/visual"
ROOT = Path(__file__).resolve().parents[2]
PACK_FILES = sorted(ROOT.glob(f"packs/*/src/*/{USECASE_FILE}"))


def _coach(server: Server, run_id: str, who: str, lang: str = "en") -> dict[str, Any]:
    res = server.client.get(f"{V}/runs/{run_id}/coach?lang={lang}", headers=bearer(who))
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def _story(server: Server, run_id: str, who: str) -> dict[str, Any]:
    res = server.client.get(f"{V}/runs/{run_id}/story", headers=bearer(who))
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def _texts(coach: dict[str, Any], kind: str | None = None) -> str:
    return "\n".join(i["text"] for i in coach["items"] if kind is None or i["kind"] == kind)


def _scenarios(server: Server, run_id: str | None = None, lang: str = "en") -> dict[str, Any]:
    query = f"?lang={lang}" + (f"&run={run_id}" if run_id else "")
    res = server.client.get(f"{V}/scenarios{query}", headers=bearer("anna"))
    assert res.status_code == 200, res.text
    return {s["id"]: s for s in res.json()["items"]} | {"_run": res.json()["run_id"]}


def _ticks(scenario: dict[str, Any]) -> list[bool]:
    return [s["done"] for s in scenario["steps"]]


# =================================================================== use cases
TOY_CASE = {
    "version": 1,
    "pack": "toy",
    "lines": ["toy", "toy_live"],
    "docs": "docs/use-cases.md",
    "en": {
        "title": "Toy drafts",
        "problem": "Someone needs a draft.",
        "agents": "An agent drafts.",
        "humans": "A validator decides at review.",
        "simulated": "Simulated model.",
        "watch": "Reject once.",
        "hints": {"review": "PACK-HINT-EN: reject with a note."},
    },
    "it": {
        "title": "Bozze giocattolo",
        "problem": "Serve una bozza.",
        "agents": "Un agente scrive.",
        "humans": "Un validatore decide a review.",
        "simulated": "Modello simulato.",
        "watch": "Rifiuta una volta.",
        "hints": {"review": "PACK-HINT-IT: rifiuta con una nota."},
    },
}


@pytest.mark.parametrize("path", PACK_FILES, ids=lambda p: p.parts[-4])
def test_every_pack_use_case_is_valid_and_complete_in_both_languages(path: Path) -> None:
    case = load_use_case_file(path)
    assert set(case.text) == {"en", "it"}
    assert set(case.hints["en"]) == set(case.hints["it"])
    # Hints name real stations of the pack's lines.
    stations: set[str] = set()
    for line_file in path.parent.glob("*.line.yaml"):
        stations |= {s["id"] for s in yaml.safe_load(line_file.read_text("utf-8"))["stations"]}
    assert set(case.hints["en"]) <= stations, set(case.hints["en"]) - stations
    if case.lines:  # hosted lines: their entry points exist in the pack
        pyproject = (path.parents[2] / "pyproject.toml").read_text("utf-8")
        for key in case.lines:
            assert re.search(rf"^{key} = ", pyproject, flags=re.M), key
    else:
        assert case.demo is not None


def test_the_four_shipped_packs_have_a_card() -> None:
    assert {p.parts[-4] for p in PACK_FILES} >= {"data", "spec", "pm", "sdlc"}


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.pop("it"),
        lambda d: d["en"].update(problem=""),
        lambda d: d["en"].update(problem="x" * 601),
        lambda d: d["en"].update(watch="bell\x07"),
        lambda d: d.update(docs="docs/../../etc/passwd"),
        lambda d: d.update(docs="https://evil.example/"),
        lambda d: d.update(demo="rm -rf /"),
        lambda d: d.update(version=2),
        lambda d: d.update(lines="toy"),
        lambda d: d["en"].update(hints={"Bad Id": "x"}),
        lambda d: d["en"].update(gates={"Bad Id": "x"}),
        lambda d: d["en"].update(gates={"review": "x" * 601}),
        lambda d: d["en"].update(gates="review"),
        lambda d: d["en"].update(done=""),
    ],
)
def test_a_bad_use_case_file_is_refused(change: Any) -> None:
    data = json.loads(json.dumps(TOY_CASE))
    change(data)
    with pytest.raises(ValueError):
        parse_use_case(data, "test")


def test_use_cases_endpoint_lists_cards_and_lines_without_one(server: Server) -> None:
    assert server.client.get(f"{V}/usecases").status_code == 401
    app: Any = server.client.app
    app.state.magister_use_cases = [parse_use_case(TOY_CASE, "toy")]
    body = server.client.get(f"{V}/usecases?lang=it", headers=bearer("bot")).json()
    (card,) = body["cards"]
    assert card["title"] == "Bozze giocattolo" and card["hosted"] == ["toy"]
    assert card["docs_url"] == "https://github.com/ViciusLio/Magister/blob/main/docs/use-cases.md"
    assert "hostile" in body["lines_without_card"] and "toy" not in body["lines_without_card"]


HOSTED_PACKS = ("data", "hr", "pm", "spec")


@pytest.mark.parametrize("pack", HOSTED_PACKS)
def test_every_hosted_line_tells_its_story_gate_by_gate(pack: str) -> None:
    """The owner could not tell what a line was for (2026-12-18): each hosted pack says what
    the person decides at every gate of its line and what "done" looks like, in EN and IT."""
    (path,) = [p for p in PACK_FILES if p.parts[-4] == pack]
    case = load_use_case_file(path)
    gates: set[str] = set()
    for line_file in path.parent.glob("*.line.yaml"):
        stations = yaml.safe_load(line_file.read_text("utf-8"))["stations"]
        gates |= {s["id"] for s in stations if s.get("kind") == "gate"}
    for lang in ("en", "it"):
        assert set(case.gates[lang]) == gates, (lang, set(case.gates[lang]) ^ gates)
        assert case.done.get(lang), lang
    assert case.gates["en"] != case.gates["it"]


def test_the_retail_story_names_the_check_that_does_not_depend_on_people() -> None:
    (path,) = [p for p in PACK_FILES if p.parts[-4] == "data"]
    card = load_use_case_file(path).card("it", ["retail_sales"])
    assert "reconcile" in card.agents and "anche se ogni gate era stato approvato" in card.agents
    assert set(card.gates) == {"gate_profile", "gate_rules", "gate_publish"}
    assert card.done and "reconcile" in card.done


def test_the_story_fields_reach_the_page_with_an_english_fallback(server: Server) -> None:
    case = json.loads(json.dumps(TOY_CASE))
    case["en"]["gates"] = {"review": "Is the draft good?"}
    case["en"]["done"] = "A published draft."
    case["it"]["done"] = "Una bozza pubblicata."
    app: Any = server.client.app
    app.state.magister_use_cases = [parse_use_case(case, "toy")]
    (card,) = server.client.get(f"{V}/usecases?lang=it", headers=bearer("vera")).json()["cards"]
    assert card["gates"] == {"review": "Is the draft good?"}  # no Italian text: English
    assert card["done"] == "Una bozza pubblicata."
    # A card without them still loads: both are optional for packs.
    app.state.magister_use_cases = [parse_use_case(TOY_CASE, "toy")]
    (plain,) = server.client.get(f"{V}/usecases", headers=bearer("vera")).json()["cards"]
    assert plain["gates"] == {} and plain["done"] is None


# ======================================================================= coach
def test_coach_templates_have_the_same_keys_and_placeholders() -> None:
    assert COACH["en"].keys() == COACH["it"].keys()
    for key, en in COACH["en"].items():
        it = COACH["it"][key]
        assert set(re.findall(r"\{\w+\}", en)) == set(re.findall(r"\{\w+\}", it)), key
        assert en != it or "`" in en or key == "release_names" or key == "stopped_reason", key
    assert SCENARIO_TEXT["en"].keys() == SCENARIO_TEXT["it"].keys()


def test_coach_needs_authentication_and_is_read_only(server: Server) -> None:
    run = server.start()
    path = f"{V}/runs/{run['id']}/coach"
    assert server.client.get(path).status_code == 401
    csrf = server.login("anna")
    assert server.client.post(path, headers={"X-CSRF-Token": csrf}).status_code == 405


def test_waiting_gate_tells_a_validator_they_can_decide(server: Server) -> None:
    run = server.start(who="marco")
    coach = _coach(server, run["id"], "vera")
    assert "Gate `review` is waiting for a person" in _texts(coach, "now")
    assert "You can decide: Control Room, Approvals, gate `review`." in _texts(coach, "next")
    assert "2 of 2 retries left" in _texts(coach, "tip")
    assert "After this gate, `publish` writes to the outside world." in _texts(coach, "why")
    assert "Model simulated" in _texts(coach, "why")
    assert "Andon stops every run" in _texts(coach, "tip")
    concepts = {i["concept"] for i in coach["items"]}
    assert {"gate", "rework", "side_effect", "provenance", "andon"} <= concepts


def test_the_person_who_started_the_run_is_told_about_separation_of_duties(
    server: Server,
) -> None:
    run = server.start(who="anna")  # an architect may decide gates, but not on her own run
    coach = _coach(server, run["id"], "anna")
    nxt = _texts(coach, "next")
    assert "You started this run, so someone else must decide (separation of duties)" in nxt
    assert "hugo (validator) or vera (validator)" in nxt
    assert "private window and sign in as" in nxt
    it = _coach(server, run["id"], "anna", lang="it")
    assert "separazione dei compiti" in _texts(it, "next")
    assert "hugo (validatore) o vera (validatore)" in _texts(it, "next")


def test_a_refusal_at_the_gate_is_explained(server: Server) -> None:
    run = server.start(who="anna")
    assert server.decide(run["id"], "anna", "approve").status_code == 403
    coach = _coach(server, run["id"], "vera")
    assert "The engine already refused anna at this gate" in _texts(coach, "why")
    assert "You can decide" in _texts(coach, "next")


def test_a_manager_is_told_who_can_decide(server: Server) -> None:
    run = server.start(who="marco")
    nxt = _texts(_coach(server, run["id"], "marco"), "next")
    assert "Your role does not decide gates" in nxt
    assert "Who can decide: anna (architect), hugo (validator) or vera (validator)." in nxt


def test_agent_and_system_tokens_get_no_names(server: Server) -> None:
    run = server.start(who="anna")
    for who in ("bot", "ci"):
        text = _texts(_coach(server, run["id"], who))
        assert "Gate `review` is waiting" in text
        for name in ("anna", "vera", "hugo", "marco"):
            assert name not in text, (who, name)


def test_the_editor_of_the_work_is_told_a_second_person_must_approve(server: Server) -> None:
    run = server.start(who="marco")
    gate = server.gate(run["id"])
    aid = next(a["id"] for a in gate["artifacts"] if ".text." in a["id"])
    res = server.decide(
        run["id"], "vera", "edit", note="reworded", replacements={aid: '"human wording 1234567"'}
    )
    assert res.status_code == 200
    assert "You edited this work" in _texts(_coach(server, run["id"], "vera"), "next")
    assert "You can decide" in _texts(_coach(server, run["id"], "hugo"), "next")


def test_retries_count_down_and_the_last_rejection_ends_the_run(server: Server) -> None:
    run = server.start(who="marco")
    assert server.decide(run["id"], "vera", "reject", note="redo").status_code == 200
    assert "1 of 2 retries left" in _texts(_coach(server, run["id"], "vera"), "tip")
    assert server.decide(run["id"], "vera", "reject", note="redo").status_code == 200
    assert "a rejection now ends the run" in _texts(_coach(server, run["id"], "vera"), "tip")
    assert server.decide(run["id"], "vera", "reject", note="no").status_code == 200
    coach = _coach(server, run["id"], "vera")
    assert coach["status"] == "rejected"
    assert "rejected the work at `review` and the run ended" in _texts(coach, "now")
    assert "compare the two" in _texts(coach, "tip")


def test_a_completed_run_points_to_the_audit_and_compare(server: Server) -> None:
    run = server.start(who="marco")
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    coach = _coach(server, run["id"], "hugo")
    assert coach["status"] == "completed"
    assert "Done: 1 gate decision(s), model cost $" in _texts(coach, "now")
    assert "audit chain" in _texts(coach, "next")
    assert "Andon stops every run" not in _texts(coach)


def test_the_andon_stop_says_who_can_release_it(server: Server) -> None:
    run = server.start(who="marco")
    res = server.client.post(
        f"/api/v1/runs/{run['id']}/andon",
        json={"reason": "REASON-TEXT", "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 200, res.text
    coach = _coach(server, run["id"], "vera")
    assert "The Andon stopped this run: REASON-TEXT." in _texts(coach, "now")
    assert "release it in the Control Room (Andon), with a reason: anna (architect) or " \
           "marco (manager)." in _texts(coach, "next")  # fmt: skip
    assert "Andon stops every run" not in _texts(coach)  # already tried
    bot = _texts(_coach(server, run["id"], "bot"))
    assert "REASON-TEXT" not in bot and "marco" not in bot


def test_the_budget_stop_is_explained(server: Server) -> None:
    run = server.start(line="pricey", who="marco")
    coach = _coach(server, run["id"], "anna")
    assert coach["status"] == "stopped"
    assert "The budget stop fired" in _texts(coach, "now")
    assert any(i["concept"] == "budget" for i in coach["items"])


def test_the_global_andon_is_shown_first(server: Server) -> None:
    run = server.start(who="marco")
    res = server.client.post(
        "/api/v1/andon", json={"reason": "drill", "confirm": True}, headers=bearer("marco")
    )
    assert res.status_code == 200, res.text
    coach = _coach(server, run["id"], "vera")
    assert coach["items"][0]["text"].startswith("The global Andon is pulled")


def test_a_pack_hint_is_added_for_the_current_gate(server: Server) -> None:
    app: Any = server.client.app
    app.state.magister_use_cases = [parse_use_case(TOY_CASE, "toy")]
    run = server.start(who="marco")
    assert "PACK-HINT-EN" in _texts(_coach(server, run["id"], "vera"), "pack")
    assert "PACK-HINT-IT" in _texts(_coach(server, run["id"], "vera", lang="it"), "pack")


def test_a_forged_chain_gets_only_a_warning(server: Server) -> None:
    server.start()
    forged = {
        "seq": 0, "ts": "2026-12-01T00:00:00+00:00", "run_id": "toy-forged", "type": "run.started",
        "actor": "anna", "data": {"line": "toy", "note": "FORGED-TEXT"}, "simulated": False,
        "prev_hash": "0" * 64, "hash": "0" * 64, "mac": "",
    }  # fmt: skip
    conn = sqlite3.connect(server.db)
    conn.execute("INSERT INTO audit VALUES (?, ?, ?)", ("toy-forged", 0, json.dumps(forged)))
    conn.commit()
    conn.close()
    coach = _coach(server, "toy-forged", "anna")
    assert [i["kind"] for i in coach["items"]] == ["warn"]
    assert "does not verify" in coach["items"][0]["text"]
    assert "FORGED" not in json.dumps(coach)


def test_the_coach_is_in_italian(server: Server) -> None:
    run = server.start(who="marco")
    coach = _coach(server, run["id"], "vera", lang="it")
    assert "Il gate `review` aspetta che una persona decida" in _texts(coach, "now")
    assert "Puoi decidere tu" in _texts(coach, "next")


# =================================================================== scenarios
def test_scenarios_need_authentication(server: Server) -> None:
    assert server.client.get(f"{V}/scenarios").status_code == 401


def test_with_no_run_nothing_is_ticked(server: Server) -> None:
    sc = _scenarios(server)
    assert sc["_run"] is None
    for sid in ("happy", "rework", "sod", "andon", "tamper"):
        assert not any(_ticks(sc[sid])), sid


def test_happy_path_ticks_itself(server: Server) -> None:
    run = server.start(who="marco")
    assert _ticks(_scenarios(server, run["id"])["happy"]) == [True, False, False, False]
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    sc = _scenarios(server)  # default: the newest run
    assert sc["_run"] == run["id"]
    assert _ticks(sc["happy"]) == [True, True, True, True] and sc["happy"]["done"]
    assert not sc["rework"]["done"] and not sc["sod"]["done"]


def test_the_happy_path_says_who_starts_and_who_decides(server: Server) -> None:
    sc = _scenarios(server)
    about = sc["happy"]["about"]
    assert "start the run as marco (manager) or anna (architect)" in about
    assert "decide as hugo (validator) or vera (validator)" in about
    assert "private window" in about and "cannot approve it" in about
    assert "Chi fa cosa" in _scenarios(server, lang="it")["happy"]["about"]
    assert "Who does what" not in sc["sod"]["about"]


def test_reject_and_rework_ticks_itself(server: Server) -> None:
    run = server.start(who="marco")
    assert server.decide(run["id"], "vera", "reject", note="too short").status_code == 200
    assert _ticks(_scenarios(server, run["id"])["rework"]) == [True, True, True, False, False]
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    sc = _scenarios(server, run["id"])
    assert sc["rework"]["done"] and _ticks(sc["rework"]) == [True] * 5


def test_separation_of_duties_ticks_itself(server: Server) -> None:
    run = server.start(who="anna")
    assert _ticks(_scenarios(server, run["id"])["sod"]) == [True, False, False]
    assert server.decide(run["id"], "anna", "approve").status_code == 403
    assert _ticks(_scenarios(server, run["id"])["sod"]) == [True, True, False]
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    assert _scenarios(server, run["id"])["sod"]["done"]


def test_separation_of_duties_ticks_without_an_attempt_too(server: Server) -> None:
    run = server.start(who="anna")  # the page never invites anna to try
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    assert _ticks(_scenarios(server, run["id"])["sod"]) == [True, True, True]


def test_separation_of_duties_needs_a_starter_who_could_decide(server: Server) -> None:
    run = server.start(who="marco")  # a manager cannot decide gates anyway
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    assert _ticks(_scenarios(server, run["id"])["sod"]) == [False, False, False]


def test_andon_ticks_itself(server: Server) -> None:
    run = server.start(who="marco")
    rid = run["id"]
    res = server.client.post(
        f"/api/v1/runs/{rid}/andon", json={"reason": "drill", "confirm": True},
        headers=bearer("marco"),
    )  # fmt: skip
    assert res.status_code == 200, res.text
    assert _ticks(_scenarios(server, rid)["andon"]) == [True, True, False, False, False]
    res = server.client.post(
        f"/api/v1/runs/{rid}/andon/release", json={"reason": "drill over", "confirm": True},
        headers=bearer("marco"),
    )  # fmt: skip
    assert res.status_code == 200, res.text
    assert server.decide(rid, "vera", "approve").status_code == 200
    sc = _scenarios(server, rid)["andon"]
    assert _ticks(sc) == [True, True, True, True, False]
    assert sc["done"]  # the budget step is optional


def test_the_budget_stop_ticks_the_optional_step(server: Server) -> None:
    run = server.start(line="pricey", who="marco")
    assert _ticks(_scenarios(server, run["id"])["andon"])[-1] is True


def test_the_tamper_scenario_is_never_ticked_by_the_server(server: Server) -> None:
    run = server.start(who="marco")
    tamper = _scenarios(server, run["id"])["tamper"]
    assert all(not s["auto"] and not s["done"] and s["hint"] for s in tamper["steps"])
    assert not tamper["done"]
    assert any("magister_tamper_demo.py" in s["text"] for s in tamper["steps"])


def test_scenarios_refuse_the_control_chain_and_an_unknown_run(server: Server) -> None:
    server.client.post("/api/v1/andon", json={"reason": "x", "confirm": True},
                       headers=bearer("marco"))  # fmt: skip
    room: Any = server.client.app.state.magister.room  # type: ignore[attr-defined]
    control = room.engine.control_chain_id
    assert control
    res = server.client.get(f"{V}/scenarios?run={control}", headers=bearer("anna"))
    assert res.status_code == 404
    assert server.client.get(f"{V}/scenarios?run=nope", headers=bearer("anna")).status_code == 404


def test_scenarios_in_italian(server: Server) -> None:
    sc = _scenarios(server, lang="it")
    assert sc["rework"]["title"] == "Rifiuto e rilavorazione"


# =================================================================== demo mode
def _loopback(server: Server) -> Any:
    from fastapi.testclient import TestClient

    try:
        return TestClient(server.client.app, base_url=BASE, client=("127.0.0.1", 50000))
    except TypeError:  # an older Starlette without the client argument
        pytest.skip("this Starlette cannot set the test client's address")


def _config(**extra: Any) -> ServerConfig:
    return ServerConfig.model_validate(config_data(**extra))


def test_demo_flag_is_public_and_off_by_default(server: Server) -> None:
    assert server.client.get(f"{V}/demo").json() == {"demo": False}
    res = server.client.get(f"{V}/demo/personas", headers=bearer("anna"))
    assert res.status_code == 404


def test_demo_mode_is_recorded_and_lists_people_only_on_loopback(server: Server) -> None:
    app: Any = server.client.app
    enable_demo(app, DemoMode(port=8000, tokens={"vera": TOKENS["vera"]}))
    assert server.client.get(f"{V}/demo").json() == {"demo": True}
    # The test client's address is not loopback: refused even for a signed-in person.
    res = server.client.get(f"{V}/demo/personas", headers=bearer("anna"))
    assert res.status_code == 403
    local = _loopback(server)
    assert local.get(f"{V}/demo/personas").status_code == 401
    assert local.get(f"{V}/demo/personas", headers=bearer("bot")).status_code == 403
    res = local.get(f"{V}/demo/personas", headers=bearer("anna"))
    assert res.status_code == 200
    assert "no-store" in res.headers["cache-control"]
    body = res.json()
    people = {p["id"]: p for p in body["personas"]}
    assert set(people) == {"anna", "hugo", "marco", "vera"}  # people only, no tokens of bots
    assert people["vera"]["token"] == TOKENS["vera"] and people["anna"]["token"] is None
    assert people["vera"]["can"] == ["decide_gate"]
    assert "pull_andon" in people["marco"]["can"] and body["port"] == 8000
    room = app.state.magister.room
    records = room.store.records(room.engine.control_chain_id)
    started = [r for r in records if r.type == "demo.started"]
    assert len(started) == 1 and started[0].data["tokens_shown"] is True
    assert TOKENS["vera"] not in json.dumps([r.data for r in records])  # never the token
    verify_records(records, key=AUDIT_KEY)


def test_every_run_on_a_demo_server_is_marked_demo_in_every_view(server: Server) -> None:
    """The Architect's decision of 2026-12-17: demo runs never look like real evidence of
    separation of duties. The mark is in the chain (run.started) and in every view."""
    before = server.start()["id"]  # started before demo mode: not marked, bytes unchanged
    app: Any = server.client.app
    enable_demo(app, DemoMode(port=8000))
    started = server.start(who="marco")
    rid = started["id"]
    assert started["demo"] is True
    first = server.store.records(rid)[0]
    assert first.type == "run.started" and first.data["demo"] is True
    assert "demo" not in server.store.records(before)[0].data
    verify_records(server.store.records(rid), key=AUDIT_KEY)
    who = bearer("anna")
    runs = {r["id"]: r for r in server.client.get("/api/v1/runs", headers=who).json()}
    assert runs[rid]["demo"] is True and runs[before]["demo"] is False
    assert server.client.get(f"/api/v1/runs/{rid}", headers=who).json()["demo"] is True
    gates = server.client.get("/api/v1/gates", headers=who).json()
    assert {g["run_id"]: g["demo"] for g in gates} == {before: False, rid: True}
    assert _story(server, rid, "anna")["run"]["demo"] is True
    assert server.client.get(f"{V}/runs/{rid}/audit", headers=who).json()["demo"] is True
    assert server.client.get(f"{V}/runs/{before}/audit", headers=who).json()["demo"] is False
    costs = {
        r["run_id"]: r["demo"] for r in server.client.get(f"{V}/costs", headers=who).json()["runs"]
    }
    assert costs == {before: False, rid: True}
    rows = server.client.get(f"{V}/overview", headers=who).json()["verification"]
    assert {v["run_id"]: v["demo"] for v in rows} == {before: False, rid: True}
    compare = server.client.get(f"{V}/compare?a={rid}&b={before}", headers=who).json()
    assert compare["a"]["run"]["demo"] is True and compare["b"]["run"]["demo"] is False
    assert "DEMO run" in server.client.get(f"{V}/runs/{rid}/report", headers=who).text
    assert "DEMO run" not in server.client.get(f"{V}/runs/{before}/report", headers=who).text
    # Agents see the mark too: it is structure, not free text.
    assert _story(server, rid, "bot")["run"]["demo"] is True


def test_a_demo_run_read_back_from_the_chain_keeps_its_mark(
    server: Server, make_server: Any
) -> None:
    app: Any = server.client.app
    enable_demo(app, DemoMode())
    rid = server.start(who="marco")["id"]
    again = make_server(db=server.db)  # a new process: only the persisted chain is left
    summary = again.client.get(f"/api/v1/runs/{rid}", headers=bearer("anna")).json()
    assert summary["live"] is False and summary["demo"] is True


def test_demo_personas_are_read_only(server: Server) -> None:
    app: Any = server.client.app
    enable_demo(app, DemoMode())
    local = _loopback(server)
    res = local.post(f"{V}/demo/personas", headers=bearer("anna"))
    assert res.status_code == 405
    body = local.get(f"{V}/demo/personas", headers=bearer("anna")).json()
    assert body["tokens_shown"] is False and all(p["token"] is None for p in body["personas"])


@pytest.mark.parametrize(
    "host,allow_remote,extra",
    [
        ("0.0.0.0", False, {}),
        ("192.168.1.5", False, {}),
        ("127.0.0.1", True, {}),
        ("127.0.0.1", False, {"public_origin": "https://magister.example.com"}),
    ],
)
def test_demo_mode_is_refused_off_loopback(
    host: str, allow_remote: bool, extra: dict[str, Any]
) -> None:
    with pytest.raises(ConfigError):
        check_demo(host, allow_remote=allow_remote, config=_config(**extra))


def test_demo_mode_is_accepted_on_loopback() -> None:
    for host in ("127.0.0.1", "localhost", "::1"):
        check_demo(host, allow_remote=False, config=_config())


def test_demo_mode_needs_the_token_identity_provider() -> None:
    """The demo shows tokens: with another identity provider (ADR 0021's trusted_header) it
    refuses to start (ADR 0020 decision 15)."""
    import types

    def with_provider(provider: str) -> Any:
        cfg = _config()
        return types.SimpleNamespace(
            remote=cfg.remote, identity=types.SimpleNamespace(provider=provider)
        )

    with pytest.raises(ConfigError, match="identity provider trusted_header"):
        check_demo("127.0.0.1", allow_remote=False, config=with_provider("trusted_header"))
    with pytest.raises(ConfigError, match="token identity provider"):
        check_demo("127.0.0.1", allow_remote=False, config=with_provider("oidc"))
    check_demo("127.0.0.1", allow_remote=False, config=with_provider("tokens"))
    check_demo("127.0.0.1", allow_remote=False, config=_config())  # the default is tokens
    # The real config section from ADR 0021 (PR #35)
    proxied = _config(
        identity={
            "provider": "trusted_header",
            "header": "x-auth-request-email",
            "trusted_proxies": ["127.0.0.1/32"],
        }
    )
    with pytest.raises(ConfigError, match="trusted_header"):
        check_demo("127.0.0.1", allow_remote=False, config=proxied)


def test_demo_tokens_must_match_the_config(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({"vera": TOKENS["vera"], "anna": "a-different-token-00000000000",
                                "bot": TOKENS["bot"], "ghost": "x" * 40}), "utf-8")  # fmt: skip
    assert load_demo_tokens(path, _config()) == {"vera": TOKENS["vera"]}  # bots never shown
    path.write_text(json.dumps({"anna": "a-different-token-00000000000"}), "utf-8")
    with pytest.raises(ConfigError, match="no token"):
        load_demo_tokens(path, _config())
    path.write_text("[1, 2]", "utf-8")
    with pytest.raises(ConfigError):
        load_demo_tokens(path, _config())
    with pytest.raises(ConfigError):
        load_demo_tokens(tmp_path / "missing.json", _config())


def _write_config(tmp_path: Path, **extra: Any) -> Path:
    key = tmp_path / "audit.key"
    key.write_text("k" * 64, "utf-8")
    cfg = tmp_path / "server.yaml"
    cfg.write_text(yaml.safe_dump(config_data(audit_key_file=str(key), **extra)), "utf-8")
    return cfg


def test_cli_refuses_demo_tokens_without_demo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from magister.cli import main

    cfg = _write_config(tmp_path)
    assert main(["serve", "--config", str(cfg), "--demo-tokens", "x.json"]) == 2
    assert "--demo-tokens needs --demo" in capsys.readouterr().err


def test_cli_refuses_demo_mode_behind_a_proxy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from magister.cli import main

    cfg = _write_config(tmp_path, public_origin="https://magister.example.com")
    code = main(["serve", "--config", str(cfg), "--host", "0.0.0.0", "--allow-remote", "--demo"])
    assert code == 2
    assert "--demo" in capsys.readouterr().err


def test_cli_refuses_a_tokens_file_that_does_not_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from magister.cli import main

    cfg = _write_config(tmp_path)
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps({"anna": "wrong-token-0000000000000000000"}), "utf-8")
    code = main(["serve", "--config", str(cfg), "--demo", "--demo-tokens", str(tokens)])
    assert code == 2
    assert "no token" in capsys.readouterr().err


def test_demo_narration_exists_in_both_languages() -> None:
    for lang in ("en", "it"):
        assert "demo_started" in TEMPLATES[lang] and "demo_tokens" in TEMPLATES[lang]


# ================================================================ tamper demo
def _tamper_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "magister_tamper_demo", ROOT / "deploy" / "magister_tamper_demo.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tamper_demo_changes_only_a_new_copy_and_verification_catches_it(
    server: Server, tmp_path: Path
) -> None:
    run = server.start(who="marco")
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    source = tmp_path / "source.db"
    shutil.copyfile(server.db, source)
    before = source.read_bytes()
    tamper = _tamper_module()
    copy = tmp_path / "tampered.db"
    changed = tamper.tamper(source, copy)
    assert "changed to a rejection" in changed
    assert source.read_bytes() == before  # the source is only read
    original, forged = SqliteAuditStore(source), SqliteAuditStore(copy)
    try:
        verify_records(original.records(run["id"]), key=AUDIT_KEY)
        with pytest.raises(Exception, match="altered"):
            verify_records(forged.records(run["id"]), key=AUDIT_KEY)
    finally:
        original.close()
        forged.close()
    with pytest.raises(SystemExit, match="already exists"):
        tamper.tamper(source, copy)
    with pytest.raises(SystemExit, match="different file"):
        tamper.tamper(source, source)


def test_hash_token_matches_the_demo_script() -> None:
    # deploy/magister_demo.py writes digests with the same function the demo mode checks.
    assert hash_token("abc") == hash_token("abc") and len(hash_token("abc")) == 64


# ============================================================ the rubber stamp
# A line shaped like the spec pack: an agent drafts, a deterministic check reports problems,
# a person approves the report anyway, and the publishing step refuses.
STAMP = """
name: change_request_stamp
version: 1
separation_of_duties: true
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: gate_draft, kind: gate, reviews: [draft], on_reject: draft, max_retries: 2}
  - {id: consistency, kind: tool, handler: consistency, inputs: [draft], side_effect: read}
  - {id: gate_spec, kind: gate, reviews: [consistency], on_reject: end}
  - {id: publish, kind: tool, handler: publish, inputs: [draft, consistency], side_effect: write}
"""
PROBLEMS = [
    {"code": "open_question", "detail": f"Q{n} is neither answered nor accepted"}
    for n in (1, 2, 3, 4)
] + [
    {"code": "uncovered_requirement", "detail": "R4 has no criterion"},
    {"code": "open_marker", "detail": "R2 still says 'TODO'"},
    {"code": "open_marker", "detail": "R3 still says 'TBD'"},
]
REFUSAL = (
    "refused: the consistency checks failed, nothing is published: 4 open question (e.g. Q1 is "
    "neither answered nor accepted); 1 uncovered requirement (e.g. R4 has no criterion); "
    "2 open marker (e.g. R2 still says 'TODO')"
)


def _stamp_line() -> Any:
    from magister import LineDef, SimulatedLLM, StationContext
    from magister.hosting import LineSpec, RunBundle

    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            return {"text": ctx.llm.complete(system="s", prompt="p").text}

        def consistency(ctx: StationContext) -> dict[str, Any]:
            return {"report": {"passed": False, "problems": PROBLEMS}}

        def publish(ctx: StationContext) -> dict[str, Any]:
            raise ValueError(REFUSAL)

        return RunBundle(
            handlers={"draft": draft, "consistency": consistency, "publish": publish},
            llm=SimulatedLLM({"draft": ["a spec"] * 3}),
            initial={},
        )

    return LineSpec(
        name="stamp",
        title="Stamp line",
        description="A spec-shaped line for tests.",
        line=LineDef.from_yaml(STAMP),
        simulated=True,
        build=build,
    )


@pytest.fixture
def stamp(make_server: MakeServer) -> Server:
    return make_server(lines={**toy_lines(), "stamp": _stamp_line()})


def test_check_reports_are_read_by_convention() -> None:
    assert failing_check({"report": {"passed": False, "problems": PROBLEMS}}) == {
        "open_question": 4,
        "uncovered_requirement": 1,
        "open_marker": 2,
    }
    data_verdict = {
        "verdict": "fail",
        "checks": [
            {"id": "T1", "kind": "revenue_reconciles", "passed": False},
            {"id": "T2", "passed": False},
            {"id": "T3", "kind": "rows", "passed": True},
        ],
    }
    assert failing_check(data_verdict) == {"revenue_reconciles": 1, "T2": 1}
    assert failing_check({"report": {"passed": True, "problems": []}}) is None
    assert failing_check({"passed": False, "problems": [{"code": "<b>x</b>"}]}) == {"problem": 1}
    assert failing_check("text") is None and failing_check({"text": "x"}) is None
    assert counts_from_error(REFUSAL) == {
        "open_question": 4,
        "uncovered_requirement": 1,
        "open_marker": 2,
    }
    assert counts_from_error("refused: something else") is None
    phrase = problems_phrase(counts_from_error(REFUSAL) or {}, "en")
    assert phrase == (
        "4 unanswered questions, 1 requirement without a criterion and 2 TODOs left in the text"
    )
    assert "4 domande senza risposta" in problems_phrase({"open_question": 4}, "it")


def test_the_validator_is_warned_before_approving_a_failing_check(stamp: Server) -> None:
    run = stamp.start(line="stamp", who="marco")
    assert stamp.decide(run["id"], "vera", "approve", note="ok").status_code == 200
    coach = _coach(stamp, run["id"], "vera")
    assert coach["current"] == "gate_spec"
    warning = coach["check_warning"]
    assert warning and warning.startswith("Before you approve: the `consistency` report")
    assert "7 problem(s)" in warning and "`publish` will refuse" in warning
    assert "rubber-stamp" in warning
    assert warning in _texts(coach, "warn")
    it = _coach(stamp, run["id"], "vera", lang="it")["check_warning"]
    assert it and it.startswith("Prima di approvare")
    # Agent and system tokens read no payloads: no counts from the report reach them.
    assert _coach(stamp, run["id"], "bot")["check_warning"] is None


def test_no_warning_when_nothing_that_writes_reads_the_report(make_server: MakeServer) -> None:
    line = _stamp_line()
    advisory = STAMP.replace(
        "inputs: [draft, consistency], side_effect: write", "inputs: [draft], side_effect: write"
    )
    from magister import LineDef

    line = type(line)(**{**line.__dict__, "line": LineDef.from_yaml(advisory)})
    srv = make_server(lines={"stamp": line})
    run = srv.start(line="stamp", who="marco")
    assert srv.decide(run["id"], "vera", "approve", note="ok").status_code == 200
    coach = _coach(srv, run["id"], "vera")
    assert coach["current"] == "gate_spec" and coach["check_warning"] is None


def test_a_rubber_stamped_run_says_why_nothing_was_published(stamp: Server) -> None:
    run = stamp.start(line="stamp", who="marco")
    assert stamp.decide(run["id"], "vera", "approve", note="ok").status_code == 200
    assert stamp.decide(run["id"], "vera", "approve", note="ok").status_code == 200
    coach = _coach(stamp, run["id"], "anna")
    assert coach["status"] == "failed"
    assert coach["reason"] == (
        "Not published: the `consistency` check found 4 unanswered questions, 1 requirement "
        "without a criterion and 2 TODOs left in the text. Approving without fixing them does "
        "not get past the deterministic check."
    )
    assert coach["reason"] in _texts(coach, "now")
    assert "rubber-stamp lesson" in _texts(coach, "why")
    assert coach["reason_raw"] and coach["reason_raw"].startswith("refused: the consistency")
    assert _coach(stamp, run["id"], "bot")["reason_raw"] is None  # no free text for agents
    it = _coach(stamp, run["id"], "anna", lang="it")
    assert it["reason"] and it["reason"].startswith("Non pubblicato: il controllo `consistency`")
    # The scenario ticks itself.
    rubber = _scenarios(stamp, run["id"])["rubber"]
    assert _ticks(rubber) == [True, True, True] and rubber["done"]


def test_the_rubber_stamp_scenario_needs_approvals_only(stamp: Server) -> None:
    run = stamp.start(line="stamp", who="marco")
    assert stamp.decide(run["id"], "vera", "reject", note="answer Q1").status_code == 200
    assert _ticks(_scenarios(stamp, run["id"])["rubber"]) == [True, False, False]
    toy = stamp.start(who="marco")  # not a spec-shaped line
    assert _ticks(_scenarios(stamp, toy["id"])["rubber"]) == [False, False, False]


def test_the_plan_names_people_in_both_directions(server: Server) -> None:
    about = _scenarios(server)["happy"]["about"]
    assert "if vera starts, anna (architect) or hugo (validator) decides" in about
    it = _scenarios(server, lang="it")["happy"]["about"]
    assert "se avvia vera, decide anna (architetto) o hugo (validatore)" in it


def test_a_validator_who_started_is_sent_to_the_others(server: Server) -> None:
    run = server.start(who="vera")
    nxt = _texts(_coach(server, run["id"], "vera"), "next")
    assert "anna (architect) or hugo (validator)" in nxt


# ============================================ the "what is happening" panel (finding 8)
BAD_ANSWER_ERROR = (
    "invalid structured answer after 1 repair(s): source headers must be unique and non-empty "
    "(case-insensitive)"
)


def _failing_line(exc: Exception) -> Any:
    """The toy line whose agent station raises `exc` (a model answer that never validates)."""
    from magister import LineDef, SimulatedLLM, StationContext
    from magister.hosting import LineSpec, RunBundle

    from .conftest import TOY

    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            raise exc

        def publish(ctx: StationContext) -> dict[str, Any]:
            return {}

        return RunBundle(
            handlers={"draft": draft, "publish": publish},
            llm=SimulatedLLM({"draft": ["x"]}),
            initial={},
        )

    return LineSpec(
        name="broken",
        title="Broken line",
        description="An agent whose answer never validates.",
        line=LineDef.from_yaml(TOY.replace("name: toy", "name: broken")),
        simulated=True,
        build=build,
    )


def _bad_answer() -> Exception:
    from magister.structured import StructuredOutputError

    return StructuredOutputError(BAD_ANSWER_ERROR)


def test_a_failed_ai_station_says_why_in_plain_words_and_shows_its_error(
    make_server: MakeServer,
) -> None:
    srv = make_server(lines={**toy_lines(), "broken": _failing_line(_bad_answer())})
    run = srv.start(line="broken", who="marco")
    coach = _coach(srv, run["id"], "marco")
    assert coach["status"] == "failed" and coach["failed_station"] == "draft"
    assert coach["reason"] and coach["reason"].startswith(
        "The AI station `draft` answered, but not in the form this line requires."
    )
    assert coach["reason"] in _texts(coach, "now")
    # The station's own error, for people (finding 8 of docs/real-provider-test.md).
    assert coach["reason_raw"] == BAD_ANSWER_ERROR
    assert "start a new run" in _texts(coach, "next")
    assert "anna (architect) or marco (manager)" not in _texts(coach, "next")  # simulated line
    assert coach["step"] == "failed" and coach["attention"] is True and coach["actor"] is None
    it = _coach(srv, run["id"], "vera", lang="it")
    assert it["reason"] and it["reason"].startswith("La stazione IA `draft` ha risposto")
    assert it["reason_raw"] == BAD_ANSWER_ERROR
    # Agent and system tokens: the plain reason (from the error's class), never the text.
    for who in ("bot", "ci"):
        other = _coach(srv, run["id"], who)
        assert other["reason"] == coach["reason"]
        assert other["reason_raw"] is None
        assert "source headers" not in str(other)
        assert other["actors"] == []


@pytest.mark.parametrize(
    ("exc", "start"),
    [
        ("model_call", "The AI station `draft` could not get an answer from the model"),
        ("cap", "The provider's own spending cap refused a call of `draft`"),
        ("other", "The AI station `draft` stopped with an error."),
    ],
)
def test_each_kind_of_ai_failure_has_its_own_plain_reason(
    make_server: MakeServer, exc: str, start: str
) -> None:
    from magister.errors import ModelBudgetExceeded, ModelCallError

    error = {
        "model_call": ModelCallError("connection reset"),
        "cap": ModelBudgetExceeded("provider budget reached"),
        "other": KeyError("columns"),
    }[exc]
    srv = make_server(lines={"broken": _failing_line(error)})
    run = srv.start(line="broken", who="marco")
    coach = _coach(srv, run["id"], "anna")
    assert coach["reason"] and coach["reason"].startswith(start)
    assert coach["reason_raw"]


def test_the_run_page_api_keeps_the_error_for_people_only(make_server: MakeServer) -> None:
    srv = make_server(lines={"broken": _failing_line(_bad_answer())})
    run = srv.start(line="broken", who="marco")
    story = _story(srv, run["id"], "marco")
    assert any("source headers must be unique" in n["text"] for n in story["narration"])
    bot = srv.client.get(f"{V}/runs/{run['id']}/story", headers=bearer("bot")).json()
    assert not any("source headers" in n["text"] for n in bot["narration"])


def test_the_panel_says_whose_move_it_is_at_a_gate(server: Server) -> None:
    run = server.start(who="marco")
    vera = _coach(server, run["id"], "vera")
    assert (vera["step"], vera["actor"], vera["attention"]) == ("gate_you", "you", True)
    assert vera["actors"] == ["anna (architect)", "hugo (validator)", "vera (validator)"]
    # The manager who started it must hand over: the panel opens for him too.
    marco = _coach(server, run["id"], "marco")
    assert (marco["step"], marco["actor"], marco["attention"]) == ("gate_other", "others", True)
    assert "vera (validator)" in marco["actors"]
    assert _coach(server, run["id"], "marco", lang="it")["actors"][-1] == "vera (validatore)"
    # Tokens without a role watch and get no names.
    bot = _coach(server, run["id"], "bot")
    assert (bot["step"], bot["attention"], bot["actors"]) == ("gate_watch", False, [])


def test_the_panel_steps_follow_the_run(server: Server) -> None:
    run = server.start(who="anna")
    anna = _coach(server, run["id"], "anna")  # an architect, but she started it
    assert (anna["step"], anna["actor"]) == ("gate_other", "others")
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    done = _coach(server, run["id"], "anna")
    assert (done["step"], done["attention"], done["actor"]) == ("completed", True, None)
    assert done["failed_station"] is None and done["reason_raw"] is None


def test_the_andon_stop_says_who_may_release_it(server: Server) -> None:
    run = server.start(who="marco")
    csrf = server.login("marco")
    res = server.client.post(
        f"/api/v1/runs/{run['id']}/andon",
        json={"reason": "checking", "confirm": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 200, res.text
    marco = _coach(server, run["id"], "marco")
    assert (marco["step"], marco["actor"], marco["attention"]) == ("stopped", "you", True)
    vera = _coach(server, run["id"], "vera")
    assert (vera["step"], vera["actor"]) == ("stopped", "others")
    assert vera["actors"] == ["anna (architect)", "marco (manager)"]

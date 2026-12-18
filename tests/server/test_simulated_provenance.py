"""Final rehearsal (17/12): a run whose decisions were all taken by a simulated person must not
be shown as "real people decide". The people badge follows the chain, in every view."""

from __future__ import annotations

import re
from pathlib import Path

from .conftest import Server, bearer
from .test_demo_people import _demo, _simulate

STATIC = Path(__file__).resolve().parents[2] / "src" / "magister" / "server" / "static"


def test_every_view_counts_the_simulated_decisions(server: Server) -> None:
    local = _demo(server)
    sim = server.start(who="anna")["id"]
    assert _simulate(local, sim, "anna", behaviour="rubber_stamp").status_code == 200
    real = server.start(who="anna")["id"]
    assert server.decide(real, "vera", "approve", note="ok").status_code == 200
    h = bearer("anna")

    overview = local.get("/api/v1/visual/overview", headers=h).json()
    by_id = {v["run_id"]: v for v in overview["verification"]}
    assert by_id[sim]["simulated_decisions"] == 1 and by_id[real]["simulated_decisions"] == 0
    for path in (f"/api/v1/runs/{sim}", f"/api/v1/visual/runs/{sim}/story"):
        body = local.get(path, headers=h).json()
        run = body.get("run", body)
        assert run["simulated_decisions"] == 1, path
    compare = local.get("/api/v1/visual/compare", params={"a": sim, "b": real}, headers=h)
    assert compare.json()["a"]["run"]["simulated_decisions"] == 1
    assert compare.json()["b"]["run"]["simulated_decisions"] == 0

    for lang, words, real_words in (
        ("en", "1 decision by a simulated person", "real people decided"),
        ("it", "1 decisione di una persona simulata", "persone reali hanno deciso"),
    ):
        report = local.get(f"/api/v1/visual/runs/{sim}/report", params={"lang": lang}, headers=h)
        assert words in report.text and real_words not in report.text
        other = local.get(f"/api/v1/visual/runs/{real}/report", params={"lang": lang}, headers=h)
        assert real_words in other.text


def test_the_page_never_says_real_people_for_simulated_decisions() -> None:
    code = (STATIC / "visual.js").read_text(encoding="utf-8")
    people = code[code.index("function provenanceChipsOnly") :]
    people = people[: people.index("\n  }\n")]
    # the real-people chip is the last branch: after people_simulated and simulated_decisions
    assert people.index("o.simulated_decisions ? simChip(o)") < people.index('t("people_real")')
    text = (STATIC / "visual-i18n.js").read_text(encoding="utf-8")
    assert "sempre una persona reale" not in text and "always real" not in text
    assert "tranne le decisioni simulate della modalità demo" in text


def test_counters_have_a_singular_form() -> None:
    for name in ("i18n.js", "visual-i18n.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        it = text[text.index("  it: {") :]
        assert not re.search(r'"1 (decisioni|esecuzioni|catene|chiamate|tentativi|giri)\b', it)
        assert '"1 decisione di una persona simulata"' in it
    for name in ("app.js", "visual.js"):
        code = (STATIC / name).read_text(encoding="utf-8")
        assert '.n === 1 && t(key + "_one") !== key + "_one"' in code, name

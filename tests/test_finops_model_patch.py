"""`cheaper_model_candidate` carries a line-file patch: a hypothesis, never applied (ADR 0023).
Kept apart from tests/test_finops.py so the metric tests and this output can change separately."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from magister.audit import SqliteAuditStore
from magister.cli import main
from magister.finops import Report, analyse_run, model_patch, recommend, render_recommendations
from magister.line import LineDef

from .test_finops import _clean_run


def _report() -> Report:
    """Five delivered runs of a station approved first time on an expensive model."""
    runs = [analyse_run(_clean_run(f"c{n}")) for n in range(5)]
    return Report([r for r in runs if r is not None])


def _db(tmp_path: Path) -> Path:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    for n in range(5):
        for rec in _clean_run(f"c{n}"):
            store.append(rec)
    store.close()
    return db


def test_the_patch_is_a_hypothesis_a_human_applies() -> None:
    report = _report()
    items = recommend(report)
    cheap = next(i for i in items if i.rule == "cheaper_model_candidate")
    patch = cheap.patch
    assert patch is not None
    assert (patch["status"], patch["applied"]) == ("hypothesis", False)
    assert "shadow run" in patch["verify_with"]
    assert (patch["line"], patch["station"], patch["set"]) == ("manual", "s", {"model": "small"})
    assert yaml.safe_load(patch["yaml"]) == {"stations": [{"id": "s", "model": "small"}]}
    assert "NOT applied" in patch["yaml"]
    # other rules keep their JSON shape
    assert all("patch" not in i.as_dict() for i in items if i.rule != "cheaper_model_candidate")
    text = render_recommendations(report, items)
    assert "line patch to try (a hypothesis, not applied)" in text
    assert "    stations:\n      - id: s\n        model: small\n" in text


def test_the_patched_station_is_a_valid_line_change() -> None:
    from magister_data.scenario import load_line

    patch = model_patch("retail_sales_consolidation/profile")
    assert patch is not None
    line = load_line()
    data = line.model_dump()
    for st in data["stations"]:
        if st["id"] == patch["station"]:
            st.update(patch["set"])
    changed = LineDef.from_dict(data)
    # the patch sets the model only: the station keeps its own max_tokens
    assert changed.station_model("profile") == ("small", line.station_model("profile")[1])
    assert changed.fingerprint() != line.fingerprint()


def test_names_that_cannot_go_into_a_line_file_get_no_patch() -> None:
    assert model_patch("line/Not An Id") is None
    shown = model_patch("evil\nline/profile")
    assert shown is not None and "\nline" not in shown["yaml"].split("edit\n")[0]
    assert yaml.safe_load(shown["yaml"]) == {"stations": [{"id": "profile", "model": "small"}]}


def test_the_cli_json_carries_the_patch(tmp_path: Path, capsys: Any) -> None:
    args = ["costs", "recommend", "--db", str(_db(tmp_path)), "--format", "json"]
    assert main(args) == 0
    recs = json.loads(capsys.readouterr().out)["recommendations"]
    cheap = next(r for r in recs if r["rule"] == "cheaper_model_candidate")
    assert cheap["patch"]["set"] == {"model": "small"} and cheap["patch"]["applied"] is False

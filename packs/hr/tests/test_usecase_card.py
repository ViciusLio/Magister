"""The use-case card for the Control Room's guided demo (docs/packs.md)."""

from __future__ import annotations

from importlib import resources
from typing import Any

import yaml

from magister_hr.hosted import LIVE_NAME, NAME

FIELDS = ("title", "problem", "agents", "humans", "simulated", "watch")


def _card() -> dict[str, Any]:
    text = (resources.files("magister_hr") / "magister_usecase.yaml").read_text("utf-8")
    data = yaml.safe_load(text)
    assert isinstance(data, dict)
    return data


def test_card_describes_the_hosted_lines_in_both_languages() -> None:
    card = _card()
    assert card["version"] == 1 and card["pack"] == "hr"
    assert card["lines"] == [NAME, LIVE_NAME]
    assert card["demo"] == "magister demo hr"
    for lang in ("en", "it"):
        for f in FIELDS:
            text = " ".join(card[lang][f].split())
            assert text and len(text) <= 600 and text.isprintable(), (lang, f)
        for hint in card[lang]["hints"].values():
            assert len(" ".join(hint.split())) <= 600


def test_card_says_demo_only_synthetic_high_risk_and_legal_review() -> None:
    card = _card()
    en = " ".join(card["en"][f] for f in FIELDS)
    it = " ".join(card["it"][f] for f in FIELDS)
    for needle in ("DEMO", "synthetic", "high-risk", "Annex III", "lawyer"):
        assert needle in en, needle
    for needle in ("DEMO", "sintetic", "alto rischio", "allegato III", "legale"):
        assert needle in it, needle


def test_card_says_propose_only_with_humans_deciding_everything() -> None:
    card = _card()
    assert "Propose-only" in card["en"]["humans"] and "decide everything" in card["en"]["humans"]
    assert "Solo proposte" in card["it"]["humans"] and "decidono tutto" in card["it"]["humans"]


def test_the_guide_validates_and_discovers_the_use_case_card() -> None:
    """The Control Room's Guide reads the card with its own parser and finds the pack through
    its `magister.demos` entry point (as packs/sdd does). Only the simulated line is hosted by
    default; hiring_round_live appears only when the server opts it in (ADR 0010)."""
    import importlib.metadata
    from pathlib import Path

    import pytest

    guide = pytest.importorskip("magister.server.guide")
    path = Path(str(resources.files("magister_hr") / "magister_usecase.yaml"))
    case = guide.load_use_case_file(path)
    assert case.pack == "hr" and case.lines == (NAME, LIVE_NAME)
    for lang in ("en", "it"):
        card = case.card(lang, hosted=[NAME])
        assert card.hosted == [NAME] and card.demo == "magister demo hr"
        assert card.docs_url.endswith("docs/adr/0017-hr-pack-hiring-round.md")
        assert set(card.hints) == {"gate_criteria", "gate_shortlist", "gate_kit"}
        assert case.hint(lang, "gate_shortlist")
    try:
        importlib.metadata.distribution("magister-hr")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("magister-hr is not installed: entry points cannot be discovered")
    cases, problems = guide.discover_use_cases()
    assert [c.pack for c in cases].count("hr") == 1
    assert not [p for p in problems if "magister_hr" in p or "magister-hr" in p], problems

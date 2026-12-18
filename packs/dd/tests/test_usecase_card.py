"""The use-case card for the Control Room's guided demo (docs/packs.md)."""

from __future__ import annotations

from importlib import resources
from typing import Any

import yaml
from magister.server.guide import parse_use_case

from magister_dd.hosted import LIVE_NAME, NAME

FIELDS = ("title", "problem", "agents", "humans", "simulated", "watch")


def _card() -> dict[str, Any]:
    text = (resources.files("magister_dd") / "magister_usecase.yaml").read_text("utf-8")
    data = yaml.safe_load(text)
    assert isinstance(data, dict)
    return data


def test_card_describes_the_hosted_lines_in_both_languages() -> None:
    card = _card()
    assert card["version"] == 1 and card["pack"] == "dd"
    assert card["lines"] == [NAME, LIVE_NAME]
    assert card["demo"] == "magister demo dd"
    for lang in ("en", "it"):
        for f in FIELDS:
            text = " ".join(card[lang][f].split())
            assert text and len(text) <= 600 and text.isprintable(), (lang, f)
        assert set(card[lang]["hints"]) == {"gate_reviews", "gate_findings"}


def test_the_control_room_accepts_the_card() -> None:
    parse_use_case(_card(), "magister_dd")


def test_the_suggested_note_names_what_the_simulated_reviewers_wait_for() -> None:
    from magister_dd.script import FIX_FINANCIAL, FIX_TECHNICAL

    card = _card()
    for lang in ("en", "it"):
        note = card[lang]["notes"]["gate_reviews"]
        assert FIX_FINANCIAL in note and FIX_TECHNICAL in note, lang
    use_case = parse_use_case(card, "magister_dd")
    assert use_case.card("it", [NAME]).notes["gate_reviews"].startswith("Revisione finanziaria")

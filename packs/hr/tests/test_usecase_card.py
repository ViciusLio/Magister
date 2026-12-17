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

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from magister_sdd.checkfile import parse_traced_check
from magister_sdd.ears import EarsError, classify
from magister_sdd.models import FeatureRequest, Requirements, Tasks, expand


@pytest.mark.parametrize(
    ("text", "pattern"),
    [
        ("THE checkout SHALL show prices in EUR", "ubiquitous"),
        ("WHEN the total is 50.00 EUR or more, THE checkout SHALL charge no fee", "event"),
        ("WHILE the shop is in maintenance THE checkout SHALL refuse orders", "state"),
        ("WHERE express delivery is offered, THE checkout SHALL add 9.90 EUR", "optional"),
        ("IF the total is negative, THEN THE checkout SHALL refuse the order", "unwanted"),
        ("WHILE on sale, WHEN the total is 20 EUR, THE checkout SHALL charge 2 EUR", "complex"),
        (
            "WHERE vouchers exist, IF the voucher expired THEN the checkout shall refuse it",
            "complex",
        ),
    ],
)
def test_ears_patterns(text: str, pattern: str) -> None:
    assert classify(text) == pattern


@pytest.mark.parametrize(
    "text",
    [
        "Free shipping above 50 EUR",  # no shall
        "The checkout should charge no fee",  # should is not shall
        "WHEN the total is high SHALL charge nothing",  # no system
        "THE SHALL charge nothing",  # empty system name
        "IF the total is negative THE checkout SHALL refuse it",  # IF without THEN
        "WHEN a, WHEN b, THE checkout SHALL do c",  # two triggers
        "Ideally THE checkout SHALL be fast",  # precondition must start with a keyword
        "THE checkout SHALL",  # no response
    ],
)
def test_non_ears_text_is_refused(text: str) -> None:
    with pytest.raises(EarsError):
        classify(text)


def test_ears_check_is_linear_on_hostile_text() -> None:
    hostile = "WHEN " + "where when if then , " * 5_000 + " the x shall y"
    with pytest.raises(EarsError):
        classify(hostile)


def _reqs(*criteria: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "introduction": "x",
        "requirements": [
            {
                "id": f"REQ-{n}",
                "title": "t",
                "user_story": "s",
                "criteria": [{"id": i, "text": t} for i, t in acs],
            }
            for n, acs in enumerate(criteria, start=1)
        ],
    }


OK = "THE checkout SHALL charge no fee"


def test_requirement_and_criterion_ids_must_be_sequential() -> None:
    Requirements.model_validate(_reqs([("REQ-1.AC-1", OK), ("REQ-1.AC-2", OK)]))
    with pytest.raises(ValidationError, match=r"REQ-1.AC-2"):
        Requirements.model_validate(_reqs([("REQ-1.AC-1", OK), ("REQ-1.AC-3", OK)]))
    bad = _reqs([("REQ-1.AC-1", OK)])
    bad["requirements"][0]["id"] = "REQ-7"
    with pytest.raises(ValidationError, match="REQ-1"):
        Requirements.model_validate(bad)


def test_criteria_must_be_ears() -> None:
    with pytest.raises(ValidationError, match="shall"):
        Requirements.model_validate(_reqs([("REQ-1.AC-1", "It is free above fifty euro")]))


def test_tasks_depend_only_on_earlier_tasks() -> None:
    task = {"title": "t", "serves": ["REQ-1"], "files": ["a.py"]}
    Tasks.model_validate({"tasks": [{"id": "T-1", "depends_on": [], **task}]})
    for deps in (["T-1"], ["T-2"], ["X-1"]):
        with pytest.raises(ValidationError, match="earlier"):
            Tasks.model_validate({"tasks": [{"id": "T-1", "depends_on": deps, **task}]})


def test_expand_refuses_invented_ids() -> None:
    reqs = Requirements.model_validate(_reqs([("REQ-1.AC-1", OK), ("REQ-1.AC-2", OK)]))
    assert expand(["REQ-1"], reqs) == {"REQ-1.AC-1", "REQ-1.AC-2"}
    assert expand(["REQ-1.AC-2"], reqs) == {"REQ-1.AC-2"}
    with pytest.raises(ValueError, match="unknown"):
        expand(["REQ-2"], reqs)


@pytest.mark.parametrize("path", ["../x.py", "/abs.py", ".kiro/specs/a.md", "a/./b.py"])
def test_request_paths_follow_the_sdlc_rules(path: str) -> None:
    with pytest.raises(ValidationError):
        FeatureRequest.model_validate(
            {"key": "AB-1", "title": "t", "description": "", "allowed_paths": [path]}
        )


def test_check_cases_must_name_criterion_ids() -> None:
    good = b'CHECK = {"module": "m", "function": "f", "argument": "str", "cases": [' + (
        b'{"input": "a", "expected": "b", "verifies": ["REQ-1.AC-1"]}]}'
    )
    assert parse_traced_check(good).cases[0].verifies == ["REQ-1.AC-1"]
    for verifies in (b'["REQ-1"]', b'["req-1.ac-1"]', b'["REQ-1.AC-1", "REQ-1.AC-1"]'):
        bad = good.replace(b'["REQ-1.AC-1"]', verifies)
        with pytest.raises(ValueError, match="verifies"):
            parse_traced_check(bad)
    with pytest.raises(ValueError, match="literal"):
        parse_traced_check(b"CHECK = __import__('os').system('true')")


def test_use_case_card_follows_the_guided_demo_format() -> None:
    """docs/packs.md: EN and IT required, at most 600 characters per text, no control chars."""
    from importlib import resources

    import yaml

    card = yaml.safe_load(
        (resources.files("magister_sdd") / "magister_usecase.yaml").read_text("utf-8")
    )
    assert card["version"] == 1 and card["pack"] == "sdd" and card["lines"] == []
    assert card["demo"] == "magister demo sdd"
    for lang in ("en", "it"):
        texts = card[lang]
        assert set(texts) >= {"title", "problem", "agents", "humans", "simulated", "watch"}
        for text in texts.values():
            assert isinstance(text, str) and 0 < len(text) <= 600
            assert all(c.isprintable() for c in text)


def test_the_guide_validates_and_discovers_the_use_case_card() -> None:
    """The Control Room's Guide reads the card with its own parser and finds the pack through
    its `magister.demos` entry point; with no hosted line it shows the CLI demo command."""
    import importlib.metadata
    from importlib import resources
    from pathlib import Path

    guide = pytest.importorskip("magister.server.guide")
    path = Path(str(resources.files("magister_sdd") / "magister_usecase.yaml"))
    case = guide.load_use_case_file(path)
    for lang in ("en", "it"):
        card = case.card(lang, hosted=["retail_sales"])
        assert card.hosted == [] and card.demo == "magister demo sdd"
        assert card.docs_url.endswith("docs/sdd.md")
    try:
        importlib.metadata.distribution("magister-sdd")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("magister-sdd is not installed: entry points cannot be discovered")
    cases, problems = guide.discover_use_cases()
    assert [c.pack for c in cases].count("sdd") == 1
    assert not [p for p in problems if "sdd" in p], problems

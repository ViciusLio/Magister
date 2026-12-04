from __future__ import annotations

import pytest

from magister_data.schemas import (
    InspectorNote,
    MalformedModelOutput,
    RuleSet,
    TestSuite,
    parse_model_json,
)


def test_fenced_and_bare_json_are_accepted() -> None:
    fenced = 'Sure.\n```json\n{"comment": "fine"}\n```\nBye.'
    assert parse_model_json(fenced, InspectorNote).comment == "fine"
    assert parse_model_json('Result: {"comment": "ok"}', InspectorNote).comment == "ok"


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("I think you should drop the refunds.", "no JSON object"),
        ('{"comment": "unterminated}', "invalid JSON"),
        ('{"comment": "x", "extra": 1}', "<unexpected field>: Extra inputs"),  # key not echoed
        ('{"tests": [{"id": "T1", "kind": "exec_python", "why": "x"}], "rationale": "r"}', "kind"),
    ],
)
def test_malformed_answers_raise_cleanly(text: str, match: str) -> None:
    model = TestSuite if "tests" in text else InspectorNote
    with pytest.raises(MalformedModelOutput, match=match):
        parse_model_json(text, model)


def test_rules_need_exactly_one_mapping_and_known_ops() -> None:
    base = '"target_schema": [{"name": "date", "type": "date"}], "rationale": "r"'
    with pytest.raises(MalformedModelOutput, match="map_columns"):
        parse_model_json(
            "{" + base + ', "rules": [{"id": "R1", "op": "flag_refunds", "why": "w"}]}', RuleSet
        )
    with pytest.raises(MalformedModelOutput, match="op"):
        parse_model_json(
            "{" + base + ', "rules": [{"id": "R1", "op": "rm_rf", "why": "w"}]}', RuleSet
        )
    with pytest.raises(MalformedModelOutput, match="unknown target"):
        parse_model_json(
            "{" + base + ', "rules": [{"id": "R1", "op": "map_columns", "why": "w", '
            '"mapping": {"x": "password"}}]}',
            RuleSet,
        )


def test_fence_parsing_is_linear_on_hostile_input() -> None:
    import time

    hostile = "```json " + "{" * 200_000 + " no closing fence"
    begin = time.perf_counter()
    with pytest.raises(MalformedModelOutput):
        parse_model_json(hostile, InspectorNote)
    assert time.perf_counter() - begin < 1.0
    many_fences = "```x```" * 50_000 + '```json {"comment": "late"} ```'
    assert parse_model_json(many_fences, InspectorNote).comment == "late"

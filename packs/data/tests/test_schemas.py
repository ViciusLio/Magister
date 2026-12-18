from __future__ import annotations

import pytest
from pydantic import ValidationError

from magister_data.schemas import (
    InspectorNote,
    MalformedModelOutput,
    MapColumns,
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


def test_the_live_rules_system_message_names_every_canonical_column() -> None:
    """A real model is told which target columns are allowed (real-provider test, finding 3:
    claude-haiku-5-5 mapped a column to an invented `sale_date`)."""
    import json

    from magister_data.handlers import AGENT_SYSTEMS, RULES_LIVE_SYSTEM, live_system
    from magister_data.schemas import CANONICAL_COLUMNS, RuleSet

    assert AGENT_SYSTEMS["propose_rules"] == (RULES_LIVE_SYSTEM, RuleSet)
    live = live_system(*AGENT_SYSTEMS["propose_rules"])
    instructions = live.split("The JSON object must validate", 1)[0]
    assert f"target must be one of: {', '.join(CANONICAL_COLUMNS)}." in instructions
    schema = json.loads(live.split("this JSON Schema: ", 1)[1])
    targets = schema["$defs"]["MapColumns"]["properties"]["mapping"]["additionalProperties"]
    assert targets["enum"] == list(CANONICAL_COLUMNS)
    for column in CANONICAL_COLUMNS:
        assert f'"{column}"' in live, column


def test_live_rules_prompt_says_headers_match_case_insensitively() -> None:
    """Real-provider test, run 4: claude-haiku-5-5 mapped both `sku` and `SKU`, which the
    validator refuses; a real model is told that one entry covers every spelling."""
    from magister_data.handlers import RULES_LIVE_SYSTEM
    from magister_data.schemas import MapColumns

    assert "match case-insensitively: list each once" in RULES_LIVE_SYSTEM
    with pytest.raises(ValidationError, match="case-insensitive"):
        MapColumns(op="map_columns", id="R1", why="w", mapping={"sku": "sku", "SKU": "sku"})


def test_the_schema_enum_does_not_change_validation() -> None:
    """The enum shapes the schema only: the validator still names the unknown target."""
    with pytest.raises(ValidationError, match="unknown target columns: sale_date"):
        MapColumns.model_validate(
            {"id": "R1", "op": "map_columns", "why": "w", "mapping": {"data": "sale_date"}}
        )

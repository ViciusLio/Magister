from __future__ import annotations

import pytest

from magister import (
    LineDef,
    LineDefinitionError,
    Permission,
    PermissionDenied,
    Principal,
    Role,
)

from .conftest import TOY_LINE


def test_only_humans_with_the_right_role_hold_permissions() -> None:
    assert Principal.human("a", Role.VALIDATOR).has(Permission.DECIDE_GATE)
    assert not Principal.human("a", Role.MANAGER).has(Permission.DECIDE_GATE)
    assert Principal.human("m", Role.MANAGER).has(Permission.PULL_ANDON)
    assert Principal.human("x", Role.ARCHITECT).has(Permission.DECIDE_GATE)
    assert not Principal.human("nobody").has(Permission.DECIDE_GATE)
    assert not Principal.agent("bot").has(Permission.DECIDE_GATE)
    assert not Principal.system("sys").has(Permission.PULL_ANDON)
    with pytest.raises(PermissionDenied):
        Principal.agent("bot").require(Permission.DECIDE_GATE)


def test_agents_cannot_hold_roles() -> None:
    with pytest.raises(ValueError):
        Principal("bot", Principal.agent("bot").kind, Role.VALIDATOR)


def test_valid_line_loads() -> None:
    line = LineDef.from_yaml(TOY_LINE)
    assert [s.id for s in line.stations] == ["draft", "review", "publish"]
    assert line.reviewing_gate("draft") is not None
    assert line.reviewing_gate("publish") is None


def bad(text: str) -> None:
    with pytest.raises(LineDefinitionError):
        LineDef.from_yaml(text)


def test_ai_output_cannot_reach_a_write_station_without_a_gate() -> None:
    bad("""
name: unsafe
stations:
  - {id: draft, kind: agent, handler: d}
  - {id: publish, kind: tool, handler: p, inputs: [draft], side_effect: write}
""")


def test_gate_must_come_before_the_write_station() -> None:
    bad("""
name: late-gate
stations:
  - {id: draft, kind: agent, handler: d}
  - {id: publish, kind: tool, handler: p, inputs: [draft], side_effect: external}
  - {id: review, kind: gate, reviews: [draft]}
""")


def test_transitive_ai_output_is_also_checked() -> None:
    bad("""
name: transitive
stations:
  - {id: draft, kind: agent, handler: d}
  - {id: clean, kind: tool, handler: c, inputs: [draft]}
  - {id: publish, kind: tool, handler: p, inputs: [clean], side_effect: write}
""")


def test_structural_errors_are_rejected() -> None:
    bad("name: x\nstations: []")
    bad(
        "name: x\nstations:\n  - {id: a, kind: tool, handler: h}\n"
        "  - {id: a, kind: tool, handler: h}"
    )
    bad("name: x\nstations:\n  - {id: a, kind: tool, handler: h, inputs: [ghost]}")
    bad("name: x\nstations:\n  - {id: a, kind: tool}")
    bad("name: x\nstations:\n  - {id: a, kind: tool, handler: h}\n  - {id: g, kind: gate}")
    bad(
        "name: x\nstations:\n  - {id: a, kind: agent, handler: h}\n"
        "  - {id: g, kind: gate, handler: h, reviews: [a]}"
    )
    bad("name: x\nsurprise: 1\nstations:\n  - {id: a, kind: tool, handler: h}")
    bad("- not a mapping")
    bad("name: [unclosed")


def test_a_station_can_have_only_one_gate_and_gates_cannot_be_read() -> None:
    bad("""
name: x
stations:
  - {id: a, kind: agent, handler: h}
  - {id: g1, kind: gate, reviews: [a]}
  - {id: g2, kind: gate, reviews: [a]}
""")
    bad("""
name: x
stations:
  - {id: a, kind: agent, handler: h}
  - {id: g, kind: gate, reviews: [a]}
  - {id: b, kind: tool, handler: h, inputs: [g]}
""")


def test_a_station_cannot_read_what_a_later_gate_reviews() -> None:
    with pytest.raises(LineDefinitionError, match="before gate 'review' has approved it"):
        LineDef.from_yaml(
            "name: t\nstations:\n"
            "  - {id: draft, kind: agent, handler: h}\n"
            "  - {id: critique, kind: agent, handler: h, inputs: [draft]}\n"
            "  - {id: review, kind: gate, reviews: [draft, critique]}\n"
        )
    ok = LineDef.from_yaml(
        "name: t\nstations:\n"
        "  - {id: draft, kind: agent, handler: h}\n"
        "  - {id: review, kind: gate, reviews: [draft]}\n"
        "  - {id: critique, kind: agent, handler: h, inputs: [draft]}\n"
    )
    assert [s.id for s in ok.stations] == ["draft", "review", "critique"]

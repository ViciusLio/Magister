from __future__ import annotations

import importlib.util
from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from magister import (
    Engine,
    LineDef,
    Principal,
    Role,
    SimClock,
    SimulatedLLM,
    StationContext,
)

# The live adapter tests need the `live` extra (httpx); the core must pass without it.
collect_ignore_glob = [] if importlib.util.find_spec("httpx") else ["live/*"]

_exporter = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(_exporter))
trace.set_tracer_provider(_provider)

TOY_LINE = """
name: toy
version: 1
budget_usd: 1.0
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 1}
  - {id: publish, kind: tool, handler: publish, inputs: [draft], side_effect: write}
"""

BOB = Principal.human("bob", Role.MANAGER)  # starts runs and operates the line
ALICE = Principal.human("alice", Role.VALIDATOR)  # decides at gates
ERIN = Principal.human("erin", Role.VALIDATOR)  # second validator


def draft(ctx: StationContext) -> dict[str, Any]:
    reply = ctx.llm.complete(system="You draft.", prompt=f"topic={ctx.initial['topic']}")
    return {"text": reply.text, "feedback_seen": ctx.feedback}


def publish(ctx: StationContext) -> dict[str, Any]:
    return {"published": ctx.inputs["draft"]["text"]}


@pytest.fixture
def spans() -> InMemorySpanExporter:
    _exporter.clear()
    return _exporter


@pytest.fixture
def line() -> LineDef:
    return LineDef.from_yaml(TOY_LINE)


@pytest.fixture
def llm() -> SimulatedLLM:
    return SimulatedLLM({"draft": ["first draft", "second draft", "third draft"]})


@pytest.fixture
def engine(llm: SimulatedLLM) -> Iterator[Engine]:
    yield Engine({"draft": draft, "publish": publish}, llm=llm, clock=SimClock(), simulated=True)

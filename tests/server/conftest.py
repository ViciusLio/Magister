"""Fixtures for the Control Room tests. Skipped when the `server` extra is not installed."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from magister import LineDef, SimulatedLLM, SqliteAuditStore, StationContext
from magister.hosting import LineSpec, RunBundle
from magister.server.app import create_app
from magister.server.config import ServerConfig, hash_token

AUDIT_KEY = b"k" * 32  # test key, obviously fake
BASE = "https://localhost"

# Obviously fake tokens, long enough for the hashing tool.
TOKENS = {
    "anna": "fake-token-anna-architect-0000000000",
    "vera": "fake-token-vera-validator-0000000000",
    "hugo": "fake-token-hugo-validator-0000000000",
    "marco": "fake-token-marco-manager-00000000000",
    "bot": "fake-token-bot-agent-000000000000000",
    "ci": "fake-token-ci-system-0000000000000000",
}
ROLES = {
    "anna": ("human", "architect"),
    "vera": ("human", "validator"),
    "hugo": ("human", "validator"),
    "marco": ("human", "manager"),
    "bot": ("agent", None),
    "ci": ("system", None),
}

TOY = """
name: toy
version: 1
budget_usd: 1.0
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 2}
  - {id: publish, kind: tool, handler: publish, inputs: [draft], side_effect: write}
"""
HOSTILE = '<img src=x onerror="alert(1)"><script>alert(2)</script>'
BIDI = "pay 100 EUR \u202eRUE 0001\u202c to\u200b account"  # reads as "pay 1000 EUR"


def bearer(name: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[name]}"}


def config_data(**extra: Any) -> dict[str, Any]:
    return {
        "principals": [
            {"id": n, "kind": k, "role": r, "token_sha256": hash_token(TOKENS[n])}
            if r
            else {"id": n, "kind": k, "token_sha256": hash_token(TOKENS[n])}
            for n, (k, r) in ROLES.items()
        ],
        **extra,
    }


def _toy_spec(
    name: str, *, answers: list[str], budget: float = 1.0, cost: float = 0.01
) -> LineSpec:
    line = LineDef.from_yaml(TOY.replace("budget_usd: 1.0", f"budget_usd: {budget}"))

    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            reply = ctx.llm.complete(system="You draft.", prompt="draft something")
            return {"text": reply.text, "feedback": ctx.feedback}

        def publish(ctx: StationContext) -> dict[str, Any]:
            (workspace / "published.txt").write_text(str(ctx.inputs["draft"]["text"]))
            return {"published": ctx.inputs["draft"]["text"]}

        return RunBundle(
            handlers={"draft": draft, "publish": publish},
            llm=SimulatedLLM({"draft": answers}, cost_per_1k_tokens=cost),
            initial={},
        )

    return LineSpec(
        name=name,
        title=f"Toy line {name}",
        description="A toy line for tests.",
        line=line,
        simulated=True,
        build=build,
    )


def toy_lines() -> dict[str, LineSpec]:
    return {
        "toy": _toy_spec("toy", answers=["first draft", "second draft", "third draft"]),
        "hostile": _toy_spec("hostile", answers=[HOSTILE, HOSTILE, HOSTILE]),
        "bidi": _toy_spec("bidi", answers=[BIDI, BIDI, BIDI]),
        # The first call costs 0.1 (5 tokens at 20 USD per 1k): over the 0.05 budget.
        "pricey": _toy_spec("pricey", answers=["costly"] * 3, budget=0.05, cost=20.0),
    }


@dataclass
class Server:
    client: TestClient
    db: Path
    workspace: Path
    store: SqliteAuditStore

    def login(self, name: str) -> str:
        res = self.client.post("/api/v1/session", json={"token": TOKENS[name]})
        assert res.status_code == 200, res.text
        csrf = res.json()["csrf_token"]
        assert isinstance(csrf, str)
        return csrf

    def start(self, line: str = "toy", who: str = "marco") -> dict[str, Any]:
        res = self.client.post("/api/v1/runs", json={"line": line}, headers=bearer(who))
        assert res.status_code == 201, res.text
        body: dict[str, Any] = res.json()
        return body

    def gate(self, run_id: str, who: str = "vera") -> dict[str, Any]:
        res = self.client.get(f"/api/v1/runs/{run_id}/gate", headers=bearer(who))
        assert res.status_code == 200, res.text
        body: dict[str, Any] = res.json()
        return body

    def decide(self, run_id: str, who: str, decision: str, *, note: str = "", **extra: Any) -> Any:
        gate = self.gate(run_id, who)
        seen = extra.pop("seen_sha256", None) or {
            a["id"]: a["content_sha256"] for a in gate["artifacts"]
        }
        return self.client.post(
            f"/api/v1/runs/{run_id}/gates/{gate['request_id']}/decision",
            json={"decision": decision, "note": note, "seen_sha256": seen, **extra},
            headers=bearer(who),
        )

    def records(self, run_id: str) -> list[dict[str, Any]]:
        res = self.client.get(f"/api/v1/runs/{run_id}", headers=bearer("anna"))
        assert res.status_code == 200, res.text
        timeline: list[dict[str, Any]] = res.json()["timeline"]
        return timeline


MakeServer = Callable[..., Server]


@pytest.fixture
def make_server(tmp_path: Path) -> Iterator[MakeServer]:
    stores: list[SqliteAuditStore] = []

    def make(
        *,
        lines: dict[str, LineSpec] | None = None,
        db: Path | None = None,
        **config: Any,
    ) -> Server:
        cfg = ServerConfig.model_validate(config_data(**config))
        db_path = db or tmp_path / "audit.db"
        workspace = tmp_path / "work"
        workspace.mkdir(exist_ok=True)
        store = SqliteAuditStore(db_path)
        stores.append(store)
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=toy_lines() if lines is None else lines,
            workspace_dir=workspace,
        )
        return Server(TestClient(app, base_url=BASE), db_path, workspace, store)

    yield make
    for store in stores:
        store.close()


@pytest.fixture
def server(make_server: MakeServer) -> Server:
    return make_server()

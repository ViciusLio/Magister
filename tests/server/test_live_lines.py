"""ADR 0010: the Control Room hosts live lines, opted in explicitly, against a local fake
provider (no real network, no real key)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from magister import LineDef, MagisterError, SqliteAuditStore, StationContext
from magister.hosting import LineSpec, RunBundle
from magister.live.ledger import SqliteLedgerStore
from magister.llm import LLMAdapter
from magister.server.app import create_app, live_setup
from magister.server.config import ConfigError, ServerConfig

from ..live.conftest import KEY, FakeProvider, Reply, openai_ok
from .conftest import AUDIT_KEY, TOY, Server, bearer, config_data, toy_lines

ENV = {"FAKE_API_KEY": KEY}


def models_yaml(path: Path, fake: FakeProvider, cap: str = "") -> Path:
    path.write_text(
        f"""
version: 1
providers:
  fakeai:
    kind: openai
    base_url: {fake.base_url}/v1
    api_key_env: FAKE_API_KEY
    model: fake-model
    max_tokens: 100
    timeout_s: 2
    max_retries: 0
    prices:
      fake-model: {{input: 1.0, output: 10.0}}
{cap}
  nocap:
    kind: openai
    base_url: {fake.base_url}/v1
    api_key_env: OTHER_KEY
    model: other-model
""",
        encoding="utf-8",
    )
    return path


def live_toy(
    name: str = "paid",
    *,
    budget: float | None = 1.0,
    swap: Callable[[LLMAdapter], LLMAdapter] | None = None,
) -> LineSpec:
    text = TOY if budget is not None else TOY.replace("budget_usd: 1.0\n", "")
    if budget is not None:
        text = text.replace("budget_usd: 1.0", f"budget_usd: {budget}")

    def build_live(workspace: Path, llm: LLMAdapter) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            reply = ctx.llm.complete(system="You draft.", prompt="draft something")
            return {"text": reply.text}

        def publish(ctx: StationContext) -> dict[str, Any]:
            return {"published": ctx.inputs["draft"]["text"]}

        return RunBundle(
            handlers={"draft": draft, "publish": publish},
            llm=swap(llm) if swap else llm,
            initial={},
        )

    def build(workspace: Path) -> RunBundle:
        raise MagisterError("needs a real model")

    return LineSpec(
        name=name,
        title=f"Paid {name}",
        description="A toy line with a real model.",
        line=LineDef.from_yaml(text),
        simulated=False,
        build=build,
        build_live=build_live,
    )


class Live:
    """A Control Room with live lines, plus every response it gave (to look for the key)."""

    def __init__(self, server: Server, fake: FakeProvider) -> None:
        self.server = server
        self.fake = fake
        self.responses: list[str] = []

    @property
    def client(self) -> TestClient:
        return self.server.client

    def call(self, method: str, path: str, who: str, **kw: Any) -> Any:
        res = self.client.request(method, "/api/v1" + path, headers=bearer(who), **kw)
        self.responses.append(res.text)
        return res

    def start(self, who: str = "marco", line: str = "paid", **body: Any) -> Any:
        return self.call("POST", "/runs", who, json={"line": line, **body})


MakeLive = Callable[..., Live]


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    server = FakeProvider()
    yield server
    server.close()


@pytest.fixture
def make_live(tmp_path: Path, fake: FakeProvider) -> Iterator[MakeLive]:
    stores: list[Any] = []

    def make(
        *,
        lines: dict[str, LineSpec] | None = None,
        live_lines: dict[str, Any] | None = None,
        cap: str = "",
        env: dict[str, str] | None = None,
        db: Path | None = None,
    ) -> Live:
        models = models_yaml(tmp_path / "magister.models.yaml", fake, cap)
        cfg = ServerConfig.model_validate(
            config_data(
                live_lines={"paid": {"provider": "fakeai"}} if live_lines is None else live_lines,
                models_config=str(models),
            )
        )
        db_path = db or tmp_path / "magister.db"
        found = {**toy_lines(), "paid": live_toy()} if lines is None else lines
        hosted, live, providers, registry = live_setup(
            cfg, found, db=db_path, environ=ENV if env is None else env
        )
        if registry is not None:
            stores.append(registry)
        workspace = tmp_path / "work"
        workspace.mkdir(exist_ok=True)
        store = SqliteAuditStore(db_path)
        stores.append(store)
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=hosted,
            workspace_dir=workspace,
            live=live,
            providers=providers,
        )
        server = Server(TestClient(app, base_url="https://localhost"), db_path, workspace, store)
        return Live(server, fake)

    yield make
    for store in stores:
        store.close()


def control_denials(store: SqliteAuditStore) -> list[Any]:
    return [
        r
        for run_id in store.run_ids()
        if run_id.startswith("control-")
        for r in store.records(run_id)
        if r.type == "run.start_denied"
    ]


# ------------------------------------------------------------------------------ opt-in
def test_a_live_variant_is_not_hosted_without_opt_in(tmp_path: Path) -> None:
    cfg = ServerConfig.model_validate(config_data())
    found = {**toy_lines(), "paid": live_toy()}
    hosted, live, providers, registry = live_setup(cfg, found, db=tmp_path / "x.db")
    assert registry is None
    assert "paid" not in hosted and "toy" in hosted
    assert live == {} and providers == []
    assert not (tmp_path / "x.db").exists()  # no models config read, no ledger opened


def test_a_live_variant_given_directly_without_a_binding_is_refused_as_before(
    make_server: Any,
) -> None:
    server = make_server(lines={"paid": live_toy()})
    res = server.client.post(
        "/api/v1/runs", json={"line": "paid", "confirm_live": True}, headers=bearer("marco")
    )
    assert res.status_code == 409 and "simulated models only" in res.json()["error"]["message"]
    assert server.store.run_ids() == []


@pytest.mark.parametrize(
    ("live_lines", "lines", "env", "message"),
    [
        ({"nope": {"provider": "fakeai"}}, None, None, "'nope' is not installed"),
        ({"toy": {"provider": "fakeai"}}, None, None, "'toy' has no live variant"),
        ({"paid": {"provider": "ghost"}}, None, None, "provider 'ghost' is not in the models"),
        ({"paid": {"provider": "fakeai"}}, None, {}, "FAKE_API_KEY is not set"),
        ({"paid": {"provider": "fakeai", "budget_usd": 0.5}}, None, None,
         "budget_usd 0.5 is below the line's worst case"),
    ],
)  # fmt: skip
def test_live_config_errors_stop_the_server(
    make_live: MakeLive,
    live_lines: dict[str, Any],
    lines: dict[str, str] | None,
    env: dict[str, str] | None,
    message: str,
) -> None:
    specs = {**toy_lines(), "paid": live_toy(budget=None if lines else 1.0)}
    with pytest.raises(ConfigError) as caught:
        make_live(live_lines=live_lines, lines=specs, env=env if env is not None else ENV)
    assert message in str(caught.value)
    assert KEY not in str(caught.value)


def test_a_missing_models_file_stops_the_server(tmp_path: Path) -> None:
    cfg = ServerConfig.model_validate(
        config_data(
            live_lines={"paid": {"provider": "fakeai"}},
            models_config=str(tmp_path / "missing.yaml"),
        )
    )
    with pytest.raises(ConfigError, match="not found"):
        live_setup(cfg, {"paid": live_toy()}, db=tmp_path / "x.db", environ=ENV)


def test_live_lines_config_is_strict() -> None:
    for bad in (
        {"paid": {"provider": "Fake AI"}},
        {"Paid": {"provider": "fakeai"}},
        {"paid": {"provider": "fakeai", "budget_usd": 0}},
        {"paid": {"provider": "fakeai", "budget_usd": float("nan")}},
        {"paid": {"provider": "fakeai", "api_key": "x"}},
    ):
        with pytest.raises(ValueError):
            ServerConfig.model_validate(config_data(live_lines=bad))


# ---------------------------------------------------------------------- who may start
def test_a_manager_starts_a_live_run_labelled_truthfully(make_live: MakeLive) -> None:
    room = make_live()
    room.fake.replies = [openai_ok("a real draft", tokens_in=100, tokens_out=20)]
    lines = {line["name"]: line for line in room.call("GET", "/lines", "vera").json()}
    paid = lines["paid"]
    assert (paid["model_simulated"], paid["people_simulated"], paid["simulated"]) == (
        False,
        False,
        False,
    )
    assert (paid["model_provider"], paid["model_name"]) == ("fakeai", "fake-model")
    assert lines["toy"]["model_provider"] is None
    res = room.start(confirm_live=True)
    assert res.status_code == 201, res.text
    run = res.json()
    assert run["status"] == "awaiting_gate"
    assert (run["model_simulated"], run["people_simulated"], run["simulated"]) == (
        False,
        False,
        False,
    )
    assert (run["model_provider"], run["model_name"]) == ("fakeai", "fake-model")
    assert run["cost_usd"] == pytest.approx((100 * 1.0 + 20 * 10.0) / 1_000_000)
    # not the line's own (simulator) budget: the line's worst case with this model
    assert run["budget_usd"] == paid["budget_usd"] and run["budget_usd"] > 1.0
    records = room.server.store.records(run["id"])
    assert records[0].data["model_simulated"] is False
    assert records[0].data["people_simulated"] is False
    assert all(r.simulated is False for r in records)
    call = next(r for r in records if r.type == "llm.call")
    assert call.data["provider"] == "fakeai" and call.data["model_version"] == "fake-model-2026"
    assert room.fake.requests[0]["headers"]["authorization"] == f"Bearer {KEY}"
    # a validator decides; the run completes
    res = room.server.decide(run["id"], "vera", "approve")
    assert res.status_code == 200 and res.json()["status"] == "completed"
    # the architect may start one too
    room.fake.replies = [openai_ok()]
    assert room.start("anna", confirm_live=True).status_code == 201


def test_confirm_live_is_required(make_live: MakeLive) -> None:
    room = make_live()
    res = room.start()
    assert res.status_code == 400 and res.json()["error"]["code"] == "confirm_required"
    assert room.server.store.run_ids() == [] and room.fake.requests == []
    assert list(room.server.workspace.iterdir()) == []
    # a simulated line does not need it, and ignores it
    assert room.start(line="toy").status_code == 201


@pytest.mark.parametrize("who", ["vera", "hugo", "bot", "ci"])
def test_others_cannot_start_a_live_run_and_the_refusal_is_audited(
    make_live: MakeLive, who: str
) -> None:
    room = make_live()
    for _ in range(3):
        res = room.start(who, confirm_live=True)
        assert res.status_code == 403, res.text
    assert room.fake.requests == []
    assert [r for r in room.server.store.run_ids() if not r.startswith("control-")] == []
    assert list(room.server.workspace.iterdir()) == []
    (denial,) = control_denials(room.server.store)  # coalesced: three refusals, one record
    assert denial.actor == who and denial.data["line"] == "paid"
    assert denial.data["real_model"] is True
    # without confirm_live, the permission is still checked (and coalesced) first
    assert room.start(who).status_code == 403
    assert len(control_denials(room.server.store)) == 1
    # simulated lines are unchanged for validators and systems
    if who in ("vera", "hugo", "ci"):
        assert room.start(who, line="toy").status_code == 201


def test_the_bundle_must_use_the_adapter_the_room_built(make_live: MakeLive) -> None:
    class Other:
        provider = "elsewhere"

        def complete(self, **kw: Any) -> Any:
            raise AssertionError("must not be called")

    room = make_live(lines={"paid": live_toy(swap=lambda llm: Other())})
    res = room.start(confirm_live=True)
    assert res.status_code == 409 and "must use the model adapter" in res.text
    assert room.server.store.run_ids() == [] and room.fake.requests == []


def test_a_budget_override_is_the_budget_runs_get(make_live: MakeLive) -> None:
    low = {"provider": "fakeai", "budget_usd": 0.5, "allow_low_budget": True}
    room = make_live(live_lines={"paid": low})  # below the worst case, explicitly allowed
    lines = {line["name"]: line for line in room.call("GET", "/lines", "marco").json()}
    assert lines["paid"]["budget_usd"] == 0.5
    room.fake.replies = [openai_ok()]
    run = room.start(confirm_live=True).json()
    assert run["budget_usd"] == 0.5
    assert room.server.store.records(run["id"])[0].data["budget_usd"] == 0.5


# ------------------------------------------------------------------------- Andon, caps
def test_the_andon_stops_and_releases_a_live_run(make_live: MakeLive) -> None:
    room = make_live()
    room.fake.replies = [openai_ok(), openai_ok("second")]
    rid = room.start(confirm_live=True).json()["id"]
    stop = {"reason": "check", "confirm": True}
    res = room.call("POST", f"/runs/{rid}/andon", "marco", json=stop)
    assert res.status_code == 200 and res.json()["status"] == "stopped"
    assert room.server.decide(rid, "vera", "reject", note="redo").status_code == 409
    res = room.call(
        "POST", f"/runs/{rid}/andon/release", "marco", json={"reason": "ok", "confirm": True}
    )
    assert res.json()["status"] == "awaiting_gate"
    res = room.server.decide(rid, "vera", "reject", note="redo")
    assert res.status_code == 200 and len(room.fake.requests) == 2


def test_the_provider_cap_pulls_the_andon_before_a_call(make_live: MakeLive) -> None:
    # worst case of one draft call ~0.00109 USD; reported usage 100/20 costs 0.0003
    room = make_live(cap="    budget_usd: 0.0012\n")
    room.fake.replies = [openai_ok(), openai_ok()]
    rid = room.start(confirm_live=True).json()["id"]
    res = room.server.decide(rid, "vera", "reject", note="once more")
    assert res.status_code == 200 and res.json()["status"] == "stopped"
    assert res.json()["andon"]["reason"] == "provider_budget_exceeded"
    assert len(room.fake.requests) == 1  # the second call was never sent


def test_a_provider_cap_below_the_worst_case_is_a_startup_warning(
    make_live: MakeLive, caplog: pytest.LogCaptureFixture
) -> None:
    """Not refused (ADR 0024): the server starts and says a run may stop at the cap."""
    with caplog.at_level(logging.WARNING, logger="magister.server"):
        room = make_live(cap="    budget_usd: 0.0012\n")
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "'paid'" in m and "$0.0012" in m and "worst case" in m and "exit 3" in m for m in warnings
    ), warnings
    assert room.start(confirm_live=True).status_code == 201
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="magister.server"):
        make_live(cap="    budget_usd: 100\n")  # a cap above the worst case: no warning
    assert not [r for r in caplog.records if "spending cap" in r.getMessage()]


def test_spend_persists_in_the_server_database_across_restarts(
    make_live: MakeLive, tmp_path: Path
) -> None:
    room = make_live(cap="    budget_usd: 0.0015\n")
    room.fake.replies = [openai_ok()]
    rid = room.start(confirm_live=True).json()["id"]
    store = SqliteLedgerStore(room.server.db)
    assert store.spent("fakeai") == pytest.approx(0.0003)
    store.close()
    # a restart: the same database, a new process
    again = make_live(cap="    budget_usd: 0.0015\n")
    history = {r["id"]: r for r in again.call("GET", "/runs", "marco").json()}[rid]
    assert history["live"] is False and history["status"] == "interrupted"
    assert history["model_simulated"] is False and history["model_provider"] == "fakeai"
    assert history["cost_usd"] == pytest.approx(0.0003)
    # each call costs 0.0003 and reserves ~0.00109 first: with 0.0003 remembered, one more
    # call fits the 0.0015 cap and then no more (a fresh ledger would allow a third)
    again.fake.replies = [openai_ok(), openai_ok()]
    assert again.start(confirm_live=True).json()["status"] == "awaiting_gate"
    third = again.start(confirm_live=True).json()
    assert third["status"] == "stopped" and third["andon"]["reason"] == "provider_budget_exceeded"


# ---------------------------------------------------------------------------- /models
def test_models_lists_names_models_and_key_booleans_for_managers_and_architects(
    make_live: MakeLive,
) -> None:
    room = make_live()
    for who in ("marco", "anna"):
        res = room.call("GET", "/models", who)
        assert res.status_code == 200
        assert res.json() == [
            {"provider": "fakeai", "model": "fake-model", "key_present": True},
            {"provider": "nocap", "model": "other-model", "key_present": False},
        ]
    for who in ("vera", "hugo", "bot", "ci"):
        res = room.call("GET", "/models", who)
        assert res.status_code == 403 and res.json()["error"]["code"] == "forbidden"


def test_models_is_empty_without_live_lines(make_server: Any) -> None:
    server = make_server()
    res = server.client.get("/api/v1/models", headers=bearer("marco"))
    assert res.status_code == 200 and res.json() == []
    assert server.client.get("/api/v1/models", headers=bearer("vera")).status_code == 403


# ------------------------------------------------------------------------------ secrets
def test_the_key_appears_in_no_response_no_log_and_nowhere_in_the_database(
    make_live: MakeLive, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    room = make_live()
    leak = json.dumps({"error": {"type": "server_error", "message": f"bad key {KEY} oops"}})
    room.fake.replies = [openai_ok(), Reply(500, leak.encode())]
    rid = room.start(confirm_live=True).json()["id"]
    room.server.decide(rid, "vera", "reject", note="again")  # the provider fails, echoing the key
    room.start("vera", confirm_live=True)  # a refused start
    for path, who in [
        ("/runs", "marco"),
        (f"/runs/{rid}", "marco"),
        (f"/runs/{rid}/audit/verify", "marco"),
        ("/audit/verify", "anna"),
        ("/lines", "vera"),
        ("/models", "anna"),
        ("/gates", "vera"),
        ("/andon", "marco"),
        ("/openapi.json", "marco"),
    ]:
        assert room.call("GET", path, who).status_code == 200
    detail = room.call("GET", f"/runs/{rid}", "marco").json()
    assert detail["status"] == "failed"
    failed = [r for r in detail["timeline"] if r["type"] in ("station.failed", "llm.call_failed")]
    assert failed and all("***" in r["data"]["error"] for r in failed)
    everything = "\n".join(room.responses)
    assert KEY not in everything and "FAKE_API_KEY" not in everything
    assert KEY not in caplog.text
    raw = room.server.db.read_bytes()
    assert KEY.encode() not in raw
    for wal in room.server.db.parent.glob(room.server.db.name + "-*"):
        assert KEY.encode() not in wal.read_bytes()

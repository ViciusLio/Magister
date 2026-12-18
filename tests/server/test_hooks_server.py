"""Observer hooks in the Control Room (ADR 0029): config, start-up order, links, the mark."""

from __future__ import annotations

import base64
import dataclasses
import http.server
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from magister import SqliteAuditStore, verify_records
from magister.hooks import decode_key, verify_signature
from magister.hosting import LineSpec, RunBundle
from magister.secrets import EnvSecretsProvider
from magister.server.app import build_hooks, create_app
from magister.server.config import ConfigError, ServerConfig
from magister.state import SqliteRunStateStore

from .conftest import AUDIT_KEY, BASE, Server, _toy_spec, bearer, config_data

KEY_TEXT = "whsec_" + base64.b64encode(b"h" * 32).decode()  # test secret, obviously fake


class _Receiver(http.server.BaseHTTPRequestHandler):
    got: ClassVar[list[tuple[dict[str, str], bytes]]] = []
    status = 204

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).got.append((dict(self.headers), body))
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def receiver() -> Iterator[tuple[int, Any]]:
    handler = type("R", (_Receiver,), {"got": [], "status": 204})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], handler
    server.shutdown()


def hooks_block(port: int, **extra: Any) -> dict[str, Any]:
    return {
        "allowed_hosts": [f"127.0.0.1:{port}"],
        "allow_private_addresses": True,
        "link_base": "http://127.0.0.1:8000",
        "webhooks": [
            {
                "name": "approvals",
                "url": f"http://127.0.0.1:{port}/hook",
                "secret": "HOOK_KEY",
                "events": ["gate.requested", "run.failed", "run.completed", "andon.pulled"],
            }
        ],
        **extra,
    }


SECRETS = EnvSecretsProvider({"HOOK_KEY": KEY_TEXT})


def _resumable(spec: LineSpec) -> LineSpec:
    def resume(workspace: Path, llm: Any) -> RunBundle:
        return spec.build(workspace)

    return dataclasses.replace(spec, resume=resume)


class Site:
    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "audit.db"
        self.workspace = tmp_path / "work"
        self.workspace.mkdir()
        self.closers: list[Any] = []

    def boot(self, *, hooks: dict[str, Any] | None = None, persist: bool = True) -> Server:
        extra: dict[str, Any] = {"workspace_dir": str(self.workspace)}
        if persist:
            extra["persist_runs"] = True
        if hooks is not None:
            extra["hooks"] = hooks
        cfg = ServerConfig.model_validate(config_data(**extra))
        store = SqliteAuditStore(self.db)
        state = SqliteRunStateStore(self.db) if persist else None
        self.closers += [store.close] + ([state.close] if state else [])
        lines = {
            "toy": _resumable(_toy_spec("toy", answers=["first draft", "second", "third"])),
            "stuck": _toy_spec("stuck", answers=["a", "b", "c"]),  # cannot resume
        }
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=lines,
            workspace_dir=self.workspace,
            state_store=state,
            hook_secrets=SECRETS,
        )
        return Server(TestClient(app, base_url=BASE), self.db, self.workspace, store)


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path)
    yield s
    for close in s.closers:
        close()


def dispatcher_of(server: Server) -> Any:
    hooks = server.client.app.state.magister.room.hooks  # type: ignore[attr-defined]
    assert hooks is not None
    return hooks


def payloads(handler: Any) -> list[dict[str, Any]]:
    return [json.loads(b) for _, b in handler.got]


def test_review_b1_a_room_started_run_gets_a_working_link(
    site: Site, receiver: tuple[int, Any]
) -> None:
    port, handler = receiver
    server = site.boot(hooks=hooks_block(port), persist=False)
    run = server.start("toy")
    rid = run["id"]
    assert rid.startswith("toy-") and len(rid) == len("toy-") + 12
    dispatcher_of(server).close(timeout=10)
    [p] = payloads(handler)
    assert p["event"] == "gate.requested"
    assert p["run_id"] == rid and p["chain"] == rid
    assert p["request"] == run["pending_gate"]["request_id"]
    assert p["url"] == f"http://127.0.0.1:8000/#/runs/{rid}"
    assert (p["line"], p["line_title"]) == ("toy", "Toy line toy")
    headers, body = handler.got[0]
    assert verify_signature(
        decode_key(KEY_TEXT),
        headers["webhook-id"],
        headers["webhook-timestamp"],
        body,
        headers["webhook-signature"],
        now=time.time(),
    )
    # The page the link opens is that run's page.
    assert server.client.get(f"/api/v1/runs/{rid}", headers=bearer("vera")).status_code == 200


def test_review_b3_restore_with_hooks_configured(site: Site, receiver: tuple[int, Any]) -> None:
    port, handler = receiver
    first = site.boot()  # no hooks
    pending = first.start("toy")["id"]
    refused = first.start("stuck")["id"]

    second = site.boot(hooks=hooks_block(port))  # restore runs while hooks are configured
    hooks = dispatcher_of(second)
    hooks.close(timeout=10)
    got = payloads(handler)
    failed = [p for p in got if p["event"] == "run.failed"]
    assert [p["run_id"] for p in failed] == [refused] and failed[0]["status"] == "failed"
    again = [p for p in got if p["event"] == "gate.requested"]
    assert [p["run_id"] for p in again] == [pending] and again[0]["renotify"] is True

    store = SqliteAuditStore(site.db)
    try:
        controls = [rid for rid in store.run_ids() if rid.startswith("control-")]
        assert controls
        for cid in controls:
            verify_records(store.records(cid), key=AUDIT_KEY)
        hook_records = [
            r for cid in controls for r in store.records(cid) if r.type.startswith("hook.")
        ]
        assert sorted(r.data["event"] for r in hook_records) == ["gate.requested", "run.failed"]
        assert all(r.type == "hook.delivered" for r in hook_records)
        assert len({r.run_id for r in hook_records}) == 1  # one control chain written
    finally:
        store.close()
    # The global Andon was not pulled fail-closed by a damaged control chain.
    state = second.client.get("/api/v1/andon", headers=bearer("vera")).json()
    assert state["global_andon"] is None

    third = site.boot(hooks=hooks_block(port))  # a later restart still verifies and resumes
    assert third.client.get("/api/v1/andon", headers=bearer("vera")).json()["global_andon"] is None
    dispatcher_of(third).close(timeout=10)


def test_an_undelivered_notification_is_marked_on_the_run_and_the_gate(
    site: Site, receiver: tuple[int, Any]
) -> None:
    port, handler = receiver
    handler.status = 400  # final: no retries
    server = site.boot(hooks=hooks_block(port), persist=False)
    rid = server.start("toy")["id"]
    hooks = dispatcher_of(server)
    deadline = time.monotonic() + 10
    while hooks.failure(rid) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    run = server.client.get(f"/api/v1/runs/{rid}", headers=bearer("vera")).json()
    assert run["notification_failed"] is True
    [item] = server.client.get("/api/v1/gates", headers=bearer("vera")).json()
    assert item["notification_failed"] is True
    hooks.close(timeout=5)


def test_no_hooks_no_mark_and_no_hook_records(site: Site) -> None:
    server = site.boot(persist=False)
    assert server.client.app.state.magister.room.hooks is None  # type: ignore[attr-defined]
    rid = server.start("toy")["id"]
    run = server.client.get(f"/api/v1/runs/{rid}", headers=bearer("vera")).json()
    assert run["notification_failed"] is False
    store = SqliteAuditStore(site.db)
    try:
        assert not [
            r for x in store.run_ids() for r in store.records(x) if r.type.startswith("hook.")
        ]
    finally:
        store.close()


def test_hooks_are_off_in_demo_mode_unless_in_demo() -> None:
    off = ServerConfig.model_validate(config_data(hooks=hooks_block(9)))
    assert build_hooks(off, SECRETS, demo=True) is None
    on = ServerConfig.model_validate(config_data(hooks=hooks_block(9, in_demo=True)))
    built = build_hooks(on, SECRETS, demo=True)
    assert built is not None
    built.close(timeout=1)


def test_a_missing_secret_stops_the_server_without_naming_its_value() -> None:
    cfg = ServerConfig.model_validate(config_data(hooks=hooks_block(9)))
    with pytest.raises(ConfigError, match="HOOK_KEY is not set"):
        build_hooks(cfg, EnvSecretsProvider({}))
    weak = EnvSecretsProvider({"HOOK_KEY": "not-a-whsec-secret"})
    with pytest.raises(ConfigError) as exc:
        build_hooks(cfg, weak)
    assert "not-a-whsec-secret" not in str(exc.value)


def test_public_origin_used_as_link_base_must_be_https() -> None:
    block = hooks_block(9)
    del block["link_base"]
    block["allow_private_addresses"] = False
    block["allowed_hosts"] = ["hooks.example.org"]
    block["webhooks"][0]["url"] = "https://hooks.example.org/x"
    with pytest.raises(ValidationError, match="link_base"):
        ServerConfig.model_validate(config_data(hooks=block, public_origin="http://127.0.0.1:8000"))
    ok = ServerConfig.model_validate(
        config_data(hooks=block, public_origin="https://magister.example.org")
    )
    assert ok.hooks is not None


def test_unknown_hook_fields_and_events_are_refused() -> None:
    block = hooks_block(9)
    block["webhooks"][0]["template"] = "{note}"
    with pytest.raises(ValidationError):
        ServerConfig.model_validate(config_data(hooks=block))
    block = hooks_block(9)
    block["webhooks"][0]["events"] = ["gate.decided"]
    with pytest.raises(ValidationError):
        ServerConfig.model_validate(config_data(hooks=block))


def test_create_app_without_a_secrets_provider_reads_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOOK_KEY", KEY_TEXT)
    cfg = ServerConfig.model_validate(config_data(hooks=hooks_block(9)))
    store = SqliteAuditStore(tmp_path / "a.db")
    try:
        app = create_app(cfg, audit_key=AUDIT_KEY, store=store, lines={}, workspace_dir=tmp_path)
        with TestClient(app, base_url=BASE):
            pass  # the lifespan closes the dispatcher
        assert app.state.magister.room.hooks is not None
    finally:
        store.close()


def test_review_na_unlinkable_line_keys_are_warned_at_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = ServerConfig.model_validate(config_data(hooks=hooks_block(9)))
    store = SqliteAuditStore(tmp_path / "a.db")
    lines = {
        "toy": _toy_spec("toy", answers=["a"]),
        "Toy-Line": _toy_spec("Toy-Line", answers=["a"]),
    }
    try:
        with caplog.at_level("WARNING", logger="magister.server"):
            app = create_app(
                cfg,
                audit_key=AUDIT_KEY,
                store=store,
                lines=lines,
                workspace_dir=tmp_path,
                hook_secrets=SECRETS,
            )
        warned = [r.getMessage() for r in caplog.records if "line key" in r.getMessage()]
        assert len(warned) == 1 and "Toy-Line" in warned[0]
        app.state.magister.room.hooks.close(timeout=1)
    finally:
        store.close()

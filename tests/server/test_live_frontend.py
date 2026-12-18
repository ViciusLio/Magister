"""ADR 0010 in a real browser: starting a live line. A validator cannot (the button is disabled
with an explanation, and the API refuses and audits); a manager confirms and starts it."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister import SqliteAuditStore
from magister.server.app import create_app, live_setup
from magister.server.config import ServerConfig

from ..live.conftest import KEY, FakeProvider, openai_ok
from .conftest import AUDIT_KEY, TOKENS, config_data, toy_lines
from .test_frontend import _browser, _free_port
from .test_live_lines import ENV, live_toy, models_yaml


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[str, FakeProvider, SqliteAuditStore]]:
    uvicorn = pytest.importorskip("uvicorn")
    fake = FakeProvider()
    cfg = ServerConfig.model_validate(
        config_data(
            # below the line's worst case, explicitly allowed: the page shows this budget
            live_lines={
                "paid": {"provider": "fakeai", "budget_usd": 0.25, "allow_low_budget": True}
            },
            models_config=str(models_yaml(tmp_path / "magister.models.yaml", fake)),
        )
    )
    db = tmp_path / "magister.db"
    lines, live, providers, registry = live_setup(
        cfg, {**toy_lines(), "paid": live_toy()}, db=db, environ=ENV
    )
    store = SqliteAuditStore(db)
    workspace = tmp_path / "work"
    workspace.mkdir()
    app = create_app(
        cfg,
        audit_key=AUDIT_KEY,
        store=store,
        lines=lines,
        workspace_dir=workspace,
        live=live,
        providers=providers,
    )
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", fake, store
    server.should_exit = True
    thread.join(timeout=5)
    store.close()
    registry.close()
    fake.close()


def _sign_in(page: Any, base: str, who: str) -> None:
    page.goto(base + "/")
    page.fill("#token", TOKENS[who])
    page.click("button[type=submit]")
    page.wait_for_selector("#tabs:not([hidden])")
    page.goto(base + "/#/runs")
    page.wait_for_selector("#start-line")


def test_a_validator_cannot_start_a_live_line(
    served: tuple[str, FakeProvider, SqliteAuditStore],
) -> None:
    base, fake, store = served
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 380, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        _sign_in(page, base, "vera")
        page.select_option("#start-line", "paid")
        assert page.is_visible("#live-info") and page.is_visible("#live-denied")
        info = page.inner_text("#live-info")
        assert "fakeai / fake-model" in info and "$0.2500" in info
        assert "manager or an architect" in page.inner_text("#live-denied")
        assert page.is_disabled("#start-run")
        # the server decides anyway: the same session, straight to the API, is refused
        session = page.request.post(base + "/api/v1/session", data={"token": TOKENS["vera"]})
        csrf = session.json()["csrf_token"]
        res = page.request.post(
            base + "/api/v1/runs",
            data={"line": "paid", "confirm_live": True},
            headers={"X-CSRF-Token": csrf, "Origin": base},
        )
        assert res.status == 403 and res.json()["error"]["code"] == "forbidden"
        assert fake.requests == []
        denied = [
            r
            for rid in store.run_ids()
            if rid.startswith("control-")
            for r in store.records(rid)
            if r.type == "run.start_denied"
        ]
        assert [(d.actor, d.data["line"]) for d in denied] == [("vera", "paid")]
        # a simulated line is still startable by a validator
        page.select_option("#start-line", "toy")
        assert page.is_hidden("#live-info") and page.is_enabled("#start-run")
        assert errors == []
    finally:
        browser.close()
        pw.stop()


def test_a_manager_confirms_and_starts_a_live_line(
    served: tuple[str, FakeProvider, SqliteAuditStore],
) -> None:
    base, fake, store = served
    fake.replies = [openai_ok("a real draft", tokens_in=100, tokens_out=20)]
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 380, "height": 800})
        dialogs: list[str] = []

        def on_dialog(dialog: Any) -> None:
            dialogs.append(dialog.message)
            dialog.dismiss()

        page.on("dialog", on_dialog)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        _sign_in(page, base, "marco")
        page.select_option("#start-line", "paid")
        assert page.is_hidden("#live-denied") and page.is_enabled("#start-run")
        page.click("#start-run")  # the first click only asks for confirmation
        page.wait_for_selector("#live-confirm:not([hidden])")
        assert "bills every call" in page.inner_text("#live-confirm")
        assert fake.requests == [] and store.run_ids() == []
        page.click("#cancel-live")
        assert page.is_hidden("#live-confirm")
        page.click("#start-run")
        page.click("#confirm-live")
        page.wait_for_selector(".timeline")
        main = page.inner_text("main")
        assert "fakeai / fake-model" in main and "live model: real spend" in main
        assert "$0.0003" in main and "$0.2500" in main  # the run's cost against its budget
        assert len(fake.requests) == 1 and KEY not in page.content()
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= 380, f"horizontal overflow at 380px: {width}"
        assert dialogs == [] and errors == []
    finally:
        browser.close()
        pw.stop()

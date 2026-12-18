"""Fixes from the hand-run dress rehearsal of PR #28 (17/12): cached pages, the intro that kept
covering the page, the Guide's suggestion, and refreshes that took away what someone was doing."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister.principals import Principal
from magister.server.auth import SessionStore

from .conftest import MakeServer, toy_lines
from .test_frontend import _browser, _serve
from .test_tips import _sign_in, _start


def test_pages_and_scripts_are_revalidated_before_use(make_server: MakeServer) -> None:
    client = make_server().client
    for path in ("/", "/visual", "/static/app.js", "/static/index.html", "/static/i18n.js"):
        res = client.get(path)
        assert res.status_code == 200, path
        assert res.headers["cache-control"] == "no-cache", path


def test_only_recently_active_people_count_for_the_alone_suggestion() -> None:
    now = [0.0]
    store = SessionStore(idle_seconds=3600, max_age_seconds=36000, clock=lambda: now[0])
    store.create(Principal.human("vera"))
    now[0] = 600.0  # vera's tab was left open, unused for ten minutes
    store.create(Principal.human("anna"))
    assert store.people_signed_in() == 2
    assert store.people_signed_in(active_within=90) == 1


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    yield from _serve(tmp_path, toy_lines())


def _page(browser: Any) -> Any:
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.errors = errors
    return page


def test_an_old_cached_page_still_boots_with_new_scripts(server: str) -> None:
    pw, browser = _browser()
    try:
        page = _page(browser)
        old = page.request.get(server + "/").text()
        import re

        old = re.sub(r'<p id="next-step".*?</p>', "", old, flags=re.S)
        old = re.sub(r'<section id="intro".*?</section>', "", old, flags=re.S)
        old = re.sub(r'<button id="help".*?</button>', "", old, flags=re.S)
        assert 'id="help"' not in old
        page.route(server + "/", lambda route: route.fulfill(body=old, content_type="text/html"))
        page.goto(server + "/")
        page.wait_for_selector("#token")
        assert page.errors == []
    finally:
        browser.close()
        pw.stop()


def test_the_intro_closes_from_any_step_and_does_not_come_back(server: str) -> None:
    pw, browser = _browser()
    try:
        page = _page(browser)
        _sign_in(page, server, "anna", intro_seen=False)
        intro = page.locator("#intro")
        intro.wait_for(state="visible")
        page.click("#intro-close")
        intro.wait_for(state="hidden")
        page.goto(server + "/#/runs")
        page.reload()
        page.wait_for_selector("#tabs:not([hidden])")
        page.wait_for_timeout(500)
        assert intro.is_hidden()
    finally:
        browser.close()
        pw.stop()


def test_a_refresh_never_takes_away_a_typed_note(server: str) -> None:
    rid = _start(server, "anna")
    pw, browser = _browser()
    try:
        page = _page(browser)
        _sign_in(page, server, "vera")
        page.goto(f"{server}/#/gates/{rid}")
        page.wait_for_selector("#note")
        page.fill("#note", "half a thought")
        page.locator("h1, h2").first.click()  # the focus leaves the note
        page.wait_for_timeout(10_000)  # several poll cycles, past the quiet period
        assert page.input_value("#note") == "half a thought"
        assert "null" not in page.inner_text("main")  # no suggested note here: nothing shown
        assert page.errors == []
    finally:
        browser.close()
        pw.stop()

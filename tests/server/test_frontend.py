"""The page never turns server data into HTML: static checks always, a real browser if available."""

from __future__ import annotations

import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister import SqliteAuditStore
from magister.server.app import STATIC, create_app
from magister.server.config import ServerConfig

from .conftest import AUDIT_KEY, HOSTILE, TOKENS, config_data, toy_lines

JS = [STATIC / "app.js", STATIC / "i18n.js"]
SINKS = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|new\s+Function|"
    r"\bFunction\s*\(|setTimeout\s*\(\s*['\"`]|setInterval\s*\(\s*['\"`]|createContextualFragment|"
    r"DOMParser|srcdoc|javascript:"
)


@pytest.mark.parametrize("path", JS, ids=lambda p: p.name)
def test_scripts_use_no_html_sinks(path: Path) -> None:
    code = path.read_text(encoding="utf-8")
    # Comments may name the forbidden APIs (the header of app.js does); code may not.
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    assert not SINKS.findall(code)


def test_index_has_no_inline_script_style_or_handlers() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)  # every script is external
    assert not re.search(r"<style|\sstyle=|\son[a-z]+=", html, flags=re.I)
    assert not re.search(r"(src|href)=\"(https?:)?//", html)  # no CDN, no external assets
    for asset in re.findall(r"(?:src|href)=\"(/static/[^\"]+)\"", html):
        assert (STATIC / asset.removeprefix("/static/")).is_file()


def test_css_loads_nothing_external() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "@import" not in css and "url(" not in css


def _keys(lang: str) -> set[str]:
    text = (STATIC / "i18n.js").read_text(encoding="utf-8")
    start = text.index(f"  {lang}: {{")
    end = text.index("\n  },", start)
    return set(re.findall(r"^\s{4}([a-z0-9_]+):", text[start:end], flags=re.M))


def test_both_languages_have_every_key_the_page_uses() -> None:
    en, it = _keys("en"), _keys("it")
    assert en and en == it
    code = (STATIC / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r"\bt\(\"([a-z0-9_]+)\"\)", code))
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    used |= set(re.findall(r"data-i18n(?:-label)?=\"([a-z0-9_]+)\"", html))
    assert used <= en, sorted(used - en)
    # Dynamic keys: statuses, roles, kinds and station kinds.
    for key in ("st_running", "st_awaiting_gate", "st_stopped", "st_completed", "st_rejected",
                "st_failed", "st_interrupted", "role_architect", "role_validator",
                "role_manager", "kind_agent", "kind_system", "k_agent", "k_tool",
                "k_inspector", "k_gate"):  # fmt: skip
        assert key in en


# --------------------------------------------------------------- real browser
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def _serve(tmp_path: Path, lines: dict[str, Any]) -> Iterator[str]:
    uvicorn = pytest.importorskip("uvicorn")
    store = SqliteAuditStore(tmp_path / "audit.db")
    workspace = tmp_path / "work"
    workspace.mkdir()
    app = create_app(
        ServerConfig.model_validate(config_data()),
        audit_key=AUDIT_KEY,
        store=store,
        lines=lines,
        workspace_dir=workspace,
    )
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)
    store.close()


@pytest.fixture
def live_server(tmp_path: Path) -> Iterator[str]:
    yield from _serve(tmp_path, toy_lines())


def _browser() -> Any:
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except Exception as exc:  # browsers not installed
        pw.stop()
        pytest.skip(f"no headless Chromium: {type(exc).__name__}")
    return pw, browser


def test_hostile_content_is_shown_as_text_in_a_real_browser(live_server: str) -> None:
    import httpx

    auth = {"Authorization": f"Bearer {TOKENS['marco']}"}
    run = httpx.post(f"{live_server}/api/v1/runs", json={"line": "hostile"}, headers=auth).json()
    rid = run["id"]
    gate = httpx.get(f"{live_server}/api/v1/runs/{rid}/gate", headers=auth).json()
    seen = {a["id"]: a["content_sha256"] for a in gate["artifacts"]}
    vera = {"Authorization": f"Bearer {TOKENS['vera']}"}
    res = httpx.post(
        f"{live_server}/api/v1/runs/{rid}/gates/{gate['request_id']}/decision",
        json={"decision": "reject", "note": HOSTILE, "seen_sha256": seen},
        headers=vera,
    )
    assert res.status_code == 200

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
        page.goto(live_server + "/")
        page.fill("#token", TOKENS["hugo"])
        page.click("button[type=submit]")
        page.wait_for_selector("#tabs:not([hidden])")
        # Run detail: the hostile note sits in the timeline.
        page.goto(f"{live_server}/#/runs/{rid}")
        page.wait_for_selector(".timeline")
        assert HOSTILE in page.inner_text("main")
        # Gate review: hostile artifact content, hashed by the page itself.
        page.goto(f"{live_server}/#/gates/{rid}")
        page.wait_for_selector(".decision")
        main_text = page.inner_text("main")
        assert HOSTILE.replace('"', '\\"') in main_text  # shown as JSON text, escaped quotes
        assert page.locator("main img, main script").count() == 0
        # hashes match: the artifacts under review plus the run's initial data (ADR 0009)
        assert page.locator(".chip-ok").count() == len(gate["artifacts"]) + 1
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= 380, f"horizontal overflow at 380px: {width}"
        page.click(".decision-actions button.primary >> nth=0")
        page.wait_for_selector(".timeline")
        assert dialogs == [] and errors == []
        status = httpx.get(f"{live_server}/api/v1/runs/{rid}", headers=auth).json()["status"]
        assert status == "completed"  # the page's own seen_sha256 matched the engine's hashes
    finally:
        browser.close()
        pw.stop()


def test_invisible_and_bidi_characters_are_shown_as_codes(live_server: str) -> None:
    import httpx

    auth = {"Authorization": f"Bearer {TOKENS['marco']}"}
    rid = httpx.post(f"{live_server}/api/v1/runs", json={"line": "bidi"}, headers=auth).json()["id"]
    for _ in range(3):  # a bit of history so the timeline has several pages and a filter
        httpx.post(
            f"{live_server}/api/v1/runs/{rid}/andon",
            json={"reason": "r", "confirm": True},
            headers=auth,
        )
        httpx.post(
            f"{live_server}/api/v1/runs/{rid}/andon/release",
            json={"reason": "r", "confirm": True},
            headers=auth,
        )
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 380, "height": 800})
        page.goto(live_server + "/")
        page.fill("#token", TOKENS["vera"])
        page.click("button[type=submit]")
        page.wait_for_selector("#tabs:not([hidden])")
        page.goto(f"{live_server}/#/gates/{rid}")
        page.wait_for_selector(".decision")
        codes = page.locator("pre .hidden-char").all_inner_texts()
        assert codes == ["\\u{202E}", "\\u{202C}", "\\u{200B}"]
        assert "\u202e" not in page.inner_text("main pre")
        assert page.locator(".chip-ok").count() == 3  # the hash still covers the stored text
        page.goto(f"{live_server}/#/runs/{rid}")
        page.wait_for_selector(".timeline")
        page.select_option("#timeline-filter", "andon.,run.halted")
        for _ in range(50):  # (wait_for_function would need eval, which our CSP forbids)
            if page.locator(".timeline li").count() == 9:
                break
            page.wait_for_timeout(100)
        types = page.locator(".timeline li .row .mono").all_inner_texts()
        assert all(" andon." in x or " run.halted" in x for x in types), types
    finally:
        browser.close()
        pw.stop()


def test_the_publication_gate_shows_and_binds_what_catalogue_reads(tmp_path: Path) -> None:
    """ADR 0009 in a real browser: at gate_publish of the retail line the page shows what the
    write step will read, hashes it as displayed and sends it as seen_context_sha256."""
    import httpx

    pytest.importorskip("magister_data")
    from magister.hosting import discover_lines

    lines, _ = discover_lines()
    served = _serve(tmp_path, {"retail_sales": lines["retail_sales"]})
    live = next(served)
    try:
        marco = {"Authorization": f"Bearer {TOKENS['marco']}"}
        vera = {"Authorization": f"Bearer {TOKENS['vera']}"}
        rid = httpx.post(f"{live}/api/v1/runs", json={"line": "retail_sales"}, headers=marco)
        rid = rid.json()["id"]
        for _ in range(2):  # approve gate_profile and gate_rules through the API
            gate = httpx.get(f"{live}/api/v1/runs/{rid}/gate", headers=vera).json()
            seen = {a["id"]: a["content_sha256"] for a in gate["artifacts"]}
            res = httpx.post(
                f"{live}/api/v1/runs/{rid}/gates/{gate['request_id']}/decision",
                json={"decision": "approve", "note": "", "seen_sha256": seen},
                headers=vera,
            )
            assert res.status_code == 200, res.text
        gate = httpx.get(f"{live}/api/v1/runs/{rid}/gate", headers=vera).json()
        assert gate["gate_id"] == "gate_publish"
        shown = [a for a in gate["acts_on"] + gate["context"] if a["content"] is not None]
        bound = {a["id"]: a["content_sha256"] for a in gate["acts_on"] if a["content"] is not None}
        bound["@initial"] = gate["initial"]["sha256"]
        pw, browser = _browser()
        try:
            page = browser.new_page(viewport={"width": 380, "height": 800})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(live + "/")
            page.fill("#token", TOKENS["hugo"])
            page.click("button[type=submit]")
            page.wait_for_selector("#tabs:not([hidden])")
            page.goto(f"{live}/#/gates/{rid}")
            page.wait_for_selector(".decision")
            text = page.inner_text("main")
            assert "After approval, these steps act on the world" in text
            assert "sales_clean.csv" in text  # the staged dataset is on screen
            assert page.locator(".chip-ok").count() == len(gate["artifacts"]) + len(shown) + 1
            page.click(".decision-actions button.primary >> nth=0")
            page.wait_for_selector(".timeline")
            assert errors == []
        finally:
            browser.close()
            pw.stop()
        detail = httpx.get(f"{live}/api/v1/runs/{rid}", headers=marco).json()
        # The rules were approved unread here, so reconcile then blocks catalogue: the run
        # fails at the write step, as designed. What matters is what the decision bound.
        assert detail["status"] == "failed"
        decided = [r for r in detail["timeline"] if r["type"] == "gate.decided"][-1]
        assert decided["data"]["gate"] == "gate_publish" and decided["actor"] == "hugo"
        # Only what is expanded on screen is bound: acts_on and the initial data, not the
        # collapsed context.
        assert decided["data"]["seen_context_sha256"] == bound
    finally:
        next(served, None)


def test_the_starter_sees_the_buttons_off_and_why_before_clicking(live_server: str) -> None:
    """Separation of duties is said before a click: the engine still refuses (and records)
    any attempt, but the person who started the run is not invited to try."""
    import httpx

    anna = {"Authorization": f"Bearer {TOKENS['anna']}"}  # architect: may decide, not here
    run = httpx.post(f"{live_server}/api/v1/runs", json={"line": "toy"}, headers=anna).json()
    rid = run["id"]
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(live_server + "/")
        page.evaluate("localStorage.setItem('magister.lang', 'en')")
        page.fill("#token", TOKENS["anna"])
        page.click("button[type=submit]")
        page.wait_for_selector("#tabs:not([hidden])")
        # Approvals: the gate is marked and not counted as hers to decide.
        page.goto(f"{live_server}/#/gates")
        page.wait_for_selector(".gate-blocked")
        assert "Started by you: needs another person" in page.inner_text("main")
        assert page.locator("#gate-count").is_hidden()
        # Gate review: every decision button is off, with the reason beside them.
        page.goto(f"{live_server}/#/gates/{rid}")
        page.wait_for_selector("#blocked-why")
        assert "You started this run, so someone else must decide" in page.inner_text(
            "#blocked-why"
        )
        buttons = page.locator(".decision-actions button")
        assert buttons.count() >= 3
        for i in range(buttons.count()):
            if buttons.nth(i).is_visible():
                assert buttons.nth(i).is_disabled()
        assert "separation of duties: the person who started" not in page.inner_text("main")
        assert errors == []
    finally:
        browser.close()
        pw.stop()
    # A validator still sees the gate as theirs: nothing changed for them.
    vera = {"Authorization": f"Bearer {TOKENS['vera']}"}
    assert any(
        g["run_id"] == rid for g in httpx.get(f"{live_server}/api/v1/gates", headers=vera).json()
    )


def test_every_engine_refusal_the_page_translates_still_exists() -> None:
    """The page maps the engine's refusal texts to plain words (the raw text stays in a
    details toggle). If the engine rewords one, this fails instead of the page silently
    showing raw text again."""
    code = (STATIC / "app.js").read_text(encoding="utf-8")
    block = code[
        code.index("const ENGINE_REASONS") : code.index("];", code.index("const ENGINE_REASONS"))
    ]
    pairs = re.findall(r'\["([^"]+)", "([a-z_]+)"\]', block)
    assert len(pairs) >= 4
    engine = (Path(__file__).parents[2] / "src" / "magister" / "engine.py").read_text(
        encoding="utf-8"
    )
    en, it = _keys("en"), _keys("it")
    for needle, key in pairs:
        assert needle in engine, needle
        assert key in en and key in it, key
    # The decision form never shows a raw engine message on its own.
    form = code[code.index("function decisionForm") : code.index("function confirmDialog")]
    assert "alertBox(err.message)" not in form and "refusalBox(err)" in form


def test_the_chosen_line_survives_the_refresh_and_is_the_one_started(live_server: str) -> None:
    """Dress-rehearsal blocker: the Runs page refresh rebuilt the start form and reset the
    line to the first one, so a click a moment later started another line."""
    import httpx

    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        page.goto(live_server + "/")
        page.evaluate("localStorage.setItem('magister.intro.seen', '1')")
        page.fill("#token", TOKENS["marco"])
        page.click("button[type=submit]")
        page.wait_for_selector("#start-line")
        options = page.eval_on_selector_all("#start-line option", "els => els.map(e => e.value)")
        assert len(options) >= 3
        third = options[2]
        page.select_option("#start-line", third)
        page.locator("main h1").first.click()  # focus leaves the select, so the refresh runs
        # Two refresh cycles: count the page's own GET /runs requests.
        seen: list[str] = []
        page.on(
            "request",
            lambda r: (
                seen.append(r.url) if r.url.endswith("/api/v1/runs") and r.method == "GET" else None
            ),
        )
        deadline = time.time() + 30  # the page refreshes every 5 s
        while len(seen) < 2 and time.time() < deadline:
            page.wait_for_timeout(250)
        assert len(seen) >= 2, "the page did not refresh twice"
        assert page.input_value("#start-line") == third
        page.click("#start-run")
        page.wait_for_url("**/#/runs/*")
        rid = page.url.rsplit("/", 1)[-1]
        auth = {"Authorization": f"Bearer {TOKENS['marco']}"}
        run = httpx.get(f"{live_server}/api/v1/runs/{rid}", headers=auth).json()
        assert run["line"] == third
    finally:
        browser.close()
        pw.stop()


# Puts the page's loads in an order chosen by the test, without waiting for a fixed time:
# `holdRuns` holds the reply to the next GET /runs until `releaseRuns()`, `inFlight` counts the
# requests whose reply the page has not yet used, and `formMissing` counts the changes that leave
# the page without the start form once it has been shown. Conditions are passed as functions: the
# page forbids eval, which Playwright uses for a plain expression.
CONTROL_LOADS = """() => {
  const real = window.fetch;
  Object.assign(window, { holdRuns: false, held: false, inFlight: 0, formMissing: 0 });
  // Two tasks later the page has done all that follows from the reply, further requests included.
  const used = () => setTimeout(() => setTimeout(() => { window.inFlight -= 1; }));
  window.fetch = async (url, options) => {
    window.inFlight += 1;
    const runs = String(url).endsWith("/api/v1/runs") && options.method === "GET";
    const hold = window.holdRuns && runs;
    if (hold) window.holdRuns = false;
    const reply = await real(url, options);
    if (hold) {
      window.held = true;
      await new Promise((done) => { window.releaseRuns = done; });
      window.held = false;
    }
    if (reply.status === 204) used();
    const json = reply.json.bind(reply);
    reply.json = () => json().finally(used);
    return reply;
  };
  let shown = false;
  const look = () => {
    const there = !!document.querySelector("main #start-line option");
    shown = shown || there;
    if (shown && !there) window.formMissing += 1;
  };
  // In a later task: a refresh moves the form and puts it back before anything is painted.
  new MutationObserver(() => setTimeout(look)).observe(
    document.querySelector("main"), { childList: true, subtree: true });
}"""


def _sign_in(page: Any, person: str) -> None:
    page.fill("#token", TOKENS[person])
    page.click("main button[type=submit]")


def _fill_start_form(page: Any) -> str:
    """Another line, a file and a pasted text; returns the line."""
    line: str = page.locator("#start-line option").nth(2).get_attribute("value")
    page.select_option("#start-line", line)
    note = {"name": "note.txt", "mimeType": "text/plain", "buffer": b"mine"}
    page.set_input_files("#start-files", note)
    page.evaluate("document.querySelector('#start-paste').value = 'typed'")
    return line


START_FORM = """() => [
  document.querySelector("#start-line").value,
  [...document.querySelector("#start-files").files].map((f) => f.name),
  document.querySelector("#start-paste").value,
]"""


def test_an_overtaken_load_does_not_take_the_start_form_away(live_server: str) -> None:
    """Signing in loads the Runs page twice. The older load, finishing last, moved the one start
    form into a page it then threw away: the form was gone until the next refresh."""
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        page.goto(live_server + "/")
        page.evaluate("localStorage.setItem('magister.intro.seen', '1')")
        page.evaluate(CONTROL_LOADS)
        page.evaluate("window.holdRuns = true")
        _sign_in(page, "marco")
        page.wait_for_selector("#start-line")  # drawn by the second load; the first is held
        page.wait_for_function("() => window.held && window.inFlight === 1")
        line = _fill_start_form(page)
        page.evaluate("window.releaseRuns()")
        page.wait_for_function("() => window.inFlight === 0")
        assert page.evaluate("window.formMissing") == 0
        assert page.locator("#start-line option").count() >= 3
        assert page.evaluate(START_FORM) == [line, ["note.txt"], "typed"]
    finally:
        browser.close()
        pw.stop()


def test_a_load_that_ends_after_signing_out_shows_nothing(live_server: str) -> None:
    """The page of the person who left must not replace the sign-in form, and the next person
    gets a start form of their own."""
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        page.goto(live_server + "/")
        page.evaluate("localStorage.setItem('magister.intro.seen', '1')")
        page.evaluate(CONTROL_LOADS)
        _sign_in(page, "marco")
        page.wait_for_selector("#start-line")
        page.wait_for_function("() => window.inFlight === 0")
        _fill_start_form(page)
        page.evaluate("location.hash = '#/andon'")
        page.wait_for_selector("#start-line", state="detached")
        page.wait_for_function("() => window.inFlight === 0")
        page.evaluate("window.holdRuns = true; location.hash = '#/runs'")
        page.wait_for_function("() => window.held && window.inFlight === 1")
        page.click("#logout")
        page.wait_for_selector("#token")
        page.evaluate("window.releaseRuns()")
        page.wait_for_function("() => window.inFlight === 0")
        assert page.locator("#token").count() == 1
        assert page.locator("#start-form").count() == 0
        _sign_in(page, "vera")
        page.wait_for_selector("#start-line")
        first = page.locator("#start-line option").first.get_attribute("value")
        assert page.evaluate(START_FORM) == [first, [], ""]
    finally:
        browser.close()
        pw.stop()


def _js_set(source: str, name: str) -> set[str]:
    match = re.search(rf"const {name} = new Set\(\[(.*?)\]\)", source, re.S)
    assert match, name
    return set(re.findall(r'"([^"]+)"', match.group(1)))


def _h_prop_keys(source: str) -> set[str]:
    """Top-level keys of every literal props object passed to h()."""
    keys: set[str] = set()
    for match in re.finditer(r'\bh\("[a-z0-9]+",\s*\{', source):
        depth, i, start = 1, match.end(), match.end()
        while depth and i < len(source):
            depth += {"{": 1, "}": -1}.get(source[i], 0)
            i += 1
        body = source[start : i - 1]
        flat, depth = [], 0
        for ch in body:
            depth += {"{": 1, "(": 1, "[": 1, "}": -1, ")": -1, "]": -1}.get(ch, 0)
            if depth == 0 or ch in "{([":
                flat.append(ch if depth == 0 else " ")
        keys.update(re.findall(r'(?:^|,)\s*"?([A-Za-z][\w-]*)"?\s*:', "".join(flat)))
    return keys


def test_element_builder_accepts_every_key_the_page_uses() -> None:
    # A key h() refuses throws at render time, and the whole view shows an error instead.
    source = (STATIC / "app.js").read_text(encoding="utf-8")
    allowed = _js_set(source, "PROPS") | _js_set(source, "ATTRS") | {"class", "text", "on", "data"}
    assert _h_prop_keys(source) - allowed == set()

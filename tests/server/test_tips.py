"""Contextual help (tips.js): one shared tooltip component for the Control Room and the visual
views, reachable by mouse, keyboard and touch; the "what do I do now" strip; the first-visit
intro. Strings in both languages."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .conftest import TOKENS, toy_lines
from .test_frontend import _browser, _serve

STATIC = Path(__file__).resolve().parents[2] / "src" / "magister" / "server" / "static"
TIPS = STATIC / "tips.js"


def _keys(path: Path, lang: str) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    start = text.index(f"  {lang}: {{")
    end = text.index("\n  },", start)
    return dict(
        re.findall(r'^\s{4}([a-z0-9_]+):\s*"((?:[^"\\]|\\.)*)"', text[start:end], flags=re.M)
    )


# ---------------------------------------------------------------- static checks
def test_the_tip_component_writes_text_only() -> None:
    code = TIPS.read_text(encoding="utf-8")
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert sink not in code, sink
    assert "textContent = el.dataset.tip" in code
    assert 'setAttribute("role", "tooltip")' in code
    assert "aria-describedby" in code
    for event in ("mouseover", "focusin", "focusout", "pointerdown", "keydown"):
        assert f'"{event}"' in code, event
    assert '"Escape"' in code


@pytest.mark.parametrize("page", ["index.html", "visual.html"])
def test_both_pages_load_the_shared_component(page: str) -> None:
    html = (STATIC / page).read_text(encoding="utf-8")
    assert '<script src="/static/tips.js" defer></script>' in html
    assert '<link rel="stylesheet" href="/static/tips.css">' in html
    assert html.index("tips.js") < html.index("app.js" if page == "index.html" else "visual.js")


def test_the_console_has_the_strip_the_intro_and_the_help_button() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="next-step"' in html and 'role="status"' in html
    assert 'id="intro"' in html and 'aria-labelledby="intro-title"' in html
    assert 'id="help"' in html and 'data-i18n-label="help_open"' in html


@pytest.mark.parametrize(
    "path", [STATIC / "i18n.js", STATIC / "visual-i18n.js"], ids=lambda p: p.name
)
def test_help_strings_exist_in_both_languages(path: Path) -> None:
    en, it = _keys(path, "en"), _keys(path, "it")
    prefixes = ("tip_", "next_", "intro_", "help_", "demo_run")
    en_help = {k for k in en if k.startswith(prefixes)}
    it_help = {k for k in it if k.startswith(prefixes)}
    assert en_help and en_help == it_help
    for key in en_help:  # the same placeholders in both languages
        assert set(re.findall(r"\{[a-z_]+\}", en[key])) == set(
            re.findall(r"\{[a-z_]+\}", it[key])
        ), key
        assert en[key].strip() and it[key].strip(), key


def test_every_help_key_the_console_uses_exists() -> None:
    code = (STATIC / "app.js").read_text(encoding="utf-8")
    found = re.findall(r'\bt[f]?\("((?:tip|next|intro|help)_[a-z0-9_]+)"', code)
    used = {k for k in found if not k.endswith("_")}  # prefixes of dynamic keys: listed below
    dynamic = {
        f"tip_st_{s}"
        for s in (
            "running",
            "awaiting_gate",
            "completed",
            "failed",
            "stopped",
            "rejected",
            "interrupted",
            "ended",
        )
    }
    dynamic |= {f"tip_role_{r}" for r in ("architect", "validator", "manager")}
    dynamic |= {
        "tip_kind_agent",
        "tip_kind_system",
        "tip_station_agent",
        "tip_station_tool",
        "tip_station_inspector",
        "tip_station_gate",
    }
    dynamic |= {f"intro_{n}{s}" for n in (1, 2, 3) for s in ("", "_title")}
    dynamic |= {f"next_none_{r}" for r in ("validator", "manager", "architect", "other")}
    en = _keys(STATIC / "i18n.js", "en")
    missing = sorted((used | dynamic) - set(en))
    assert not missing, missing


# ---------------------------------------------------------------- real browser
@pytest.fixture
def tip_server(tmp_path: Path) -> Iterator[str]:
    yield from _serve(tmp_path, toy_lines())


def _start(base: str, who: str) -> str:
    import httpx

    res = httpx.post(
        f"{base}/api/v1/runs",
        json={"line": "toy"},
        headers={"Authorization": f"Bearer {TOKENS[who]}"},
    )
    assert res.status_code == 201, res.text
    rid: str = res.json()["id"]
    return rid


def _sign_in(page: Any, base: str, who: str, *, intro_seen: bool = True) -> None:
    page.goto(base + "/")
    page.evaluate("localStorage.setItem('magister.lang', 'en')")
    if intro_seen:
        page.evaluate("localStorage.setItem('magister.intro.seen', '1')")
    else:
        page.evaluate("localStorage.removeItem('magister.intro.seen')")
    page.reload()
    page.fill("#token", TOKENS[who])
    page.click("button[type=submit]")
    page.wait_for_selector("#tabs:not([hidden])")


def test_tips_open_on_hover_focus_and_tap_and_close_again(tip_server: str) -> None:
    _start(tip_server, "marco")
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        _sign_in(page, tip_server, "vera")
        page.goto(f"{tip_server}/#/runs")
        chip = page.locator("main .chip.has-tip", has_text="waiting").first
        chip.wait_for()
        tip = page.locator("#magister-tip")
        # Mouse
        chip.hover()
        tip.wait_for(state="visible")
        assert "Waits for a person" in tip.inner_text()
        assert "magister-tip" in (chip.get_attribute("aria-describedby") or "")
        page.mouse.move(2, 2)
        tip.wait_for(state="hidden")
        assert "magister-tip" not in (chip.get_attribute("aria-describedby") or "")
        # Keyboard: the chip takes focus, the tip follows it, Escape closes it.
        assert chip.get_attribute("tabindex") == "0"
        chip.focus()
        tip.wait_for(state="visible")
        page.keyboard.press("Escape")
        tip.wait_for(state="hidden")
        # Buttons explain what they do.
        page.goto(f"{tip_server}/#/gates")
        page.locator("main a", has_text="Review").first.click()
        approve = page.locator(".decision-actions button.primary").first
        approve.wait_for()
        assert "Approve: the work goes on" in (approve.get_attribute("data-tip") or "")
        assert errors == []
    finally:
        browser.close()
        pw.stop()


def test_tips_open_on_tap_on_a_touch_screen(tip_server: str) -> None:
    _start(tip_server, "marco")
    pw, browser = _browser()
    try:
        context = browser.new_context(
            viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, locale="en-US"
        )
        page = context.new_page()
        _sign_in(page, tip_server, "vera")
        page.goto(f"{tip_server}/#/runs")
        chip = page.locator("main .chip.has-tip", has_text="waiting").first
        chip.wait_for()
        chip.tap()
        tip = page.locator("#magister-tip")
        tip.wait_for(state="visible")
        assert "Waits for a person" in tip.inner_text()
        box = tip.bounding_box()
        assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= 390  # on screen
        page.locator("main h1").first.tap()
        tip.wait_for(state="hidden")
        context.close()
    finally:
        browser.close()
        pw.stop()


def test_the_strip_says_what_to_do_now_for_each_person(tip_server: str) -> None:
    _start(tip_server, "anna")  # anna started it: vera or hugo must decide
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        strip = page.locator("#next-step")
        _sign_in(page, tip_server, "vera")
        strip.wait_for(state="visible")
        # (The page's CSP forbids evaluating strings, so wait on locators, not functions.)
        strip.filter(has_text=re.compile("waits? for you")).wait_for()
        assert "1 gate waits for you" in strip.inner_text()
        href = strip.locator("a").get_attribute("href", timeout=2000) or ""
        assert href.startswith("#/gates/")
        page.click("#logout")
        _sign_in(page, tip_server, "anna")
        strip.filter(has_text="You started").wait_for()
        assert "must decide at" in strip.inner_text()
        page.click("#logout")
        _sign_in(page, tip_server, "marco")
        strip.filter(has_text="your role cannot decide").wait_for()
        assert "null" not in strip.inner_text()  # no link here, and no stray text either
    finally:
        browser.close()
        pw.stop()


def test_the_intro_shows_once_and_reopens_from_the_help_button(tip_server: str) -> None:
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 900}, locale="en-US")
        _sign_in(page, tip_server, "vera", intro_seen=False)
        intro = page.locator("#intro")
        intro.wait_for(state="visible")
        assert "Step 1 of 3" in intro.inner_text()
        page.click("#intro-next")
        page.click("#intro-next")
        assert "Tips everywhere" in intro.inner_text()
        page.click("#intro-done")
        intro.wait_for(state="hidden")
        assert page.evaluate("localStorage.getItem('magister.intro.seen')") == "1"
        page.reload()
        page.wait_for_selector("#tabs:not([hidden])")
        assert intro.is_hidden()
        page.click("#help")
        intro.wait_for(state="visible")
        assert page.evaluate("document.activeElement.id") == "intro-next"
    finally:
        browser.close()
        pw.stop()


def test_station_nodes_in_the_visual_views_have_tips(tip_server: str) -> None:
    rid = _start(tip_server, "marco")
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1200, "height": 900}, locale="en-US")
        _sign_in(page, tip_server, "vera")
        page.goto(f"{tip_server}/visual#/story/{rid}")
        node = page.locator(".node.has-tip", has_text="draft").first
        node.wait_for()
        node.focus()
        tip = page.locator("#magister-tip")
        tip.wait_for(state="visible")
        assert "AI step draft" in tip.inner_text()
    finally:
        browser.close()
        pw.stop()

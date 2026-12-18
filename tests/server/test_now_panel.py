"""The "what is happening" panel of the Control Room: a side panel that tells a first-time user,
in plain words and in both languages, what the run is doing, whose move it is, what each button
does and why a run stopped. It reads the guide's coach (tests in test_guide.py); these checks
are about the page."""

from __future__ import annotations

import re

from .test_tips import STATIC, _keys

APP = STATIC / "app.js"


def test_panel_strings_exist_in_both_languages_with_the_same_placeholders() -> None:
    en, it = _keys(STATIC / "i18n.js", "en"), _keys(STATIC / "i18n.js", "it")
    en_np = {k for k in en if k.startswith("np_")}
    assert en_np and en_np == {k for k in it if k.startswith("np_")}
    for key in en_np:
        assert set(re.findall(r"\{[a-z_]+\}", en[key])) == set(
            re.findall(r"\{[a-z_]+\}", it[key])
        ), key
        assert en[key].strip() and it[key].strip() and en[key] != it[key], key


def test_every_panel_key_the_page_uses_exists() -> None:
    code = APP.read_text(encoding="utf-8")
    used = set(re.findall(r'\bt[f]?\("(np_[a-z0-9_]+)"', code))
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    used |= set(re.findall(r'data-i18n="(np_[a-z0-9_]+)"', html))
    en = _keys(STATIC / "i18n.js", "en")
    assert used and used <= set(en), sorted(used - set(en))
    # Every button the panel explains has its explanation.
    for key in ("np_btn_approve", "np_btn_reject", "np_btn_edit", "np_btn_stop",
                "np_btn_release", "np_btn_confirm", "np_btn_cancel"):  # fmt: skip
        assert key in used, key


def test_the_page_has_the_panel_and_a_button_to_reopen_it() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="now-panel"' in html and 'aria-labelledby="now-title"' in html
    assert 'id="now-open"' in html and 'aria-controls="now-panel"' in html
    code = APP.read_text(encoding="utf-8")
    # Opens by itself on the coach's `attention`, once per step and person; closes on Esc.
    assert "c.attention" in code and '"magister.panel." + state.me.principal.id' in code
    assert 'ev.key === "Escape"' in code
    # It opens by itself only where it fits beside the page (the CSS gives it room from
    # 1200px); on a narrower screen it would cover the page's buttons, so the 💬 button is
    # flagged instead. Every automatic opening goes through that check.
    assert 'PANEL_ROOM = "(min-width: 1200px)"' in code
    assert code.count("setPanelOpen(true, false)") == 1  # only inside panelAutoOpen
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "@media (min-width: 1200px)" in css and "body.np-open" in css
    assert 'id="now-flag"' in html and 'data-i18n="np_flag"' in html
    # The engine's error is shown as text, only when the server sent it (people only).
    assert "c.reason_raw ?" in code and "visibleText(c.reason_raw)" in code


def test_story_strings_exist_in_both_languages_and_the_page_uses_them() -> None:
    en, it = _keys(STATIC / "i18n.js", "en"), _keys(STATIC / "i18n.js", "it")
    story = {k for k in en if k.startswith("story_")}
    assert story and story == {k for k in it if k.startswith("story_")}
    for key in story:
        assert set(re.findall(r"\{[a-z_]+\}", en[key])) == set(
            re.findall(r"\{[a-z_]+\}", it[key])
        ), key
    code = APP.read_text(encoding="utf-8")
    used = set(re.findall(r'"(story_[a-z0-9_]+)"', code))  # t("story_x") or part("story_x")
    assert used and used <= story, sorted(used - story)
    # Shown where a person picks a line, on the run page, on the gate page and in the panel.
    for place in ('id: "start-story"', 'id: "run-story"', 'id: "gate-story"', 'id: "np-decide"'):
        assert place in code, place

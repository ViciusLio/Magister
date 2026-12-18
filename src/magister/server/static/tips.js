/* Magister: contextual tips, one shared component for the Control Room and the visual views.
 *
 * An element opts in with `MagisterTips.tip(el, text)`: the text goes in `data-tip`, and an
 * element that cannot take focus gets `tabindex="0"`, so keyboard users reach it too. One
 * tooltip element (role="tooltip") serves the whole page:
 *   - mouse: shown on hover;
 *   - keyboard: shown on focus, hidden on blur or Escape;
 *   - touch: a tap shows it, a second tap or a tap elsewhere hides it.
 * While shown, the target's aria-describedby names it, so screen readers read it as the
 * element's description. Tips only explain: what they say is also on the page or in the docs.
 * Text only (textContent): never HTML.
 */
(function () {
  "use strict";

  const ID = "magister-tip";
  let box = null;
  let target = null;
  let pinned = false; // opened by a tap: stays until the next tap

  function ensure() {
    if (box && document.body.contains(box)) return box;
    box = document.createElement("div");
    box.id = ID;
    box.className = "tip-box";
    box.setAttribute("role", "tooltip");
    box.hidden = true;
    document.body.append(box);
    return box;
  }

  const FOCUSABLE = /^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY|DETAILS)$/;

  /** Give `el` a tip. Returns `el`, so it can wrap an element where it is built. */
  function tip(el, text) {
    if (!el || !text) return el;
    el.dataset.tip = String(text);
    el.classList.add("has-tip");
    if (!FOCUSABLE.test(el.tagName) && !el.hasAttribute("tabindex")) el.setAttribute("tabindex", "0");
    return el;
  }

  function describe(el, on) {
    const ids = (el.getAttribute("aria-describedby") || "").split(/\s+/).filter((x) => x && x !== ID);
    if (on) ids.push(ID);
    if (ids.length) el.setAttribute("aria-describedby", ids.join(" "));
    else el.removeAttribute("aria-describedby");
  }

  function place(el) {
    const r = el.getBoundingClientRect();
    const b = box.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    let left = r.left + r.width / 2 - b.width / 2;
    left = Math.max(8, Math.min(left, vw - b.width - 8));
    let top = r.bottom + 8;
    if (top + b.height > vh - 8 && r.top - b.height - 8 > 8) top = r.top - b.height - 8; // flip above
    box.style.left = Math.round(left + window.scrollX) + "px";
    box.style.top = Math.round(top + window.scrollY) + "px";
  }

  function show(el, byTap) {
    if (!el || !el.dataset.tip) return;
    ensure();
    if (target && target !== el) { describe(target, false); pinned = false; }
    target = el;
    pinned = !!byTap || (pinned && el === target); // the focus that follows a tap keeps it pinned
    box.textContent = el.dataset.tip;
    box.hidden = false;
    describe(el, true);
    place(el);
  }

  function hide() {
    if (target) describe(target, false);
    target = null;
    pinned = false;
    if (box) box.hidden = true;
  }

  const owner = (node) => (node && node.closest ? node.closest("[data-tip]") : null);

  document.addEventListener("mouseover", (ev) => {
    if (pinned) return;
    const el = owner(ev.target);
    if (el) show(el, false);
  });
  document.addEventListener("mouseout", (ev) => {
    if (pinned || !target) return;
    const to = owner(ev.relatedTarget);
    if (to !== target) hide();
  });
  document.addEventListener("focusin", (ev) => {
    const el = owner(ev.target);
    if (el) show(el, false);
    else if (!pinned) hide();
  });
  document.addEventListener("focusout", (ev) => {
    if (!pinned && target && owner(ev.target) === target) hide();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && target) hide();
  });
  // Touch: a tap on an element with a tip shows it (the element still does its own job, a
  // button is still pressed); a second tap on it, or a tap anywhere else, hides it.
  document.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType !== "touch" && ev.pointerType !== "pen") return;
    const el = owner(ev.target);
    if (el && el === target && pinned) hide();
    else if (el) show(el, true);
    else hide();
  }, true);
  window.addEventListener("resize", () => { if (target) place(target); });
  window.addEventListener("hashchange", hide);

  window.MagisterTips = Object.freeze({ tip, show, hide, ID });
})();

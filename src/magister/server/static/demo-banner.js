/* Magister Control Room: the "DEMO, not for real use" banner of `magister serve --demo`.
 * Loaded by the main page; reads only the public demo flag. Text is inserted as text. */
"use strict";

(() => {
  const TEXT = {
    en: ["DEMO, not for real use.", " Demo people are listed for a presentation on this machine. ", "Guided demo ↗"],
    it: ["DEMO, non per uso reale.", " Le persone della demo sono elencate per una presentazione su questo computer. ", "Demo guidata ↗"],
  };
  function lang() {
    try {
      const saved = window.localStorage.getItem("magister.lang");
      if (saved === "it" || saved === "en") return saved;
    } catch (_) {
      /* no storage: fall back to the browser language */
    }
    return String(navigator.language || "en").slice(0, 2).toLowerCase() === "it" ? "it" : "en";
  }
  async function show() {
    let data = null;
    try {
      const res = await fetch("/api/v1/visual/demo", { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store", redirect: "error" });
      data = res.ok ? await res.json() : null;
    } catch (_) {
      return;
    }
    if (!data || data.demo !== true || document.getElementById("demo-banner")) return;
    const [title, text, linkText] = TEXT[lang()];
    const banner = document.createElement("p");
    banner.id = "demo-banner";
    banner.className = "demo-banner";
    banner.setAttribute("role", "note");
    const strong = document.createElement("strong");
    strong.textContent = "⚠ " + title;
    const link = document.createElement("a");
    link.setAttribute("href", "/visual#/guide");
    link.textContent = linkText;
    banner.append(strong, document.createTextNode(text), link);
    document.body.prepend(banner);
  }
  show();
})();

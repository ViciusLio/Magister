/* Magister Control Room, visual views: overview, live run story, presenter mode, audit log,
 * costs, comparison and the run report. Read only. Vanilla JS, no build step.
 *
 * Safety rules for this file (enforced by tests/server/test_visual_frontend.py):
 * - every value that comes from the server is inserted as text (textContent, text nodes,
 *   setAttribute on a fixed allow-list), never parsed as HTML;
 * - no innerHTML, outerHTML, insertAdjacentHTML, document.write, eval or Function;
 * - nothing here changes a run: every request is a GET (sign-in and sign-out aside).
 */
"use strict";

(() => {
  const I18N = window.MAGISTER_VISUAL_I18N;
  const STORY_POLL_MS = 2000; // the live story: short polling (no custom headers on EventSource)
  const PAGE_POLL_MS = 5000;
  const SVG = "http://www.w3.org/2000/svg";
  const state = {
    me: null,
    csrf: null,
    lang: "en",
    seq: 0,
    shownKey: "",
    view: "",
    key: "",
    polling: false,
    lastVersion: "",
    lastNarration: 0,
    presenter: false,
    audit: { run: "", types: "", offset: 0 },
    runs: null,
    useCases: null,
    demo: false,
  };

  // ------------------------------------------------------------------ storage
  function load(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  }
  function save(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (_) {
      /* private mode: the preference is simply not kept */
    }
  }

  // --------------------------------------------------------------------- i18n
  function pickLang() {
    const saved = load("magister.lang"); // shared with the Control Room page
    if (saved && Object.prototype.hasOwnProperty.call(I18N, saved)) return saved;
    const wanted = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || "en"];
    for (const tag of wanted) {
      const code = String(tag).slice(0, 2).toLowerCase();
      if (Object.prototype.hasOwnProperty.call(I18N, code)) return code;
    }
    return "en";
  }
  function t(key) {
    const table = I18N[state.lang] || I18N.en;
    if (Object.prototype.hasOwnProperty.call(table, key)) return table[key];
    if (Object.prototype.hasOwnProperty.call(I18N.en, key)) return I18N.en[key];
    return key;
  }
  function tf(key, values) {
    // one: the key's "_one" form when it has one ("1 decisione simulata", not "1 decisioni")
    if (values && values.n === 1 && t(key + "_one") !== key + "_one") key += "_one";
    return t(key).replace(/\{([a-z_]+)\}/g, (_, name) => (Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : ""));
  }
  function applyStatic() {
    document.documentElement.lang = state.lang;
    document.title = "Magister · " + t("app_sub");
    for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);
    for (const el of document.querySelectorAll("[data-i18n-label]")) el.setAttribute("aria-label", t(el.dataset.i18nLabel));
    for (const el of document.querySelectorAll("[data-i18n-title]")) el.setAttribute("title", t(el.dataset.i18nTitle));
    $("lang").value = state.lang;
  }

  // ---------------------------------------------------------------------- DOM
  const $ = (id) => document.getElementById(id);
  const PROPS = new Set(["value", "checked", "disabled", "hidden", "selected", "open"]);
  const ATTRS = new Set(["id", "href", "type", "for", "name", "role", "title", "lang", "min", "max", "low", "high", "optimum",
    "tabindex", "aria-label", "aria-live", "aria-current", "aria-describedby", "aria-labelledby", "aria-pressed",
    "aria-hidden", "colspan", "scope", "datetime", "download"]);
  // Links: internal routes, the Control Room page, the report download and the project's docs.
  const SAFE_HREF = /^(#\/|\/#\/|\/$|\/api\/v1\/visual\/runs\/[A-Za-z0-9_.%\-]+\/report\?lang=(en|it)$|https:\/\/github\.com\/ViciusLio\/Magister\/blob\/main\/docs\/[A-Za-z0-9_.\/-]+(#[a-z0-9-]+)?$)/;

  /** Build an element. Strings always become text nodes; unknown attributes are refused. */
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    setProps(el, props);
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }
  function setProps(el, props) {
    if (!props) return;
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") el.setAttribute("class", value);
      else if (key === "text") el.textContent = String(value);
      else if (key === "on") for (const [ev, fn] of Object.entries(value)) el.addEventListener(ev, fn);
      else if (key === "data") for (const [k, v] of Object.entries(value)) el.dataset[k] = String(v);
      else if (key === "style") for (const [k, v] of Object.entries(value)) el.style.setProperty(k, String(v));
      else if (PROPS.has(key)) el[key] = value;
      else if (ATTRS.has(key)) {
        if (key === "href" && !SAFE_HREF.test(String(value))) throw new Error("refused link");
        el.setAttribute(key, value === true ? "" : String(value));
      } else throw new Error("refused attribute " + key);
    }
  }
  /** An SVG element; numeric geometry only, text as text nodes. */
  const SVG_ATTRS = new Set(["viewBox", "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "width", "height", "d", "points",
    "class", "role", "aria-label", "aria-hidden", "tabindex", "text-anchor", "preserveAspectRatio", "focusable"]);
  function s(tag, attrs, ...children) {
    const el = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (!SVG_ATTRS.has(key)) throw new Error("refused svg attribute " + key);
      el.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }
  const enc = encodeURIComponent;
  const route = (...parts) => "#/" + parts.map(enc).join("/");
  const link = (parts, ...children) => h("a", { href: route(...parts) }, ...children);
  function money(n) {
    if (typeof n !== "number" || !isFinite(n)) return "–";
    let text = n.toFixed(4).replace(/0+$/, "");
    const [whole, frac] = text.split(".");
    text = whole + "." + (frac || "").padEnd(2, "0");
    return "$" + (state.lang === "it" ? text.replace(".", ",") : text);
  }
  function compact(n) {
    if (typeof n !== "number" || !isFinite(n)) return "–";
    if (n < 1000) return String(Math.round(n));
    const text = (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
    return state.lang === "it" ? text.replace(".", ",") : text;
  }
  const short = (hash) => (typeof hash === "string" && hash.length > 16 ? hash.slice(0, 12) + "…" : String(hash || "–"));
  function when(ts) {
    if (!ts) return "–";
    const d = new Date(ts);
    return isNaN(d.getTime()) ? String(ts) : d.toLocaleString(state.lang === "it" ? "it-IT" : "en-GB");
  }
  function clock(ts) {
    const d = new Date(ts);
    return isNaN(d.getTime()) ? "" : d.toLocaleTimeString(state.lang === "it" ? "it-IT" : "en-GB");
  }
  function age(seconds) {
    if (typeof seconds !== "number" || !isFinite(seconds)) return "–";
    if (seconds < 60) return tf("age_s", { n: Math.max(0, Math.round(seconds)) });
    if (seconds < 3600) return tf("age_m", { n: Math.round(seconds / 60) });
    if (seconds < 86400) return tf("age_h", { n: Math.round(seconds / 360) / 10 });
    return tf("age_d", { n: Math.round(seconds / 8640) / 10 });
  }
  function statusText(status) {
    const key = "st_" + status;
    const text = t(key);
    return text === key ? String(status) : text;
  }
  const STATUS_ICON = { completed: "✔", running: "▶", awaiting_gate: "⏸", stopped: "⛔", rejected: "✖", failed: "✖", interrupted: "⚠", unreadable: "⚠", ended: "■" };
  const STATUS_KIND = { completed: "ok", running: "info", awaiting_gate: "wait", stopped: "bad", rejected: "warn", failed: "bad", interrupted: "warn", unreadable: "bad" };
  function chip(text, kind) {
    return h("span", { class: "chip" + (kind ? " chip-" + kind : "") }, text);
  }
  /** Give an element a contextual tip (tips.js: hover, focus, tap). Returns the element. */
  function tip(el, text) {
    return window.MagisterTips && text ? window.MagisterTips.tip(el, text) : el;
  }
  const known = (key) => (t(key) === key ? "" : t(key));
  function statusChip(status) {
    return tip(chip((STATUS_ICON[status] || "•") + " " + statusText(status), STATUS_KIND[status] || ""), known("tip_st_" + status));
  }
  // ADR 0008: say what was simulated, always in words.
  function demoChip(o) {
    return o && o.demo ? tip(chip("🎭 " + t("demo_run"), "demo"), t("demo_run_t")) : null;
  }
  function simChip(o) {
    return o && o.simulated_decisions ? tip(chip("🎭 " + tf("sim_chip", { n: o.simulated_decisions }), "demo"), t("sim_chip_t")) : null;
  }
  function provenanceChips(o) {
    const demo = demoChip(o);
    if (demo) return [demo, provenanceChipsOnly(o)];
    return provenanceChipsOnly(o);
  }
  function provenanceChipsOnly(o) {
    if (o.provenance_declared === false) {
      return [tip(chip("⚠ " + t("prov_flag_only"), "warn"), t("tip_prov_flag")), o.model_simulated ? tip(chip("◇ " + t("model_sim"), "sim"), t("tip_model_sim")) : tip(chip("◆ " + t("model_live"), "warn"), t("tip_model_live"))];
    }
    const live = !o.model_simulated ? tip(chip("◆ " + t("model_live") + (o.model_provider ? ": " + o.model_provider + " / " + (o.model_name || "?") : ""), "warn"), t("tip_model_live")) : null;
    return [
      live || tip(chip("◇ " + t("model_sim"), "sim"), t("tip_model_sim")),
      o.people_simulated ? tip(chip(t("people_sim"), "sim"), t("tip_people_sim"))
        : o.simulated_decisions ? simChip(o)
          : tip(chip("👤 " + t("people_real"), "human"), t("tip_people_real")),
    ];
  }
  function alertBox(message) {
    return h("p", { class: "error", role: "alert" }, message);
  }
  function card(title, ...children) {
    return h("section", { class: "card" }, title ? h("h2", null, title) : null, ...children);
  }
  function announce(text) {
    const el = $("announce");
    el.textContent = "";
    window.setTimeout(() => {
      el.textContent = text;
    }, 50);
  }

  // ---------------------------------------------------------------------- API
  class ApiError extends Error {
    constructor(status, code, message) {
      super(message);
      this.status = status;
      this.code = code;
    }
  }
  async function api(method, path, body) {
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (method !== "GET" && state.csrf) headers["X-CSRF-Token"] = state.csrf;
    if (state.polling) headers["X-Magister-Poll"] = "1"; // background refresh: no session renewal
    let res;
    try {
      res = await fetch("/api/v1" + path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      });
    } catch (_) {
      throw new ApiError(0, "network", t("err_network"));
    }
    if (res.status === 204) return null;
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    if (!res.ok) {
      const err = data && data.error ? data.error : { code: "http_" + res.status, message: res.statusText };
      if (res.status === 401 && path !== "/session") signedOut();
      throw new ApiError(res.status, String(err.code), String(err.message));
    }
    return data;
  }

  // ------------------------------------------------------------------ session
  function signedOut() {
    state.me = null;
    state.csrf = null;
    renderChrome();
    renderLogin(t("err_401"));
  }
  function renderChrome() {
    const signedIn = !!state.me;
    $("tabs").hidden = !signedIn;
    const who = $("who");
    who.hidden = !signedIn;
    who.replaceChildren();
    if (signedIn) {
      const p = state.me.principal;
      who.append(h("span", { class: "sr-only" }, t("signed_in_as") + " "), h("strong", null, p.id), " · ", p.kind === "human" ? t("role_" + p.role) : t("kind_" + p.kind));
    }
  }
  function renderLogin(message) {
    state.view = "login";
    const input = h("input", { id: "token", type: "password" });
    input.autocomplete = "off";
    input.required = true;
    input.spellcheck = false;
    input.maxLength = 512;
    const error = h("p", { class: "error", role: "alert", hidden: !message }, message || "");
    const form = h("form", { class: "card narrow", on: { submit: onSubmit } },
      h("h1", null, t("sign_in_title")),
      h("p", { class: "muted" }, t("sign_in_text")),
      h("label", { for: "token" }, t("token")),
      input,
      error,
      h("div", { class: "actions" }, h("button", { type: "submit", class: "primary" }, t("sign_in"))));
    async function onSubmit(ev) {
      ev.preventDefault();
      const token = input.value.trim();
      if (!token) return;
      try {
        const me = await api("POST", "/session", { token });
        input.value = "";
        state.me = me;
        state.csrf = me.csrf_token;
        renderChrome();
        if (!location.hash || location.hash === "#/") location.hash = "#/guide";
        else render();
      } catch (err) {
        input.value = "";
        error.textContent = err.message;
        error.hidden = false;
      }
    }
    $("main").replaceChildren(form);
    input.focus();
  }

  // ------------------------------------------------------------------- router
  function parseHash() {
    const raw = (location.hash || "#/guide").replace(/^#\/?/, "");
    try {
      return raw.split("/").filter(Boolean).map(decodeURIComponent);
    } catch (_) {
      return ["guide"];
    }
  }
  const VIEWS = { guide: renderGuide, overview: renderOverview, story: renderStory, audit: renderAudit, costs: renderCosts, compare: renderCompare };

  async function render(opts) {
    if (!state.me) return;
    const [view, ...args] = parseHash();
    const name = VIEWS[view] ? view : "guide";
    const key = name + ":" + args.join("/");
    // A background refresh may keep the page still only once this route has been drawn:
    // otherwise it could supersede the navigation's own render and leave "Loading…".
    const quiet = !!(opts && opts.quiet) && state.shownKey === key;
    const seq = ++state.seq;
    for (const a of document.querySelectorAll("#tabs a[data-view]")) {
      if (a.dataset.view === name) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
    const main = $("main");
    if (state.key !== key) {
      state.shownKey = "";
      state.lastVersion = "";
      state.lastNarration = 0;
      main.replaceChildren(h("p", { class: "muted" }, t("loading")));
    }
    state.view = name;
    state.key = key;
    try {
      const content = await VIEWS[name](args, quiet);
      if (seq !== state.seq) return;
      if (content) {
        const focusId = document.activeElement && main.contains(document.activeElement) ? document.activeElement.id : "";
        main.replaceChildren(content);
        state.shownKey = key;
        if (focusId && $(focusId)) $(focusId).focus();
      }
    } catch (err) {
      if (seq !== state.seq || err.status === 401) return;
      main.replaceChildren(card(t("error"), alertBox(err.message),
        h("div", { class: "actions" }, h("button", { type: "button", on: { click: () => render() } }, t("retry")))));
    }
  }

  // A refresh must never take away what someone is doing: text typed in a note (even after the
  // focus moved), or a button they are about to press twice (Andon pull, then confirm).
  const QUIET_AFTER_MS = 6000;
  let lastTouch = 0;
  let dirty = false;
  document.addEventListener("pointerdown", () => { lastTouch = Date.now(); }, true);
  document.addEventListener("keydown", () => { lastTouch = Date.now(); }, true);
  document.addEventListener("input", (ev) => {
    const main = $("main");
    if (main && ev.target && main.contains(ev.target)) dirty = true;
  }, true);
  window.addEventListener("hashchange", () => { dirty = false; });
  function busyHuman() {
    if (Date.now() - lastTouch < QUIET_AFTER_MS) return true;
    if (dirty) {
      // still dirty only while a typed field keeps text
      const main = $("main");
      const typed = main ? [...main.querySelectorAll("textarea, input[type=text], input:not([type])")].some((el) => el.value && el.value !== el.defaultValue) : false;
      if (typed) return true;
      dirty = false;
    }
    return !!document.querySelector("dialog[open]");
  }
  async function poll() {
    if (document.hidden || !state.me || state.polling || state.view === "login") return;
    if (busyHuman()) return;
    const active = document.activeElement;
    if (active && $("main").contains(active) && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName)) return;
    state.polling = true;
    try {
      await render({ quiet: true });
    } finally {
      state.polling = false;
    }
  }
  let lastPoll = 0;
  function tick() {
    const every = state.view === "story" || state.view === "compare" ? STORY_POLL_MS : PAGE_POLL_MS;
    if (Date.now() - lastPoll >= every) {
      lastPoll = Date.now();
      poll();
    }
  }

  async function runList() {
    const runs = await api("GET", "/runs");
    state.runs = runs;
    return runs;
  }
  function runPicker(id, runs, chosen, onPick, labelKey) {
    const select = h("select", { id, on: { change: () => onPick(select.value) } },
      h("option", { value: "" }, t("pick_run")),
      runs.map((r) => h("option", { value: r.id, selected: r.id === chosen }, r.id + " · " + statusText(r.status))));
    return h("div", { class: "picker" }, h("label", { for: id }, t(labelKey || "run")), select);
  }

  // ---------------------------------------------------------------- overview
  function tile(label, value, extra, opts) {
    return h("div", { class: "tile" + (opts && opts.hero ? " tile-hero" : "") },
      h("p", { class: "tile-label" }, label),
      h("p", { class: "tile-value" }, value),
      extra ? h("div", { class: "tile-extra" }, extra) : null);
  }
  /** Ranked horizontal bars, one hue; label, bar, value at the tip; the table view is the list itself. */
  function barList(rows, opts) {
    const max = Math.max(...rows.map((r) => r.value), 0) || 1;
    return h("ul", { class: "bars" + (opts && opts.compact ? " bars-compact" : ""), "aria-label": opts && opts.label },
      rows.map((r) => h("li", { class: "bar-row", tabindex: 0, title: r.label + ": " + r.display },
        h("span", { class: "bar-label" }, r.icon ? h("span", { "aria-hidden": "true" }, r.icon + " ") : null, r.label),
        h("span", { class: "bar-track", "aria-hidden": "true" },
          h("span", { class: "bar-fill" + (r.series ? " series-" + r.series : ""), style: { width: Math.max(r.value > 0 ? 2 : 0, (r.value / max) * 100) + "%" } })),
        h("span", { class: "bar-value" }, r.display))));
  }
  function spendMeter(spent, budget) {
    const wrap = h("div", { class: "spend" });
    if (!budget) {
      wrap.append(h("p", { class: "muted small" }, t("no_budget_today")));
      return wrap;
    }
    const share = spent / budget;
    const meter = h("meter", { min: 0, max: budget, low: budget * 0.7, high: budget * 0.9, optimum: 0, "aria-label": t("spend_vs_budget") });
    meter.value = Math.min(spent, budget);
    wrap.append(meter, h("p", { class: "small" }, tf("spend_of", { spent: money(spent), budget: money(budget), pct: Math.round(share * 100) })));
    return wrap;
  }

  async function renderOverview(_args, quiet) {
    const o = await api("GET", "/visual/overview");
    const version = JSON.stringify([o.by_status, o.gates_waiting.map((g) => [g.run_id, g.gate_id]), o.global_andon, o.runs_stopped, o.spend_today_usd,
      o.verification.map((v) => [v.run_id, v.status, v.verify && v.verify.ok, v.verify && v.verify.head]), state.lang]);
    if (quiet && version === state.lastVersion) {
      for (const el of document.querySelectorAll("[data-age]")) if (el.dataset.age !== "") el.textContent = age(Number(el.dataset.age) + (Date.now() - Number(el.dataset.at)) / 1000);
      return null;
    }
    state.lastVersion = version;
    const andonOn = !!o.global_andon;
    const kpis = h("div", { class: "tiles" },
      tile([t("k_waiting"), " ", concept("gate")], String(o.gates_waiting.length), o.gates_waiting.length ? h("span", { class: "small" }, tf("oldest", { age: age(o.gates_waiting[0].age_seconds) })) : h("span", { class: "small muted" }, t("nobody_waiting")), { hero: true }),
      tile(t("k_lines"), String(o.lines.length), h("span", { class: "small muted" }, o.line_titles.join(" · "))),
      tile(t("k_runs"), String(o.runs_total), h("span", { class: "small muted" }, tf("runs_today", { n: o.runs_today }))),
      tile([t("k_andon"), " ", concept("andon")], andonOn ? "⛔ " + t("andon_global_on") : o.runs_stopped.length ? "⛔ " + tf("andon_runs", { n: o.runs_stopped.length }) : "✔ " + t("andon_clear"),
        andonOn ? h("span", { class: "small" }, o.global_andon.reason, " · ", o.global_andon.automatic ? t("automatic") : t("by") + " " + o.global_andon.by) : null),
      tile([t("k_spend_today"), " ", concept("budget")], money(o.spend_today_usd), spendMeter(o.spend_today_usd, o.budget_today_usd)));
    const statusRows = o.by_status.map((c) => ({ label: statusText(c.status), icon: STATUS_ICON[c.status], value: c.count, display: String(c.count) }));
    const byStatus = card(t("runs_by_status"), statusRows.length ? barList(statusRows, { label: t("runs_by_status") }) : h("p", { class: "muted" }, t("no_runs")));
    const now = Date.now();
    const waiting = card(t("gates_waiting"),
      o.gates_waiting.length
        ? h("div", { class: "table-wrap" }, h("table", null,
          h("thead", null, h("tr", null, h("th", { scope: "col" }, t("gate")), h("th", { scope: "col" }, t("run")), h("th", { scope: "col" }, t("waiting_for")), h("th", { scope: "col" }, h("span", { class: "sr-only" }, t("actions"))))),
          h("tbody", null, o.gates_waiting.map((g) => h("tr", null,
            h("td", { class: "mono" }, "⏸ " + g.gate_id),
            h("td", null, h("span", { class: "mono" }, g.run_id), h("br"), h("span", { class: "muted small" }, g.line_title)),
            h("td", { class: "num" }, h("span", { data: { age: g.age_seconds === null ? "" : g.age_seconds, at: now } }, age(g.age_seconds))),
            h("td", { class: "stack" }, link(["story", g.run_id], t("watch")), h("a", { href: "/#/gates/" + enc(g.run_id) }, t("review_in_room"))))))))
        : h("p", { class: "muted" }, t("nobody_waiting")));
    const live = o.model_runs_live;
    const provenance = card([t("provenance_title"), " ", concept("provenance")],
      h("p", null, h("span", { class: "chips" }, chip("◇ " + tf("n_model_sim", { n: o.model_runs_simulated }), "sim"), chip("◆ " + tf("n_model_live", { n: live }), live ? "warn" : ""),
        o.provenance_undeclared ? chip("⚠ " + tf("n_undeclared", { n: o.provenance_undeclared }), "warn") : null)),
      h("p", { class: "muted small" }, t("provenance_text")));
    const verRows = o.verification.map((v) => h("tr", null,
      h("td", null, link(["story", v.run_id], h("span", { class: "mono" }, v.run_id)), h("br"), h("span", { class: "muted small" }, v.line_title)),
      h("td", null, statusChip(v.status)),
      h("td", null, h("span", { class: "chips" }, provenanceChips(v))),
      h("td", null, v.verify
        ? [h("span", { class: v.verify.ok ? "ok-text" : "error" }, v.verify.ok ? "✔ " + t("verify_ok") : "✖ " + t("verify_fail")), h("br"),
          h("span", { class: "mono small", title: v.verify.head || "" }, short(v.verify.head)), " · ", link(["audit", v.run_id], t("open_audit"))]
        : h("span", { class: "muted small" }, t("not_verified_here")))));
    const verification = card([t("verification_title"), " ", concept("audit")],
      h("p", { class: "muted small" }, tf("verified_newest", { n: o.verified_newest })),
      o.verification.length
        ? h("div", { class: "table-wrap" }, h("table", null,
          h("thead", null, h("tr", null, h("th", { scope: "col" }, t("run")), h("th", { scope: "col" }, t("status")), h("th", { scope: "col" }, t("provenance")), h("th", { scope: "col" }, t("audit")))),
          h("tbody", null, verRows)))
        : h("p", { class: "muted" }, t("no_runs")));
    return h("div", { class: "view-overview" },
      h("div", { class: "row spread" }, h("h1", null, t("overview_title")), h("span", { class: "muted small" }, t("updated"), " ", clock(o.now))),
      andonOn ? h("p", { class: "andon-banner", role: "alert" }, "⛔ ", h("strong", null, t("andon_global_on")), " — ", o.global_andon.reason) : null,
      kpis,
      h("div", { class: "grid-2" }, byStatus, waiting),
      provenance,
      verification);
  }

  // -------------------------------------------------------------- run story
  const STATE_ICON = { pending: "○", running: "▶", done: "✔", waiting: "⏸", approved: "✔", rejected: "✖", failed: "✖", stopped: "⛔" };
  const KIND_ICON = { agent: "🤖", inspector: "🔎", tool: "⚙", gate: "◆" };
  function stationNode(st, opts) {
    const effect = st.kind !== "gate" && st.side_effect !== "read" ? chip((st.side_effect === "external" ? "↗ " : "✎ ") + t("se_" + st.side_effect), "warn") : null;
    const rule = st.kind === "gate"
      ? h("p", { class: "small muted" }, st.on_reject && st.on_reject !== "end" ? tf("loop_back", { to: st.on_reject, n: st.max_retries === null ? "?" : st.max_retries }) : t("loop_end"))
      : null;
    const facts = [];
    if (st.attempts > 1) facts.push(tf(st.kind === "gate" ? "rounds_n" : "attempts_n", { n: st.attempts }));
    if (st.calls) facts.push(tf("calls_cost", { n: st.calls, tokens: compact(st.tokens), cost: money(st.cost_usd) }));
    const nodeTip = [known("tip_station_" + st.kind) ? tf("tip_station_" + st.kind, { id: st.id }) : "", packHint(opts && opts.line, st.id)].filter(Boolean).join(" ");
    const node = h("li", {
      class: "node node-" + st.kind + " state-" + st.state + (st.current ? " is-current" : ""),
      "aria-current": st.current ? "step" : null,
      tabindex: opts && opts.focusable === false ? null : 0,
      "aria-label": [st.id, t("k_" + st.kind), t("s_" + st.state)].join(", "),
    },
    h("div", { class: "node-head" }, h("span", { class: "node-kind", "aria-hidden": "true" }, KIND_ICON[st.kind] || "•"), h("strong", { class: "mono" }, st.id)),
    h("p", { class: "node-sub small" }, t("k_" + st.kind), st.kind !== "gate" && st.side_effect === "read" ? " · " + t("se_read") : ""),
    h("p", { class: "node-state" }, h("span", { class: "state-badge" }, (STATE_ICON[st.state] || "•") + " " + t("s_" + st.state))),
    effect,
    rule,
    facts.length ? h("p", { class: "small muted" }, facts.join(" · ")) : null);
    if (opts && opts.focusable === false) return node; // not reachable by keyboard: no tip
    return tip(node, nodeTip);
  }
  function packHint(lineKey, station) {
    const cards = state.useCases && state.useCases.data ? state.useCases.data.cards || [] : [];
    const card = cards.find((c) => (!lineKey || c.lines.includes(lineKey)) && c.hints && c.hints[station]);
    return card ? card.hints[station] : "";
  }
  function lineDiagram(story, opts) {
    return h("ol", { class: "flow" + (opts && opts.compact ? " flow-compact" : ""), "aria-label": t("diagram_label") },
      story.stations.map((st) => stationNode(st, Object.assign({}, opts, { line: story.run.line }))));
  }
  const TONE_ICON = { info: "•", ai: "🤖", human: "👤", ok: "✔", warn: "⚠", bad: "✖", system: "⚙" };
  function narrationList(items, opts) {
    return h("ol", { class: "narration" + (opts && opts.big ? " narration-big" : "") },
      items.map((n) => h("li", { class: "tone-" + n.tone },
        h("span", { class: "tone-icon", "aria-hidden": "true" }, TONE_ICON[n.tone] || "•"),
        h("span", { class: "nar-text" }, n.text),
        h("time", { class: "muted small", datetime: n.ts }, clock(n.ts) + " · #" + n.seq))));
  }
  function gateHistory(story) {
    const gates = story.gates.filter((g) => g.rounds.length);
    if (!gates.length) return h("p", { class: "muted" }, t("no_gate_yet"));
    return h("div", { class: "gate-history" }, gates.map((g) => h("div", { class: "gate-lane" },
      h("h3", { class: "mono" }, "◆ " + g.gate),
      h("ol", { class: "rounds" }, g.rounds.map((r, i) => {
        const word = r.decision ? t("d_" + r.decision) : t("d_waiting");
        const icon = { approve: "✔", reject: "✖", edit: "✎" }[r.decision] || "⏸";
        return h("li", { class: "round round-" + (r.decision || "waiting") },
          h("p", null, h("strong", null, icon + " " + tf("round_n", { n: i + 1 }) + ": " + word)),
          h("p", { class: "small" }, r.by ? t("by") + " " + r.by : t("waiting_validator"), r.decided_at ? " · " + clock(r.decided_at) : "",
            r.simulated ? [" ", tip(chip("🎭 " + t("sim_person_chip"), "demo"), t("sim_chip_t"))] : null),
          r.note ? h("p", { class: "small note-text" }, "“", r.note, "”") : null,
          r.refusals.length ? h("p", { class: "small warn-text" }, "⚠ " + tf("refused_here", { who: r.refusals.join(", ") })) : null);
      })))));
  }
  function costLine(run) {
    const budget = run.budget_usd;
    return h("div", { class: "cost" },
      tip(h("span", { class: "cost-label" }, t("cost"), ": ", h("strong", null, money(run.cost_usd)), " / ", budget ? money(budget) + " " + t("budget") : t("no_budget")), t("tip_cost")),
      budget ? (() => {
        const m = h("meter", { min: 0, max: budget, low: budget * 0.7, high: budget * 0.9, optimum: 0, "aria-label": t("cost") });
        m.value = Math.min(run.cost_usd, budget);
        return m;
      })() : null);
  }
  function currentFocus(story, coachData) {
    const st = story.stations.find((x) => x.current);
    const last = story.narration[story.narration.length - 1];
    let headline;
    if (story.run.status === "awaiting_gate" && st) headline = tf("now_waiting", { gate: st.id });
    else if (story.run.status === "running" && st) headline = tf("now_running", { station: st.id });
    else if (story.run.status === "stopped") headline = t("now_stopped");
    else headline = statusText(story.run.status);
    return h("section", { class: "card focus focus-" + (STATUS_KIND[story.run.status] || "info"), "aria-live": "off" },
      h("p", { class: "focus-label" }, t("now")),
      h("p", { class: "focus-headline" }, (STATUS_ICON[story.run.status] || "•") + " " + headline),
      story.waiting_since ? h("p", { class: "small" }, tf("waiting_since", { age: age((Date.now() - new Date(story.waiting_since).getTime()) / 1000) })) : null,
      coachData && coachData.reason
        ? [h("p", { class: "focus-last focus-reason" }, codeText(coachData.reason)),
          coachData.reason_raw ? h("details", { class: "small" }, h("summary", null, t("technical_detail")), h("code", null, coachData.reason_raw)) : null]
        : last ? h("p", { class: "focus-last" }, last.text) : null,
      story.run.andon ? h("p", { class: "andon-flag" }, "⛔ ", t("andon_on"), ": ", story.run.andon.reason, " (", story.run.andon.automatic ? t("automatic") : t("by") + " " + story.run.andon.by, ")") : null);
  }

  async function pickRunView(viewName, titleKey) {
    const runs = await runList();
    return h("div", null, h("h1", null, t(titleKey)),
      runs.length ? card(null, runPicker("pick-" + viewName, runs, "", (id) => { if (id) location.hash = route(viewName, id); }),
        h("ul", { class: "run-links" }, runs.slice(0, 12).map((r) => h("li", null, link([viewName, r.id], h("span", { class: "mono" }, r.id)), " ", statusChip(r.status), " ", h("span", { class: "muted small" }, r.line_title, " · ", when(r.started_at))))))
        : h("p", { class: "muted" }, t("no_runs")));
  }

  async function renderStory(args, quiet) {
    const runId = args[0];
    if (!runId) return pickRunView("story", "story_title");
    const picked = chosenScenario();
    const [story, coachData, scen, cases] = await Promise.all([
      api("GET", "/visual/runs/" + enc(runId) + "/story?lang=" + state.lang),
      api("GET", "/visual/runs/" + enc(runId) + "/coach?lang=" + state.lang),
      picked || (state.demo && pickedScenario() === null) ? scenariosFor(runId) : null,
      useCases().catch(() => null),
    ]);
    const chosen = chosenScenario(scen);
    const scenario = scen ? scen.items.find((x) => x.id === chosen) || null : null;
    const version = [story.version, coachData.version, scenario ? JSON.stringify(scenario.steps.map((x) => x.done)) : ""].join("|");
    if (quiet && version === state.lastVersion) return null; // nothing new: keep the page still
    const fresh = story.narration.slice(state.lastNarration);
    if (state.lastVersion && fresh.length) announce(fresh[fresh.length - 1].text);
    state.lastVersion = version;
    state.lastNarration = story.narration.length;
    const lineCase = cases ? cases.cards.find((c) => c.lines.includes(story.run.line)) : null;
    const run = story.run;
    const header = h("section", { class: "card" },
      h("div", { class: "row spread" }, h("h1", { class: "mono break" }, run.id), statusChip(run.status)),
      h("p", { class: "muted" }, run.line_title, " · ", t("started_by"), " ", run.triggered_by, " · ", when(run.started_at)),
      h("div", { class: "chips" }, provenanceChips(run), run.live ? chip("● " + t("live"), "info") : chip(t("history"), "warn")),
      costLine(run),
      h("p", { class: "links small" },
        link(["audit", run.id], t("open_audit")), " · ", link(["costs", run.id], t("open_costs")), " · ", link(["compare", run.id], t("compare_with")), " · ",
        h("a", { href: "/api/v1/visual/runs/" + enc(run.id) + "/report?lang=" + state.lang, download: "magister-run-" + run.id + ".html" }, "⤓ " + t("download_report")),
        run.pending_gate ? [" · ", h("a", { href: "/#/gates/" + enc(run.id) }, t("review_in_room"))] : null));
    const diagram = card(t("the_line"),
      story.stations_from === "audit" ? h("p", { class: "note small" }, t("from_audit")) : null,
      lineDiagram(story),
      h("p", { class: "legend small muted" }, t("legend")),
      h("p", { class: "concepts-row small" }, t("explain"), " ", ["gate", "agent", "tool", "inspector", "side_effect", "rework"].map((k) => concept(k, t("c_" + k)))));
    const presenterItems = story.narration.slice(-6);
    const narration = card(t("narration_title"),
      story.payloads_visible ? null : h("p", { class: "note small" }, t("payloads_withheld")),
      story.narration.length ? narrationList(state.presenter ? presenterItems : story.narration, { big: state.presenter }) : h("p", { class: "muted" }, t("no_events")));
    const gates = card(t("gate_history"), gateHistory(story));
    return h("div", { class: "view-story" },
      state.presenter ? null : h("p", null, link(["story"], "← " + t("all_runs"))),
      state.presenter ? h("h1", { class: "presenter-title" }, run.line_title, h("span", { class: "mono muted" }, " · " + run.id)) : header,
      currentFocus(story, coachData),
      coachPanel(coachData, scenario, state.presenter),
      !state.presenter && lineCase ? useCaseCard(lineCase, { collapsed: true }) : null,
      diagram,
      h("div", { class: state.presenter ? "grid-2 presenter-grid" : "" }, narration, gates));
  }

  // ---------------------------------------------------------------- audit log
  const AUDIT_FILTERS = [["", "f_all"], ["gate.", "f_gates"], ["andon.,run.halted", "f_andon"], ["llm.", "f_models"], ["station.", "f_stations"], ["artifact.", "f_artifacts"], ["gate.decision_denied,andon.denied,run.start_denied", "f_refusals"], ["run.", "f_run"]];
  function payloadList(data) {
    const list = h("dl", { class: "kv" });
    for (const [key, value] of Object.entries(data || {})) {
      let text;
      if (typeof value === "string") text = value;
      else if (value === null || typeof value !== "object") text = String(value);
      else text = JSON.stringify(value);
      if (text.length > 600) text = text.slice(0, 600) + "…";
      list.append(h("dt", null, key), h("dd", { class: /sha256|hash/.test(key) ? "mono hash" : "" }, text || "–"));
    }
    return list;
  }
  async function renderAudit(args, quiet) {
    const runId = args[0];
    if (!runId) return pickRunView("audit", "audit_title");
    if (state.audit.run !== runId) state.audit = { run: runId, types: "", offset: 0 };
    const q = "?offset=" + state.audit.offset + "&limit=100&types=" + enc(state.audit.types) + "&lang=" + state.lang;
    const a = await api("GET", "/visual/runs/" + enc(runId) + "/audit" + q);
    const version = [a.verify.records, a.verify.head, a.verify.ok, a.total, a.offset, state.audit.types, state.lang].join("|");
    if (quiet && version === state.lastVersion) return null;
    state.lastVersion = version;
    const v = a.verify;
    const verify = h("section", { class: "card verify-card verify-" + (v.ok ? "ok" : "bad") },
      h("h2", null, t("verify_title")),
      a.demo ? h("p", { class: "chips" }, demoChip(a), " ", t("demo_run_t")) : null,
      h("p", { class: v.ok ? "ok-text big-verdict" : "error big-verdict" }, v.ok ? "✔ " + t("verify_ok") : "✖ " + t("verify_fail")),
      v.error ? alertBox(v.error) : null,
      h("dl", { class: "kv" },
        h("dt", null, t("records")), h("dd", null, String(v.records)),
        h("dt", null, t("head")), h("dd", { class: "mono hash" }, v.head || "–"),
        h("dt", null, t("sealed_q")), h("dd", null, v.sealed ? t("sealed") : t("open_chain")),
        h("dt", null, t("anchor_q")), h("dd", null, v.anchored ? t("anchored") : t("not_anchored"))));
    const select = h("select", { id: "audit-filter", on: { change: () => {
      state.audit.types = select.value;
      state.audit.offset = 0;
      render();
    } } }, AUDIT_FILTERS.map(([value, key]) => h("option", { value, selected: value === state.audit.types }, t(key))));
    const move = (offset) => () => {
      state.audit.offset = Math.max(0, offset);
      render();
    };
    const first = a.total ? a.offset + 1 : 0;
    const controls = h("div", { class: "row spread" },
      h("span", { class: "row" }, h("label", { for: "audit-filter" }, t("show")), select),
      h("span", { class: "muted small" }, first + "–" + (a.offset + a.entries.length) + " / " + a.total),
      h("span", { class: "row" },
        h("button", { type: "button", disabled: a.offset === 0, on: { click: move(a.offset - 100) } }, "‹ " + t("previous")),
        h("button", { type: "button", disabled: a.next_offset === null, on: { click: move(a.next_offset || 0) } }, t("next") + " ›")));
    const chain = h("ol", { class: "chain" }, a.entries.map((e) => h("li", { class: "chain-rec" },
      h("div", { class: "row spread" }, h("span", { class: "mono" }, "#" + e.seq + " " + e.type), h("time", { datetime: e.ts, class: "muted small" }, when(e.ts))),
      h("p", null, e.text),
      h("p", { class: "small muted" }, t("by"), " ", h("strong", null, e.actor), e.simulated ? " · " + t("simulated") : ""),
      h("p", { class: "small mono chain-link", title: e.prev_hash + " → " + e.hash }, short(e.prev_hash), " → ", h("strong", null, short(e.hash))),
      a.payloads_visible && e.data ? h("details", null, h("summary", null, t("payload")), payloadList(e.data)) : null)));
    return h("div", { class: "view-audit" },
      h("p", null, link(["story", runId], "← " + t("back_story"))),
      h("h1", null, t("audit_title"), " ", h("span", { class: "mono muted" }, runId)),
      verify,
      card(t("chain_title"),
        a.payloads_visible ? null : h("p", { class: "note small" }, t("payloads_withheld")),
        controls,
        a.entries.length ? chain : h("p", { class: "muted" }, t("no_events"))));
  }

  // -------------------------------------------------------------------- costs
  /** Cumulative spend (step line) against the budget, one axis in USD, x = model call order. */
  function burnChart(points, budget) {
    const W = 640, H = 220, L = 56, R = 16, T = 14, B = 30;
    const top = Math.max(budget || 0, points.length ? points[points.length - 1].cost_usd : 0) * 1.1 || 0.01;
    const x = (i) => L + (points.length <= 1 ? 0 : (i / (points.length - 1)) * (W - L - R));
    const y = (v) => T + (1 - v / top) * (H - T - B);
    const ticks = [0, top / 2, top].map((v) => s("g", null,
      s("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: "grid" }),
      s("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" }, money(v))));
    let d = "";
    points.forEach((p, i) => {
      const prev = i ? points[i - 1].cost_usd : 0;
      d += (i ? " L" : "M") + x(i) + " " + y(prev) + " L" + x(i) + " " + y(p.cost_usd);
    });
    const svg = s("svg", { viewBox: "0 0 " + W + " " + H, class: "chart", role: "img", "aria-label": t("burn_label") },
      ticks,
      s("line", { x1: L, x2: W - R, y1: H - B, y2: H - B, class: "axis" }),
      budget ? s("g", null, s("line", { x1: L, x2: W - R, y1: y(budget), y2: y(budget), class: "budget-line" }),
        s("text", { x: W - R, y: y(budget) - 6, "text-anchor": "end", class: "tick label-strong" }, t("budget") + " " + money(budget))) : null,
      d ? s("path", { d, class: "burn" }) : null,
      points.map((p, i) => s("circle", { cx: x(i), cy: y(p.cost_usd), r: 4, class: "burn-dot", tabindex: 0, role: "img", "aria-label": "#" + p.seq + " " + money(p.cost_usd) },
        s("title", null, "#" + p.seq + " · " + clock(p.ts) + " · " + money(p.cost_usd)))),
      points.length ? s("text", { x: x(points.length - 1), y: y(points[points.length - 1].cost_usd) - 10, "text-anchor": "end", class: "tick label-strong" }, money(points[points.length - 1].cost_usd)) : null,
      s("text", { x: L, y: H - 8, class: "tick" }, t("first_call")),
      s("text", { x: W - R, y: H - 8, "text-anchor": "end", class: "tick" }, t("last_call")));
    return h("figure", { class: "chart-wrap" }, svg,
      h("details", null, h("summary", null, t("as_table")), h("table", null,
        h("thead", null, h("tr", null, h("th", { scope: "col" }, "#"), h("th", { scope: "col" }, t("time")), h("th", { scope: "col" }, t("cumulative")))),
        h("tbody", null, points.map((p) => h("tr", null, h("td", { class: "num" }, String(p.seq)), h("td", null, clock(p.ts)), h("td", { class: "num" }, money(p.cost_usd))))))));
  }
  async function renderCosts(args, quiet) {
    const runId = args[0] || "";
    const c = await api("GET", "/visual/costs" + (runId ? "?run=" + enc(runId) : ""));
    const version = JSON.stringify([c.total_usd, c.runs.length, c.burn.length, runId, state.lang]);
    if (quiet && version === state.lastVersion) return null;
    state.lastVersion = version;
    const runs = c.runs;
    const pick = runPicker("costs-run", runs.map((r) => ({ id: r.run_id, status: r.status })), runId, (id) => { location.hash = id ? route("costs", id) : "#/costs"; }, "scope");
    pick.querySelector("option").textContent = t("all_runs_scope");
    const rows = (items) => items.map((i) => ({ label: i.key, value: i.cost_usd, display: money(i.cost_usd) + " · " + tf("n_calls", { n: i.calls }) }));
    const runRows = runs.map((r) => h("tr", null,
      h("td", null, link(["costs", r.run_id], h("span", { class: "mono" }, r.run_id)), h("br"), h("span", { class: "muted small" }, r.line_title)),
      h("td", null, statusChip(r.status), " ", demoChip(r), " ", simChip(r), " ", r.model_simulated ? chip("◇ " + t("model_sim"), "sim") : chip("◆ " + t("model_live"), "warn")),
      h("td", { class: "num" }, money(r.cost_usd)),
      h("td", { class: "num" }, r.budget_usd ? money(r.budget_usd) + " (" + Math.round((r.cost_usd / r.budget_usd) * 100) + "%)" : "–"),
      c.finops ? [h("td", { class: "num" }, r.first_pass_rate === null ? "–" : Math.round(r.first_pass_rate * 100) + "%"),
        h("td", { class: "num" }, r.rework_usd === null ? "–" : money(r.rework_usd)),
        h("td", null, r.reconciles === null ? "–" : r.reconciles ? "✔" : "✖ " + t("not_reconciled"))] : null));
    const burnTitle = c.burn_run ? tf("burn_title", { run: c.burn_run }) : t("burn_none");
    return h("div", { class: "view-costs" },
      h("h1", null, t("costs_title")),
      card(null, h("div", { class: "row spread" }, pick, h("p", { class: "tile-inline" }, t("total"), " ", h("strong", null, money(runId ? (runs.find((r) => r.run_id === runId) || {}).cost_usd : c.total_usd))))),
      c.finops ? null : h("p", { class: "note small" }, t("finops_pending")),
      h("div", { class: "grid-2" },
        card(t("by_station"), c.stations.length ? barList(rows(c.stations), { label: t("by_station") }) : h("p", { class: "muted" }, t("no_costs"))),
        card(t("by_model"), c.models.length ? barList(rows(c.models), { label: t("by_model") }) : h("p", { class: "muted" }, t("no_costs")))),
      card(burnTitle, c.burn.length ? burnChart(c.burn, c.burn_budget_usd) : h("p", { class: "muted" }, t("no_costs")),
        c.burn_run && !runId ? h("p", { class: "small" }, link(["costs", c.burn_run], t("this_run_only"))) : null),
      card(t("per_run"), runs.length ? h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", { scope: "col" }, t("run")), h("th", { scope: "col" }, t("status")), h("th", { scope: "col" }, t("cost")), h("th", { scope: "col" }, t("budget")),
          c.finops ? [h("th", { scope: "col" }, t("first_pass")), h("th", { scope: "col" }, t("rework")), h("th", { scope: "col" }, t("reconciles"))] : null)),
        h("tbody", null, runRows))) : h("p", { class: "muted" }, t("no_runs"))));
  }

  // ------------------------------------------------------------------ compare
  function compareBars(a, b) {
    const ids = [];
    for (const st of a.stations.concat(b.stations)) if (!ids.includes(st.id)) ids.push(st.id);
    const cost = (story, id) => (story.stations.find((x) => x.id === id) || { cost_usd: 0 }).cost_usd;
    const max = Math.max(...ids.map((id) => Math.max(cost(a, id), cost(b, id))), 0) || 1;
    const rows = ids.filter((id) => cost(a, id) || cost(b, id));
    if (!rows.length) return h("p", { class: "muted" }, t("no_costs"));
    return h("div", null,
      h("p", { class: "legend-row small" }, h("span", { class: "key series-1", "aria-hidden": "true" }), " A · " + a.run.id + "   ", h("span", { class: "key series-2", "aria-hidden": "true" }), " B · " + b.run.id),
      h("ul", { class: "bars bars-paired" }, rows.map((id) => h("li", { class: "bar-pair" },
        h("span", { class: "bar-label mono" }, id),
        ["a", "b"].map((side) => {
          const v = cost(side === "a" ? a : b, id);
          return h("span", { class: "bar-line", tabindex: 0, title: side.toUpperCase() + " · " + id + ": " + money(v) },
            h("span", { class: "bar-tag" }, side.toUpperCase()),
            h("span", { class: "bar-track", "aria-hidden": "true" }, h("span", { class: "bar-fill series-" + (side === "a" ? 1 : 2), style: { width: (v > 0 ? Math.max(2, (v / max) * 100) : 0) + "%" } })),
            h("span", { class: "bar-value" }, money(v)));
        })))));
  }
  async function renderCompare(args, quiet) {
    const runs = await runList();
    let [a, b] = args;
    if (a && !b) {
      const base = runs.find((r) => r.id === a);
      const other = runs.find((r) => r.id !== a && base && r.line === base.line);
      if (other) b = other.id;
    }
    if (!a || !b) {
      const pickA = runPicker("cmp-a", runs, a || "", (id) => { location.hash = route("compare", id, b || ""); }, "run_a");
      const pickB = runPicker("cmp-b", runs, b || "", (id) => { if (a) location.hash = route("compare", a, id); }, "run_b");
      return h("div", null, h("h1", null, t("compare_title")), card(null, h("p", { class: "muted" }, t("compare_intro")), h("div", { class: "row" }, pickA, pickB)));
    }
    const c = await api("GET", "/visual/compare?a=" + enc(a) + "&b=" + enc(b) + "&lang=" + state.lang);
    const version = [c.a.version, c.b.version].join("|");
    if (quiet && version === state.lastVersion) return null;
    state.lastVersion = version;
    const d = c.divergence;
    const stepText = (st) => {
      if (!st) return t("step_none");
      const [id, what] = st.split(":");
      return id === "andon" ? t("step_andon") : tf("step_" + (what || "ok"), { id });
    };
    const STOPPER_ICON = { gate: "◆", check: "⚙", agent: "🤖", andon: "⛔", integrity: "🔒", other: "•" };
    const stopper = (kind, text) => (kind
      ? [" ", chip(STOPPER_ICON[kind] + " " + t("stopper_" + kind), kind === "gate" || kind === "check" ? "info" : "warn"), " ", h("span", { class: "small" }, text || "")]
      : null);
    const summary = card(t("divergence_title"),
      c.same_line ? null : h("p", { class: "note small" }, t("different_lines")),
      d.step === null ? h("p", { class: "ok-text" }, "= " + t("same_path"))
        : h("p", { class: "big-text" }, tf("diverge_at", { n: d.step + 1 }), " ", h("strong", null, "A: ", stepText(d.a_step)), " · ", h("strong", null, "B: ", stepText(d.b_step))),
      h("dl", { class: "kv" },
        h("dt", null, "A"), h("dd", null, statusChip(d.a_outcome), stopper(d.a_stopped_kind, d.a_stopped_by)),
        h("dt", null, "B"), h("dd", null, statusChip(d.b_outcome), stopper(d.b_stopped_kind, d.b_stopped_by))));
    const lane = (label, story) => h("section", { class: "card lane" },
      h("h2", null, label + " · ", link(["story", story.run.id], h("span", { class: "mono" }, story.run.id))),
      h("p", { class: "muted small" }, t("started_by"), " ", story.run.triggered_by, " · ", money(story.run.cost_usd)),
      h("div", { class: "chips" }, provenanceChips(story.run)),
      lineDiagram(story, { compact: true, focusable: false }),
      h("h3", null, t("gate_history")), gateHistory(story),
      h("details", null, h("summary", null, t("narration_title")), narrationList(story.narration)));
    return h("div", { class: "view-compare" },
      h("h1", null, t("compare_title")),
      card(null, h("div", { class: "row" },
        runPicker("cmp-a", runs, a, (id) => { if (id) location.hash = route("compare", id, b); }, "run_a"),
        runPicker("cmp-b", runs, b, (id) => { if (id) location.hash = route("compare", a, id); }, "run_b"))),
      summary,
      h("div", { class: "grid-2 lanes" }, lane("A", c.a), lane("B", c.b)),
      card(t("cost_per_station"), compareBars(c.a, c.b)));
  }

  // ------------------------------------------------------------- guided demo
  // Concepts the page explains in plain words; each links to its doc.
  const DOCS = "https://github.com/ViciusLio/Magister/blob/main/docs/";
  const CONCEPT_DOCS = {
    gate: "concepts.md#gate", agent: "concepts.md#station", tool: "concepts.md#station", inspector: "concepts.md#station",
    side_effect: "guarantees.md#enforced-today", sod: "guarantees.md#enforced-today", andon: "concepts.md#andon", budget: "models.md",
    audit: "audit.md#how-it-is-built", provenance: "audit.md#provenance-simulated-model-and-people", rework: "concepts.md#gate",
    roles: "concepts.md#the-three-human-roles", personas: "demo.md",
  };
  const CONCEPTS = Object.keys(CONCEPT_DOCS);
  let conceptSeq = 0;
  /** A "?" that opens a short plain-language explanation and a link to the doc. */
  function concept(key, label) {
    if (!CONCEPT_DOCS[key]) return null;
    const id = "concept-" + ++conceptSeq;
    return h("details", { class: "concept" },
      h("summary", { "aria-label": t("what_is") + " " + t("c_" + key) + "?", title: t("c_" + key) }, label || "?"),
      h("span", { class: "concept-pop", id, role: "note" },
        h("strong", null, t("c_" + key)), ": ", t("c_" + key + "_t"), " ",
        h("a", { href: DOCS + CONCEPT_DOCS[key] }, t("read_more"))));
  }
  /** Text with `code` spans, inserted as text. */
  function codeText(text) {
    return String(text).split("`").map((part, i) => (i % 2 ? h("code", null, part) : part));
  }
  const COACH_ICON = { now: "▶", next: "➜", tip: "💡", why: "ℹ", warn: "⚠", pack: "📘" };
  function coachPanel(c, scenario, big) {
    return h("section", { class: "card coach" + (big ? " coach-big" : ""), "aria-labelledby": "coach-title" },
      h("h2", { id: "coach-title" }, "🧭 " + t("coach_title")),
      h("ul", { class: "coach-list" }, c.items.filter((i) => !big || i.kind === "now" || i.kind === "next" || i.kind === "warn").map((i) => h("li", { class: "coach-" + i.kind },
        h("span", { class: "coach-icon", "aria-hidden": "true" }, COACH_ICON[i.kind] || "•"),
        h("span", { class: "coach-kind" }, t("ck_" + i.kind)),
        h("span", { class: "coach-text" }, codeText(i.text)),
        i.concept ? concept(i.concept) : null))),
      scenario ? scenarioChecklist(scenario, { compact: true }) : null);
  }
  function scenarioChecklist(sc, opts) {
    const done = sc.steps.filter((x) => x.done).length;
    return h("div", { class: "scenario" + (opts && opts.compact ? " scenario-compact" : "") },
      h("h3", null, tf("scenario_named", { title: sc.title }), " ", h("span", { class: "muted small" }, tf("steps_done", { n: done, total: sc.steps.length }))),
      h("ol", { class: "checklist" }, sc.steps.map((st) => {
        if (st.auto) {
          return h("li", { class: st.done ? "is-done" : "" },
            h("span", { class: "check", "aria-hidden": "true" }, st.done ? "✔" : "○"),
            h("span", { class: "sr-only" }, st.done ? t("step_is_done") : t("step_is_open")), " ", codeText(st.text));
        }
        const key = "magister.check." + sc.id + "." + st.id;
        const box = h("input", { type: "checkbox", id: "chk-" + st.id, checked: load(key) === "1", on: { change: () => save(key, box.checked ? "1" : "0") } });
        return h("li", { class: "manual" }, box, " ", h("label", { for: "chk-" + st.id }, codeText(st.text)), st.hint ? h("span", { class: "muted small" }, " · " + st.hint) : null);
      })),
      sc.done ? h("p", { class: "ok-text" }, "✔ " + t("scenario_done")) : null);
  }
  async function useCases() {
    if (!state.useCases || state.useCases.lang !== state.lang) {
      state.useCases = { lang: state.lang, data: await api("GET", "/visual/usecases?lang=" + state.lang) };
    }
    return state.useCases.data;
  }
  function useCaseCard(c, opts) {
    const rows = [["uc_problem", c.problem], ["uc_agents", c.agents], ["uc_humans", c.humans], ["uc_simulated", c.simulated], ["uc_watch", c.watch]];
    const body = [
      h("dl", { class: "uc" }, rows.map(([k, v]) => [h("dt", null, t(k), k === "uc_simulated" ? concept("provenance") : k === "uc_humans" ? concept("gate") : null), h("dd", null, codeText(v))])),
      h("p", { class: "small" },
        c.hosted.length ? [t("uc_hosted"), " ", c.hosted.map((k, i) => [i ? ", " : "", h("code", null, k)]), " · ", h("a", { href: "/" }, t("uc_start"))]
          : c.demo ? [t("uc_cli"), " ", h("code", null, c.demo)] : t("uc_not_here"),
        " · ", h("a", { href: c.docs_url }, t("read_more"))),
    ];
    if (opts && opts.collapsed) {
      return h("details", { class: "card uc-card" }, h("summary", null, h("strong", null, "📘 " + t("uc_for_line") + ": "), c.title), body);
    }
    return h("section", { class: "card uc-card" }, h("h3", null, "📘 " + c.title), body);
  }
  async function scenariosFor(runId) {
    return api("GET", "/visual/scenarios?lang=" + state.lang + (runId ? "&run=" + enc(runId) : ""));
  }
  function pickedScenario() {
    try {
      return window.sessionStorage.getItem("magister.scenario");
    } catch (_) {
      return null;
    }
  }
  function chosenScenario(scen) {
    const id = pickedScenario();
    if (id === null && scen && scen.suggested) return scen.suggested; // never picked: the suggestion
    return id && /^[a-z]+$/.test(id) ? id : "";
  }

  async function renderGuide(args, quiet) {
    const runId = args[0] || "";
    const [cases, scen, runs] = await Promise.all([useCases(), scenariosFor(runId), runList()]);
    const demo = state.demo ? await api("GET", "/visual/demo/personas").catch(() => null) : null;
    const chosen = chosenScenario(scen);
    const version = JSON.stringify([scen, chosen, !!demo, demo && demo.personas.length, state.lang, runs.length]);
    if (quiet && version === state.lastVersion) return null;
    state.lastVersion = version;
    const runForList = scen.run_id;
    const menu = h("ul", { class: "scenario-menu" }, scen.items.map((sc) => h("li", null,
      h("button", { type: "button", class: "scenario-pick" + (sc.id === chosen ? " is-chosen" : ""), "aria-pressed": sc.id === chosen ? "true" : "false",
        on: { click: () => { try { window.sessionStorage.setItem("magister.scenario", sc.id === chosen ? "" : sc.id); } catch (_) { /* not kept */ } state.lastVersion = ""; render(); } } },
      h("strong", null, (sc.done ? "✔ " : "") + sc.title), h("span", { class: "small" }, sc.about)))));
    const current = scen.items.find((x) => x.id === chosen);
    const picker = runs.length ? runPicker("guide-run", runs, runForList || "", (id) => { location.hash = id ? route("guide", id) : "#/guide"; }, "scenario_run") : null;
    const step1 = card("1 · " + t("guide_step1"),
      h("p", { class: "muted" }, t("guide_step1_text")),
      menu,
      current ? h("div", { class: "scenario-box" },
        picker,
        runForList ? h("p", { class: "small" }, t("checklist_for"), " ", link(["story", runForList], h("span", { class: "mono" }, runForList)), " · ", link(["story", runForList], t("watch_live"))) : h("p", { class: "muted small" }, t("scenario_no_run")),
        scenarioChecklist(current)) : h("p", { class: "muted small" }, t("scenario_choose")));
    const step2 = h("section", { class: "guide-cases" }, h("h2", null, "2 · " + t("guide_step2")),
      h("p", { class: "muted" }, t("guide_step2_text")),
      cases.cards.length ? h("div", { class: "grid-2" }, cases.cards.map((c) => useCaseCard(c))) : h("p", { class: "muted" }, t("uc_none")),
      cases.lines_without_card.length ? h("p", { class: "muted small" }, t("uc_without"), " ", cases.lines_without_card.join(", ")) : null);
    const step3 = card("3 · " + t("guide_step3"), personasBlock(demo));
    const step4 = card("4 · " + t("guide_step4"),
      h("dl", { class: "glossary" }, CONCEPTS.map((k) => [h("dt", null, t("c_" + k)), h("dd", null, t("c_" + k + "_t"), " ", h("a", { href: DOCS + CONCEPT_DOCS[k] }, t("read_more")))])));
    return h("div", { class: "view-guide" },
      h("h1", null, "🧭 " + t("guide_title")),
      h("p", { class: "lead" }, t("guide_intro")),
      h("ol", { class: "how small" }, ["how_1", "how_2", "how_3", "how_4"].map((k) => h("li", null, t(k)))),
      step1, step2, step3, step4);
  }
  const PERMS = ["decide_gate", "pull_andon", "release_andon", "start_live_run", "edit_line"];
  function personasBlock(demo) {
    if (!state.demo) return [h("p", { class: "muted" }, t("personas_off")), h("pre", { class: "cmd" }, "magister serve --demo --config demo-data\\config\\server.yaml --db demo-data\\magister.db")];
    if (!demo) return h("p", { class: "muted" }, t("personas_hidden"));
    const origin = "http://localhost:" + (demo.port || location.port || "8000");
    return [
      h("p", null, tf("personas_intro", { url: origin })),
      h("p", { class: "muted small" }, t("personas_origins")),
      demo.tokens_shown ? h("p", { class: "warn-text small" }, "⚠ " + t("personas_tokens_note")) : h("p", { class: "muted small" }, t("personas_no_tokens"), " ", h("code", null, "python deploy\\magister_demo.py tokens")),
      h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", { scope: "col" }, t("person")), h("th", { scope: "col" }, t("role_col")), h("th", { scope: "col" }, t("p_can")), demo.tokens_shown ? h("th", { scope: "col" }, t("token")) : null)),
        h("tbody", null, demo.personas.map((p) => h("tr", { class: state.me && state.me.principal.id === p.id ? "is-me" : "" },
          h("td", null, h("strong", null, p.id), state.me && state.me.principal.id === p.id ? h("span", { class: "muted small" }, " (" + t("you") + ")") : null),
          h("td", null, t("role_" + p.role), " ", concept("roles")),
          h("td", { class: "small" }, PERMS.filter((x) => p.can.includes(x)).map((x) => t("perm_" + x)).join(" · ") || "–"),
          demo.tokens_shown ? h("td", null, p.token ? tokenField(p) : "–") : null))))),
    ];
  }
  function tokenField(p) {
    const input = h("input", { type: "password", id: "tok-" + p.id, value: p.token, "aria-label": tf("token_of", { who: p.id }) });
    input.readOnly = true;
    const show = h("button", { type: "button", class: "ghost small-btn", "aria-pressed": "false", on: { click: () => {
      const on = input.type === "password";
      input.type = on ? "text" : "password";
      show.setAttribute("aria-pressed", on ? "true" : "false");
    } } }, t("show"));
    const copy = h("button", { type: "button", class: "ghost small-btn", on: { click: async () => {
      try {
        await navigator.clipboard.writeText(p.token);
        announce(tf("copied", { who: p.id }));
        copy.textContent = "✔ " + t("copy");
      } catch (_) {
        input.type = "text";
        input.select();
      }
    } } }, t("copy"));
    return h("span", { class: "token-field" }, input, show, copy);
  }
  async function loadDemoStatus() {
    try {
      const res = await fetch("/api/v1/visual/demo", { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store", redirect: "error" });
      const data = res.ok ? await res.json() : null;
      state.demo = !!(data && data.demo === true);
    } catch (_) {
      state.demo = false;
    }
    const banner = $("demo-banner");
    banner.hidden = !state.demo;
    banner.replaceChildren(h("strong", null, "⚠ " + t("demo_banner")), " ", t("demo_banner_text"));
  }

  // --------------------------------------------------------------------- boot
  function applyTheme(theme) {
    if (theme === "dark" || theme === "light") document.documentElement.dataset.theme = theme;
    else delete document.documentElement.dataset.theme;
  }
  function currentTheme() {
    const set = document.documentElement.dataset.theme;
    if (set) return set;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  function setPresenter(on) {
    state.presenter = !!on;
    document.body.classList.toggle("presenter", state.presenter);
    $("presenter").setAttribute("aria-pressed", state.presenter ? "true" : "false");
    save("magister.presenter", state.presenter ? "1" : "0");
    state.lastVersion = "";
    if (state.me) render();
  }

  async function boot() {
    state.lang = pickLang();
    applyTheme(load("magister.theme"));
    applyStatic();
    state.presenter = load("magister.presenter") === "1";
    document.body.classList.toggle("presenter", state.presenter);
    $("presenter").setAttribute("aria-pressed", state.presenter ? "true" : "false");
    $("lang").addEventListener("change", (ev) => {
      state.lang = Object.prototype.hasOwnProperty.call(I18N, ev.target.value) ? ev.target.value : "en";
      save("magister.lang", state.lang);
      applyStatic();
      renderChrome();
      loadDemoStatus();
      state.lastVersion = "";
      if (state.me) render();
      else renderLogin("");
    });
    $("theme").addEventListener("click", () => {
      const next = currentTheme() === "dark" ? "light" : "dark";
      applyTheme(next);
      save("magister.theme", next);
    });
    $("presenter").addEventListener("click", () => setPresenter(!state.presenter));
    document.addEventListener("keydown", (ev) => {
      const tag = document.activeElement ? document.activeElement.tagName : "";
      if (ev.altKey || ev.ctrlKey || ev.metaKey || /^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
      if (ev.key === "p" || ev.key === "P") setPresenter(!state.presenter);
      else if (ev.key === "Escape" && state.presenter) setPresenter(false);
    });
    window.addEventListener("hashchange", () => render());
    await loadDemoStatus();
    try {
      const me = await api("GET", "/session");
      state.me = me;
      state.csrf = me.csrf_token;
      renderChrome();
      render();
    } catch (_) {
      renderChrome();
      renderLogin("");
    }
    setInterval(tick, 500);
  }

  boot();
})();

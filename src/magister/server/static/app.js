/* Magister Control Room: one page, vanilla JS, no build step.
 *
 * Safety rules for this file (enforced by tests/server/test_frontend.py):
 * - every value that comes from the server is inserted as text (textContent, text nodes,
 *   setAttribute on a fixed allow-list), never parsed as HTML;
 * - no innerHTML, outerHTML, insertAdjacentHTML, document.write, eval or Function;
 * - the server decides every permission: hidden buttons are only a convenience.
 */
"use strict";

(() => {
  const I18N = window.MAGISTER_I18N;
  const POLL_MS = 5000;
  const state = {
    me: null,
    csrf: null,
    lang: "en",
    lines: null,
    seq: 0,
    view: "",
    busy: false,
    polling: false,
    timeline: { run: "", offset: 0, types: "" },
  };
  const TIMELINE_PAGE = 200;
  const TIMELINE_FILTERS = [
    ["", "filter_all"],
    ["gate.", "filter_gates"],
    ["andon.,run.halted", "filter_andon"],
    ["gate.decision_denied,andon.denied", "filter_denials"],
    ["llm.", "filter_models"],
  ];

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
    const saved = load("magister.lang");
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
  function applyStatic() {
    document.documentElement.lang = state.lang;
    document.title = "Magister " + t("app_sub");
    for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);
    for (const el of document.querySelectorAll("[data-i18n-label]")) el.setAttribute("aria-label", t(el.dataset.i18nLabel));
    $("lang").value = state.lang;
  }

  // ---------------------------------------------------------------------- DOM
  const $ = (id) => document.getElementById(id);
  const PROPS = new Set(["value", "checked", "disabled", "hidden", "required", "selected", "open", "rows", "maxLength", "readOnly", "spellcheck", "multiple", "accept"]);
  const ATTRS = new Set(["id", "href", "type", "for", "name", "role", "title", "lang", "min", "max", "step", "low", "high", "optimum",
    "inputmode", "autocomplete", "placeholder", "tabindex", "aria-label", "aria-live", "aria-current", "aria-describedby",
    "aria-labelledby", "aria-invalid", "aria-expanded", "aria-controls", "aria-hidden", "colspan", "scope", "datetime", "translate"]);

  /** Build an element. Strings always become text nodes; unknown attributes are refused. */
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === "class") el.className = value;
        else if (key === "text") el.textContent = String(value);
        else if (key === "on") for (const [ev, fn] of Object.entries(value)) el.addEventListener(ev, fn);
        else if (key === "data") for (const [k, v] of Object.entries(value)) el.dataset[k] = String(v);
        else if (PROPS.has(key)) el[key] = value;
        else if (ATTRS.has(key)) {
          // Internal routes, and the guided demo page (where the demo people are listed).
          if (key === "href" && !String(value).startsWith("#/") && value !== "/visual#/guide") throw new Error("only internal links");
          el.setAttribute(key, value === true ? "" : String(value));
        } else throw new Error("refused attribute " + key);
      }
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }
  const enc = encodeURIComponent;
  const link = (path, ...children) => h("a", { href: "#/" + path.map(enc).join("/") }, ...children);
  const money = (n) => (typeof n === "number" && isFinite(n) ? "$" + n.toFixed(4) : "–");
  const short = (hash) => (typeof hash === "string" && hash.length > 16 ? hash.slice(0, 12) + "…" : String(hash));
  function when(ts) {
    if (!ts) return "–";
    const d = new Date(ts);
    return isNaN(d.getTime()) ? String(ts) : d.toLocaleString(state.lang === "it" ? "it-IT" : "en-GB");
  }
  function statusText(status) {
    const key = "st_" + status;
    const text = t(key);
    return text === key ? String(status) : text;
  }
  function chip(text, kind) {
    return h("span", { class: "chip" + (kind ? " chip-" + kind : "") }, text);
  }
  /** t() with {name} placeholders filled. */
  function tf(key, vars) {
    // one: the key's "_one" form when it has one ("1 decisione simulata", not "1 decisioni")
    if (vars && vars.n === 1 && t(key + "_one") !== key + "_one") key += "_one";
    return t(key).replace(/\{([a-z_]+)\}/g, (m, k) => (vars && k in vars ? String(vars[k]) : m));
  }
  /** Give an element a contextual tip (tips.js: hover, focus, tap). Returns the element. */
  function tip(el, text) {
    return window.MagisterTips && text ? window.MagisterTips.tip(el, text) : el;
  }
  // ADR 0008: say what was simulated. `simulated` alone means a full rehearsal.
  function provenanceChips(o) {
    // A run started on a --demo server: a demonstration, never evidence (ADR 0020).
    const demo = o && o.demo ? tip(chip("🎭 " + t("demo_run"), "demo"), t("demo_run_t")) : null;
    return demo ? [demo, provenanceOnly(o)] : provenanceOnly(o);
  }
  function provenanceOnly(o) {
    // A chain that does not state its provenance may have had real people: never a rehearsal.
    if (o.provenance_declared === false) {
      return [tip(chip(t("prov_flag_only"), "warn"), t("tip_prov_flag")), modelChip(o)];
    }
    if (o.simulated) return [tip(chip(t("simulated"), "sim"), t("tip_simulated"))];
    const live = !o.model_simulated && o.model_provider ? tip(chip(o.model_provider + " / " + (o.model_name || "?"), "warn"), t("tip_model_live")) : null;
    return [
      live,
      modelChip(o),
      o.people_simulated ? tip(chip(t("people_sim"), "sim"), t("tip_people_sim")) : null,
    ];
  }
  function simChip(o) {
    return o && o.simulated_decisions ? tip(chip("🎭 " + tf("sim_chip", { n: o.simulated_decisions }), "demo"), t("sim_chip_t")) : null;
  }
  // ADR 0029: a notification about this run was not delivered; the person may not know.
  function notifyChip(o) {
    return o && o.notification_failed ? tip(chip("🔕 " + t("notify_failed"), "warn"), t("notify_failed_t")) : null;
  }
  function modelChip(o) {
    return o.model_simulated ? tip(chip(t("model_sim"), "sim"), t("tip_model_sim")) : tip(chip(t("model_live"), "warn"), t("tip_model_live"));
  }
  function statusChip(status) {
    const kind = { completed: "ok", running: "info", awaiting_gate: "wait", stopped: "bad", rejected: "warn", failed: "bad", interrupted: "warn" }[status];
    return tip(chip(statusText(status), kind || ""), t("tip_st_" + status) === "tip_st_" + status ? "" : t("tip_st_" + status));
  }
  function roleText(p) {
    if (!p) return "";
    if (p.kind !== "human") return t("kind_" + p.kind);
    return t("role_" + p.role);
  }
  const can = (perm) => !!(state.me && state.me.permissions.includes(perm));

  function toast(text, kind) {
    const el = $("toast");
    el.textContent = text;
    el.className = "toast" + (kind ? " toast-" + kind : "");
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => {
      el.hidden = true;
    }, 4000);
  }
  function alertBox(message) {
    return h("p", { class: "error", role: "alert" }, message);
  }

  // ------------------------------------------------- who may decide (UX only)
  // Mirrors the engine's rules so the page can say "not you" before a click. The engine still
  // checks every decision and records every refusal; nothing here relaxes it.
  const ENGINE_REASONS = [
    ["separation of duties", "why_sod_started"],
    ["cannot approve their own edit", "why_sod_edited"],
    ["role does not allow deciding gates", "why_role"],
    ["only humans can decide gates", "why_not_human"],
    ["the Andon is pulled", "why_andon"],
  ];
  /** A refusal in plain words, with the engine's own text kept in a details toggle. */
  function refusalBox(err) {
    const raw = String(err && err.message ? err.message : err);
    const hit = ENGINE_REASONS.find(([needle]) => raw.includes(needle));
    if (!hit) return alertBox(raw);
    return h("div", { class: "error", role: "alert" },
      h("p", null, t(hit[1])),
      h("details", { class: "small" }, h("summary", null, t("technical_detail")), h("code", null, raw)));
  }
  async function linesByKey() {
    if (!state.sodLines) {
      try {
        const lines = await api("GET", "/lines");
        state.sodLines = {};
        for (const l of lines) state.sodLines[l.name] = state.sodLines[l.line_name] = l.separation_of_duties !== false;
      } catch (_) {
        return {};
      }
    }
    return state.sodLines;
  }
  /** Why the signed-in person cannot decide this gate, or null. `gate` is a queue item or a
   * gate detail (which also lists who edited each artifact). */
  function blockedReason(gate, sod) {
    const me = state.me && state.me.principal;
    if (!me || !can("decide_gate")) return null;
    if (sod[gate.line] !== false && gate.triggered_by === me.id) return "sod_started";
    if ((gate.artifacts || []).some && gate.artifacts.some((a) => a.edited_by === me.id)) return "sod_edited";
    return null;
  }
  const plain = (text) => String(text).replace(/`/g, ""); // the guide marks names with backticks
  /** The guide's coach for a run (plain-language reason, check warning), or null. Read only. */
  async function coachFor(runId) {
    try {
      return await api("GET", "/visual/runs/" + enc(runId) + "/coach?lang=" + enc(state.lang));
    } catch (_) {
      return null;
    }
  }
  /** Why a run ended, in plain words when the guide knows them; the raw text in a toggle. */
  function endReason(run, coach) {
    if (coach && coach.reason) {
      return h("div", { class: "end-reason" },
        h("p", null, plain(coach.reason)),
        coach.reason_raw ? h("p", { class: "small" }, h("span", { class: "muted" }, t("np_error")), " ", h("code", { class: "np-error" }, visibleText(coach.reason_raw))) : null,
        run.end_reason ? h("details", { class: "small" }, h("summary", null, t("technical_detail")), h("code", null, run.end_reason)) : null);
    }
    return run.end_reason ? h("p", { class: "muted small" }, knownReason(run.end_reason)) : null;
  }
  /** The engine's fixed outcome texts, in the page's language; anything else as written. */
  function knownReason(text) {
    if (text === "all stations done") return t("reason_all_done");
    if (text === "the line definition changed during the run") return t("reason_line_changed");
    const rejected = /^rejected at gate '([^']+)'$/.exec(text);
    if (rejected) return tf("reason_rejected_at", { gate: rejected[1] });
    return text;
  }
  /** Demo mode only (magister serve --demo): the demo people, or null. Read once. */
  function demoPeople() {
    // One request shared by every caller (the strip and the gate page ask at the same time):
    // caching a placeholder value instead made a concurrent caller see "not demo mode".
    if (!state.demoPeople) {
      state.demoPeople = (async () => {
        try {
          const res = await fetch("/api/v1/visual/demo", { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store", redirect: "error" });
          const flag = res.ok ? await res.json() : null;
          return flag && flag.demo === true ? (await api("GET", "/visual/demo/personas")).personas : null;
        } catch (_) {
          return null;
        }
      })();
    }
    return state.demoPeople;
  }
  async function demoDeciders(gate) {
    // Demo mode only: names of people who could decide instead.
    const people = await demoPeople();
    if (!people) return null;
    const me = state.me.principal.id;
    return people.filter((p) => p.id !== me && p.id !== gate.triggered_by && p.can.includes("decide_gate")).map((p) => p.id);
  }

  // ------------------------------------------------------- names with tips
  // Per-pack wording comes from the packs' use-case cards (magister_usecase.yaml).
  async function loadUseCases() {
    if (state.useCases && state.useCases.lang === state.lang) return;
    try {
      const data = await api("GET", "/visual/usecases?lang=" + enc(state.lang));
      state.useCases = { lang: state.lang, cards: data.cards || [] };
    } catch (_) {
      state.useCases = { lang: state.lang, cards: [] };
    }
  }
  /** The pack's suggested rejection note for this gate (use-case card `notes`), or "". */
  function suggestedNote(lineKey, gateId) {
    const cards = state.useCases ? state.useCases.cards : [];
    const card = cards.find((c) => (!lineKey || c.lines.includes(lineKey)) && c.notes && c.notes[gateId]);
    return card ? card.notes[gateId] : "";
  }
  /** "Use the suggested note": fills the note on request, never by itself (a note is also
   * recorded with an approval). */
  function suggestButton(gate, area) {
    const text = suggestedNote(gate.line, gate.gate_id);
    if (!text) return null;
    return h("p", { class: "small" }, h("button", { type: "button", class: "link-btn suggest-note", on: { click: () => { area.value = text; area.focus(); } } }, "💡 " + t("use_suggested")), " ", h("span", { class: "muted" }, "“" + text + "”"));
  }
  function packHint(lineKey, station) {
    const cards = state.useCases ? state.useCases.cards : [];
    const card = cards.find((c) => (lineKey ? c.lines.includes(lineKey) : true) && c.hints && c.hints[station]);
    return card ? card.hints[station] : "";
  }
  // ------------------------------------------------------- the line's story
  // "What this line is about", from the pack's own use-case card (magister_usecase.yaml): the
  // business problem, what the AI does and what plain code checks, the people, what is decided
  // at each gate and what "done" looks like. Packs own their story; the page shows it as text.
  function storyCard(lineKey) {
    const cards = state.useCases ? state.useCases.cards : [];
    return lineKey ? cards.find((c) => c.lines.includes(lineKey)) || null : null;
  }
  /** What the person decides at this gate, from the line's story, or "". */
  function gateStory(lineKey, gateId) {
    const card = storyCard(lineKey);
    return card && card.gates ? card.gates[gateId] || "" : "";
  }
  function storyBody(lineKey, current) {
    if (!state.useCases) return [h("p", { class: "muted small" }, t("loading"))];
    const card = storyCard(lineKey);
    if (!card) return [h("p", { class: "muted small" }, t("story_none"))];
    const part = (key, text) => (text ? h("div", { class: "story-part" }, h("h4", null, t(key)), h("p", null, text)) : null);
    const gates = Object.entries(card.gates || {});
    return [
      part("story_problem", card.problem),
      part("story_agents", card.agents),
      part("story_humans", card.humans),
      gates.length ? h("div", { class: "story-part" }, h("h4", null, t("story_gates")),
        h("ol", { class: "story-gates" }, gates.map(([gid, text]) => h("li", { class: gid === current ? "story-now" : "" },
          h("strong", { class: "mono" }, gid), gid === current ? [" ", chip(t("story_now"), "wait")] : null, " — ", text)))) : null,
      part("story_done", card.done),
      part("story_model", card.simulated),
    ].filter(Boolean);
  }
  /** The story as a collapsible block: `open` for a first look (the start form). */
  function storyBlock(lineKey, opts) {
    const card = storyCard(lineKey);
    const title = card ? tf("story_title_of", { title: card.title }) : t("story_title");
    return h("details", { class: "story" + (opts && opts.card ? " card" : ""), id: opts && opts.id ? opts.id : null, open: !!(opts && opts.open) },
      h("summary", null, "📖 ", title), storyBody(lineKey, opts && opts.current));
  }

  const joinTip = (...parts) => parts.filter(Boolean).join(" ");
  function gateName(lineKey, gateId) {
    return tip(h("span", { class: "mono" }, gateId), joinTip(tf("tip_gate", { id: gateId }), packHint(lineKey, gateId)));
  }
  function stationName(lineKey, id, kind) {
    const key = "tip_station_" + kind;
    const base = t(key) === key ? "" : tf(key, { id });
    return tip(h("span", { class: "mono" }, id), joinTip(base, packHint(lineKey, id)));
  }

  // ------------------------------------------------- "what do I do now" strip
  async function renderNextStrip(gates, sod, andon) {
    const el = $("next-step");
    if (!el) return;
    if (!state.me) {
      el.hidden = true;
      return;
    }
    const line = h("span");
    let kind = "";
    let open = null;
    const mine = can("decide_gate") ? gates.filter((g) => !blockedReason(g, sod)) : [];
    const started = gates.filter((g) => blockedReason(g, sod) === "sod_started");
    if (andon && andon.global_andon) {
      kind = "next-stop";
      line.append(t("next_andon"));
      if (can("release_andon")) open = ["andon"];
    } else if (mine.length) {
      kind = "next-wait";
      line.append(tf("next_gates", { n: mine.length, gates: mine.slice(0, 3).map((g) => g.gate_id + " (" + g.run_id + ")").join(", ") + (mine.length > 3 ? ", …" : "") }));
      open = ["gates", mine[0].run_id];
    } else if (started.length) {
      kind = "next-wait";
      const g = started[0];
      const people = await demoDeciders(g);
      line.append(tf("next_started", { run: g.run_id, gate: g.gate_id, names: people && people.length ? people.join(t("or_word")) : t("next_someone_else") }));
      open = ["gates", g.run_id];
    } else if (!can("decide_gate") && gates.length) {
      line.append(tf("next_cannot", { n: gates.length }));
    } else {
      const role = state.me.principal.kind === "human" ? state.me.principal.role : "other";
      const key = "next_none_" + role;
      line.append(t(key) === key ? t("next_none_other") : t(key));
    }
    el.className = "next-strip" + (kind ? " " + kind : "");
    el.replaceChildren(...[h("strong", null, t("next_label")), " ", line, open ? link(open, t("next_open") + " →") : null].filter(Boolean)); // replaceChildren writes null as text
    el.hidden = false;
  }

  // ------------------------------------------- "what is happening" panel
  // A side panel that says, in plain words, what the run in front of the person is doing,
  // whose move it is and what each button does, from the guide's coach (read only). It opens
  // by itself once per step that needs this person (a gate, a stop, the end of a run, the live
  // confirmation) and can be closed and reopened. It only explains: the server decides.
  const panel = { key: "", local: false, active: new Set() };
  const OVER = ["completed", "failed", "rejected", "ended", "interrupted", "unreadable"];
  // The panel opens by itself only where it fits beside the page (the CSS gives it room from
  // 1200px). On a narrower screen it would cover the buttons the person needs, so the 💬 button
  // is flagged instead and the person opens the panel when they want.
  const PANEL_ROOM = "(min-width: 1200px)";
  function flagPanel(on) {
    const btn = $("now-open");
    const flag = $("now-flag");
    if (btn) btn.classList.toggle("np-flagged", on);
    if (flag) flag.hidden = !on;
  }
  function panelAutoOpen() {
    if (window.matchMedia && window.matchMedia(PANEL_ROOM).matches) setPanelOpen(true, false);
    else flagPanel(true);
  }
  function setPanelOpen(open, byUser) {
    const box = $("now-panel");
    const btn = $("now-open");
    if (!box || !btn) return;
    if (open) flagPanel(false);
    box.hidden = !open;
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    document.body.classList.toggle("np-open", open);
    if (byUser) {
      const target = open ? $("now-close") : btn;
      if (target) target.focus();
    }
  }
  function fillPanel(...content) {
    const box = $("now-panel");
    if (!box) return;
    box.replaceChildren(
      h("div", { class: "row spread np-top" },
        h("h2", { id: "now-title" }, t("np_title")),
        h("button", { type: "button", class: "ghost np-close", id: "now-close", "aria-label": t("np_close"), on: { click: () => setPanelOpen(false, true) } }, "×")),
      ...content.flat(Infinity).filter(Boolean),
      h("p", { class: "muted small np-foot" }, t("np_auto")));
  }
  function npSection(title, ...children) {
    const kids = children.flat(Infinity).filter(Boolean);
    return kids.length ? h("section", { class: "np-sec" }, h("h3", null, title), kids) : null;
  }
  function npItems(items, test) {
    const rows = items.filter(test);
    return rows.length ? h("ul", { class: "np-list" }, rows.map((i) => h("li", { class: "np-" + i.kind }, plain(i.text)))) : null;
  }
  function npButtons(pairs) {
    const rows = pairs.filter(Boolean);
    return rows.length ? h("dl", { class: "np-buttons" }, rows.map(([label, text]) => [h("dt", null, label), h("dd", null, text)])) : null;
  }
  function npTurn(c) {
    const names = (c.actors || []).join(t("or_word"));
    const text = c.actor === "you" ? t("np_turn_you")
      : c.actor === "others" ? (names ? tf("np_turn_others", { names }) : t("np_turn_others_anon"))
        : c.actor === "machine" ? t("np_turn_machine")
          : c.actor === "nobody" ? t("np_turn_nobody") : t("np_turn_over");
    return h("p", { class: "np-turn np-turn-" + (c.actor || "over"), id: "np-turn" }, text);
  }
  /** The panel for one run, from its coach. */
  function panelForRun(c) {
    const items = c.items || [];
    const [, here] = parseHash();
    const onRun = here === c.run_id;
    const live = ["running", "awaiting_gate"].includes(c.status);
    const buttons = [];
    const todo = [];
    if (c.step === "gate_you") {
      buttons.push(["✔ " + t("approve"), t("np_btn_approve")], ["✖ " + t("reject"), t("np_btn_reject")], ["✍ " + t("edit"), t("np_btn_edit")]);
      if (!(state.view === "gate" && onRun)) todo.push(h("p", null, link(["gates", c.run_id], t("np_open_gate") + " →")));
    }
    if (live && can("pull_andon")) buttons.push(["⛔ " + t("stop_run"), t("np_btn_stop")]);
    if (c.step === "stopped" && can("release_andon")) buttons.push([t("release_run"), t("np_btn_release")]);
    if (OVER.includes(c.step) && state.me.principal.kind === "human") todo.push(h("p", null, link(["runs"], t("np_start_again") + " →")));
    if (!onRun) todo.push(h("p", null, link(["runs", c.run_id], t("np_open_run") + " →")));
    // A failure: the plain reason, then the engine's own error (people only, finding 8).
    const failed = c.status === "failed" && c.reason
      ? npSection(t("np_failed_title"), h("div", { class: "np-failed", id: "np-failed" },
        h("p", null, plain(c.reason)),
        c.reason_raw ? [h("p", { class: "small" }, h("strong", null, t("np_error"))), h("code", { class: "np-error", id: "np-error" }, visibleText(c.reason_raw))]
          : h("p", { class: "muted small" }, t("np_error_hidden"))))
      : null;
    const isReason = (i) => failed && i.text === c.reason;
    const decide = c.status === "awaiting_gate" ? gateStory(c.line, c.current) : "";
    if (decide) todo.unshift(h("p", { class: "np-decide", id: "np-decide" }, h("strong", null, t(c.step === "gate_you" ? "story_decide_here" : "story_decided_here")), " ", decide));
    return [
      h("div", { class: "row spread np-head" }, h("span", { class: "mono break" }, c.run_id), statusChip(c.status)),
      npSection(t("np_now"), npItems(items, (i) => (i.kind === "now" || i.kind === "warn") && !isReason(i))),
      failed,
      npSection(t("np_turn"), npTurn(c)),
      // What to do: the coach's next steps, how to reach the person who decides, and links.
      npSection(t("np_todo"), npItems(items, (i) => i.kind === "next" || i.concept === "personas"), todo),
      npSection(t("np_buttons"), npButtons(buttons)),
      npSection(t("story_title"), storyBlock(c.line, { current: c.status === "awaiting_gate" ? c.current : null })),
      items.some((i) => ["why", "tip", "pack"].includes(i.kind) && i.concept !== "personas")
        ? h("details", { class: "np-sec" }, h("summary", null, t("np_more")), npItems(items, (i) => ["why", "tip", "pack"].includes(i.kind) && i.concept !== "personas"))
        : null,
    ];
  }
  function panelNoRun() {
    return [npSection(t("np_now"), h("p", null, t("np_no_run"))),
      npSection(t("np_todo"), h("p", null, can("start_live_run") || state.me.principal.role ? t("np_no_run_start") : ""), can("decide_gate") ? h("p", null, t("np_no_run_wait")) : null)];
  }
  /** The live confirmation (ADR 0010): what is billed and what each button does. */
  function panelLiveConfirm(line) {
    panel.local = true;
    panel.key = "";
    const model = (line.model_provider || "?") + " / " + (line.model_name || "?");
    fillPanel(
      npSection(t("np_now"), h("p", null, h("strong", null, t("np_live_title"))),
        h("p", null, line.budget_usd ? tf("np_live_cost", { model, budget: money(line.budget_usd) }) : tf("np_live_cost_nocap", { model }))),
      npSection(t("np_turn"), npTurn({ actor: "you" })),
      npSection(t("np_buttons"), npButtons([[t("live_confirm_start"), t("np_btn_confirm")], [t("cancel"), t("np_btn_cancel")]])),
      npSection(t("np_more"), h("p", null, t("np_live_after"))));
    panelAutoOpen();
  }
  function endLiveConfirm() {
    if (!panel.local) return;
    panel.local = false;
    panel.key = "";
    refreshGateCount();
  }
  /** The run this person most likely follows: the one in the address, a gate waiting for them,
   * a run they started that waits for someone, then the newest active or own run. */
  async function focusRunId(gates, sod) {
    const [view, id] = parseHash();
    if ((view === "runs" || view === "gates") && id) return id;
    const mine = can("decide_gate") ? gates.filter((g) => !blockedReason(g, sod)) : [];
    if (mine.length) return mine[0].run_id;
    const me = state.me.principal.id;
    const started = gates.find((g) => g.triggered_by === me);
    if (started) return started.run_id;
    let runs = state.runsCache && Date.now() - state.runsCache.at < 3000 ? state.runsCache.runs : null;
    if (!runs) {
      try {
        runs = await api("GET", "/runs");
      } catch (_) {
        return null;
      }
    }
    const active = ["running", "awaiting_gate", "stopped"];
    const newest = [...runs].sort((a, b) => String(b.started_at || "").localeCompare(String(a.started_at || "")));
    const pick = newest.find((r) => r.triggered_by === me && active.includes(r.status))
      || newest.find((r) => active.includes(r.status))
      || newest.find((r) => r.triggered_by === me || panel.active.has(r.id));
    return pick ? pick.id : null;
  }
  async function updatePanel(gates, sod) {
    const box = $("now-panel");
    const btn = $("now-open");
    if (!box || !btn || !state.me) return;
    btn.hidden = false;
    if (panel.local) return; // the live confirmation stays until it is answered
    const runId = await focusRunId(gates, sod);
    const c = runId ? await coachFor(runId) : null;
    if (panel.local || !state.me) return; // answered or signed out meanwhile
    const cards = state.useCases ? state.useCases.cards.length : -1; // the story arrived
    const key = [state.lang, state.view, runId || "", c ? c.version : "", c ? c.step : "", cards].join("|");
    if (key !== panel.key) {
      panel.key = key;
      fillPanel(c ? panelForRun(c) : panelNoRun());
    }
    if (!c) return;
    if (!OVER.includes(c.step)) panel.active.add(c.run_id);
    // Opens by itself once per step that needs this person. A run that is already over opens
    // it only on its own page or if this page saw it running: not for old runs at sign-in.
    const [, here] = parseHash();
    const seenKey = "magister.panel." + state.me.principal.id;
    const mark = c.run_id + "|" + c.step + "|" + c.version;
    const relevant = !OVER.includes(c.step) || here === c.run_id || panel.active.has(c.run_id);
    if (c.attention && relevant && load(seenKey) !== mark) {
      save(seenKey, mark);
      panelAutoOpen();
    }
  }

  // ------------------------------------------------------ first-visit intro
  const INTRO_KEY = "magister.intro.seen";
  function showIntro(step) {
    const box = $("intro");
    if (!box) return;
    const n = Math.max(1, Math.min(3, step || 1));
    state.introStep = n;
    const close = () => {
      box.hidden = true;
      save(INTRO_KEY, "1");
      const help = $("help");
      if (help) help.focus();
    };
    const buttons = h("div", { class: "actions" },
      n > 1 ? h("button", { type: "button", class: "ghost", on: { click: () => showIntro(n - 1) } }, t("intro_back")) : null,
      n < 3 ? h("button", { type: "button", class: "primary", id: "intro-next", on: { click: () => showIntro(n + 1) } }, t("intro_next"))
        : h("button", { type: "button", class: "primary", id: "intro-done", on: { click: close } }, t("intro_done")));
    save(INTRO_KEY, "1"); // shown once: later visits reach it from "?"
    box.replaceChildren(
      h("button", { type: "button", class: "ghost intro-close", id: "intro-close", "aria-label": t("intro_close"), on: { click: close } }, "×"),
      h("p", { class: "intro-step" }, tf("intro_step", { n })),
      h("h2", { id: "intro-title" }, t("intro_" + n + "_title")),
      h("p", null, t("intro_" + n)),
      buttons);
    box.hidden = false;
    const first = box.querySelector("button.primary");
    if (first && step) first.focus();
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
    const raw = typeof Blob !== "undefined" && body instanceof Blob; // an upload (ADR 0026)
    if (body !== undefined) headers["Content-Type"] = raw ? (body.type || "application/octet-stream") : "application/json";
    if (method !== "GET" && state.csrf) headers["X-CSRF-Token"] = state.csrf;
    if (state.polling) headers["X-Magister-Poll"] = "1"; // background refresh: no session renewal
    let res;
    try {
      res = await fetch("/api/v1" + path, {
        method,
        headers,
        body: body === undefined ? undefined : raw ? body : JSON.stringify(body),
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

  async function sha256hex(text) {
    const bytes = new TextEncoder().encode(text);
    const digest = await window.crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
  }
  const cryptoReady = () => !!(window.isSecureContext && window.crypto && window.crypto.subtle);

  /** Canonical JSON of a flat object of ASCII texts and whole numbers (a write, ADR 0031): the
   * page computes the hash of what it shows, it does not repeat the server's. */
  const canonicalFlat = (o) => JSON.stringify(Object.fromEntries(Object.keys(o).sort().map((k) => [k, o[k]])));

  /** Indent canonical JSON text without parsing it, so numbers are shown exactly as stored. */
  function prettyJson(text) {
    let out = "";
    let depth = 0;
    let inString = false;
    let escaped = false;
    const pad = (n) => "\n" + "  ".repeat(n);
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (inString) {
        out += c;
        if (escaped) escaped = false;
        else if (c === "\\") escaped = true;
        else if (c === '"') inString = false;
        continue;
      }
      if (c === '"') {
        inString = true;
        out += c;
      } else if (c === "{" || c === "[") {
        const next = text[i + 1];
        if ((c === "{" && next === "}") || (c === "[" && next === "]")) {
          out += c + next;
          i++;
        } else {
          depth++;
          out += c + pad(depth);
        }
      } else if (c === "}" || c === "]") {
        depth = Math.max(0, depth - 1);
        out += pad(depth) + c;
      } else if (c === ",") out += "," + pad(depth);
      else if (c === ":") out += ": ";
      else out += c;
    }
    return out;
  }

  // ------------------------------------------------------------------ session
  function signedOut() {
    state.me = null;
    state.csrf = null;
    renderChrome();
    renderLogin(t("err_401"));
  }

  function renderChrome() {
    const who = $("who");
    const signedIn = !!state.me;
    $("tabs").hidden = !signedIn;
    $("logout").hidden = !signedIn;
    who.hidden = !signedIn;
    who.replaceChildren();
    if (signedIn) {
      const p = state.me.principal;
      const role = p.kind === "human" ? t("tip_role_" + p.role) : t("tip_kind_" + p.kind);
      who.append(h("span", { class: "sr-only" }, t("signed_in_as") + " "), h("strong", null, p.id), " · ", tip(h("span", { class: "role" }, roleText(p)), role));
    }
    const linesTab = document.querySelector('[data-view="lines"]');
    if (linesTab) linesTab.hidden = !can("edit_line");
    const note = $("memory-note");
    if (note) {
      // ADR 0013: with persist_runs the server restores live runs after a restart.
      note.dataset.i18n = state.me && state.me.run_state_persisted ? "persisted_note" : "memory_note";
      note.textContent = t(note.dataset.i18n);
    }
    const help = $("help");
    if (help) help.hidden = !signedIn;
    if (!signedIn) {
      if ($("now-open")) $("now-open").hidden = true;
      setPanelOpen(false, false);
      panel.key = "";
      panel.local = false;
      if ($("next-step")) $("next-step").hidden = true;
      if ($("intro")) $("intro").hidden = true;
    } else {
      if (!state.useCases || state.useCases.lang !== state.lang) loadUseCases().then(() => { if (state.view && state.view !== "login") route(); });
      if (load(INTRO_KEY) !== "1" && $("intro") && $("intro").hidden) showIntro(0);
    }
  }

  function renderLogin(message) {
    state.view = "login";
    state.seq += 1; // a page still loading must not replace the sign-in form
    const input = h("input", { id: "token", type: "password", autocomplete: "off", required: true, spellcheck: false, maxLength: 512 });
    const error = h("p", { class: "error", role: "alert", hidden: !message }, message || "");
    const form = h(
      "form",
      { class: "card narrow", on: { submit: onSubmit } },
      h("h1", null, t("sign_in_title")),
      h("p", { class: "muted" }, t("sign_in_text")),
      h("label", { for: "token" }, t("token")),
      input,
      error,
      h("div", { class: "actions" }, h("button", { type: "submit", class: "primary" }, t("sign_in")))
    );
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
        if (!location.hash || location.hash === "#/") location.hash = "#/runs";
        else route();
      } catch (err) {
        input.value = "";
        error.textContent = err.message;
        error.hidden = false;
      }
    }
    $("main").replaceChildren(form);
    input.focus();
  }

  async function signOut() {
    try {
      await api("DELETE", "/session");
    } catch (_) {
      /* the session may already be gone */
    }
    state.me = null;
    state.csrf = null;
    renderChrome();
    renderLogin("");
  }

  // ------------------------------------------------------------------- router
  function parseHash() {
    const raw = (location.hash || "#/runs").replace(/^#\/?/, "");
    try {
      return raw.split("/").filter(Boolean).map(decodeURIComponent);
    } catch (_) {
      return ["runs"];
    }
  }

  async function route() {
    if (!state.me) return;
    const [view, id] = parseHash();
    const seq = ++state.seq;
    const views = { runs: renderRuns, gates: id ? renderGate : renderGates, andon: renderAndon, lines: renderLines };
    const key = view === "runs" && id ? "run" : view === "gates" && id ? "gate" : views[view] ? view : "runs";
    state.view = key;
    for (const a of document.querySelectorAll("#tabs a")) {
      if (a.dataset.view === (key === "run" ? "runs" : key === "gate" ? "gates" : key)) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
    const render = key === "run" ? renderRun : views[key === "gate" ? "gates" : key] || renderRuns;
    const main = $("main");
    if (!main.firstChild || main.dataset.view !== key + ":" + (id || "")) {
      main.replaceChildren(h("p", { class: "muted" }, t("loading")));
    }
    main.dataset.view = key + ":" + (id || "");
    try {
      const content = await render(id);
      if (seq !== state.seq) return; // a newer navigation won
      main.replaceChildren(content);
    } catch (err) {
      if (seq !== state.seq || err.status === 401) return;
      main.replaceChildren(
        h("section", { class: "card" }, h("h1", null, t("error")), alertBox(err.message),
          h("div", { class: "actions" }, h("button", { type: "button", on: { click: () => route() } }, t("retry"))))
      );
    }
    refreshGateCount();
  }

  async function refreshGateCount() {
    if (!state.me) return;
    try {
      const gates = await api("GET", "/gates");
      const sod = await linesByKey();
      const andon0 = await api("GET", "/andon");
      const mine = gates.filter((g) => !blockedReason(g, sod)).length;
      const el = $("gate-count");
      el.textContent = String(mine);
      el.hidden = mine === 0;
      el.title = "";
      el.dataset.tip = t("tip_gate_count");
      await renderNextStrip(gates, sod, andon0);
      await updatePanel(gates, sod);
      const andon = andon0;
      const banner = $("global-andon");
      banner.hidden = !andon.global_andon;
      banner.replaceChildren();
      if (andon.global_andon) {
        banner.append(h("strong", null, t("global_on")), " — ", andon.global_andon.reason, " (", t("by"), " ", andon.global_andon.by, ")");
      }
    } catch (_) {
      /* shown on the next navigation */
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
    if (document.hidden || !state.me || state.busy || state.polling) return;
    if (($("confirm") && $("confirm").open) || busyHuman()) return;
    const active = document.activeElement;
    if (active && $("main").contains(active) && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName)) return;
    state.polling = true;
    try {
      if (["runs", "gates", "andon", "run"].includes(state.view)) await route();
      else await refreshGateCount();
    } finally {
      state.polling = false;
    }
  }

  // Characters that are invisible or change text direction can make a reviewer read something
  // other than what is stored. Show them as visible escapes (the hash still covers the original).
  const HIDDEN = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u00AD\u034F\u061C\u115F\u1160\u17B4\u17B5\u180B-\u180F\u200B-\u200F\u2028-\u202E\u2060-\u206F\u3164\uFE00-\uFE0F\uFEFF\uFFA0\uFFF0-\uFFFB]|\uDB40[\uDC00-\uDDEF]/g;
  function countHidden(text) {
    const found = String(text).match(HIDDEN);
    return found ? found.length : 0;
  }
  function visibleText(text) {
    const value = String(text);
    const nodes = [];
    let last = 0;
    for (const match of value.matchAll(HIDDEN)) {
      if (match.index > last) nodes.push(document.createTextNode(value.slice(last, match.index)));
      const code = match[0].codePointAt(0).toString(16).toUpperCase().padStart(4, "0");
      nodes.push(h("span", { class: "hidden-char", title: t("hidden_char") }, "\\u{" + code + "}"));
      last = match.index + match[0].length;
    }
    if (last < value.length) nodes.push(document.createTextNode(value.slice(last)));
    return nodes;
  }

  // --------------------------------------------------------------------- runs
  function costMeter(run) {
    const budget = run.budget_usd;
    const wrap = h("div", { class: "cost" });
    const label = tip(h("span", { class: "cost-label" }), t("tip_cost"));
    label.append(t("cost"), ": ", h("strong", null, money(run.cost_usd)), " / ", budget ? money(budget) + " " + t("budget") : t("no_budget"));
    wrap.append(label);
    if (budget) {
      const meter = h("meter", { min: 0, max: budget, low: budget * 0.7, high: budget * 0.9, optimum: 0, "aria-label": t("cost") });
      meter.value = Math.min(run.cost_usd, budget);
      wrap.append(meter);
    }
    return wrap;
  }

  function runCard(run, coach) {
    const title = link(["runs", run.id], run.id);
    const card = h(
      "article",
      { class: "card run" + (run.andon ? " has-andon" : "") },
      h("div", { class: "row spread" }, h("h3", { class: "mono" }, title), statusChip(run.status)),
      h("p", { class: "muted" }, run.line_title, " · ", t("started_by"), " ", run.triggered_by, " · ", when(run.started_at)),
      h("div", { class: "chips" }, provenanceChips(run), simChip(run), notifyChip(run), run.live ? null : tip(chip(t("history"), "warn"), t("tip_history"))),
      costMeter(run)
    );
    if (run.andon) {
      card.append(h("p", { class: "andon-flag" }, "⛔ ", t("andon_on"), ": ", run.andon.reason, " (", run.andon.automatic ? t("automatic") : t("by") + " " + run.andon.by, ")"));
    }
    if (run.pending_gate) {
      card.append(
        h("p", { class: "row spread" }, h("span", null, t("waiting_at"), " ", gateName(run.line, run.pending_gate.gate_id)),
          link(["gates", run.id], t("review")))
      );
    }
    if (run.end_reason && !run.pending_gate) card.append(endReason(run, coach));
    return card;
  }

  async function startForm() {
    if (!state.lines) state.lines = await api("GET", "/lines");
    if (!state.me || state.me.principal.kind === "agent") return null;
    if (!state.lines.length) return h("section", { class: "card" }, h("h2", null, t("start_title")), h("p", { class: "muted" }, t("no_lines")));
    // The form is built once per person and language and kept across the 3-second refresh:
    // rebuilding it reset the chosen line, so a click a moment later started another line.
    const formKey = [state.me.principal.id, state.lang, state.lines.map((l) => l.name).join(",")].join("|");
    if (state.startForm && state.startForm.key === formKey) {
      if (state.startForm.cards !== state.useCases) { // the cards arrived after the form
        state.startForm.cards = state.useCases;
        state.startForm.story();
      }
      return state.startForm.el;
    }
    const label = (l) => l.title + (l.model_simulated ? " (" + t("model_sim") + ")" : " (" + t("model_live") + ")");
    const select = h("select", { id: "start-line" }, state.lines.map((l) => h("option", { value: l.name }, label(l))));
    const error = h("p", { class: "error", role: "alert", hidden: true });
    const button = tip(h("button", { type: "submit", class: "primary", id: "start-run" }, t("start")), t("tip_start"));
    // Live lines (ADR 0010): what is billed, who may start, and an explicit confirmation step.
    const story = h("div", { id: "start-story" });
    const showStory = () => {
      const keep = story.firstChild ? story.firstChild.open : true; // keep it as the person left it
      story.replaceChildren(storyBlock(select.value, { open: keep }));
    };
    const liveInfo = h("p", { class: "note", id: "live-info", hidden: true });
    const denied = h("p", { class: "note", id: "live-denied", hidden: true }, t("live_start_denied"));
    const confirmButton = tip(h("button", { type: "button", class: "danger", id: "confirm-live" }, t("live_confirm_start")), t("tip_start_live"));
    const cancelButton = h("button", { type: "button", id: "cancel-live" }, t("cancel"));
    // ADR 0026 (security review, item 9): what leaves the server, not only what it costs.
    const confirmFiles = h("p", { class: "note", id: "live-confirm-files", hidden: true }, t("live_confirm_files"));
    const confirmBox = h("div", { class: "note", id: "live-confirm", hidden: true },
      h("p", null, t("live_confirm_text")), confirmFiles, h("div", { class: "row" }, confirmButton, cancelButton));
    const selected = () => state.lines.find((l) => l.name === select.value);
    // ADR 0026: files for a line that takes them, uploaded as raw bytes before the start.
    const files = h("input", { type: "file", id: "start-files", multiple: true });
    const paste = h("textarea", { id: "start-paste", rows: 4, maxLength: 200000, placeholder: t("inputs_paste_ph") });
    const inputsLimits = h("p", { class: "small muted", id: "inputs-limits" });
    const inputsLive = h("p", { class: "note", id: "inputs-live", hidden: true });
    const inputsDone = h("ul", { class: "small", id: "inputs-done" });
    const inputsBox = h("fieldset", { class: "inputs", id: "start-inputs", hidden: true },
      h("legend", null, t("inputs_title")),
      inputsLimits,
      h("label", { for: "start-files" }, t("inputs_files")), files,
      h("label", { for: "start-paste" }, t("inputs_paste")), paste,
      inputsLive, inputsDone);
    const kib = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MiB" : Math.ceil(n / 1024) + " KiB");
    function showInputs(line) {
      const accepts = line && line.run_inputs;
      inputsBox.hidden = !accepts;
      inputsDone.replaceChildren();
      if (!accepts) return;
      files.accept = accepts.formats.map((f) => "." + f).join(",");
      inputsLimits.replaceChildren(tf("inputs_limits", {
        files: String(accepts.max_files), formats: accepts.formats.join(", "),
        size: kib(accepts.max_input_bytes), text: kib(accepts.max_extracted_bytes),
      }));
      const live = !line.model_simulated;
      inputsLive.hidden = !live;
      inputsLive.textContent = live ? (accepts.live_inputs_accepted ? t("inputs_live") : t("inputs_live_off")) : "";
    }
    async function uploadAll(line) {
      // Each file, and the pasted text as a file, goes to POST /uploads; the ids start the run.
      const blobs = [...files.files];
      if (paste.value.trim()) blobs.push(new File([paste.value], "pasted.txt", { type: "text/plain" }));
      const ids = [];
      inputsDone.replaceChildren();
      for (const blob of blobs) {
        const query = "?line=" + enc(line.name) + "&name=" + enc(blob.name || "upload");
        const up = await api("POST", "/uploads" + query, blob);
        ids.push(up.upload_id);
        inputsDone.append(h("li", null, h("strong", null, up.name), " · ", up.format, " · ", kib(up.text_bytes), " ", t("inputs_text"),
          up.flags.length ? [" · ", chip("⚠ " + t("inputs_flags") + ": " + up.flags.join(", "), "bad")] : null));
      }
      return ids;
    }
    function refresh() {
      showStory();
      showInputs(selected());
      const line = selected();
      const live = !!line && !line.model_simulated;
      if (!confirmBox.hidden) endLiveConfirm();
      confirmBox.hidden = true;
      error.hidden = true;
      liveInfo.hidden = !live;
      denied.hidden = !live || can("start_live_run");
      button.disabled = live && !can("start_live_run");
      button.dataset.tip = live ? t("tip_start_live") : t("tip_start");
      if (live) {
        liveInfo.textContent = "";
        liveInfo.append(t("live_line_info"), " ", h("strong", null, (line.model_provider || "?") + " / " + (line.model_name || "?")), " · ",
          line.budget_usd ? money(line.budget_usd) + " " + t("budget") : t("live_no_cap"));
      }
    }
    async function start(body) {
      endLiveConfirm();
      button.disabled = true;
      confirmButton.disabled = true;
      state.busy = true;
      try {
        const line = selected();
        if (line && line.run_inputs) {
          const ids = await uploadAll(line);
          if (ids.length) body = { ...body, uploads: ids, ...(body.confirm_live ? { confirm_live_inputs: true } : {}) };
        }
        const run = await api("POST", "/runs", body);
        toast(t("started") + ": " + run.id, "ok");
        location.hash = "#/runs/" + enc(run.id);
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
      } finally {
        button.disabled = false;
        confirmButton.disabled = false;
        state.busy = false;
      }
    }
    select.addEventListener("change", refresh);
    confirmButton.addEventListener("click", () => start({ line: select.value, confirm_live: true }));
    cancelButton.addEventListener("click", () => { confirmBox.hidden = true; endLiveConfirm(); });
    refresh();
    const form = h(
      "form",
      {
        class: "card",
        id: "start-form",
        on: {
          submit: async (ev) => {
            ev.preventDefault();
            const line = selected();
            if (line && !line.model_simulated) {
              confirmBox.hidden = false; // the billed start needs a second, explicit click
              confirmFiles.hidden = !line.run_inputs;
              panelLiveConfirm(line);
              return;
            }
            await start({ line: select.value });
          },
        },
      },
      h("h2", null, t("start_title")),
      h("label", { for: "start-line" }, t("line")),
      h("div", { class: "row" }, select, button),
      inputsBox,
      story,
      liveInfo,
      denied,
      confirmBox,
      error
    );
    state.startForm = { key: formKey, el: form, story: showStory, cards: state.useCases };
    return form;
  }

  async function renderRuns() {
    const seq = state.seq; // this load's number: route() has just set it
    const [runs, form, working] = await Promise.all([api("GET", "/runs"), startForm(), atWorkNow()]);
    state.runsCache = { at: Date.now(), runs };
    const coaches = {};
    await Promise.all(runs.filter((r) => r.status === "failed").slice(0, 12).map(async (r) => {
      coaches[r.id] = await coachFor(r.id);
    }));
    // The start form is one element, kept: an overtaken load, whose page route() throws away,
    // must not take it out of the page on screen.
    if (seq !== state.seq) return null;
    return h(
      "div",
      null,
      form,
      working,
      h("h1", null, t("runs_title")),
      runs.length ? h("div", { class: "grid" }, runs.map((r) => runCard(r, coaches[r.id]))) : h("p", { class: "muted" }, t("no_runs"))
    );
  }

  // ------------------------------------------------------------ factory floor
  // The run drawn as a factory: one work place per station, with its role, model, what it
  // received and produced (with hashes), cost and state, and the hand-offs between them. Built
  // by the server from the audit chain and the line definition (GET /visual/runs/{id}/floor).
  // Stations of one run work one after another: the page never suggests otherwise.
  const FLOOR_ICON = { agent: "🤖", inspector: "🔍", tool: "⚙️", gate: "👤" };
  const FLOOR_CHIP = { working: "info", deciding: "wait", done: "ok", refused: "bad", stopped: "bad", cancelled: "bad", queued: "", idle: "" };
  /** Why the engine stopped a parallel branch (`station.cancelled`, ADR 0016), in plain words. */
  function cancelText(reason) {
    if (reason === "andon") return t("fl_cancel_andon");
    if (reason && reason.startsWith("sibling_failed:")) return tf("fl_cancel_sibling", { id: reason.slice("sibling_failed:".length) });
    return visibleText(reason || "");
  }
  async function floorFor(runId) {
    try {
      return await api("GET", "/visual/runs/" + enc(runId) + "/floor?lang=" + enc(state.lang));
    } catch (_) {
      return null;
    }
  }
  function modelText(m) {
    if (!m) return "";
    const name = m.provider === "simulated" && !m.model ? t("fl_sim_model") : (m.provider || "?") + " / " + (m.model || "?");
    return name + " · " + tf("fl_tier", { tier: m.tier === "default" ? t("fl_tier_default") : m.tier });
  }
  /** A master's workers (ADR 0025): one row per wave, every task a small card, the supervisor's
   * verdict after the wave. Counters against the line's bounds. */
  function floorTask(task) {
    const stateText = task.state === "question" ? t("fl_task_st_question") : t("fl_st_" + task.state);
    return h("li", { class: "floor-task fs-" + task.state + (task.state === "working" ? " is-current" : "") },
      h("div", { class: "row spread" },
        h("strong", { class: "small" }, h("span", { "aria-hidden": "true" }, task.supervisor ? "🔍 " : "🤖 "), task.kind, " ", h("span", { class: "mono muted" }, task.task)),
        chip(stateText, FLOOR_CHIP[task.state] || "")),
      task.model || task.calls ? h("p", { class: "muted small floor-task-model" }, task.model ? h("span", { class: "mono" }, task.model) : null,
        task.calls ? [" · ", money(task.cost_usd)] : null) : null);
  }
  function floorOrchestration(o) {
    if (!o) return null;
    const counters = tf("fl_orch_counters", { round: o.round, max_rounds: o.max_rounds ?? "?", tasks: o.tasks, max_tasks: o.max_tasks ?? "?", max_workers: o.max_workers ?? "?", messages: o.messages });
    return h("div", { class: "floor-orch" },
      h("p", { class: "small" }, h("strong", null, "⇉ ", t("fl_orch_title")), " · ", counters),
      o.orchestration > 1 ? h("p", { class: "muted small" }, tf("fl_orch_again", { n: o.orchestration })) : null,
      o.refused ? alertBox(tf("fl_orch_refused", { code: o.refused })) : null,
      o.waves.map((w) => h("div", { class: "floor-group floor-wave" },
        h("p", { class: "small muted floor-group-label" }, tf("fl_wave", { round: w.round, n: w.tasks.length }), w.outcome ? [" · ", t("fl_group_" + w.outcome)] : null),
        h("ol", { class: "floor-parallel floor-tasks", "aria-label": tf("fl_wave", { round: w.round, n: w.tasks.length }) }, w.tasks.map(floorTask)),
        w.supervisor ? h("p", { class: "small floor-verdict" }, h("span", { "aria-hidden": "true" }, "🔍 "), t("fl_wave_supervisor"), " ", h("span", { class: "mono muted" }, w.supervisor.task), ": ",
          w.verdict ? t("fl_verdict_" + w.verdict) : t("fl_st_" + w.supervisor.state)) : null)));
  }
  function floorStation(st, orch) {
    const kv = h("dl", { class: "kv floor-kv" });
    const row = (key, ...value) => kv.append(h("dt", null, t(key)), h("dd", null, ...value));
    if (st.model) row("fl_model", modelText(st.model));
    if (st.kind !== "gate") {
      row("fl_receives", st.received.length ? h("span", { class: "mono small break" }, st.received.join(", "))
        : st.inputs.length ? h("span", { class: "muted" }, tf("fl_from", { from: st.inputs.join(", ") })) : h("span", { class: "muted" }, t("fl_from_start")));
      row("fl_produces", st.produced.length ? h("ul", { class: "floor-art" }, st.produced.map((a) => h("li", null,
        h("span", { class: "mono small break" }, a.id), a.sha256 ? [" ", h("span", { class: "mono muted small", title: a.sha256 }, "sha " + short(a.sha256))] : null)))
        : h("span", { class: "muted" }, t("fl_nothing_yet")));
    } else {
      row("fl_reviews", h("span", { class: "mono" }, st.inputs.join(", ")));
      if (st.decision) row("fl_decided", (st.decided_by ? st.decided_by + ": " : "") + t("fl_dec_" + st.decision));
    }
    if (st.calls) row("fl_work", tf("fl_calls", { n: st.calls, tin: st.tokens_in, tout: st.tokens_out }), " · ", money(st.cost_usd));
    if (st.cancelled) row("fl_cancelled_why", cancelText(st.cancelled));
    const stateKey = "fl_st_" + st.floor_state;
    return h("li", { class: "floor-st fk-" + st.kind + " fs-" + st.floor_state + (st.current ? " is-current" : ""), id: "floor-" + st.id },
      h("div", { class: "row spread" },
        h("strong", null, h("span", { "aria-hidden": "true" }, FLOOR_ICON[st.kind] || "•"), " ", stationName(null, st.id, st.kind), " ", h("span", { class: "muted small" }, t("k_" + st.kind))),
        chip(t(stateKey), FLOOR_CHIP[st.floor_state] || "")),
      h("p", { class: "small floor-role" }, st.role),
      kv,
      st.attempts > 1 ? h("p", { class: "muted small" }, tf("fl_attempts", { n: st.attempts })) : null,
      floorOrchestration(orch));
  }
  function floorSection(floor) {
    if (!floor) return null;
    // Rows in line order: one station each, or a parallel group (ADR 0016) side by side.
    const byId = new Map(floor.stations.map((st) => [st.id, st]));
    const orchOf = (st) => (floor.orchestrations || []).find((o) => o.station === st.id);
    const rows = floor.lanes && floor.lanes.length ? floor.lanes : floor.stations.map((st) => [st.id]);
    const items = [];
    rows.forEach((ids, i) => {
      const row = ids.map((id) => byId.get(id)).filter(Boolean);
      if (!row.length) return;
      if (i) {
        const from = [...new Set(floor.handoffs.filter((x) => ids.includes(x.target) && !ids.includes(x.source) && x.artifacts.length).map((x) => x.source))];
        items.push(h("li", { class: "floor-arrow" }, h("span", { "aria-hidden": "true" }, row.length > 1 ? "⇊" : "↓"), from.length ? " " + tf("fl_handoff", { from: from.join(", ") }) : ""));
      }
      if (row.length === 1) items.push(floorStation(row[0], orchOf(row[0])));
      const info = (floor.groups || []).find((g) => g.group === row[0].group);
      if (row.length > 1) items.push(h("li", { class: "floor-group" },
        h("p", { class: "small muted floor-group-label" }, h("span", { "aria-hidden": "true" }, "⇉ "), tf("fl_parallel", { n: row.length, group: row[0].group || "" }),
          info && info.max_parallel && info.max_parallel < row.length ? [" · ", tf("fl_parallel_max", { n: info.max_parallel })] : null,
          info && info.outcome ? [" · ", t("fl_group_" + info.outcome)] : null),
        h("ol", { class: "floor-parallel", "aria-label": tf("fl_parallel", { n: row.length, group: row[0].group || "" }) }, row.map((st) => floorStation(st)))));
    });
    const working = floor.agents_working || 0;
    return h("section", { class: "card floor", id: "floor" },
      h("h2", null, "🏭 ", t("fl_title")),
      h("p", { class: "muted small" }, t("fl_intro")),
      h("p", { class: "floor-count", "aria-live": "polite" }, h("span", { "aria-hidden": "true" }, "🤖 "), h("strong", null, String(working)), " ", t(working === 1 ? "fl_agents_now_one" : "fl_agents_now")),
      h("p", { class: "chips floor-legend" }, ["agent", "inspector", "tool", "gate"].map((k) => chip((FLOOR_ICON[k]) + " " + t("fl_kind_" + k), ""))),
      h("ol", { class: "floor-line", "aria-label": t("fl_title") }, items));
  }
  /** Everyone at work right now, across runs (Runs page). */
  async function atWorkNow() {
    let now;
    try {
      now = await api("GET", "/visual/floor?lang=" + enc(state.lang));
    } catch (_) {
      return null;
    }
    const tileOf = (n, key) => h("div", { class: "floor-tile" }, h("strong", null, String(n)), h("span", { class: "small muted" }, t(key)));
    return h("section", { class: "card at-work", id: "at-work" },
      h("h2", null, "🏭 ", t("fl_now_title")),
      h("div", { class: "row floor-tiles" }, tileOf(now.active_runs, "fl_now_runs"), tileOf(now.agents_working, "fl_now_agents"), tileOf(now.tools_working, "fl_now_tools"), tileOf(now.gates_waiting, "fl_now_gates")),
      now.workers.length ? h("ul", { class: "floor-workers" }, now.workers.map((w) => h("li", null,
        h("span", { "aria-hidden": "true" }, FLOOR_ICON[w.kind] || "•"), " ", h("strong", { class: "mono" }, w.station), " ",
        chip(t(w.floor_state === "deciding" ? "fl_st_deciding" : "fl_st_working"), w.floor_state === "deciding" ? "wait" : "info"), " · ",
        link(["runs", w.run_id], w.run_id), " · ", w.line_title, w.model ? [" · ", h("span", { class: "small" }, modelText(w.model))] : null)))
        : h("p", { class: "muted" }, t("fl_now_none")),
      h("p", { class: "muted small" }, t("fl_now_note")));
  }

  // ---------------------------------------------------------------- run detail
  function dataSummary(data) {
    const list = h("dl", { class: "kv" });
    for (const [key, value] of Object.entries(data || {})) {
      let text;
      if (typeof value === "string") text = /^[0-9a-f]{64}$/.test(value) ? short(value) : value;
      else if (value === null || typeof value !== "object") text = String(value);
      else if (Array.isArray(value)) text = value.map((v) => (typeof v === "string" ? v : JSON.stringify(v))).join(", ");
      else text = Object.entries(value).map(([k, v]) => k + "=" + (typeof v === "string" && /^[0-9a-f]{64}$/.test(v) ? short(v) : JSON.stringify(v))).join(", ");
      if (text.length > 400) text = text.slice(0, 400) + "…";
      list.append(h("dt", null, visibleText(key)), h("dd", null, text ? visibleText(text) : "–"));
    }
    return list;
  }

  function verifyCard(runId, result) {
    const box = h("section", { class: "card" }, h("h2", null, t("verify_title")));
    const body = h("div", null);
    function show(v) {
      body.replaceChildren(
        ...[h("p", { class: v.ok ? "ok-text" : "error" }, v.ok ? "✔ " + t("verify_ok") : "✖ " + t("verify_fail")),
        v.error ? alertBox(v.error) : null,
        h("p", { class: "muted small" }, String(v.records), " ", t("records"), " · ", t("head"), " ", h("span", { class: "mono", title: v.head || "" }, v.head ? short(v.head) : "–"), " · ", v.sealed ? t("sealed") : t("open_chain")),
        h("p", { class: "muted small" }, v.anchored ? t("anchored") : t("not_anchored"))].filter(Boolean)
      );
    }
    show(result);
    const again = h("button", {
      type: "button",
      on: {
        click: async () => {
          again.disabled = true;
          try {
            show(await api("GET", "/runs/" + enc(runId) + "/audit/verify"));
          } catch (err) {
            body.replaceChildren(alertBox(err.message));
          } finally {
            again.disabled = false;
          }
        },
      },
    }, t("verify_again"));
    box.append(body, h("div", { class: "actions" }, again));
    return box;
  }

  function andonButtons(run, after) {
    const box = h("div", { class: "actions" });
    if (!run.live || ["completed", "rejected", "failed"].includes(run.status)) return box;
    if (run.andon && can("release_andon")) {
      box.append(tip(h("button", { type: "button", class: "primary", on: { click: () => releaseRun(run, after) } }, t("release_run")), t("tip_andon_release")));
    } else if (!run.andon && can("pull_andon")) {
      box.append(tip(h("button", { type: "button", class: "danger", on: { click: () => stopRun(run, after) } }, "⛔ ", t("stop_run")), t("tip_andon_pull")));
    }
    return box;
  }

  function timelineControls(run) {
    const select = h("select", { id: "timeline-filter", on: { change: () => {
      state.timeline.types = select.value;
      state.timeline.offset = 0;
      route();
    } } }, TIMELINE_FILTERS.map(([value, key]) => h("option", { value, selected: value === state.timeline.types }, t(key))));
    const first = run.timeline_total ? run.timeline_offset + 1 : 0;
    const last = run.timeline_offset + run.timeline.length;
    const move = (offset) => () => {
      state.timeline.offset = Math.max(0, offset);
      route();
    };
    return h("div", { class: "row spread timeline-controls" },
      h("label", { for: "timeline-filter", class: "sr-only" }, t("filter")),
      select,
      h("span", { class: "muted small" }, first + "–" + last + " / " + run.timeline_total),
      h("span", { class: "row" },
        h("button", { type: "button", disabled: run.timeline_offset === 0, on: { click: move(run.timeline_offset - TIMELINE_PAGE) } }, "‹ " + t("previous")),
        h("button", { type: "button", disabled: run.timeline_next === null, on: { click: move(run.timeline_next || 0) } }, t("next") + " ›")));
  }

  async function renderRun(runId) {
    if (state.timeline.run !== runId) state.timeline = { run: runId, offset: 0, types: "" };
    const query = "?offset=" + state.timeline.offset + "&limit=" + TIMELINE_PAGE + "&types=" + enc(state.timeline.types);
    const [run, verify] = await Promise.all([api("GET", "/runs/" + enc(runId) + query), api("GET", "/runs/" + enc(runId) + "/audit/verify")]);
    const [coach, floor] = await Promise.all([run.status === "failed" ? coachFor(runId) : null, floorFor(runId)]);
    const summary = h(
      "section",
      { class: "card" },
      h("div", { class: "row spread" }, h("h1", { class: "mono break" }, run.id), statusChip(run.status)),
      h("dl", { class: "kv" },
        h("dt", null, t("line")), h("dd", null, run.line_title),
        h("dt", null, t("started_by")), h("dd", null, run.triggered_by),
        h("dt", null, t("started_at")), h("dd", null, when(run.started_at)),
        run.end_reason ? [h("dt", null, t("end_reason")), h("dd", null, endReason(run, coach))] : null),
      h("div", { class: "chips" }, provenanceChips(run), simChip(run), notifyChip(run), run.live ? null : chip(t("history"), "warn")),
      costMeter(run),
      run.andon ? h("p", { class: "andon-flag" }, "⛔ ", t("andon_on"), ": ", run.andon.reason, " (", run.andon.automatic ? t("automatic") : t("by") + " " + run.andon.by, ")") : null,
      run.pending_gate ? h("p", null, t("waiting_at"), " ", h("strong", { class: "mono" }, run.pending_gate.gate_id), " · ", link(["gates", run.id], t("review"))) : null,
      floor ? h("p", null, h("button", { type: "button", class: "link-btn", id: "to-floor", on: { click: () => { const el = $("floor"); if (el) el.scrollIntoView({ block: "start" }); } } }, "🏭 " + t("fl_open") + " ↓")) : null,
      andonButtons(run, () => route())
    );
    const costs = h("section", { class: "card" }, h("h2", null, t("costs_title")));
    if (run.costs.length) {
      costs.append(
        h("div", { class: "table-wrap" },
          h("table", null,
            h("thead", null, h("tr", null, h("th", { scope: "col" }, t("station")), h("th", { scope: "col" }, t("model")), h("th", { scope: "col" }, t("calls")), h("th", { scope: "col" }, t("tokens")), h("th", { scope: "col" }, t("cost")))),
            h("tbody", null, run.costs.map((c) => h("tr", null, h("td", { class: "mono" }, c.station), h("td", null, c.model), h("td", { class: "num" }, String(c.calls)), h("td", { class: "num" }, c.tokens_in + " / " + c.tokens_out), h("td", { class: "num" }, money(c.cost_usd)))))))
      );
    } else costs.append(h("p", { class: "muted" }, t("no_costs")));
    const timeline = h(
      "section",
      { class: "card" },
      h("h2", null, t("timeline_title")),
      timelineControls(run),
      h("ol", { class: "timeline" },
        run.timeline.map((r) =>
          h("li", { class: "event ev-" + r.type.split(".")[0] },
            h("div", { class: "row spread" }, h("span", { class: "mono" }, "#" + r.seq + " " + r.type), h("time", { datetime: r.ts, class: "muted small" }, when(r.ts))),
            h("p", { class: "small" }, t("by"), " ", h("strong", null, r.actor), r.simulated ? " · " + t("simulated") : ""),
            dataSummary(r.data))))
    );
    await loadUseCases();
    const story = storyBlock(run.line, { card: true, id: "run-story", current: run.pending_gate ? run.pending_gate.gate_id : null });
    return h("div", null, h("p", null, link(["runs"], "← " + t("back"))), summary, writeCard(run.write), floorSection(floor), story, verifyCard(run.id, verify), costs, timeline);
  }

  // -------------------------------------------------------------------- gates
  async function renderGates() {
    const gates = await api("GET", "/gates");
    const sod = await linesByKey();
    return h(
      "div",
      null,
      h("h1", null, t("gates_title")),
      can("decide_gate") ? null : h("p", { class: "note" }, t("no_decide")),
      gates.length
        ? h("div", { class: "grid" }, gates.map((g) =>
          h("article", { class: "card" + (blockedReason(g, sod) ? " gate-blocked" : "") },
            h("div", { class: "row spread" }, h("h3", null, gateName(g.line, g.gate_id)), h("span", { class: "chips" }, provenanceChips(g), notifyChip(g))),
            h("p", { class: "muted" }, g.line_title, " · ", h("span", { class: "mono" }, g.run_id)),
            h("p", { class: "muted small" }, t("started_by"), " ", g.triggered_by, " · ", String(g.artifacts), " ", t("artifacts_n")),
            blockedReason(g, sod) ? h("p", { class: "chips" }, chip("👥 " + t("needs_other_person"), "wait")) : null,
            h("div", { class: "actions" }, link(["gates", g.run_id], blockedReason(g, sod) ? t("view_only") : t("review"))))))
        : h("p", { class: "muted" }, t("no_gates"))
    );
  }

  function provenance(a) {
    const chips = h("div", { class: "chips" });
    if (a.ai_generated) chips.append(tip(chip("🤖 " + t("ai_label"), "ai"), t("tip_ai")));
    if (a.advisory) chips.append(tip(chip(t("advisory_label"), "advisory"), t("tip_advisory")));
    if (a.edited_by) chips.append(chip("✍ " + t("human_label"), "human"));
    if (!a.ai_generated && !a.edited_by) chips.append(chip(t("tool_label"), ""));
    chips.append(chip(a.status, ""));
    return chips;
  }

  function artifactCard(a, opts) {
    const card = h("article", { class: "card artifact" + (a.ai_generated ? " is-ai" : "") });
    card.append(...[
      h("h3", { class: "mono break" }, a.id),
      provenance(a),
      a.advisory ? h("p", { class: "advisory-text" }, t("advisory_text")) : a.ai_generated && opts.review ? h("p", { class: "advisory-text" }, t("ai_proposal")) : null,
      h("dl", { class: "kv" },
        h("dt", null, t("station")), h("dd", null, stationName(null, a.station_id, a.station_kind), " (", t("k_" + a.station_kind), ")"),
        h("dt", null, t("produced_by")), h("dd", { class: "mono" }, a.produced_by),
        a.edited_by ? [h("dt", null, t("edited_by")), h("dd", { class: "mono" }, a.edited_by)] : null,
        a.decided_by ? [h("dt", null, t("decided_by")), h("dd", { class: "mono" }, a.decided_by)] : null,
        h("dt", null, t("hash_server")), h("dd", { class: "mono hash" }, a.content_sha256),
        opts.review || "_seen" in a ? [h("dt", null, t("hash_seen")), h("dd", { class: "mono hash" }, a._seen || "–", " ",
          a._seen === a.content_sha256 && a.intact ? tip(chip("✔ " + t("hash_ok"), "ok"), t("tip_hash_ok")) : tip(chip("✖ " + t("hash_bad"), "bad"), t("tip_hash_bad")))] : null),
    ].filter((x) => x !== null)); // DOM append would turn null into the text "null"
    if (!a.intact) card.append(alertBox(t("not_intact")));
    if (a.content !== null && a.content !== undefined) {
      const hidden = countHidden(a.content);
      if (hidden) card.append(alertBox(t("hidden_warning") + " (" + hidden + ")"));
      const pre = h("pre", { class: "content", tabindex: 0, "aria-label": a.id }, visibleText(prettyJson(a.content)));
      if (opts.collapsed) {
        // ADR 0025: a message of the closure, opened on request; the decision records which.
        const box = h("details", { class: "opened-check" }, h("summary", null, t("open_to_check")), pre);
        box.addEventListener("toggle", () => { if (box.open && opts.onOpen) opts.onOpen(a.id); });
        card.append(box);
      } else card.append(pre);
    } else if (opts.bound) card.append(alertBox(t("acts_on_large")));
    else card.append(h("p", { class: "muted small" }, t("content_hidden")));
    if (!opts.review && opts.bound === undefined && "_seen" in a) card.append(h("p", { class: "muted small" }, t("context_not_bound")));
    return card;
  }

  // ADR 0027: the automatic evaluator's attempts, verdicts and diffs. Every one is shown in
  // full and bound to the decision (seen_evaluation_sha256); those never opened are recorded
  // as unopened. A verdict is advisory: it approves nothing.
  function evaluationSection(gate) {
    if (!gate.evaluation || !gate.evaluation.length) return null;
    return h("section", { class: "card evaluation", id: "evaluation" },
      h("h2", null, t("eval_title")),
      h("p", { class: "advisory-text" }, t("eval_intro")),
      gate.evaluation.map((loop) => h("div", { class: "eval-loop" },
        h("h3", null, stationName(gate.line, loop.station, "agent"), " · ", t("eval_ended_" + (loop.ended || "open")), " · ", tf("eval_attempts", { n: loop.attempts.length })),
        loop.attempts.map((at) => {
          const ids = [at.verdict.id, ...(at.under_review ? [] : at.artifacts.map((a) => a.id))];
          const box = h("details", { class: "card eval-attempt eval-" + at.outcome },
            h("summary", null, tf("eval_attempt", { n: at.auto_attempt }), " ",
              chip(t("eval_outcome_" + at.outcome), at.outcome === "pass" ? "ok" : "bad"),
              at.failing.length ? h("span", { class: "mono small" }, " " + at.failing.join(", ")) : null,
              at.under_review ? h("span", { class: "muted" }, " · " + t("eval_under_review")) : null),
            artifactCard(at.verdict, { review: false, bound: true }),
            at.diff ? h("div", null, h("h4", null, t("eval_diff")), h("pre", { class: "content diff", tabindex: 0, "aria-label": t("eval_diff") }, visibleText(at.diff))) : null,
            at.under_review ? h("p", { class: "muted small" }, t("eval_see_above")) : at.artifacts.map((a) => artifactCard(a, { review: false, bound: true })));
          box.addEventListener("toggle", () => {
            if (box.open) ids.forEach((id) => gate._openedEval.add(id));
          });
          return box;
        }))));
  }

  // ADR 0026, decision 7: the documents a person supplied, shown in full or plainly marked as
  // not read in full. Never implies that anyone read them.
  function documentsSection(gate) {
    const docs = [...(gate.acts_on || []), ...gate.context].filter((a, i, all) => a.run_input && all.indexOf(a) === i);
    if (!docs.length) return null;
    return h("section", { class: "card documents", id: "documents" },
      h("h2", null, t("doc_title")),
      docs.map((a) => {
        const shown = a.content !== null && a.content !== undefined;
        return h("div", { class: "document" },
          shown ? h("p", { class: "note" }, "✔ ", t("doc_shown")) : alertBox(t("doc_not_read")),
          artifactCard(a, { review: false, bound: shown }));
      }));
  }

  // ADR 0009: the write/external steps after this gate and what they will read.
  function sideEffectsSection(gate) {
    if (!gate.side_effects || !gate.side_effects.length) return null;
    return h("section", { class: "card" },
      h("h2", null, t("effects_title")),
      h("ul", null, gate.side_effects.map((e) => h("li", null,
        h("span", { class: "mono" }, e.station_id), " (", e.side_effect, ") ", t("effects_reads"), ": ",
        h("span", { class: "mono break" }, e.reads.join(", ") || "–"),
        e.pending.length ? [h("br"), t("effects_pending"), " ", h("span", { class: "mono" }, e.pending.join(", "))] : null))),
      gate.acts_on.map((a) => artifactCard(a, { review: false, bound: true })),
      initialCard(gate.initial));
  }

  // Every station can read the run's initial data: shown and bound with the side effects.
  function initialCard(init) {
    if (!init) return null;
    const card = h("article", { class: "card artifact" },
      h("h3", null, t("initial_title")),
      h("dl", { class: "kv" },
        h("dt", null, t("hash_server")), h("dd", { class: "mono hash" }, init.sha256),
        "_seen" in init ? [h("dt", null, t("hash_seen")), h("dd", { class: "mono hash" }, init._seen || "–", " ",
          init._seen === init.sha256 ? chip("✔ " + t("hash_ok"), "ok") : chip("✖ " + t("hash_bad"), "bad"))] : null));
    if (init.content !== null && init.content !== undefined) {
      card.append(h("pre", { class: "content", tabindex: 0, "aria-label": t("initial_title") }, visibleText(prettyJson(init.content))));
    } else card.append(alertBox(t("acts_on_large")));
    return card;
  }

  /** The files an approval saves (ADR 0031): destination by its label, name and full text. */
  function writesSection(gate) {
    if (!gate.writes || !gate.writes.length) return null;
    return h("section", { class: "card", id: "gate-writes" },
      h("h2", null, "💾 ", t("write_title")),
      gate.writes.map((w) => {
        if (w.code) return h("div", null, h("p", null, t("write_to"), " ", h("strong", null, w.label || w.connector)), alertBox(t("write_blocked") + " " + writeCode(w.code)));
        return h("article", { class: "artifact" },
          h("p", null, t("write_intro")),
          h("dl", { class: "kv" },
            h("dt", null, t("write_to")), h("dd", null, h("strong", null, w.label || w.connector)),
            h("dt", null, t("write_name")), h("dd", { class: "mono break" }, w.write.name),
            h("dt", null, t("write_hash")), h("dd", { class: "mono hash" }, w.write.content_sha256, " ",
              w._ok ? chip("✔ " + t("hash_ok"), "ok") : chip("✖ " + t("hash_bad"), "bad"))),
          h("pre", { class: "content", tabindex: 0, "aria-label": w.write.name }, visibleText(w.content)));
      }));
  }
  const WRITE_CODES = ["target_missing", "target_unsafe", "target_changed", "not_approved", "permission_denied", "conflict", "too_large", "no_space", "unsupported_shape", "verify_failed", "internal"];
  const writeCode = (code) => (WRITE_CODES.includes(code) ? t("wc_" + code) : String(code));

  /** What happened to the run's file, and what a person has to do (ADR 0031, decision 6). */
  function writeCard(w) {
    if (!w) return null;
    const bad = w.state !== "saved" && w.state !== "writing";
    return h("section", { class: "card", id: "run-write" },
      h("h2", null, "💾 ", t("write_run_title")),
      h("p", { class: bad ? "error" : null, role: bad ? "alert" : null }, t("ws_" + w.state)),
      w.code && bad ? h("p", null, writeCode(w.code)) : null,
      h("dl", { class: "kv" },
        h("dt", null, t("write_to")), h("dd", null, w.label || w.connector),
        w.name ? [h("dt", null, t("write_name")), h("dd", { class: "mono break" }, w.name)] : null,
        w.content_sha256 ? [h("dt", null, t("write_hash")), h("dd", { class: "mono hash" }, w.content_sha256)] : null),
      w.state === "unknown" || w.state === "unresolved" ? h("p", { class: "note" }, t("write_look")) : null);
  }

  async function renderGate(runId) {
    let gate;
    try {
      gate = await api("GET", "/runs/" + enc(runId) + "/gate");
    } catch (err) {
      if (err.status === 404) return h("div", null, h("p", null, link(["gates"], "← " + t("back"))), h("p", { class: "note" }, t("gate_gone")));
      throw err;
    }
    const hashing = cryptoReady();
    let consistent = hashing;
    const seen = {};
    for (const a of gate.artifacts) {
      a._seen = hashing ? await sha256hex(a.content) : null;
      seen[a.id] = a._seen;
      if (a._seen !== a.content_sha256 || !a.intact) consistent = false;
    }
    // ADR 0009: what the side-effect steps will read is shown expanded, hashed as displayed and
    // bound (seen_context_sha256); what is too large to show is recorded as unseen. Collapsed
    // context is checked but only shown, never bound: it may hold superseded versions.
    const seenContext = {};
    const unseen = [];
    const effects = gate.side_effects && gate.side_effects.length;
    // ADR 0026: a supplied document is always one or the other: shown in full and bound, or
    // recorded as not read in full. The server refuses a decision that says neither.
    for (const a of [...(gate.acts_on || []), ...gate.context]) {
      if (!a.intact) consistent = false; // even when the content is not shown
      if (a.content === null || a.content === undefined) {
        if (((gate.acts_on || []).includes(a) || a.run_input) && !unseen.includes(a.id)) unseen.push(a.id);
        continue;
      }
      a._seen = hashing ? await sha256hex(a.content) : null;
      if (a._seen !== a.content_sha256) consistent = false;
      if ((gate.acts_on || []).includes(a) || a.run_input) {
        // Shown but not bindable (security review, item 11): recorded as not read in full,
        // never left out, which the server would refuse.
        if (a.bindable) seenContext[a.id] = a._seen;
        else if (!unseen.includes(a.id)) unseen.push(a.id);
      }
    }
    // ADR 0027: every returned attempt and verdict, hashed as displayed and bound.
    gate._seenEval = {};
    gate._openedEval = new Set(); // evaluation attempts opened (ADR 0027)
    for (const loop of gate.evaluation || []) {
      for (const at of loop.attempts) {
        for (const a of [at.verdict, ...(at.under_review ? [] : at.artifacts)]) {
          a._seen = hashing ? await sha256hex(a.content) : null;
          if (a._seen !== a.content_sha256 || !a.intact) consistent = false;
          gate._seenEval[a.id] = a._seen;
        }
      }
    }
    const expectedEval = Object.keys(gate.evaluation_sha256 || {}).sort().join(",");
    if (Object.keys(gate._seenEval).sort().join(",") !== expectedEval) consistent = false;
    if (effects && gate.initial) {
      if (gate.initial.content !== null && gate.initial.content !== undefined) {
        gate.initial._seen = hashing ? await sha256hex(gate.initial.content) : null;
        if (gate.initial._seen !== gate.initial.sha256) consistent = false;
        seenContext["@initial"] = gate.initial._seen;
      }
    }
    // ADR 0031: the file an approval saves, hashed as displayed and bound. What cannot be
    // prepared, or does not match, disables the approval only: an edit or a rejection repairs it.
    gate._seenWrites = {};
    gate._canApprove = true;
    for (const w of gate.writes || []) {
      if (w.code || !w.write || typeof w.content !== "string") {
        gate._canApprove = false;
        continue;
      }
      const text = hashing ? await sha256hex(w.content) : null;
      const whole = hashing ? await sha256hex(canonicalFlat(w.write)) : null;
      w._ok = hashing && text === w.write.content_sha256 && whole === w.write_sha256;
      if (!w._ok) gate._canApprove = false;
      gate._seenWrites[w.station] = whole;
    }
    // ADR 0025: at an end gate the orchestration's messages are shown collapsed; what is not
    // under the closure (the bundle) is shown in full and counts as opened.
    const closure = new Set(gate.closure || []);
    const opened = new Set(gate.artifacts.filter((a) => !closure.has(a.id)).map((a) => a.id));
    gate._opened = opened;
    await loadUseCases();
    state.view = "gate"; // never auto-refreshed: the content under review must not move
    const wrap = h("div", null,
      h("p", null, link(["gates"], "← " + t("back"))),
      h("section", { class: "card" },
        h("h1", null, t("gate_title"), ": ", gateName(gate.line, gate.gate_id)),
        h("p", { class: "muted" }, gate.line_title, " · ", link(["runs", gate.run_id], gate.run_id), " · ", t("started_by"), " ", gate.triggered_by),
        h("p", { class: "muted small" }, t("reviews"), ": ", gate.reviews.join(", "), " · ", t("on_reject"), ": ", gate.on_reject === "end" ? t("end_run") : t("retry_from") + " " + gate.on_reject),
        gateStory(gate.line, gate.gate_id) ? h("p", { class: "note gate-story", id: "gate-story" }, h("strong", null, t("story_decide_here")), " ", gateStory(gate.line, gate.gate_id)) : null,
        storyBlock(gate.line, { current: gate.gate_id })),
      hashing ? null : alertBox(t("no_crypto")),
      h("h2", null, t("reviewing")),
      closure.size ? h("p", { class: "note" }, tf("closure_note", { n: closure.size })) : null,
      gate.artifacts.map((a) => artifactCard(a, { review: true, collapsed: closure.has(a.id), onOpen: (id) => opened.add(id) })),
      documentsSection(gate),
      evaluationSection(gate),
      sideEffectsSection(gate),
      writesSection(gate));
    const otherContext = gate.context.filter((a) => !a.run_input);
    if (otherContext.length) {
      wrap.append(h("details", { class: "card" }, h("summary", null, t("context_title"), " (", String(otherContext.length), ")"),
        otherContext.map((a) => artifactCard(a, { review: false }))));
    }
    await loadUseCases();
    const blocked = blockedReason(gate, await linesByKey());
    const gateCoach = await coachFor(gate.run_id);
    if (gateCoach && gateCoach.check_warning) {
      wrap.append(h("p", { class: "error check-warning", role: "alert" }, "⚠ ", plain(gateCoach.check_warning)));
    }
    const deciders = blocked ? await demoDeciders(gate) : null;
    wrap.append(decisionForm(gate, seen, seenContext, unseen, consistent && !blocked, { blocked, deciders }));
    if (blocked || !can("decide_gate")) {
      const sim = await simulateBox(gate);
      if (sim) wrap.append(sim);
    }
    return wrap;
  }

  /** Demo mode only: a presenter who is alone lets a demo person decide, with a scripted
   * behaviour. The engine decides as that person, with every check (ADR 0020). */
  async function simulateBox(gate) {
    if (!(await demoPeople())) return null;
    let people;
    try {
      people = (await api("GET", "/demo/runs/" + enc(gate.run_id) + "/gate/people")).people;
    } catch (_) {
      return null;
    }
    if (!people.length) return null;
    const who = h("select", { id: "sim-person" }, people.map((p) => h("option", { value: p }, p)));
    const how = h("select", { id: "sim-behaviour" },
      ["careful", "rubber_stamp", "reject"].map((b) => h("option", { value: b }, t("sim_" + b))));
    const note = h("textarea", { id: "sim-note", rows: 2, maxLength: 2000, placeholder: t("sim_note_ph") });
    note.value = suggestedNote(gate.line, gate.gate_id); // only ever sent with "reject"
    const noteRow = h("div", { hidden: true }, h("label", { for: "sim-note" }, t("note")), note, suggestButton(gate, note));
    const error = h("div", { "aria-live": "assertive" });
    const button = h("button", { type: "button", class: "primary", id: "sim-go" });
    const label = () => button.replaceChildren(tf("sim_go", { person: who.value }));
    const hint = h("p", { class: "small muted", id: "sim-hint" });
    const describe = () => {
      hint.replaceChildren(t("sim_" + how.value + "_t"));
      noteRow.hidden = how.value !== "reject";
      label();
    };
    who.addEventListener("change", describe);
    how.addEventListener("change", describe);
    button.addEventListener("click", async () => {
      button.disabled = true;
      error.replaceChildren();
      try {
        const out = await api("POST", "/demo/runs/" + enc(gate.run_id) + "/gates/" + enc(gate.request_id) + "/simulate",
          { behaviour: how.value, note: note.value, person: who.value });
        toast(tf("sim_done", { person: out.person, decision: t(out.decision === "approve" ? "sim_approved" : "sim_rejected"), note: out.note }), out.decision === "approve" ? "ok" : "");
        location.hash = "#/runs/" + enc(gate.run_id);
      } catch (err) {
        error.append(refusalBox(err));
        button.disabled = false;
      }
    });
    describe();
    return h("section", { class: "card simulate", id: "simulate" },
      h("h2", null, "🎭 ", t("sim_title")),
      h("p", null, t("sim_intro")),
      h("div", { class: "row" },
        h("label", { for: "sim-person" }, t("sim_person")), who,
        h("label", { for: "sim-behaviour" }, t("sim_behaviour")), how),
      hint, noteRow,
      h("div", { class: "actions" }, button),
      error);
  }

  function decisionForm(gate, seen, seenContext, unseen, consistent, why) {
    const box = h("section", { class: "card decision", id: "decision" }, h("h2", null, t("decision_title")));
    if (!can("decide_gate")) {
      box.append(h("p", { class: "note" }, t("no_decide")));
      return box;
    }
    if (why && why.blocked) {
      const names = why.deciders && why.deciders.length ? why.deciders.join(t("or_word")) : "";
      box.append(h("div", { class: "note blocked-note", id: "blocked-why", role: "note" },
        h("p", null, h("strong", null, "👥 " + t(why.blocked === "sod_started" ? "blocked_started" : "blocked_edited"))),
        names ? h("p", null, t("blocked_demo") + " " + names + ". ", h("a", { href: "/visual#/guide" }, t("blocked_how"))) : null));
    }
    const note = h("textarea", { id: "note", rows: 3, maxLength: 4000, "aria-describedby": "note-hint" });
    const error = h("div", { "aria-live": "assertive" });
    const editors = gate.artifacts.map((a) => ({ id: a.id, original: a.content, area: h("textarea", { class: "mono editor", rows: 14, spellcheck: false, "aria-label": t("edit") + " " + a.id, value: prettyJson(a.content) }) }));
    const editBox = h("div", { class: "editors", hidden: true },
      h("p", { class: "note" }, t("edit_hint")),
      editors.map((e) => h("div", null, h("p", { class: "mono small" }, e.id), e.area)));
    const buttons = [];
    // ADR 0031: a file that cannot be prepared, or not shown exactly, cannot be approved.
    const saves = gate.writes && gate.writes.length;
    const approveIt = () => send({ decision: "approve", note: note.value, seen_sha256: seen, ...(saves ? { seen_writes_sha256: gate._seenWrites } : {}) });
    const allowed = (handler) => consistent && (handler !== approveIt || gate._canApprove);
    const button = (label, cls, handler) => {
      const b = h("button", { type: "button", class: cls, disabled: !allowed(handler), "aria-describedby": why && why.blocked ? "blocked-why" : null, on: { click: handler } }, label);
      b._handler = handler;
      buttons.push(b);
      return b;
    };
    async function send(body) {
      if (Object.keys(seenContext).length) body.seen_context_sha256 = seenContext;
      if (unseen.length) body.unseen_context = unseen;
      if (Object.keys(gate.evaluation_sha256 || {}).length) {
        body.seen_evaluation_sha256 = gate._seenEval;
        const unopened = Object.keys(gate._seenEval).filter((id) => !gate._openedEval.has(id));
        body.unopened = unopened; // always sent: an omitted list records nothing as opened
      }
      if (gate.closure && gate.closure.length) body.opened = [...gate._opened];
      error.replaceChildren();
      buttons.forEach((b) => (b.disabled = true));
      state.busy = true;
      try {
        await api("POST", "/runs/" + enc(gate.run_id) + "/gates/" + enc(gate.request_id) + "/decision", body);
        toast(t("decided"), "ok");
        location.hash = "#/runs/" + enc(gate.run_id);
      } catch (err) {
        error.replaceChildren(refusalBox(err));
        buttons.forEach((b) => (b.disabled = !allowed(b._handler)));
      } finally {
        state.busy = false;
      }
    }
    const approve = button("✔ " + t(saves ? "approve_save" : "approve"), "primary", approveIt);
    const whyOff = why && why.blocked ? tf("tip_blocked", { why: t(why.blocked === "sod_started" ? "why_sod_started" : "why_sod_edited") }) : "";
    const decisionTip = (el, key) => tip(el, whyOff ? t(key) + " " + whyOff : t(key));
    decisionTip(approve, "tip_approve");
    const reject = button("✖ " + t("reject"), "danger", () => {
      if (!note.value.trim()) {
        note.setAttribute("aria-invalid", "true");
        error.replaceChildren(alertBox(t("note_required")));
        note.focus();
        return;
      }
      note.removeAttribute("aria-invalid");
      send({ decision: "reject", note: note.value, seen_sha256: seen });
    });
    decisionTip(reject, "tip_reject");
    const editToggle = button("✍ " + t("edit"), "", () => {
      editBox.hidden = !editBox.hidden;
      editToggle.textContent = editBox.hidden ? "✍ " + t("edit") : t("cancel_edit");
      submitEdit.hidden = editBox.hidden;
    });
    const submitEdit = button(t("submit_edit"), "primary", () => {
      const replacements = {};
      for (const e of editors) {
        const text = e.area.value;
        try {
          JSON.parse(text); // early feedback only; the server parses the text itself
        } catch (err) {
          error.replaceChildren(alertBox(t("invalid_json") + " (" + e.id + ")"));
          return;
        }
        if (text !== prettyJson(e.original)) replacements[e.id] = text;
      }
      if (!Object.keys(replacements).length) {
        error.replaceChildren(alertBox(t("nothing_changed")));
        return;
      }
      send({ decision: "edit", note: note.value, seen_sha256: seen, replacements });
    });
    submitEdit.hidden = true;
    decisionTip(editToggle, "tip_edit");
    decisionTip(submitEdit, "tip_submit_edit");
    box.append(
      h("label", { for: "note" }, t("note")),
      note,
      h("p", { id: "note-hint", class: "hint" }, t("note_hint")),
      suggestButton(gate, note) || "",
      editBox,
      error,
      h("div", { class: "actions decision-actions" }, approve, reject, editToggle, submitEdit)
    );
    return box;
  }

  // -------------------------------------------------------------------- Andon
  function confirmDialog({ title, text, budget }) {
    const dialog = $("confirm");
    const reason = $("confirm-reason");
    const budgetRow = $("confirm-budget-row");
    const budgetInput = $("confirm-budget");
    const error = $("confirm-error");
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    reason.value = "";
    budgetInput.value = "";
    budgetRow.hidden = !budget;
    $("confirm-budget-hint").textContent = budget && budget.required ? t("budget_needed") : "";
    budgetInput.required = !!(budget && budget.required);
    error.hidden = true;
    return new Promise((resolve) => {
      const form = $("confirm-form");
      function cleanup(result) {
        form.removeEventListener("submit", onSubmit);
        $("confirm-cancel").removeEventListener("click", onCancel);
        dialog.removeEventListener("cancel", onCancel);
        if (dialog.open) dialog.close();
        resolve(result);
      }
      function onSubmit(ev) {
        ev.preventDefault();
        const why = reason.value.trim();
        if (!why) {
          error.textContent = t("reason_required");
          error.hidden = false;
          return;
        }
        let extra = null;
        if (budget && budgetInput.value !== "") extra = Number(budgetInput.value);
        if (budget && budget.required && !(extra > 0)) {
          error.textContent = t("budget_needed_short");
          error.hidden = false;
          return;
        }
        cleanup({ reason: why, extra });
      }
      function onCancel(ev) {
        if (ev) ev.preventDefault();
        cleanup(null);
      }
      form.addEventListener("submit", onSubmit);
      $("confirm-cancel").addEventListener("click", onCancel);
      dialog.addEventListener("cancel", onCancel);
      dialog.showModal();
      reason.focus();
    });
  }

  async function andonAction(call) {
    state.busy = true;
    try {
      await call();
      toast(t("done"), "ok");
    } catch (err) {
      toast(err.message, "bad");
    } finally {
      state.busy = false;
      route();
    }
  }

  async function stopRun(run) {
    const answer = await confirmDialog({ title: t("confirm_stop"), text: run.id + " — " + t("confirm_stop_text") });
    if (answer) await andonAction(() => api("POST", "/runs/" + enc(run.id) + "/andon", { reason: answer.reason, confirm: true }));
  }

  async function releaseRun(run) {
    const required = !!(run.andon && run.andon.reason === "budget_exceeded");
    const answer = await confirmDialog({ title: t("confirm_release"), text: run.id + " — " + t("confirm_release_text"), budget: { required } });
    if (!answer) return;
    const body = { reason: answer.reason, confirm: true };
    if (answer.extra !== null) body.extra_budget_usd = answer.extra;
    await andonAction(() => api("POST", "/runs/" + enc(run.id) + "/andon/release", body));
  }

  async function renderAndon() {
    const data = await api("GET", "/andon");
    const global = h("section", { class: "card" + (data.global_andon ? " has-andon" : "") }, h("h1", null, t("andon_title")), h("p", { class: "muted" }, t("andon_intro")));
    if (data.global_andon) {
      global.append(h("p", { class: "andon-flag" }, "⛔ ", t("global_on"), ": ", data.global_andon.reason, " (", t("by"), " ", data.global_andon.by, ")"));
    } else global.append(h("p", null, t("global_off")));
    const actions = h("div", { class: "actions" });
    if (!can("pull_andon") && !can("release_andon")) global.append(tip(h("p", { class: "note" }, t("andon_no_perm")), t("tip_andon_need")));
    if (!data.global_andon && can("pull_andon")) {
      actions.append(h("button", { type: "button", class: "danger big", on: { click: async () => {
        const answer = await confirmDialog({ title: t("confirm_stop_all"), text: t("confirm_stop_all_text") });
        if (answer) await andonAction(() => api("POST", "/andon", { reason: answer.reason, confirm: true }));
      } } }, "⛔ ", t("stop_all")));
      tip(actions.lastChild, t("tip_andon_pull"));
    }
    if (data.global_andon && can("release_andon")) {
      actions.append(h("button", { type: "button", class: "primary big", on: { click: async () => {
        const answer = await confirmDialog({ title: t("confirm_release_all"), text: t("confirm_release_all_text") });
        if (answer) await andonAction(() => api("POST", "/andon/release", { reason: answer.reason, confirm: true }));
      } } }, t("release_all")));
      tip(actions.lastChild, t("tip_andon_release"));
    }
    global.append(actions);
    const list = data.runs.length
      ? h("div", { class: "grid" }, data.runs.map((run) => {
        const card = runCard(run);
        card.append(andonButtons(run));
        return card;
      }))
      : h("p", { class: "muted" }, t("no_active"));
    return h("div", null, global, h("h2", null, t("runs_title")), list);
  }

  // -------------------------------------------------------------------- lines
  async function renderLines() {
    state.lines = await api("GET", "/lines");
    return h("div", null,
      h("h1", null, t("lines_title")),
      h("p", { class: "muted" }, t("lines_intro")),
      state.lines.length ? state.lines.map((l) =>
        h("section", { class: "card" },
          h("div", { class: "row spread" }, h("h2", null, l.title), h("span", { class: "chips" }, provenanceChips(l))),
          h("p", { class: "muted" }, l.description),
          h("dl", { class: "kv" },
            h("dt", null, t("line")), h("dd", { class: "mono" }, l.line_name),
            h("dt", null, t("version")), h("dd", null, l.version),
            h("dt", null, t("budget")), h("dd", null, l.budget_usd ? money(l.budget_usd) : t("no_budget")),
            h("dt", null, tip(h("span", null, t("sod")), t("tip_sod"))), h("dd", null, l.separation_of_duties ? t("yes") : t("no")),
            h("dt", null, t("fingerprint")), h("dd", { class: "mono hash" }, l.fingerprint)),
          h("ol", { class: "stations" }, l.stations.map((s) =>
            h("li", { class: "station st-" + s.kind },
              h("div", { class: "row spread" }, h("strong", null, stationName(l.name, s.id, s.kind)), chip(t("k_" + s.kind), s.kind === "gate" ? "wait" : s.kind === "tool" ? "" : "ai")),
              s.kind === "gate"
                ? h("p", { class: "small" }, t("reviews"), ": ", s.reviews.join(", "), " · ", t("on_reject"), ": ", s.on_reject === "end" ? t("end_run") : t("retry_from") + " " + s.on_reject, " · ", t("max_retries"), ": ", String(s.max_retries))
                : h("p", { class: "small" }, s.inputs.length ? [t("reads"), ": ", s.inputs.join(", "), " · "] : null, t("side_effect"), ": ", s.side_effect)))))) : h("p", { class: "muted" }, t("no_lines")));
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

  /** Listen on an element of the page if it is there: a page cached before an update may lack
   * newer elements, and boot must still bring the Control Room up. */
  function listen(id, type, fn) {
    const el = $(id);
    if (el) el.addEventListener(type, fn);
  }
  async function boot() {
    state.lang = pickLang();
    applyTheme(load("magister.theme"));
    applyStatic();
    listen("lang", "change", (ev) => {
      state.lang = Object.prototype.hasOwnProperty.call(I18N, ev.target.value) ? ev.target.value : "en";
      save("magister.lang", state.lang);
      panel.local = false;
      panel.key = "";
      applyStatic();
      renderChrome();
      if ($("intro") && !$("intro").hidden) showIntro(state.introStep || 1);
      if (state.me) route();
      else renderLogin("");
    });
    listen("theme", "click", () => {
      const next = currentTheme() === "dark" ? "light" : "dark";
      applyTheme(next);
      save("magister.theme", next);
    });
    listen("logout", "click", signOut);
    listen("help", "click", () => showIntro(1));
    listen("now-open", "click", () => setPanelOpen(true, true));
    document.addEventListener("keydown", (ev) => {
      const box = $("now-panel");
      if (ev.key === "Escape" && box && !box.hidden && !document.querySelector("dialog[open]")) setPanelOpen(false, box.contains(document.activeElement));
    });
    window.addEventListener("hashchange", route);
    try {
      const me = await api("GET", "/session");
      state.me = me;
      state.csrf = me.csrf_token;
      renderChrome();
      route();
    } catch (_) {
      renderChrome();
      renderLogin("");
    }
    setInterval(poll, POLL_MS);
  }

  boot();
})();

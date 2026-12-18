# ADR 0020 — Control Room visual views (read-only showcase)

- Status: **Accepted** (2026-12-17) by the Architect, after a second-model review (Sonnet, on
  head 4288a5c), with the decisions recorded in "Architect's decisions (2026-12-17)" below.
  Proposed the same day.
- Date: 2026-12-17
- Depends on: ADR 0006 (Control Room), ADR 0008 (provenance), ADR 0010 (live lines)

## Context
The Control Room is a working console: queues, forms, timelines of raw records. To show how
Magister works (in a demo, to a team, after the fact) people need to *see* a run: the line as a
diagram, each station's state as it moves, the gate decisions in order, what was spent, whether
the audit chain holds, and how two runs of the same line differ. All of that is already in what
the engine records; nothing new needs to be stored.

## Decision
1. **A second page, read only.** `/visual` (static `visual.html`, `visual.js`,
   `visual-i18n.js`, `visual.css`) with six views: overview, live run story, presenter mode,
   audit log viewer, costs, comparison of two runs; plus a static HTML report per run. The page
   follows the rules of the existing one (no build step, no CDN, no inline script or style,
   every server value inserted as text, EN/IT, light/dark) and is tested the same way. It never
   calls an action: decisions and the Andon stay in the Control Room page, which it links to.
2. **A separate router, mounted by `create_app`.** `magister.server.visual` adds
   `GET /api/v1/visual/{overview, runs/{id}/story, runs/{id}/audit, costs, compare,
   runs/{id}/report}`. Every endpoint is a GET behind the same authentication as the v1 API
   (session cookie or Bearer token); a POST/PUT/DELETE gets 405. The engine, the v1 API and
   the room are unchanged (three lines in `app.py` mount the router).
3. **Only recorded data.** Station states, gate history, narration, spend and the budget burn
   are derived from the audit chain (and the line definition when it is the one the chain
   recorded, by fingerprint); run state comes from the room. A chain that does not verify is
   shown as unreadable and nothing is read from it, as in ADR 0006.
4. **Narration in plain language** (`magister.server.story`): one sentence per record type,
   English and Italian, domain-agnostic (names of stations, gates, models and people only).
   Unknown record types get a generic sentence, so newer engines never break the story.
5. **A read rule for payloads, stricter than v1.** Record payloads (`data`) and free text in
   the narration (rejection notes, error messages, Andon reasons) are returned by these views
   only to **people with a role** (`visual.may_read_payloads`). Agent and system tokens get the
   structure: types, actors, stations, states, hashes, verification. This does not change the
   v1 API, which still returns payloads to every authenticated principal (ADR 0006, open
   question 2); it means the new views never widen what an agent token sees and gives the
   later read policy one place to change.
6. **Live updates by short polling, not Server-Sent Events.** The story view polls every 2 s
   (other views every 5 s) with `X-Magister-Poll: 1`, so background refresh never extends a
   session (ADR 0006). `EventSource` cannot send that header (or any custom header), and a
   held-open stream per viewer would be a new kind of connection to bound behind the proxy.
   Each story carries a `version` (records, head, status); the page redraws only when it
   changes, so a projected screen stays still between events.
7. **FinOps adapter.** The costs view reads spend from `llm.call` records. When
   `magister.finops` (PR #23) is installed it adds first-pass rate, rework and reconciliation
   per run through a small adapter (`visual.CostInsights`); without it those columns are hidden
   and the page says why.

### Addendum: the guided demo (same date)
A first try on `main` showed that people who are not developers could not follow a demo from
the views alone ("you can't understand anything; the demo must be guided"). So:

8. **Use-case cards from packs.** A pack may ship `magister_usecase.yaml` (docs/packs.md):
   the business problem, what the agents do, where people decide, what is simulated, what to
   watch for, and optional hints per station, in EN and IT. It is read without importing the
   pack, validated and capped; new packs bring their own text, the core stays domain-agnostic.
   `GET /api/v1/visual/usecases`.
9. **A coach, read only** (`magister.server.guide`). `GET /api/v1/visual/runs/{id}/coach`
   says, for the run and the person looking, what is happening now and what to do next, from
   the station and gate kinds, the run's status, the audit records and the configured roles:
   who may decide the pending gate (the rules of `Engine.decide`: role, separation of duties,
   no self-approval of an edit), retries left, what the gate releases, Andon and budget stops,
   refusals already recorded. It never calls an action; if its text and the engine ever
   disagree, the engine wins and the refusal is recorded. Agent and system tokens get no
   people's names and no free text (decision 5).
10. **Scenarios with self-ticking checklists.** `GET /api/v1/visual/scenarios?run=` ticks the
    steps of *happy path*, *reject and rework*, *separation of duties* and *Andon and budget
    stop* from one run's audit records. *Tampered audit detected* is offline: a script
    (`deploy/magister_tamper_demo.py`) changes one record in a **new copy** of a demo database
    and `magister audit verify` fails; the server never touches its own database for it, so
    those steps are ticked by hand.
11. **Demo mode** (`magister serve --demo [--demo-tokens FILE]`).
    - It adds a "DEMO, not for real use" banner on both pages and a panel listing the people
      in the config, their roles and their permissions.
    - It adds **no way to act as someone else**: every action still needs that person's own
      token, checked as always. The panel says how to sign in as another person in a private
      window.
    - With `--demo-tokens FILE` (the JSON `deploy/magister_demo.py` writes), the panel also
      shows each person's token. Only tokens whose SHA-256 is the digest the config holds for
      that person are shown, never an agent's or a system's. They are shown only to a person
      with a role, from a loopback client, with `Cache-Control: no-store`.
    - The server refuses `--demo` with a non-loopback bind, `--allow-remote` or a non-loopback
      public origin, and appends `demo.started` (whether tokens are shown, and whose) to the
      engine's control chain at start. The tokens never go into the record.
    - `GET /api/v1/visual/demo` (no sign-in) returns only whether demo mode is on, for the
      banner.

### Architect's decisions (2026-12-17)
The second-model review found that agent and system tokens received Andon reasons through
`/visual/overview` (`global_andon.reason`) and `/visual/runs/{id}/story` (`run.andon.reason`),
against decision 5. The Architect decided:

12. **Agents never see Andon reasons.** Not in the visual views, and not in the Control Room
    API either (`GET /api/v1/runs`, `/api/v1/runs/{id}`, `/api/v1/andon`, which gave them
    before this decision). For agent and system tokens the Andon reason and a run's end reason
    (which can repeat it or an error message) are returned empty, and the `reason` field is
    left out of `andon.*`, `run.halted`, `run.resumed` and `run.ended` records in a run's
    timeline. The structure stays: that a run stopped, by whom, automatically or not, and when.
    One place decides it (`server/readers.py`); `tests/server/test_andon_reasons.py` and
    `test_visual_api.py` check every endpoint for every role. This narrows ADR 0006 open
    question 2 for Andon reasons only; other payloads in the v1 timeline are unchanged.
13. **Demo tokens may be shown in the page**, only with `--demo` on loopback, as decision 11
    describes.
14. **Every run started on a `--demo` server is marked `demo: true`**, so a demonstration never
    reads as real evidence of separation of duties: `Engine.start(..., demo=True)` writes
    `demo: true` into the run's `run.started` record (inside the hash chain, so the mark cannot
    be removed without breaking verification) and keeps it on the run's state; `RunSummary`,
    the gate queue, the visual views (story, overview, audit, costs, compare) and the HTML
    report show a "DEMO run" mark. A chain read back after a restart keeps it. Runs started
    without `--demo` are unchanged, byte for byte. A run restored after a restart
    (ADR 0013) takes the mark from its `run.started` record, never from the saved document.
15. **`--demo` needs the token identity provider.** It refuses to start, in code, with any
    other provider, in particular ADR 0021's `trusted_header` (PR #35): the demo shows tokens,
    and behind a header-trusting proxy on the same host every remote user is a loopback
    client. `check_demo` asks ADR 0021's `identity_provider_kind(config)` and refuses
    `trusted_header` with ADR 0021's own message, and any provider added later until it is
    reviewed; the simulated-person endpoint checks it again.
16. **A presenter who is alone may let a demo person decide (simulated).** On the owner's
    request. In demo mode only (`--demo`, loopback, the token identity provider; refused
    otherwise), on a gate the signed-in person cannot decide, the page offers "Let vera decide
    (simulated)" with a behaviour: *careful* (approves only when no check report the reviewer
    can read fails; otherwise rejects with a note made from the report), *rubber stamp*
    (approves everything with "ok", to show the deterministic check still stopping it), or
    *reject* with the presenter's note.
    - The engine decides **as the demo person** (`Engine.decide` with that principal): the
      role, separation of duties, the editor rule, the Andon and the hashes of what is
      reviewed apply exactly as if they had clicked. Asking for the starter is refused by the
      engine and recorded as `gate.decision_denied`, like any other attempt of theirs.
    - `gate.decided` records `simulated_person: true`, the `behaviour` and `requested_by` (the
      presenter). The run counts its simulated decisions (`simulated_decisions`), rebuilt from
      the chain at restore; every view shows a "simulated person" mark, and the coach says what
      happened ("vera (simulated person) rejected at `gate_spec`: The checks fail: 4 unanswered
      questions…").
    - `run.started` keeps `people_simulated: false`: it is written when the run starts, before
      anyone decides, and the chain is append-only; a run with simulated decisions is a
      demonstration twice over (it is also a DEMO run).
    - The engine itself (not only the server) refuses a simulated person unless the run was
      started as a demo run (`demo: true` in its `run.started`) with a simulated model, and
      records the refusal as `gate.decision_denied`. A run started without `--demo`, then
      restored on a `--demo` server, and a live line started on a `--demo` server never take
      one (supervisor review, 2026-12-17).
    - The Guide adds the scenario *Alone at the keyboard*, suggested when demo mode is on and
      at most one person is signed in, unless the presenter picked another.
    - Server code: `server/demo_people.py` (`POST /api/v1/demo/runs/{id}/gates/{request}/simulate`
      and a hint of who could decide); the CLI demos' persona scripts are per pack and drive
      the engine in-process, so they are not reused directly; the careful behaviour reads check
      reports by the same convention as the coach.

## Consequences
- A demo can be run from one screen (presenter mode: large type, high contrast, the current
  step in focus) and handed out afterwards as a self-contained HTML report with no scripts and
  no external assets.
- The overview recomputes the newest 20 chains on every refresh; with many long chains that is
  work on each poll. Older runs are verified on demand (audit view).
- Reading every chain for the overview and costs is linear in the audit database; fine for a
  team-sized server, to be revisited with persistence (ADR 0013) and pagination if needed.

- The guide is presentation only: no engine, gate or audit code changed for it. One new
  record type (`demo.started`) goes to the control chain; the narration and the audit viewer
  name it.
- With `--demo-tokens`, anyone at the presenter's machine who can sign in sees every demo
  person's token. That is the point of a demo, and the reason it is loopback-only and refused
  for real deployments.

## Alternatives considered
- Adding the views to `app.js`: one file for everything, but conflicts with every other change
  to the console and mixes actions with a page meant to be projected.
- Server-Sent Events: see 6.
- Rendering narration in the browser: two copies of the templates (page and report); the
  server keeps one, tested per record type.
- A "switch persona" button that acts as another person from one session: refused. It would
  make one token act as another identity and break the guarantees of separation of duties and
  of the audit trail (who decided).
- Showing tokens without `--demo-tokens` (reading the demo data folder by convention): refused;
  the presenter must name the file, and the server checks every token against the config.

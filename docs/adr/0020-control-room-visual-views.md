# ADR 0020 — Control Room visual views (read-only showcase)

- Status: **Proposed** (2026-12-17). Needs the Architect's approval and a second-model review
  (it adds a read rule to the Control Room).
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

## Consequences
- A demo can be run from one screen (presenter mode: large type, high contrast, the current
  step in focus) and handed out afterwards as a self-contained HTML report with no scripts and
  no external assets.
- The overview recomputes the newest 20 chains on every refresh; with many long chains that is
  work on each poll. Older runs are verified on demand (audit view).
- Reading every chain for the overview and costs is linear in the audit database; fine for a
  team-sized server, to be revisited with persistence (ADR 0013) and pagination if needed.

## Alternatives considered
- Adding the views to `app.js`: one file for everything, but conflicts with every other change
  to the console and mixes actions with a page meant to be projected.
- Server-Sent Events: see 6.
- Rendering narration in the browser: two copies of the templates (page and report); the
  server keeps one, tested per record type.

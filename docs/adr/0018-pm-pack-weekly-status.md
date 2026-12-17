# ADR 0018 — PM pack: weekly project status grounded in a Jira-like export

- Status: **Proposed** (2026-12-17)
- Date: 2026-12-17
- Depends on: ADR 0002 (gates, audit), ADR 0004 (advisory AI outputs), ADR 0007 (live adapters),
  ADR 0008 (provenance), ADR 0009 (gates bind what side effects act on), ADR 0010 (live lines)
- Needs: Architect's approval; a second-model review of the grounding check (it is a safety
  control of the pack)

## Context
The data and SDLC packs show the line on data and on code. A project manager's weekly status is
the commonest report an organisation asks of agents, and the one where a plausible but wrong
sentence is cheapest to write and most expensive to send: an invented ticket, a wrong count, a
status greener than the numbers. We want a reference pack where those failures are stopped by a
program, not by a reviewer's attention, and where no model-written code runs.

## Decision
1. **Line** `weekly_project_status` v1, stations: `tickets`, `metrics` (tools, read),
   `status_draft`, `raid` (agents), `gate_report`, `grounding_check` (tool, read),
   `stakeholder_report` (agent), `gate_send`, `publish` (tool, write to an outbox).
2. **Grounded text is structured text.** Agents answer JSON: claims with a *kind*, the ticket keys
   they cite and the figures (metric name, value) they quote. The check compares them with the
   metrics and the export: keys exist; every number in the text is a declared figure of the same
   statement and equals the metric; kinds overdue/blocked/completed/scope_added/scope_removed
   cite only keys of the matching metric list; RAID items have existing evidence and a role of
   the export; the traffic light is not greener than `suggested_rag`; the executive report keeps
   the approved status. Schemas are lax on content so that the check, not a schema error, names
   the problem to the person.
3. **Where the check runs.** The engine forbids a station from reading an artifact that a later
   gate reviews (`LineDef` validation), so a tool cannot sit between an agent and its gate.
   Therefore: (a) the agent handlers attach `grounding_preview` (advisory, same code) as a separate
   artifact the person sees at `gate_report` / `gate_send`; (b) `grounding_check` runs right after
   `gate_report` on the approved artifacts and fails the station on any violation; (c) `publish`
   re-runs the check on the draft, the RAID log and the executive report, and verifies that the
   `grounding_check` result is for this exact draft. An approved but ungrounded text therefore
   ends the run `failed`; it does not loop back to the agent (fail closed, visible in the audit).
4. **Metrics are code.** Throughput, overdue, blocked (status or an open blocker link), scope change
   (vs the previous report's scope, else creation dates), burn-up, 3-week velocity, forecast
   finish, suggested traffic light. No model touches a number.
5. **No model-written code runs.** The only side effect is writing three text files, never over
   an existing one, with every model-written string escaped (HTML entities; Markdown specials).
6. **Live.** `magister demo pm --live`: run budget default $0.15, one JSON repair and one
   preview-driven re-ask per agent; people stay personas; the simulated manager never grants
   money on a live run. `pm_weekly_status_live` is a live variant for the Control Room (ADR 0010).
7. **Personas:** careful, rubberstamp, absent. Seed 4 is the demo's default (a slipping milestone).

Note (2026-12-17): the live run budget default is now the line's computed worst case with the
chosen model, printed at start ($1.80 for a provider without prices), instead of $0.15; a run
stopped by the Andon exits 3. The decision above is unchanged.

## Consequences
- The guarantees are narrow and listed (README "What is guaranteed / not guaranteed"): a real
  ticket that does not support its sentence, numbers in words, causes and names in free text
  and bad export data pass the check. The person at the gate remains necessary.
- A grounded-looking report can still be wrong if the export is wrong.
- `publish` holds the same check as `grounding_check` on purpose: duplicated, so that a change
  to the line cannot silently remove the last defence.
- Not assessed under the EU AI Act. The pack does not rate or rank people; it uses roles, not
  names. Any use that changes this needs a legal review first.

## Alternatives rejected
- Check before the gate on the proposed artifacts: refused by the engine (and rightly).
- Let the model self-check: not deterministic, so not a control.
- Free-text numbers matched against all metrics: a count taken from the wrong metric would pass.

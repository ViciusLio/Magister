# ADR 0024 — Live run budget from the line's worst case

- Status: **Accepted** (2026-12-18) by the Architect.
- Date: 2026-12-18
- Depends on: ADR 0002 (budget Andon), ADR 0007 (live adapters, worst-case budget checks,
  provider caps), ADR 0010 (live lines in the Control Room), ADR 0023 (per-station models)

## Context

Every line YAML has a `budget_usd` for one run. Those budgets were tuned on the simulator: a few
cents ($0.03 for data, $0.05 for spec and sdlc, $0.25 for pm), small enough that the simulated
stories stop where they should (the data pack's `--chaos` cost spike, for example).

A run with a real model costs more. The engine checks every call before it is sent: it stops
the run (automatic Andon, `budget_exceeded`) when what was spent plus that call's worst case
would exceed the run budget. With a budget tuned on the simulator, a normal real run therefore
stops before it ends. A controller found it on 2026-12-17: `magister demo spec --live
--budget-usd 0.10` stopped after 2 of the line's 18 possible calls.

## Decision

1. **A live run with no configured budget uses the line's computed worst case**, and says so
   at startup (`worst case for this line: $X (N model calls, at most $Y each); run budget $Z`;
   the Control Room writes it to its log). This holds for every live entry point:
   `magister demo data|pm|spec|sdlc --live` without `--budget-usd`, a Control Room `live_lines`
   entry without `budget_usd`, and `deploy/` with `MAGISTER_DEMO_LIVE_BUDGET_USD` empty.
2. **A configured budget below the worst case is refused at startup** unless it is explicitly
   accepted: `--allow-low-budget` on the demos (exit 2 otherwise), `allow_low_budget: true` on
   the `live_lines` entry (the server does not start otherwise). With the flag the run may stop
   at the Andon before it ends (exit 3), as before.
3. **The worst case is computed from the line** (core `magister.budget`): the sum over AI
   stations of runs x asks per run x (1 + JSON repairs) x the per-call bound of the adapter the
   station is **routed** to (ADR 0023: its own model and `max_tokens`). A station runs once,
   plus `max_retries` for every later gate that sends a rejection back to it or to an earlier
   station. The per-call bound is the adapter's own `estimate_max_cost_usd` for the largest
   request the pack can send (`LineSpec.live_prompt_bytes`; each pack's `budget.py`). A re-run
   after an Andon release is not counted: on a live run only a real manager releases the Andon,
   and the release grants the extra budget it needs.
4. **The line YAML budgets stay as they are.** They are the simulator's demo budgets.
5. `magister demo sdlc --live` keeps its own limit of 1 USD per run (it executes model-written
   code). A worst case above it is refused unless `--allow-low-budget` is set.
   *Amended 2026-12-18 (owner decision, recorded in
   [ADR 0025](0025-orchestrated-lines-master-and-workers.md)):* the limit is per line. It stays
   1 USD for `change_request_to_pr`; the planned `orchestrated_change` line gets 7 USD per run,
   and its demo's provider caps must each cover that provider's share of the worst case.

## Alternatives considered

- **Raise the line YAML budgets to the worst case.** Rejected. `budget_usd` is part of the
  line's fingerprint (`line_sha256`) and of every recorded chain: changing it changes every
  chain head quoted in the docs, the presentation and the test fixtures, and it removes the
  simulated budget-stop stories (the `--chaos` spike no longer reaches a $0.65 budget).
- **Keep fixed defaults per demo** ($0.15 for pm, $0.25 for data, $0.05 for sdlc). Rejected:
  they were guesses, and each stopped normal real runs.
- **Warn instead of refusing a low budget.** Rejected: a warning in a log is easy to miss, and
  the failure (a run stopped halfway, a person waiting at an Andon) comes later and looks like
  a bug.
- **Use one per-call bound (the dearest station's) for every call.** Rejected: with per-station
  models a cheap `small` station would be priced like the dearest one. Pricing each station
  with its routed model is both tighter and still a bound.

## Consequences

- **Upgrade effect: existing configurations with a small budget stop starting.** A
  `live_lines` entry, or a script that passes `--budget-usd`, with a budget below the line's
  worst case is refused after the upgrade until the budget is raised, removed (the worst case
  is then used) or the flag is set (`allow_low_budget: true`, `--allow-low-budget`). CI and
  the docs that demonstrate a budget stop on purpose set the flag.
- Default budgets with prices can be large, because they are bounds: every gate retry and
  repair used, one token per byte of the largest possible request, every answer as long as
  `max_tokens`. For pm and spec, whose input is the user's, the largest request is their
  schema limit (docs/models.md, "Line budgets", has the table). A normal run costs much less;
  the provider cap (`budget_usd` in the models config) still applies to every run.
- **A provider cap below the worst case is a warning, not a refusal** (orchestrator decision,
  2026-12-18). The cap (`budget_usd` in the models config) is shared by every run of the
  provider; refusing it would stop the pm line with prices from starting under any usual cap.
  At startup the Control Room logs a `WARNING` naming the line, its worst case and the cap, and
  saying a run may stop halfway at the cap (Andon `provider_budget_exceeded`, exit 3 in the
  demos). The cap still holds: the engine checks it before every call.
- The old startup error "no run budget and no provider cap" can no longer happen for a live
  line: it always has a run budget now.
- Each pack's `tests/test_<pack>_line_budget.py` checks the live default against an independent count
  under reference configs, and that routing a station to a dearer model raises it.
- The worst case is an estimate made before the run. The engine's check before every call
  stays the guarantee: a run never spends past its budget.

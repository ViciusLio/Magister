# ADR 0003 — Simulator and reference use case

- Status: **Accepted** (2026-12-03)
- Date: 2026-12-03
- Depends on: ADR 0002

## Context
A framework is only convincing if people can see it work in minutes, without API
keys, accounts or cost. The simulator must also be a real product feature: architects
should be able to rehearse a line before it touches production.

## Decisions

### 1. Simulation mode is a first-class engine feature
- **Simulated LLM adapter**: deterministic, scenario-scripted responses (seeded), so runs are reproducible and usable as golden tests in CI.
- **Simulated humans (personas)**: `careful` (catches planted errors), `hasty` (approves quickly), `absent` (lets gates time out). They act through the same gate API as real people.
- **Chaos injections**: tool timeouts, cost spikes, malformed model output, a confidently wrong agent proposal.
- **Dry-run / what-if**: estimate cost, gate load and likely bottlenecks of a line before deployment.
- Everything the simulator does is recorded in the same audit chain, flagged `simulated=true`, so simulated and real runs are never confused.
  *Amended 2026-12-04:* the flag was later also set on runs with a real model (`--live`) and on
  runs decided by real people (Control Room). [ADR 0008](0008-run-provenance-model-and-people.md)
  (Proposed) splits it into `model_simulated` and `people_simulated`; `simulated=true` then means a
  full rehearsal (both simulated).

### 2. Reference use case: Data Factory — "Retail sales consolidation"
Three branches send messy daily CSV exports (different encodings, date formats, decimal separators, duplicates, refunds as negative amounts).

Line:
1. `ingest` (tool) → raw artifacts
2. `profile` (agent) → data quality report
3. `propose_rules` (agent) → cleaning and mapping rules
4. **Gate 1: Validator approves schema and business rules**
5. `transform` (tool) → clean dataset
6. `generate_tests` (agent) → data tests
7. `inspect` (inspector, different agent) → checks results against tests and rules (advisory);
   a deterministic `reconcile` tool checks the clean data against the sources, read with the
   pack's known schemas (structural, amended 2026-12-03)
8. **Gate 2: Validator approves publication**
9. `catalogue` (tool) → documentation and lineage

Planted story, so the demo is meaningful: the agent proposes to drop rows with negative
amounts, which are actually refunds.
- With the `careful` validator, Gate 1 rejects it with a note and the agent revises.
- With the `hasty` validator, the inspector flags the revenue mismatch and Gate 2 stops publication: **defence in depth**.
  *Amended 2026-12-03:* the inspector is an advisory AI check, and a validator who reads it is
  still a person who can approve anyway. The structural check is a deterministic `reconcile`
  tool that re-reads the raw exports with the pack's own known export schemas (not with the
  agent's rules) and compares rows, revenue, quantities, SKUs and receipts with the clean
  dataset; `catalogue` refuses to publish on a mismatch, so a validator who approves every gate
  (`rubberstamp` persona) cannot publish data that disagrees with the sources as those schemas
  read them. It is not a general guarantee: it is only as good as the pack's known schemas.
- A cost-spike injection triggers an automatic Andon, and the manager resumes the run.
Every path ends with `magister audit verify` passing.

### 3. Demo experience
- `magister demo data` runs offline with the simulator. Options: `--persona careful|hasty|absent`, `--chaos`, `--live` (real LLM, needs keys).
- Terminal live view, then a self-contained HTML run report: timeline, gate decisions, cost, audit verification result.
- `docker compose up` adds an OpenTelemetry collector and a trace UI to show the same run as traces and metrics.
- The Control Room (Phase 3) replays the same runs visually, and the HR and commercial packs ship their own scenarios.

## Consequences
- The simulator doubles as the test harness for the engine and for every pack.
- Demo data is synthetic and generated; no real personal data is ever used.

## Open questions for the Architect
1. Is the retail sales scenario right for the first demo, or do you prefer one from your real data domain?
2. Should the HTML report be part of the open core? (proposed: yes)

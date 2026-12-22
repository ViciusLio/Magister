# ADR 0002 — Engine, human gates, audit trail and telemetry

- Status: **Accepted** (2026-12-03). Open questions resolved: separation of duties on by default, payload retention 90 days, signing in the open core.
- Date: 2026-12-03
- Depends on: ADR 0001

## Context
Phase 1 builds the domain-agnostic engine. The three properties that make Magister
different (and that AI Act compliance depends on) are: gates agents cannot skip, a
tamper-evident record of everything, and first-class observability. They must be
designed before any code is written.

## Core concepts
- **Line**: versioned, declarative (YAML) graph of stations. Validated against a schema on load.
- **Station**: one step. Kinds: `agent`, `tool`, `inspector` (an agent that only judges), `gate`.
- **Artifact**: immutable, content-addressed output (hash + metadata). Status: `proposed → approved | rejected | superseded`.
- **Principal**: who acts. `kind` = `human | agent | system`; humans carry a role.
- **Roles**: `architect` (edits lines/rules, grants waivers), `validator` (decides at gates), `manager` (monitors, pulls the Andon).
- **Run**: one execution of a line, with its own state machine and audit chain.

## Decisions

### 1. Gates are enforced by the engine, not by convention
- Stations downstream of a gate can only read artifacts with status `approved`. This is a data-flow rule in the engine, so no agent or tool can route around it.
  *Amended 2026-12-04 (see [ADR 0004](0004-pack-demos-and-advisory-ai-outputs.md)):* stations read
  artifacts that are `approved` **or `released`**. `released` is the status of output from a station
  that no gate reviews; it can be AI output. Output of a station a gate reviews stays `proposed`, and
  nothing reads it, until a human approves it. The load-time rule is that no `write` or `external`
  station may depend, directly or transitively, on AI output that no earlier gate reviewed; unreviewed
  AI output can still feed read-only stations, where it is advisory.
- Gate decisions: `approve`, `reject` (with mandatory note, routes back or ends the run), `edit` (human-modified artifact is stored as a new artifact, linked to the original).
- Only principals of kind `human` with role `validator` (or higher) may decide. Agents and system principals are rejected at the API boundary.
- **Separation of duties**: the principal who triggered or edited an artifact cannot be its approver unless the line explicitly allows it.
- **Waivers**: skipping a gate is possible only as an architect-signed, time-limited waiver stored with the line version and written to the audit chain. There is no runtime flag that disables a gate.
- Gates declare a timeout policy; on timeout the run **pauses** (never auto-approves).

### 2. Andon (stop-the-line)
- Any `manager` can stop one run, one line or everything. The engine checks the stop flag before every station and every LLM/tool call.
- Automatic Andon triggers: budget exceeded, error-rate threshold, failed audit verification, repeated gate rejections.
- Resuming requires an explicit human action, recorded in the audit chain.

### 3. Audit trail
- Append-only records in canonical JSON. Each record contains `prev_hash` and its own SHA-256, forming a **hash chain** per run, with the chain head anchored in the line's global chain.
- Optional Ed25519 signing of chain heads (enterprise module can add external anchoring/WORM storage).
- Record types include: `run.started`, `station.started/finished`, `llm.call` (provider, model, model version, prompt hash, token counts, cost, latency), `tool.call`, `artifact.proposed`, `gate.requested`, `gate.decided`, `andon.pulled/released`, `waiver.applied`, `config.changed`.
- `magister audit verify <run>` recomputes the chain and fails loudly on any gap or alteration.
- **Privacy vs. record-keeping**: by default records store hashes and references; payloads live in a separate store with configurable retention, encryption and redaction, so GDPR erasure does not break the chain.
- Storage behind an interface: SQLite by default (zero-config), Postgres as the production backend.

### 4. Telemetry
- OpenTelemetry for traces, metrics and logs; one span per station and per model/tool call, using the GenAI semantic conventions where available.
- Core metrics: cost per run/station, tokens, latency, gate wait time, approval/rejection/edit rates, Andon events, inspector failure rate.
- Telemetry is for operations; the audit chain is for accountability. They are correlated by `run_id` and `trace_id` but stored separately.

### 5. Integration surface
- **LLM adapter protocol** (Claude, OpenAI, local) plus a **simulated adapter** (see ADR 0003).
- **Tools via MCP**; tools declare their side-effect level (`read`, `write`, `external`) and the line decides which need a gate.
  *Amended 2026-12-22 by [ADR 0031](0031-connector-contract.md):* external systems are reached through
  one connector contract, with native adapters first and MCP as one adapter; a gate always comes
  before a connector write. The planned `tool.call` record becomes `connector.called`.
- **OpenAPI HTTP service** and Python API over the same core, so existing systems can trigger runs and receive webhooks.
- Minimal core dependencies: `pydantic`, `pyyaml`, `opentelemetry-api`. Everything else is an optional extra (`magister[postgres]`, `magister[openai]`, `magister[server]`).

## EU AI Act mapping (to be reviewed by a qualified lawyer)
| Engine feature | Relevant provisions |
|---|---|
| Gates, roles, Andon | Art. 14 human oversight |
| Audit chain, retention | Art. 12 record-keeping; Art. 26 deployer log retention |
| Provenance, model/version in records, labelled AI-produced artifacts | Art. 13 transparency; Art. 50 transparency duties |
| Budgets, inspectors, error-rate Andon, tests | Art. 9 risk management; Art. 15 accuracy, robustness, cybersecurity |
| HR pack (propose-only, explained rejections) | Annex III employment use cases = high-risk |

Mapping lives in `docs/ai-act/` and each claim cites its article. Magister helps
operators meet obligations; it does not by itself make a deployment compliant.

## Consequences
- More design up front, but gates and audit become properties of the engine that every pack inherits.
- Packs cannot weaken gates or audit; they can only add stricter policies.

## Open questions for the Architect
1. Is separation of duties on by default? (proposed: yes)
2. Default retention for payloads? (proposed: 90 days, configurable; hashes kept indefinitely)
3. Ship Ed25519 signing in the open core or keep it enterprise? (proposed: open core signing, enterprise anchoring)

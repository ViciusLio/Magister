# Roadmap

Status legend: [ ] todo · [~] in progress (an open pull request, or partly done) · [x] done (on `main`)

This page records where the project stands and what comes next. It gives no dates: work is
ordered, not scheduled. Last updated 2026-12-22.

## Where it stands

**Beta 0.1.0b1, not production-ready.** On `main`: the core, seven reference packs (data, spec,
pm, sdlc, sdd, hr, dd), parallel stations in one run, orchestrated lines with a tool master and the
flagship `orchestrated_change`, run inputs (uploaded files), lines written in YAML without a pack, the automatic code check before a gate, observer hooks (signed webhooks), the Control Room with its guided demo, real-model adapters with per-station model
selection, FinOps reports, opt-in persistence of run state, opt-in signed audit checkpoints, and
production artefacts (image, Helm chart, observability) tested in CI only. Version 0.1.0b1 is not
tagged and not on PyPI: on 2026-12-17 the owner decided not to publish for now, so everyone
installs from a clone of the repository or a Codespace. The release workflow is ready, not used
([Releasing](releasing.md)). Colleagues evaluate it first: [Guide for evaluators](evaluate.md). Real model
providers have been exercised against a local fake server, and Anthropic once for real
([first real-provider test](real-provider-test.md): after the fixes of PR #54 the data demo completes end to end). What is still missing before
production is in the [production-readiness checklist](production-readiness.md).

## Still open

No pull request is open for roadmap items on 2026-12-18. What comes next is under [Next](#next).

## Merged on 2026-12-18

| PR | What it added |
|---|---|
| [#45](https://github.com/ViciusLio/Magister/pull/45) | Every live entry point defaults to the line's routed worst case (ADR 0024) |
| [#53](https://github.com/ViciusLio/Magister/pull/53) | First real-provider test (Anthropic) and the documentation gaps it found ([report](real-provider-test.md)) |
| [#54](https://github.com/ViciusLio/Magister/pull/54), [#56](https://github.com/ViciusLio/Magister/pull/56) | Data pack fixes found by the real-provider test: `propose_rules` names the columns, per-station `max_tokens`, case-insensitive headers |
| [#55](https://github.com/ViciusLio/Magister/pull/55) | Real-provider test, run 4 from the Control Room |
| [#57](https://github.com/ViciusLio/Magister/pull/57) | Control Room: a "what is happening" panel, each line's story, and why a station failed |
| [#58](https://github.com/ViciusLio/Magister/pull/58) | ADR 0016 (parallel stations) and ADR 0025 (orchestrated lines) Accepted, with the [parallel-agents](usecases/parallel-agents.md) and [factory](usecases/factory-that-built-magister.md) use cases |
| [#59](https://github.com/ViciusLio/Magister/pull/59) | Control Room: a factory floor for each run, who is at work now, ready for parallel stations |
| [#60](https://github.com/ViciusLio/Magister/pull/60) | Parallel stations inside one run (ADR 0016): `parallel:` groups in the engine, state format 2, and the DD pack with `magister demo dd` |
| [#61](https://github.com/ViciusLio/Magister/pull/61), [#63](https://github.com/ViciusLio/Magister/pull/63) | DD demo: the citation check shown at the gate, a suggested note, paced reviewers; output room for Haiku and the Anthropic worst case in the docs |
| [#62](https://github.com/ViciusLio/Magister/pull/62) | Control Room: a run still starting shows as running, not as history |
| [#64](https://github.com/ViciusLio/Magister/pull/64) | ADR 0026, run inputs at start and document triage (Accepted; design only) |
| [#65](https://github.com/ViciusLio/Magister/pull/65) | ADR 0028, lines without a pack (design only) |
| [#66](https://github.com/ViciusLio/Magister/pull/66) | ADR 0027, an automatic evaluator before the gate (Accepted) |
| [#68](https://github.com/ViciusLio/Magister/pull/68) | Run inputs (ADR 0026): files supplied at start, hardened extraction of txt, md, csv, xlsx, docx and pdf, gate coverage ([Run inputs](run-inputs.md)) |
| [#70](https://github.com/ViciusLio/Magister/pull/70) | Lines without a pack (ADR 0028): `magister new line`, `check`, `run`, the prompt agent, `line_files`, [Your first line](first-line.md) |
| [#71](https://github.com/ViciusLio/Magister/pull/71) | Refactor: the parallel scheduler moves into `parallel.py`, plus flagship follow-ups |
| [#73](https://github.com/ViciusLio/Magister/pull/73) | Automatic evaluator, phase 1 (ADR 0027): a code check before the gate, the line `vendor_due_diligence_evaluated` ([The evaluator](evaluator.md)) |
| [#74](https://github.com/ViciusLio/Magister/pull/74), [#76](https://github.com/ViciusLio/Magister/pull/76) | Observer hooks (ADR 0029): signed webhooks when a gate waits ([Notifications](hooks.md)) |
| [#75](https://github.com/ViciusLio/Magister/pull/75) | The built-in document reader and the YAML-only [document-triage](../examples/document-triage/README.md) line |
| [#67](https://github.com/ViciusLio/Magister/pull/67) | Orchestrated lines with a tool master (ADR 0025 phase 2): `orchestrates:` stations, bounds, plan and results gates, worst-case budget, state format 3 |
| [#69](https://github.com/ViciusLio/Magister/pull/69) | The flagship line `orchestrated_change`, "the factory that built Magister" (sdlc pack, `magister demo factory`, golden chains). Its tests are written, not run |

## Merged on 2026-12-17

| PR | What it added |
|---|---|
| [#13](https://github.com/ViciusLio/Magister/pull/13) | ADR 0012, implementation language and process boundaries (Accepted) |
| [#15](https://github.com/ViciusLio/Magister/pull/15) | Test suites honest about platforms; supported platforms documented |
| [#16](https://github.com/ViciusLio/Magister/pull/16) | Docker-free demo runbook (Windows and Codespace), use-case map, devcontainer, optional Compose stack |
| [#17](https://github.com/ViciusLio/Magister/pull/17) | Packaging at 0.1.0b1, release workflow with Trusted Publishing, changelog |
| [#18](https://github.com/ViciusLio/Magister/pull/18) | Persistent run state, pending gates and Andon across restarts, opt-in (ADR 0013) |
| [#19](https://github.com/ViciusLio/Magister/pull/19) | SDLC live models behind a proven separate-user check boundary on Linux, opt-in (ADR 0014) |
| [#20](https://github.com/ViciusLio/Magister/pull/20) | Data pack type check fixed under the current mypy |
| [#21](https://github.com/ViciusLio/Magister/pull/21) | SDD pack: governed spec-driven development with traceability from requirement to check (`magister-sdd`, ADR 0015) |
| [#22](https://github.com/ViciusLio/Magister/pull/22) | Spec pack: change request to approved specification (`magister-spec`) |
| [#23](https://github.com/ViciusLio/Magister/pull/23) | FinOps: `magister costs report` and `magister costs recommend` |
| [#24](https://github.com/ViciusLio/Magister/pull/24) | PM pack: weekly project status with a deterministic grounding check (`magister-pm`, ADR 0018) |
| [#25](https://github.com/ViciusLio/Magister/pull/25) | HR pack: a propose-only hiring round, demo only (`magister-hr`, ADR 0017) |
| [#26](https://github.com/ViciusLio/Magister/pull/26) | AuditStore contract suite, experimental Postgres audit store, production-readiness checklist, ADR 0019 |
| [#27](https://github.com/ViciusLio/Magister/pull/27) | Evidence-based comparison with Orca (EN/IT) |
| [#28](https://github.com/ViciusLio/Magister/pull/28) | Read-only visual views and the guided demo in the Control Room (ADR 0020) |
| [#29](https://github.com/ViciusLio/Magister/pull/29) | Presentation and demonstration (EN/IT), published to GitHub Pages |
| [#30](https://github.com/ViciusLio/Magister/pull/30) | Documentation refresh, glossary (EN/IT), docs link checker |
| [#31](https://github.com/ViciusLio/Magister/pull/31) | Production image and Helm chart, tested in CI only |
| [#32](https://github.com/ViciusLio/Magister/pull/32) | Production observability as code: SLOs, alerts, dashboard, collector, runbooks |
| [#33](https://github.com/ViciusLio/Magister/pull/33) | The making of Magister, a retrospective (EN/IT) |
| [#34](https://github.com/ViciusLio/Magister/pull/34) | Dress-rehearsal fixes: busy-port message, demo timing, five distributions in releasing.md |
| [#35](https://github.com/ViciusLio/Magister/pull/35) | Identity and secrets behind pluggable providers (ADR 0021) |
| [#36](https://github.com/ViciusLio/Magister/pull/36) | Spec live budget from the line's worst case; a stopped run exits 3 |
| [#37](https://github.com/ViciusLio/Magister/pull/37) | Ed25519 signed audit checkpoints and external anchors (ADR 0022) |
| [#38](https://github.com/ViciusLio/Magister/pull/38) | FinOps counts delivered outputs, not gate approvals (format /2) |
| [#39](https://github.com/ViciusLio/Magister/pull/39) | Alert on saved runs ended at restart |
| [#40](https://github.com/ViciusLio/Magister/pull/40) | Cheaper CI without losing coverage ([CI cost](ci-cost.md)) |
| [#41](https://github.com/ViciusLio/Magister/pull/41) | Data live budget from the line's worst case |
| [#43](https://github.com/ViciusLio/Magister/pull/43) | Contract suites for `RunStateStore` and the spend ledger; ledgers settle a reservation once, by id |
| [#44](https://github.com/ViciusLio/Magister/pull/44) | Per-station model selection (ADR 0023) |
| [#46](https://github.com/ViciusLio/Magister/pull/46) | Presentation: guided-demo slide, merged PRs, FinOps format /2 numbers |
| [#47](https://github.com/ViciusLio/Magister/pull/47) | A test that the guided demo finds the HR use-case card |
| [#49](https://github.com/ViciusLio/Magister/pull/49) | A simulated person decides only in a demo run with a simulated model (engine check) |

Earlier work (2026-12-03 and 2026-12-04, PRs #1 to #12): the engine, the data pack, the Control
Room, real-model adapters, run provenance, gate binding, live lines and the SDLC pack. The
[changelog](../CHANGELOG.md) lists it.

## Decisions

| ADR | Subject | Status |
|---|---|---|
| [0001](adr/0001-foundations.md) | Foundations | Accepted |
| [0002](adr/0002-engine-gates-audit-telemetry.md) | Engine, gates, audit, telemetry | Accepted (amended 2026-12-04) |
| [0003](adr/0003-simulator-and-reference-use-case.md) | Simulator and reference use case | Accepted |
| [0004](adr/0004-pack-demos-and-advisory-ai-outputs.md) | Pack demos and advisory AI outputs | Accepted |
| [0005](adr/0005-ancestor-check-stops-at-reviewed-stations.md) | Ancestor check relaxation | Deferred (not implemented) |
| [0006](adr/0006-control-room.md) | Control Room v0 | Accepted |
| [0007](adr/0007-live-llm-adapters.md) | Live LLM adapters, models config, budget checks | Accepted (amended) |
| [0008](adr/0008-run-provenance-model-and-people.md) | Run provenance: simulated model, simulated people | Accepted |
| [0009](adr/0009-gates-bind-what-side-effects-act-on.md) | Gates bind what side-effect steps act on | Accepted |
| [0010](adr/0010-control-room-live-lines.md) | Live lines in the Control Room | Proposed (implemented on `main`) |
| [0011](adr/0011-sdlc-pack-change-request-to-pr.md) | SDLC pack | Proposed (implemented on `main`) |
| [0012](adr/0012-implementation-language-and-process-boundaries.md) | Implementation language and process boundaries | Accepted 2026-12-17 |
| [0013](adr/0013-persistent-run-state.md) | Persistent run state | Accepted 2026-12-17 |
| [0014](adr/0014-sdlc-check-isolation-separate-user.md) | SDLC checks behind a separate-user boundary | Accepted 2026-12-17 |
| [0015](adr/0015-governed-sdd-pack.md) | Governed SDD pack | Accepted 2026-12-17 |
| [0016](adr/0016-parallel-stations-in-one-run.md) | Parallel stations inside one run | Accepted 2026-12-18; implemented in #60 (merged) |
| [0017](adr/0017-hr-pack-hiring-round.md) | HR pack, propose-only hiring round | Accepted 2026-12-17 |
| [0018](adr/0018-pm-pack-weekly-status.md) | PM pack | Proposed (implemented on `main`) |
| [0019](adr/0019-beta-to-production-compatibility-rules.md) | Beta-to-production compatibility rules | Accepted 2026-12-17 |
| [0020](adr/0020-control-room-visual-views.md) | Control Room visual views and guided demo | Accepted 2026-12-17 |
| [0021](adr/0021-pluggable-identity-and-secrets.md) | Pluggable identity and secrets | Accepted 2026-12-17 |
| [0022](adr/0022-signed-checkpoints-and-external-anchors.md) | Signed checkpoints and external anchors | Accepted 2026-12-17 |
| [0023](adr/0023-per-station-model-selection.md) | Per-station model selection | Accepted 2026-12-17 |
| [0024](adr/0024-live-run-budget-from-the-lines-worst-case.md) | Live run budget from the line's worst case | Accepted 2026-12-18; implemented in #45 (merged) |
| [0025](adr/0025-orchestrated-lines-master-and-workers.md) | Orchestrated lines: a master agent dispatching to worker agents | Accepted 2026-12-18; phase 2 (tool master) and the flagship line implemented in #67 and #69 (merged); the AI master (phase 2b) is not built |
| [0026](adr/0026-run-inputs-and-document-triage.md) | Run inputs supplied at start, and document triage | Accepted 2026-12-18; implemented in #68 and #75 (merged); retention of uploaded files is not decided |
| [0027](adr/0027-automatic-evaluator-before-the-gate.md) | Automatic evaluator before the gate (adaptive evaluation loop) | Accepted 2026-12-18 (all 12 recommendations); phase 1 (deterministic check) implemented in #73 (merged); the AI judge (phase 2) is not built |
| [0028](adr/0028-lines-without-a-pack.md) | Lines without a pack: YAML files, `magister run`, built-in handlers | Accepted 2026-12-18 implemented in #70 and #75 (merged) |
| [0029](adr/0029-observer-hooks.md) | Observer hooks: signed webhooks when a gate waits (host-configured, ids and links only) | Accepted 2026-12-18; implemented in #76 (merged); chat adapters and approver identity are not built |
| [0031](adr/0031-connector-contract.md) | Connector contract: a gate before every connector write, folder save first, MCP as one adapter later | Accepted 2026-12-22 (all 10 recommendations); first slice implemented (folder). 0030 is reserved for retention of documents |
| [0032](adr/0032-vital-signs-of-a-line.md) | `magister vitals`: read-only vital signs of a line, computed from the audit chains | Accepted 2026-12-22 (all 9 recommendations); first slice built |

Independent evaluation of ADRs 0004-0007: [EVALUATION-2026-12-04](adr/EVALUATION-2026-12-04.md).

## Done

### Foundations
- [x] Repo governance (AGENTS.md, CLAUDE.md, ADR 0001), licence, NOTICE, CONTRIBUTING, SECURITY,
  CODE_OF_CONDUCT
- [x] `pyproject.toml`, `src/` layout, lint, type and test tooling, CI
- [x] README in English and Italian; documentation index; glossary (EN/IT); docs link checker
- [x] CI cost: concurrency, docs-only runs, caches, nightly full matrix ([CI cost](ci-cost.md);
  PR #40 reports 136 runs and about 1,000 job-minutes in the two weeks before the change)

### Engine
- [x] Line definition schema (YAML), validation, fingerprint
- [x] Stations, agents, inspectors, tools, retries, budgets
- [x] Human gates (approve, reject with notes, edit) with Architect, Validator and Manager roles;
  separation of duties; decisions bound to what the person saw
- [x] Audit chain (append-only, tamper-evident) and provenance per artifact and per run
- [x] Signed audit checkpoints (Ed25519) and external anchors, opt-in (ADR 0022)
- [x] AuditStore contract suite; experimental Postgres audit store (ADR 0019)
- [x] Contract suites for `RunStateStore` and the spend ledger; a reservation settles once, by id
- [x] Andon: one run or all, manual or automatic on budget
- [x] Persistent run state, pending gates and Andon across restarts, opt-in (ADR 0013)
- [x] OpenTelemetry traces, metrics and logs
- [x] Real models (`magister[live]`): OpenAI-compatible presets and native Anthropic, pre-call
  worst-case budget check, provider caps, persistent spend ledger, `magister models list|check`
- [x] Per-station model selection and tiers (ADR 0023). Second-model review pending
- [x] FinOps: `magister costs report|recommend`, read from verified audit chains only; metrics
  count delivered outputs (format /2)

### Packs and demos
- [x] Data pack: retail sales consolidation, `magister demo data`, personas, `--chaos`, `--live`
- [x] Spec pack: change request to approved specification, `magister demo spec`
- [x] PM pack: weekly status and RAID log, `magister demo pm`
- [x] SDLC pack: change request to pull request, `magister demo sdlc`; real models only behind
  the Linux separate-user boundary (ADR 0014)
- [x] SDD pack: governed spec-driven development, `magister demo sdd` (Linux); real
  models refused until its checks run behind a proven boundary (ADR 0015)
- [x] HR pack: propose-only hiring round, `magister demo hr`, demo only on synthetic candidates;
  AI Act and GDPR mapping flagged for legal review (ADR 0017)
- [x] Live budgets of spec, pm and data computed from the line's worst case
- [x] Demo runbook (EN/IT), use-case map (EN/IT), devcontainer, presentation site (EN/IT), the
  making of Magister (EN/IT)

### Parallel agents and orchestrated lines (2026-12-18)
- [x] Parallel stations inside one run: `parallel:` groups, one budget share per member, one audit
  chain (ADR 0016, PR #60)
- [x] DD pack: vendor due diligence with three reviewer agents in parallel, `magister demo dd`
  (PR #60, #61, #63)
- [x] Orchestrated lines with a deterministic (tool) master: rounds and waves of declared worker
  kinds under bounds, internal gates, an end gate over the whole closure (ADR 0025, PR #67)
- [x] The flagship line `orchestrated_change`, `magister demo factory`: it writes tests but does
  not run them, and ends in a pull-request proposal in a local outbox (PR #69)

### Inputs, YAML lines, evaluator and notifications (2026-12-18)
- [x] Run inputs: files supplied at start, with hardened extraction and gate coverage (ADR 0026,
  PR #68). Retention of uploaded files is not decided
- [x] Lines without a pack: `magister new line|check|run`, the built-in prompt agent and
  document reader, `line_files` (ADR 0028, PR #70, #75); [first line](first-line.md)
- [x] YAML-only document-triage line, hosted by the demo stack (PR #75)
- [x] Automatic evaluator, phase 1: a deterministic check before the gate, retries with notes,
  every attempt shown at the gate (ADR 0027, PR #73)
- [x] Observer hooks: signed webhooks when a gate waits, an Andon is pulled or a run ends
  (ADR 0029, PR #76)

### Control Room and production
- [x] Control Room v0: approvals, run detail with audit verification, Andon, EN/IT, light and dark
- [x] `/api/v1` with an OpenAPI description; token identities, sessions with CSRF protection
- [x] Live lines in the Control Room, opt-in (ADR 0010, Proposed)
- [x] Visual views and the guided demo, demo mode with simulated people (ADR 0020)
- [x] "What is happening" panel in the Control Room: plain-language step, whose move, what each
  button does, and why a run stopped with the station's error (finding 8 of
  `docs/real-provider-test.md`; PR #57), and each line's story ("what this line is
  about", gate by gate, from the pack's use-case card)
- [x] Factory floor in the Control Room: each run as stations (agent, inspector, code, gate) with
  role, model and tier, hand-offs with hashes, cost and state, and an "at work now" card across
  runs; built from the audit chain and the line, no new engine data (PR #59)
- [x] Identity and secrets behind providers (ADR 0021): token digests and environment variables
  by default; SSO through an OIDC-fronting proxy (`trusted_header`) and secret files
  (`secrets: {provider: file}`)
- [x] Production-readiness checklist and ADR 0019; PR template with a *Production gap* section
- [x] Production image and Helm chart, tested in CI only (never on a real cluster)
- [x] Production observability as code: SLOs, alerts, dashboard, collector, runbooks, audit
  probe
- [x] Packaging of the core and every pack at one version; release workflow with Trusted
  Publishing to TestPyPI and PyPI behind manual approval (ready, not used)
- [x] Guide for evaluators (EN/IT) and an evaluation feedback form

## Next

In order of priority within each phase. Items marked [~] are in an open pull request or partly
done.

### Phase A: from beta to a first tagged release
- [ ] Collect colleagues' evaluations ([Guide for evaluators](evaluate.md)) and act on them
- [ ] Tag `v0.1.0b1` and publish: deferred by the owner on 2026-12-17; the workflow is ready,
  not used ([Releasing](releasing.md))
- [x] Line budgets that cover the worst case of a real run in every pack (PR #45, merged 2026-12-18)
- [ ] Exercise every live line against at least one real provider, with
  `magister models check` first, and record the result
- [ ] Second-model review of per-station model selection (ADR 0023); per-line tier overrides in
  `live_lines`
- [ ] Retail line v2: `gate_publish` reviews a tool-made summary of the dataset and `catalogue`
  checks its hash (new line version, new fingerprint)

### Phase A2: what the 2026-12-18 work left open
- [ ] The AI master for orchestrated lines (ADR 0025, phase 2b) and the AI judge for the
  evaluator (ADR 0027, phase 2)
- [ ] Sandboxed execution of the tests the factory writes, and a live-model variant of the
  factory
- [ ] Control Room navigation: tabs and a side index
- [ ] Chat adapters for notifications (Slack, Teams) and the approver's identity in them (ADR 0029)
- [ ] The open items of ADR 0026, among them retention and deletion of uploaded files (ADR 0030,
  not written yet)
- [x] Save an approved result to a folder from a YAML-only line: the first slice of the connector
  contract ([ADR 0031](adr/0031-connector-contract.md), [guide](save-results.md))
- [x] Read-only vital signs of a line, `magister vitals`: where runs stop, gate waits, uncertain
  writes ([ADR 0032](adr/0032-vital-signs-of-a-line.md), [guide](vitals.md)). After 30
  real runs or 8 weeks: which decision did each sign change? A sign that changed none goes

### Phase B: isolation and more packs
- [~] Out-of-process handlers and process boundaries (ADR 0012, Accepted 2026-12-17: the engine
  stays Python; the untrusted-worker-output rule is a condition of the worker runner; an
  independent verifier is declined for now). Stays open until the worker runner exists
- [ ] SDD live models: run its checks behind a proven boundary first (ADR 0015)
- [ ] Commercial pack: request, quote, margin check, contract draft
- [~] Per-pack AI Act mapping, flagged for legal review (HR has the first)

### Phase C: hardening for production
Area by area, with acceptance criteria: [production-readiness checklist](production-readiness.md).
- [ ] Native OIDC/SSO and vault secrets providers; the audit key through `SecretsProvider` with
  a key id; per-role read permissions
- [ ] Postgres audit store out of experimental; Postgres for the run state; payload retention
  and redaction
- [ ] Waivers (architect-signed, time-limited gate skips)
- [ ] Gate timeouts and error-rate Andon triggers
- [ ] MCP as an adapter of the connector contract (ADR 0031); streaming and tool
  calling; per-period provider budgets and a ledger
  reset command; background execution of live stations
- [ ] Simulator: tool-timeout injection, dry-run and what-if
- [ ] Quality metrics, incidents view and notifications in the Control Room; a Costs view with
  `delivery_rate` and the four spend buckets; multi-tenant design
- [ ] Image publishing and a first install on a real cluster
- [ ] ADR 0005 stays Deferred; if a real line needs it, first an ADR for veto-only inputs

# Roadmap

Status legend: [ ] todo · [~] in progress or waiting for a decision · [x] done (on `main`)

This page records where the project stands and what comes next. It gives no dates: work is
ordered, not scheduled. Last updated 2026-12-17.

## Where it stands

**Beta 0.1.0b1, not production-ready.** The core, four reference packs (data, spec, pm, sdlc),
the Control Room, real-model adapters, FinOps reports and the release workflow are on `main`.
Version 0.1.0b1 is not tagged and not on PyPI yet: the owner does that by hand
([Releasing](releasing.md)). Real model providers have been exercised only against a local fake
server. Seven pull requests wait for the Architect's decision on their ADR (see below).

## Merged on 2026-12-17

| PR | What it added |
|---|---|
| [#15](https://github.com/ViciusLio/Magister/pull/15) | Test suites honest about platforms; supported platforms documented |
| [#16](https://github.com/ViciusLio/Magister/pull/16) | Docker-free demo runbook (Windows and Codespace), use-case map, devcontainer, optional Compose stack |
| [#17](https://github.com/ViciusLio/Magister/pull/17) | Packaging at 0.1.0b1, release workflow with Trusted Publishing, changelog |
| [#20](https://github.com/ViciusLio/Magister/pull/20) | Data pack type check fixed under the current mypy |
| [#22](https://github.com/ViciusLio/Magister/pull/22) | Spec pack: change request to approved specification (`magister-spec`) |
| [#23](https://github.com/ViciusLio/Magister/pull/23) | FinOps: `magister costs report` and `magister costs recommend` |
| [#24](https://github.com/ViciusLio/Magister/pull/24) | PM pack: weekly project status with a deterministic grounding check (`magister-pm`, ADR 0018) |
| [#27](https://github.com/ViciusLio/Magister/pull/27) | Evidence-based comparison with Orca (EN/IT) |
| [#29](https://github.com/ViciusLio/Magister/pull/29) | Presentation and demonstration (EN/IT), published to GitHub Pages |

Earlier work (2026-12-03 and 2026-12-04, PRs #1 to #12): the engine, the data pack, the Control
Room, real-model adapters, run provenance, gate binding, live lines and the SDLC pack. The
[changelog](../CHANGELOG.md) lists it.

## Waiting for a decision

Each of these is an open pull request with a *Proposed* ADR. Nothing in it is on `main` until the
Architect decides.

| PR | ADR | What it would add |
|---|---|---|
| [#13](https://github.com/ViciusLio/Magister/pull/13) | 0012 | Implementation language and process boundaries: the engine stays Python; a versioned protocol for out-of-process pack handlers; an optional independent audit verifier later |
| [#18](https://github.com/ViciusLio/Magister/pull/18) | 0013 | Persistent run state: pending gates and the Andon survive a restart of the Control Room |
| [#19](https://github.com/ViciusLio/Magister/pull/19) | 0014 | SDLC checks run as a separate, unprivileged OS user with no network (Linux opt-in); only then real models for the SDLC line |
| [#21](https://github.com/ViciusLio/Magister/pull/21) | 0015 | SDD pack: governed spec-driven development with traceability from requirement to check |
| [#25](https://github.com/ViciusLio/Magister/pull/25) | 0017 | HR pack: a propose-only hiring round (no ranking, no automatic rejection) |
| [#26](https://github.com/ViciusLio/Magister/pull/26) | 0019 | Production-readiness checklist (EN/IT) and the rules that keep the step from beta to production cheap |
| [#28](https://github.com/ViciusLio/Magister/pull/28) | 0020 | Read-only visual views and a guided demo in the Control Room |
| [#37](https://github.com/ViciusLio/Magister/pull/37) | 0022 | Ed25519-signed checkpoints of audit heads published to an external anchor; `audit verify --anchors --public-key` detects rewrite, truncation and deleted runs up to the last checkpoint |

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
| [0018](adr/0018-pm-pack-weekly-status.md) | PM pack | Proposed (implemented on `main`) |
| 0012, 0013, 0014, 0015, 0017, 0019, 0020 | see "Waiting for a decision" | Proposed, in open PRs |

Independent evaluation of ADRs 0004-0007: [EVALUATION-2026-12-04](adr/EVALUATION-2026-12-04.md).
ADR number 0016 is not used yet.

## Done

### Foundations
- [x] Repo governance (AGENTS.md, CLAUDE.md, ADR 0001), licence, NOTICE, CONTRIBUTING, SECURITY,
  CODE_OF_CONDUCT
- [x] `pyproject.toml`, `src/` layout, lint, type and test tooling, CI
- [x] README in English and Italian; documentation index; glossary (EN/IT); docs link checker

### Engine
- [x] Line definition schema (YAML), validation, fingerprint
- [x] Stations, agents, inspectors, tools, retries, budgets
- [x] Human gates (approve, reject with notes, edit) with Architect, Validator and Manager roles;
  separation of duties; decisions bound to what the person saw
- [x] Audit chain (append-only, tamper-evident) and provenance per artifact and per run
- [x] Andon: one run or all, manual or automatic on budget
- [x] OpenTelemetry traces, metrics and logs
- [x] Real models (`magister[live]`): OpenAI-compatible presets and native Anthropic, pre-call
  worst-case budget check, provider caps, persistent spend ledger, `magister models list|check`
- [x] FinOps: `magister costs report|recommend`, read from verified audit chains only

### Packs and demos
- [x] Data pack: retail sales consolidation, `magister demo data`, personas, `--chaos`, `--live`
- [x] Spec pack: change request to approved specification, `magister demo spec`
- [x] PM pack: weekly status and RAID log, `magister demo pm`
- [x] SDLC pack: change request to pull request, `magister demo sdlc` (simulated model only)
- [x] Demo runbook (EN/IT), use-case map (EN/IT), devcontainer, presentation site (EN/IT)

### Control Room and release
- [x] Control Room v0: approvals, run detail with audit verification, Andon, EN/IT, light and dark
- [x] `/api/v1` with an OpenAPI description; token identities, sessions with CSRF protection
- [x] Live lines in the Control Room, opt-in (ADR 0010, Proposed)
- [x] Packaging of the core and every pack at one version; release workflow with Trusted
  Publishing to TestPyPI and PyPI behind manual approval

## Next

In order of priority within each phase. Items marked [~] are in an open pull request.

### Phase A: from beta to a first tagged release
- [ ] Tag `v0.1.0b1` and publish to PyPI (owner's one-time setup in [Releasing](releasing.md))
- [~] Production-readiness checklist (PR #26, ADR 0019)
- [~] Persistent run state, pending gates and Andon across restarts (PR #18, ADR 0013)
- [ ] Exercise every live line against at least one real provider, with
  `magister models check` first, and record the result
- [ ] Retail line v2: `gate_publish` reviews a tool-made summary of the dataset and `catalogue`
  checks its hash (new line version, new fingerprint)

### Phase B: isolation and more packs
- [~] Out-of-process handlers and process boundaries (PR #13, ADR 0012)
- [~] SDLC checks behind a separate-user boundary, then real models for the SDLC line (PR #19,
  ADR 0014)
- [~] SDD pack (PR #21, ADR 0015)
- [~] HR pack, propose-only (PR #25, ADR 0017)
- [ ] Commercial pack: request, quote, margin check, contract draft
- [ ] Per-pack AI Act mapping, flagged for legal review

### Phase C: hardening for production
- [~] Visual views and guided demo in the Control Room (PR #28, ADR 0020)
- [ ] Authenticated identities: OIDC/SSO (or an OIDC-fronting proxy), per-role read permissions
- [ ] Waivers (architect-signed, time-limited gate skips)
- [ ] Ed25519 signing and external anchoring of audit heads: in review ([#37](https://github.com/ViciusLio/Magister/pull/37), ADR 0022);
  then an S3 Object Lock / Azure immutable blob anchor, Control Room wiring, key revocation
- [ ] Postgres audit store; payload retention and redaction
- [ ] Gate timeouts and error-rate Andon triggers
- [ ] MCP tool support; streaming and tool calling; per-period provider budgets and a ledger
  reset command; background execution of live stations
- [ ] Simulator: tool-timeout injection, dry-run and what-if
- [ ] Quality metrics, incidents view and notifications in the Control Room; multi-tenant design
- [ ] Helm chart
- [ ] ADR 0005 stays Deferred; if a real line needs it, first an ADR for veto-only inputs

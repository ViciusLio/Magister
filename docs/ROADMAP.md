# Roadmap

Status legend: [ ] todo · [~] in progress · [x] done

## Design
- [x] ADR 0002 engine, gates, audit, telemetry (amended 2026-12-04: `approved` or `released`)
- [x] ADR 0003 simulator and reference use case
- [x] ADR 0004 pack demos and advisory AI outputs (Accepted 2026-12-04, wording fixed)
- [x] ADR 0005 ancestor check relaxation: **Deferred** 2026-12-04 (not implemented; see the
  evaluation for the trigger and the safer direction)
- [x] ADR 0006 Control Room v0 (Accepted 2026-12-04 with the evaluation's changes)
- [x] ADR 0007 live LLM adapters, models config, worst-case budget checks (Accepted 2026-12-04
  with the evaluation's changes)
- [x] Independent evaluation of ADRs 0004-0007 (`docs/adr/EVALUATION-2026-12-04.md`)
- [x] ADR 0008 run provenance: `model_simulated` and `people_simulated` (Accepted 2026-12-04 by
  the Architect, after its second-model review)
- [x] ADR 0009 gates show and bind what side-effect steps act on (Accepted 2026-12-04, same)
- [x] ADR 0007 amendment (2026-12-04): Architect decisions on who may spend (architect, manager),
  a persistent provider ledger, and the unknown-price cap
- [~] ADR 0010 Control Room live lines (Proposed; implemented on `feat/live-control-room`;
  second-model review done 2026-12-04, R1-R7 and I8 fixed with regression tests; awaiting the
  Architect's approval)
- [x] ADR 0007 amendment: a real model with no bound on spend is refused at start (same branch)
- [ ] ADR 0012 implementation language and process boundaries (Proposed, awaiting the
  Architect): engine stays Python; language-neutral, versioned protocol for out-of-process pack
  handlers; optional independent audit verifier later. Follow-ups if accepted, in order:
  - [ ] isolated runner for the SDLC check only: `sandbox_test` stays in-process and keeps the
    comparison; only the code under test runs in the sandbox (no new protocol)
  - [ ] handler protocol ADR from what that taught; evaluate MCP (stdio, sampling) first
  - [ ] worker runner behind a flag, off by default; worker-only handlers fail closed
  - [ ] other untrusted handlers, as packs choose
  - [ ] chain format draft with conformance vectors (documents format v1, changes no record);
    public follow-up ADR only after ADRs 0008 to 0010 are accepted
  - [ ] optional, after Ed25519 head signing: independent audit verifier (Go or Rust), same
    conformance vectors

## Phase 0 — Foundations
- [x] Repo governance: AGENTS.md, CLAUDE.md, ADR 0001
- [x] Licence (Apache-2.0), NOTICE, CONTRIBUTING, SECURITY, CODE_OF_CONDUCT
- [x] `pyproject.toml`, `src/` layout, lint/type/test tooling, CI
- [x] README (EN) and README.it.md

## Phase 1 — Engine + Data line
- [x] Line definition schema (YAML) and validation
- [x] Engine: stations, agents, tools, state, retries, cost limits
- [x] Human gates (approve / reject with notes / edit) with Architect, Validator, Manager roles
- [x] Audit log (append-only, tamper-evident) and provenance per artifact
- [x] OpenTelemetry traces, metrics, logs
- [~] LLM adapters (ADR 0007, Accepted): OpenAI-compatible adapter with presets (OpenAI, Gemini,
  Groq, OpenRouter, Mistral, Cloudflare, NVIDIA, Cohere, SambaNova, Ollama, LM Studio) and native
  Anthropic, behind `magister[live]`; `magister.models.yaml`, `magister models list|check`,
  worst-case pre-call budget check, per-provider caps, audited JSON repair. Second-model review
  (2026-12-04): H1-H3, M1-M3, L1-L3 fixed with regression tests (ADR 0007, "Review"). Verified
  only against a local fake server: real providers still to be exercised by a human with
  `magister models check`
  - [x] persist provider spend across processes (SQLite ledger, crash recovery; `--ledger` for
    the CLI and the demo) and Control Room hosting of live lines (explicit `live_lines` opt-in,
    managers and architects only, `confirm_live`, `/api/v1/models`, `retail_sales_live`):
    ADR 0010 (Proposed), branch `feat/live-control-room`, reviewed, awaiting approval
  - [ ] streaming and tool calling; per-period provider budgets and a ledger reset command;
    background execution of live stations (today in the request thread)
- [ ] MCP tool support
- [ ] Waivers (architect-signed, time-limited gate skips), Ed25519 signing of chain heads
- [ ] Postgres audit store, payload retention and redaction
- [ ] Out-of-process handlers (sandbox; design proposed in ADR 0012), authenticated identities, external head anchoring, persistent Andon state
- [ ] Gate timeouts and error-rate Andon triggers
- [x] Data pack: ingest, profile, transform, test, catalogue (`packs/data`, `magister-data`)
- [~] Simulator: simulated LLM, personas (careful/hasty/absent), cost-spike chaos (`--chaos`);
  malformed output covered by tests via script override; `--live` done (ADR 0007); tool-timeout injection and dry-run / what-if still to do (ADR 0003)
- [x] Reference use case: retail sales Data Factory, `magister demo data` (ADR 0004 for the demo entry point)
  - [ ] retail line v2: `gate_publish` reviews a tool-made summary of the dataset and
    `catalogue` checks its hash (pack requirement, docs/packs.md); new line version, new
    fingerprint
  - review fixes: deterministic `reconcile` before publication, `gate_profile`, note-dependent
    revision via `SimulatedLLM` `When` entries, stricter line validation; ADR 0005 drafted, then
    Deferred (2026-12-04)
- [~] HTML run report done (data pack); OTel docker-compose demo still to do

## Phase 2 — More packs
- [~] SDLC pack: change request → spec → patch → checks → PR (ADR 0011, Proposed; `packs/sdlc`,
  `magister demo sdlc`, line v2). Second-model adversarial review done 2026-12-04, findings
  H1-H7, M1-M6, L1-L7 fixed with regression tests (checks out of process and judged by the
  engine, one path rule, base and PR payload binding, live models refused). Next: out-of-process
  sandbox first; only then MCP tools with real credentials (Jira/Bitbucket/Jenkins), live models
  and a hosted line
- [ ] Commercial pack: request → quote → margin check → contract draft
- [ ] HR pack: job brief → screening → shortlist → interview kit (propose-only, human decides)
- [ ] `docs/ai-act/` mapping per pack, flagged for legal review

## Phase 3 — Control Room and hardening
- [x] Control Room v0 (ADR 0006, Accepted 2026-12-04; second-model security review done
  2026-12-04, findings M1-M4 and L1-L8 fixed with regression tests): `magister serve` behind `magister[server]`, token-digest identities, sessions with
  CSRF, approval queue bound to `seen_sha256` computed by the page, run detail with server-side
  audit verification, Andon (one/all, budget release), read-only lines, EN/IT, light/dark;
  lines discovered via `magister.lines` (data pack: `retail_sales`). Engine: per-run
  handlers/model/simulated flag, audited Andon refusals. See docs/control-room.md
  - [ ] persist run state (today in memory: a restart loses live runs), quality metrics,
    incidents view, notifications, OIDC/SSO (or an OIDC-fronting proxy), per-role read
    permissions (today agent tokens read everything)
  - [ ] ADR 0005 stays Deferred; if a real line needs it, first an ADR for veto-only inputs
- [~] OpenAPI service (`/api/v1`, OpenAPI JSON) and authentication (tokens); multi-tenant considerations still to do
- [ ] Helm chart, release automation, PyPI publishing

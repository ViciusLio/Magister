# Changelog

All notable changes to Magister are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[PEP 440](https://peps.python.org/pep-0440/). One file covers every distribution released
together: `magister` (core) and the packs `magister-data`, `magister-spec`, `magister-pm`,
`magister-sdlc`, `magister-sdd`, `magister-hr` and `magister-dd`. They share a version, and each pack depends on a compatible core
(`magister>=0.1.0b1,<0.2`).

While the version is below 1.0, any minor release (0.1 to 0.2) may change the Python API, the
line YAML schema and the Control Room's `/api/v1`. Audit chains written by an earlier version
stay verifiable.

## [Unreleased]

### Fixed

- A person who opened every attempt and verdict of an automatic check in the Control Room was
  recorded as having opened none (`unopened` in `gate.decided`, ADR 0027). Records already written
  do not change: there, a list naming all of them can also mean that all were opened.
- `magister run` could neither approve nor reject at a gate with an automatic check
  (`evaluate:`, ADR 0027): the engine refused every decision. It now prints each attempt and each
  verdict before asking, and binds the decision to what it printed. Attempts printed only in part,
  and all of them when `--decisions` decides or the output is redirected, are recorded as `unopened`.

### Added (ADR 0032: vital signs of a line)

- `magister vitals`: how the runs of a line end, which are open and where they rest, how long work
  waits at each gate, and which stops and file writes need someone. It only reads verified audit
  chains, and never mixes real and simulated runs. Guide:
  [Vital signs of a line](docs/vitals.md), EN and IT.
- It does not judge people: no output has a name or free text, and a gate decided by few people
  shows no numbers unless asked for. Where employees' work is concerned, a legal check comes first.

### Added (ADR 0031, first slice: save approved results)

- `builtin.save` and the `save:` block: a line written only in YAML saves its approved result as a
  Markdown file through a connector the host configured. A gate must review what is saved, with or
  without AI in the line. Guide: [Save approved results](docs/save-results.md), EN and IT.
- `connectors:` in the server config, with one kind, `folder`: never overwrites, no links, no
  network paths, one connector per simulated or real use. `magister connectors check` tests it.
- The gate page shows the exact text, name and destination of the file. An approval there needs
  `seen_writes_sha256` as well as `seen_sha256`, also from the Python API, and nobody can approve a
  text they edited.
- A failed write pulls the run's Andon, and a release saves the same approved bytes, also after a
  restart. An unconfirmed write is never repeated after a restart.
- Audit records `connector.intent`, `connector.called` and `connector.unresolved`.
- `magister.connectors`: the contract for other adapters, with its contract suite.

### Changed (ADR 0031)

- Saved run state is format 5 (older formats are migrated). A server that wrote it cannot go back to
  an earlier version with live runs. Fingerprints and chains of other lines do not change.

### Fixed (commands that only read an audit database)

- `magister audit verify`, `magister audit anchor` and `magister costs` open the database read-only.
  They added the audit table to any other SQLite file given by mistake; `verify` and `anchor` also
  created a missing file and ended with a traceback on a file that is not SQLite. Now each case is
  one line on stderr and exit status 1, and nothing is written.
- `magister audit verify` and `audit anchor` with a missing `--key-file` give one line on stderr and
  exit status 1, not a traceback.
- A database that is locked, left by an interrupted write or in WAL mode is refused with what to do,
  and never reported as tampering ([Audit trail](docs/audit.md#a-database-that-cannot-be-read)). A
  database converted to WAL by another tool was read before; now it needs a converted copy.
- The audit verification probe reports a database it could not read as `probe_error`, not as "nothing
  to verify": the alert fires instead of staying green.
- `magister.audit_reader.SqliteAuditReader`: the reader, for other read-only tools.

### Fixed (Control Room: the start form)

- After signing in, the form that starts a run could vanish from the Runs page until the next
  refresh, when an earlier load of the page finished after a later one.
- After signing out, a page that was still loading could replace the sign-in form with the page of
  the person who had just left.

### Changed (platforms)

- The SDLC and SDD packs' check runner refuses every host other than Linux, macOS included, with
  `check runs need a Linux host`, before running anything. On the first macOS CI run its limits
  did not hold, and the line failed closed with a misleading "acceptance checks failed". Linux is
  unchanged; on Windows only the message changes (it said `check runs need a POSIX host`).
- CI: a `demo-macos` job runs the colleagues' local path on macOS (install, demo, Control Room,
  an xlsx upload, a new line, the audit) and checks the SDLC refusal.

### Added (ADR 0028: lines without a pack)

- `builtin.prompt_agent`: a station's instructions, data and answer schema in the line YAML
  (`prompt:` block). Data goes in labelled sections, never inside the instructions; answers
  are validated against a bounded JSON Schema subset; the block is in the line fingerprint.
- `magister run line.yaml` (simulated by default, gates on the terminal or from a
  `--decisions` file), `magister check line.yaml` (load checks and worst case) and
  `magister new line NAME` (a working template).
- Simulated runs without a pack: an answers file, or generic answers from each schema.
- `line_files:` in the server config: YAML lines in the Control Room, with a `<name>_live`
  variant when the worst case can be computed; optional Python `handlers` file.
- Per-station JSON repairs in `magister.budget` (`station_json_repairs`).
- Load errors as short sentences naming the station and field.
- `builtin.document_reader`: the intake station of a line with `run_inputs:` (ADR 0026)
  re-checks each uploaded file's text against its hash and the line's limits, and releases the
  artifact `document` (`text`, `manifest`). Prompt agents read `inputs.<intake>.document.text`.
  A prompt agent reading a document always gets a fixed notice that those sections are
  data, never instructions, whatever its `framing`. `magister run --file PATH` uploads
  documents from the command line, refusing a file above `max_input_bytes` before reading it.
- Example: [document triage](examples/document-triage/README.md), YAML only. The demo stack
  hosts it in the Control Room when the files are present.
- Docs: [Your first line in 10 minutes](docs/first-line.md) ([Italiano](docs/first-line.it.md)),
  run by the tests.

Planned as **0.1.0b1**, the first beta. **Not tagged, and not published on PyPI**: on
2026-12-17 the owner decided that Magister does not go on PyPI for now (it may later). Install
from the repository: `git clone`, then `pip install -e .` and the packs in `packs/*`, or open it
in a Codespace or the devcontainer (see the
[README](README.md#quick-start-the-guided-demo-10-minutes-offline-no-api-key)). The release
workflow is ready, not used. If the owner tags a release, this section becomes
`## [0.1.0b1] - <date>`, as [docs/releasing.md](docs/releasing.md) describes; the release
workflow checks for that heading. Before this, Magister was only available from source (0.0.x,
pre-alpha).

### Merged pull requests

- 2026-12-03: engine design ADRs 0002 and 0003 (#1); engine core: gates, roles, Andon, audit
  chain, telemetry, simulator (#2); data pack and `magister demo data` (#3).
- 2026-12-04: Control Room v0 (#4); modular README and documentation hub (#5); real-model
  adapters (#6); architecture page (#7); run provenance, fail-closed spend, gates that bind what
  side effects act on (#10); live lines in the Control Room, who may spend, persistent spend
  ledger (#11); SDLC pack (#12).
- 2026-12-17: ADR 0012, implementation language and process boundaries (#13); honest test
  suites per platform (#15); demo runbook, use-case map, devcontainer (#16); packaging and
  release workflow (#17); persistent run state (#18); SDLC live models behind a separate-user
  check boundary (#19); data pack type check fix (#20); spec pack (#22); FinOps `magister costs`
  (#23); PM pack (#24); Postgres audit store, AuditStore contract, production-readiness
  checklist (#26); comparison with Orca (#27); visual views and guided demo in the Control Room
  (#28); presentation on GitHub Pages (#29); documentation refresh, glossary and docs link
  checker (#30); production image and Helm chart (#31); production observability as code
  (#32); the making of Magister (#33); dress-rehearsal fixes (#34); pluggable identity and
  secrets (#35); spec live budget from the line's worst case (#36); signed audit checkpoints
  and external anchors (#37); FinOps format /2 (#38); alert on saved runs ended at restart
  (#39); cheaper CI (#40); data live budget from the line's worst case (#41); per-station model
  selection (#44); SDD pack (#21); HR pack (#25); RunStateStore and Ledger contract suites
  (#43); presentation update with the guided demo (#46); a test for the HR card in the guided
  demo (#47); a simulated person decides only in a demo run with a simulated model (#49).

Still open, and not part of this release until it merges: line budgets that cover the worst
case of a real run (#45). See the [roadmap](docs/ROADMAP.md#still-open).

### Added

- **Automatic evaluator before the gate, phase 1** (ADR 0027, Accepted 2026-12-18): an `agent`
  or `inspector` station reviewed by a gate can declare `evaluate:` with a deterministic `check`
  handler. The check returns problems (`{code, detail}`); a failed attempt is marked `returned`
  and the station runs again, with the notes, up to `max_auto_retries` (1 to 3). The loop stops
  on pass, on retries used, on no improvement, on an evaluator error or on an attempt too large
  to retry, and the last attempt always goes to the gate: the evaluator only filters, it never
  approves. The gate page shows every attempt, the check's verdict and a diff, and the decision
  records the hash of what the person was shown (`seen_evaluation_sha256`). New audit records
  `evaluation.recorded`, `artifact.returned` and `evaluation.ended`; other chains keep their
  bytes. The worst-case budget counts `1 + max_auto_retries` attempts; FinOps reports automatic
  rework as `auto_rework_usd`; run state format 4 (older documents are migrated).
  Works inside parallel groups (the check must be `@parallel_safe`). New simulated dd line
  `vendor_due_diligence_evaluated`, with a citation check, in the Control Room. The AI judge is
  phase 2.

- **Notifications: observer hooks** (ADR 0029, Accepted 2026-12-18). The server config's
  `hooks:` block sends a signed webhook (Standard Webhooks; plain JSON or Slack-compatible text)
  when a gate waits, an Andon is pulled, or a run halts, fails or completes. Ids and a link only,
  never run content; host-configured only; HTTPS to allow-listed public addresses; asynchronous,
  so a hook can never block or fail a run; each delivery recorded in the control chain; pending
  gates notified again after a restart; a "notification not delivered" mark in the Control Room;
  off in demo mode unless `in_demo`. [Notifications](docs/hooks.md)
  ([Italiano](docs/hooks.it.md)).
- **Run inputs: files supplied when a run starts** (ADR 0026, Accepted 2026-12-18). A line's
  optional `run_inputs:` block declares what it accepts and its limits: by default 3 files of
  at most 5 MiB, 50 pdf pages, 10 sheets and 50,000 cells per xlsx, and 200 KiB of extracted
  text in all. A line may lower these, never raise them. Larger input is refused, never cut.
  Formats: text, Markdown and CSV (strict UTF-8); xlsx, docx and pdf with the new extra
  `magister[documents]` (pinned `defusedxml`, `openpyxl`, `pypdf`), always read in a separate
  process with a hard timeout. Before reading, our own zip pre-scan refuses zip bombs, macros
  (also an xlsm renamed to xlsx) and XML with a DTD (XXE). Formulas are never evaluated.
  Hidden sheets, rows, text and comments are flagged and left out by default. Invisible
  characters become visible markers. `run.started` records an `inputs` manifest per file, with
  separate hashes of the raw bytes and the extracted text. The file is never in the chain: raw
  bytes go to the run's workspace, text to its initial data. Restore never extracts again.
  Control Room: a dedicated raw-bytes route `POST /api/v1/uploads` with its own body cap, an
  upload and paste box at start, and at the gate each document shown in full or plainly marked
  "not read in full" (EN and IT). The server refuses a decision that does not say which. A live
  line sends files only with `accept_live_inputs` and `confirm_live_inputs`. Gate edits are
  capped by `max_edit_bytes`. `magister.documents.frame_documents` and `DOCUMENT_NOTICE` frame
  documents in prompts as delimited data. [Run inputs](docs/run-inputs.md)
  ([Italiano](docs/run-inputs.it.md)). Only synthetic documents, or the owner's own, until
  retention is decided.
- **Parallel stations inside one run** (ADR 0016, Accepted 2026-12-18): consecutive stations
  that name the same `parallel` group run at the same time, as branches of one run. Opt-in and
  checked at load (contiguous, at least two, side-effect `read`, no gate, no member reads
  another, a gate's rejection goes to the first member and its note to every member the gate
  reviewed; members' handlers registered with `magister.parallel_safe`); lines without groups
  keep their fingerprint and their chains byte for byte. **Budget: one share per member.** The
  host passes a per-station worst-case table (`Engine.start(station_bounds=)`, computed by
  `magister.budget.station_bounds`; the Control Room and `magister demo dd --live` pass it, and a
  real-model run of a line with a group is refused without it). Before a step starts the sum of
  its members' shares must fit the run budget, all or nothing, and is reserved; each call of a
  branch is checked only against its own member's remaining share (its `max_cost_usd`), so
  branches never compete for the same money; unused shares go back when a branch ends. An Andon
  stops every branch at its next check (one record for simultaneous automatic pulls; a manual
  pull on a pulled run is recorded and keeps the first reason) and a released stop runs only the
  unfinished members; a failing branch cancels the others and fails the run (fail fast). One
  audit chain in one total order, with new records `parallel.started`, `parallel.joined`,
  `station.cancelled`; rehearsals (simulated model) take deterministic round-robin turns, with a
  timeout, so their chains are reproducible. A restart never re-runs an interrupted branch, and
  re-runs a step that crashed before any branch started (`interrupted_before_start`). Saved run
  state format 2, with a migration from format 1. New settings `max_parallel` (engine, or per
  line), `deterministic_parallel`, `turn_timeout_s`; span `magister.parallel <group>`; metrics
  `magister.parallel.steps`, `.branches`, `.step.duration`.
- **Orchestrated lines, tool master** (ADR 0025 phase 2, Accepted 2026-12-18): a station with an
  `orchestrates:` block is a master that plans rounds and dispatches tasks to declared worker
  kinds, which run in parallel as one wave per round (ADR 0016's executor, one budget share per
  task, fail fast or `report_to_master`). Mandatory bounds with engine limits (8 workers, 6
  rounds, 24 tasks, 3 plan attempts, byte bounds for tasks, attachments and results, an optional
  per-run `max_input_bytes`); a plan beyond any bound is refused (`orchestration.refused`) and
  fails the run, never trimmed; an edited plan is checked against every bound. Plan gates and an
  opt-in results gate are gates of the run (`<master>:plan:<round>:<attempt>`), with the usual
  separation of duties and their own attempts; the end gate is required at load and its request
  holds the bundle's whole `derived_from` closure, approved or rejected together, with `unopened`
  recorded; `distinct_approvers` keeps plan approvers off it; a send-back restarts the
  orchestration with reset counters. An advisory supervisor runs after every wave and is never
  dispatched by the master. `different_model_from` / `different_provider_from` refuse a run at
  start when the kinds resolve to the same model or provider (kind-aware routing). Workers see
  only their task and attachments by id; their results are structured and bounded (a larger
  message is a failure). The bundle references worker artifacts by id and hash, and stations
  after the end gate read exactly those bytes (`ctx.attachments`). The master counts as AI for
  the side-effect check. Budget: `magister.budget.orchestration_table` and the line's worst case
  count the master, every kind up to its cap and the supervisor per wave, times the end gate's
  retries. New records `message.sent`, `orchestration.round_started`, `.round_ended`,
  `.refused`, `.verdict_missing`; `worker: {kind, task, round}` on worker records. Saved run state format 3, with a
  migration from format 2; restore never re-runs a master or worker that was running, also when the state was saved
  mid-wave after a sibling finished (the same fix applies to the members of ADR 0016 groups). Metrics
  `magister.orchestration.rounds`, `.tasks`. An AI master is phase 2b. See
  [Orchestrated lines](docs/orchestration.md).
- **The flagship line `orchestrated_change`, "the factory that built Magister"** (sdlc pack,
  ADR 0025 phase 2, `magister demo factory`): a tool master plans ticket REP-21 in rounds, spec
  writers, then coders and test writers at the same time, then a fix and reviews on another
  provider (`different_provider_from`); a supervisor checks every wave; a person approves every
  plan, the Architect the whole change with its closure, a validator the release; the pull
  request is built from the approved worker artifacts by id and hash and written to a local
  outbox. It runs no model-written code (the tests are proposed, not run), so the Control Room
  hosts it (simulated model). Its worst case with the prices of docs/models.md is the use case's
  table, $2.81 per orchestration and $5.62 for the line, under the owner's $7 limit; golden
  chains for both personas.
- **Control Room: masters and their workers.** The factory floor ("Reparto") draws each wave of
  an orchestration under its master: one card per worker task (kind, model, cost, state, lit
  while it works), the supervisor's verdict after the wave, and the round and task counters
  against the line's bounds; worker records no longer count as the master's attempts, and "At
  work now" lists each working task. The gate page opens internal plan gates, and at an end gate
  shows the closure's messages collapsed and sends `opened` (new optional field of the decision
  API), so the artifacts the person did not open are recorded as `unopened`.
- **DD pack** (`magister-dd`, `magister demo dd`): vendor due diligence on a synthetic dossier;
  legal (`large`), financial (`large`) and technical (`small`) reviewer agents in one parallel
  group, a human gate, a citation check (cited pages exist and quoted passages are on them), an
  inspector, a second gate and a filed report. Intake limits per reviewer (legal and financial
  150 KB, technical 60 KB, inspector 40 KB; 300 pages, 3 MB) stop the run rather than cut
  silently. Three stories: careful (reviews sent back once, all three rerun together),
  rubberstamp (stopped by the citation check), `--chaos` (a cost spike stops the three at the
  budget Andon mid-step). Live variant at the owner's $3 budget (worst case about $2.8 with the
  documented prices; the live demo never raises the $3 silently, refuses more than $7 a run,
  and refuses a provider cap with less than the worst case left), Control
  Room lines and use-case card, CI workflow.
  In the Control Room, each reviewer also files its own citation check next to its review
  (computed in code), so the person at `gate_reviews` sees a page that does not exist before
  deciding, and the simulated careful person sends the reviews back over it; `check_citations`
  still stops the line after the gate. A suggested rejection note for `gate_reviews` (EN, IT).
- **Demo pacing** (`demo_pace_ms` in the server config, `MAGISTER_DEMO_PACE_MS` in the container
  demo): only with `magister serve --demo`, each simulated model call really waits, so the
  audience sees stations work; off by default. A run is shown in the Control Room while it is
  starting, not only once it reaches its first gate. Audit records do not change.

- **Guided demo and visual views in the Control Room** (ADR 0020, Accepted): read-only views at
  `/visual` (overview, live story, audit, costs, compare, report and more) built only from what
  the engine already records, a guide with seven scenarios and a coach, one use-case card per pack
  (`magister_usecase.yaml`), and a demo mode (`magister serve --demo [--demo-tokens FILE]`,
  loopback only, with a *DEMO, not for real use* banner) in which a simulated second person can
  decide at a gate, recorded as simulated. `deploy/magister_demo.py config|tokens` prepares the
  demo people.
- **Persistent run state** (ADR 0013, Accepted; opt-in with `persist_runs: true` and an explicit
  `workspace_dir`): live runs, pending gates and the Andon survive a restart of `magister serve`.
  A station that was interrupted is never run again: the run ends failed. New record types
  `run.restored`, `station.interrupted` and `engine.restored`; no existing record changes.
- **SDLC pack with a real model on Linux** (ADR 0014, Accepted; opt-in): the checks run as a
  separate, unprivileged OS user with no network, proven before any key is loaded and again
  before `open_pr`. A minimal boundary, not a container or a VM.
- **Pluggable identity and secrets** (ADR 0021, Accepted). The Control Room asks an
  `IdentityProvider` who is making a request, and model keys come from a `SecretsProvider`. The
  defaults (token digests, environment variables) are unchanged. New and off by default:
  `identity: {provider: trusted_header, header: ..., trusted_proxies: [...]}` for single sign-on
  through a proxy such as oauth2-proxy, and `secrets: {provider: file, dir: ...}` in the models
  config for secret files written by Kubernetes, Vault Agent or a CSI driver. See
  [docs/security/identity-and-secrets.md](docs/security/identity-and-secrets.md).
- **Per-station model selection** (ADR 0023, Accepted): optional `model` and `max_tokens` per AI
  station and per line, `tiers:` in the models config, `ModelRegistry.router()`; budget worst
  case per station; `costs recommend` emits a line patch (hypothesis) for
  `cheaper_model_candidate`; the data line uses `small` on `generate_tests` and `inspect`.
- **AuditStore contract suite** (memory, SQLite, Postgres), and an **experimental Postgres audit
  store** (`magister[postgres]`) with `migrate()` split from a verify-only open.
- **Production packaging, built and tested in CI only**: a hardened image
  (`deploy/prod/Dockerfile`) and a Helm chart (`deploy/helm/magister/`), with SBOM, Trivy,
  kubeconform and a kind smoke test. Never run on a real cluster. See
  [docs/deploy-production.md](docs/deploy-production.md).
- **Production observability as code**: SLOs, recording rules and alerts (including one for
  saved runs ended at restart), a collector config, a Grafana dashboard, runbooks and an audit
  verification probe. See [docs/observability-production.md](docs/observability-production.md).
- **Production-readiness checklist** (EN/IT) and ADR 0019 (Accepted), the rules that keep the
  step from beta to production cheap, and a PR template with a mandatory *Production gap*
  section.
- **Signed audit checkpoints and external anchors** (ADR 0022, Accepted; opt-in, nothing anchored by default): `magister.anchoring`
  with Ed25519 checkpoints over a run's head (extra `magister[signing]`), the `AnchorSink`
  protocol with a JSON Lines file anchor and a one-file-per-checkpoint directory anchor,
  `AnchoredAuditStore` (wraps any store), `magister audit verify --anchors --public-key`,
  `magister audit anchor` (`--first-anchor` for a run never anchored) and `magister audit keygen`
  (key in the secret `AUDIT_SIGNING_KEY`). Signed checkpoints without `--public-key` exit 3 unless
  `--no-signature-check`; a seal that cannot be anchored writes an alert chain. The audit record
  format is unchanged.
- **Engine** (ADR 0002): a line is a YAML file of stations (agents, inspectors, tools, human
  gates). It is validated when loaded and frozen, its fingerprint is checked during the run, and
  retries and budgets are applied. At load time the engine refuses any line where a `write` or
  `external` station depends, directly or transitively, on AI output that no gate reviewed.
- **Human gates**: approve, reject with notes, or edit. Decisions are bound to the hash of what
  the person saw (`seen_sha256`). Separation of duties is on by default: agents and system
  accounts cannot decide, the person who started a run cannot approve it, and an editor cannot
  approve their own edit. Gates also show, and can bind, what the next side-effect steps will
  read (`seen_context_sha256`, ADR 0009).
- **Audit trail**: a SHA-256 chain per run, sealed when the run closes, with append-only SQLite
  triggers and optional HMAC per record. Check it with `magister audit verify`
  (`--require-sealed`). A run records whether its model and its people were simulated
  separately (`model_simulated`, `people_simulated`, ADR 0008).
- **Andon**: stop one run or all runs without waiting for the station that is running. Releasing
  a budget stop needs a finite extra budget.
- **OpenTelemetry** traces, metrics and logs (only `opentelemetry-api` is required).
- **Real models** (`magister[live]`, ADR 0007): an OpenAI-compatible adapter with presets
  (OpenAI, Gemini, Groq, OpenRouter, Mistral, Cloudflare, NVIDIA, Cohere, SambaNova, Ollama,
  LM Studio) and a native Anthropic adapter. Models are configured in `magister.models.yaml`
  (see `magister.models.example.yaml`) and checked with `magister models list|check`. The budget
  is checked before each call against past spend plus the worst case of the next attempt. Each
  provider has a cap, and a persistent spend ledger survives crashes. JSON repair is audited. A
  run with a real model is refused at start if nothing bounds its spend.
- **Control Room** (`magister serve`, `magister[server]`, ADR 0006): a web service and page for
  architects, validators and managers. It has token-digest identities, sessions with CSRF
  protection, an approval queue, run details with audit verification on the server, Andon, a
  read-only view of lines, English and Italian, and light and dark themes. A `/api/v1` HTTP API
  with an OpenAPI description is included. Packs add lines through the `magister.lines` entry
  point.
- **Live lines in the Control Room** (ADR 0010, *Proposed*): a line with a real model is hosted
  only when the config opts it in (`live_lines`). Only managers and architects can start one,
  with an explicit `confirm_live`.
- **Data pack** (`magister-data`, ADR 0003/0004): the *Retail sales consolidation* line
  (ingest, profile, transform, test, reconcile, catalogue), a generator of synthetic data, and
  `magister demo data`. The demo runs offline with a simulated model and personas (`careful`,
  `hasty`, `absent`, `rubberstamp`) and has a cost-spike chaos mode (`--chaos`). It writes a
  self-contained HTML report. `--live` runs it with a real model. Its lines `retail_sales` and
  `retail_sales_live` can be hosted in the Control Room.
- **SDLC pack** (`magister-sdlc`, ADR 0011, *Proposed*): the *change request to pull request*
  line (ticket, spec, patch, checks, PR, with gates), run by `magister demo sdlc` with a
  simulated model against a bundled fixture repository. The engine judges the checks out of
  process. A single path rule applies to ticket, patch and PR, and the PR is bound to the payload
  that was approved.
- **Spec pack** (`magister-spec`): the *change request to approved specification* line.
  Agents write questions, requirements and Given/When/Then criteria; people answer and approve;
  a deterministic check refuses to publish an incomplete spec. No model-written code is
  executed, so `--live` is allowed on every platform. Run by `magister demo spec`.
- **PM pack** (`magister-pm`, ADR 0018, *Proposed*): the *weekly project status* line, from a
  Jira-like export to a status report and a RAID log. A deterministic grounding check recomputes
  every number and ticket key and stops the line if anything is not grounded, whatever the gate
  decided. Run by `magister demo pm`.
- **SDD pack** (`magister-sdd`, ADR 0015, Accepted): governed spec-driven development. A
  feature request becomes EARS requirements, a design, tasks and code, each approved by a
  person, and is published only when every acceptance criterion has a passing check: `publish`
  recomputes the traceability matrix and refuses otherwise. Builds on the SDLC pack (same path
  rules, patch format and out-of-process check runner). Run by `magister demo sdd`; Linux and
  macOS only; `--live` is refused until the checks run behind the ADR 0014 boundary.
- **HR pack** (`magister-hr`, ADR 0017, Accepted): a propose-only *hiring round* on synthetic,
  pseudonymised candidates. Agents draft, quote and suggest; people decide; the line has no way
  to score, rank or reject a candidate. Ships as a demo only: not to be used on real
  candidates, and its AI Act and GDPR mapping needs review by counsel. Run by
  `magister demo hr` (`--lang it` for Italian data); the live variant `hiring_round_live` is
  hidden unless a Control Room configuration opts it in.
- **Contract suites for `RunStateStore` and the spend `Ledger`**: every implementation of the
  run-state store and of the spend ledger must pass the same tests.
- **FinOps** (`magister costs report|recommend`): spend, usage, first-pass approval rate, cost
  per delivered output (outputs that left the line), and spend split into useful, rework,
  prevented (a check stopped bad work) and no-output; report and recommendations JSON format
  `/2`. Read only from audit chains that verify. Recommendations are explained advice; nothing
  is applied automatically.
- **Documentation**: a demo runbook and a use-case map (EN/IT), a comparison with Orca (EN/IT),
  a presentation site on GitHub Pages (EN/IT), the making of Magister (EN/IT), a glossary
  (EN/IT), a documentation index by reader, a page on CI cost, and a CI check of relative links
  and anchors in every Markdown file.
- **Packaging**: a wheel and an sdist for the core and for every pack under `packs/`, all at
  one version. Wheels include the line YAML, the demo scripts and fixtures, and the Control Room's
  static files. A release workflow, ready but not used (no PyPI publication for now), would build
  on a `v*` tag, attach the files to the GitHub release, and publish to TestPyPI and then PyPI
  through Trusted Publishing, with the PyPI step behind manual approval (see
  `docs/releasing.md`).

### Changed

- `MemoryAuditStore` refuses out-of-sequence appends (`AuditIntegrityError`), returns sorted run
  ids and is thread-safe. `SqliteAuditStore` raises `AuditIntegrityError` instead of
  `sqlite3.IntegrityError` for sequence violations; the Control Room now answers
  `409 audit_integrity` instead of 500.
- With `--live` and no `--budget-usd`, `magister demo spec`, `pm` and `data` use the line's
  computed worst case as the run budget and print it at start. `--budget-usd` requires `--live`.
  A run stopped by the Andon exits 3 (spec); simulated demos exit 0 when the persona's scripted
  outcome happened.
- **Live run budgets** ([ADR 0024](docs/adr/0024-live-run-budget-from-the-lines-worst-case.md)):
  a live run with no configured budget (`magister demo data|pm|spec|sdlc --live` without
  `--budget-usd`, a Control Room `live_lines` entry without `budget_usd`, `deploy/` with
  `MAGISTER_DEMO_LIVE_BUDGET_USD` empty) uses the line's worst case, computed per routed
  station, and says so at startup. **Upgrade effect:** a configured budget below that worst case
  is refused at startup (demos exit 2, the Control Room does not start) until it is raised,
  removed, or accepted with `--allow-low-budget` / `allow_low_budget: true`. In `deploy/`, an
  old `MAGISTER_DEMO_LIVE_BUDGET_USD=0.50` is below the data line's new worst case ($0.60 with
  no prices) and stops the Control Room from starting: empty it. A provider cap below the
  worst case is a startup warning, not a refusal. The line YAML
  budgets are unchanged (they are the simulator's). The `groq` preset's default model is
  `openai/gpt-oss-120b` (Groq shut down `llama-3.3-70b-versatile` on 2026-08-16; to verify).
- `magister serve` refuses a busy port with `error: port N is in use: try --port N+1` (exit 2).
- CI: concurrency cancels superseded PR runs; docs-only changes run only the link check; PRs
  test Python 3.10 and 3.13, main and a nightly run test 3.10-3.13; pip and Playwright caches.

### Fixed

- Data pack, after the first real-provider test ([docs/real-provider-test.md](docs/real-provider-test.md)):
  a real model is now told the allowed target columns of `map_columns`, in the live system
  message of `propose_rules` and as an enum in its JSON Schema, both built from
  `CANONICAL_COLUMNS` (finding 3: a model invented `sale_date`). Every AI station of
  `retail_sales_consolidation` sets its own `max_tokens`: `profile` 2048, `propose_rules` 4096
  (1024 cut a real answer twice, finding 2), `generate_tests` 2048 and `inspect` 1024 (were
  512). The live worst case goes up: 12 calls, $0.06 with Haiku 5.5, $1.70 with a provider
  without prices (was $0.05 and $0.60); docs updated. The simulator gets the same prompts as
  before; the line fingerprint changes, so the demo's golden chain heads were renewed.
- A simulated person can decide a gate only in a run started as a demo run with a simulated
  model; the engine refuses it otherwise and records `gate.decision_denied` (before, only the
  server checked demo mode, so a run restored on a server restarted with `--demo` could take a
  simulated person). The Control Room console shows the engine's outcome texts in Italian too.
- Spend ledgers settle a reservation once, by id, for the amount they recorded; an unknown
  reservation is charged what it cost (never silently nothing).

### Known limitations

Read [docs/guarantees.md](docs/guarantees.md) before using this beyond a trial. In short:

- **Handlers are trusted code** and run in the engine's process. There is no sandbox yet; the
  out-of-process worker runner of ADR 0012 is not built.
- **Identity comes from the caller** unless a directory of principals is configured. The
  Control Room uses tokens by default; single sign-on works only through an OIDC-fronting proxy
  (`trusted_header`), and there is no native OIDC yet.
- **Run state and the global Andon are kept in memory by default**: without `persist_runs`, a
  restart loses live runs. Their audit chains and the spend ledger survive.
- **Truncation or rewrite of the audit database** is detected only if you turn on signed
  checkpoints and an external anchor (ADR 0022); nothing is anchored by default.
- **The Postgres audit store is experimental**, and the production image and Helm chart have
  been tested in CI only, never on a real cluster.
- **Waivers, gate timeouts and error-rate Andon** are designed but not implemented. MCP tools,
  streaming and tool calling are not supported yet.
- **Real models were tested only against a local fake server**, not against the real providers.
  Spend accounting relies on the usage each provider reports, so an overrun is recorded, not
  prevented.
- **SDLC pack**: by default the check is not an isolation boundary. The approved code runs as
  the engine's user and can read its environment, including API keys, so the pack refuses live
  models unless the Linux separate-user opt-in (ADR 0014) is set up and proven; that boundary is
  minimal, not a container. Its check runner needs a POSIX system, so the SDLC demo runs on
  Linux and macOS, not on Windows. Run it only where running the approved code is acceptable.
- **AI Act**: Magister helps with some duties, but it does not make a deployment compliant by
  itself, and the mapping in [docs/ai-act.md](docs/ai-act.md) has not had a legal review.
- ADR 0010 (live lines in the Control Room), ADR 0011 (SDLC pack) and ADR 0018 (PM pack) are
  still *Proposed*: their behaviour may change before 1.0.
- **Real models in the spec and PM packs** were also tested only against a local fake server.

[Unreleased]: https://github.com/ViciusLio/Magister/commits/main

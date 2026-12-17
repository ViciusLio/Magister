# Changelog

All notable changes to Magister are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[PEP 440](https://peps.python.org/pep-0440/). One file covers the three distributions released
together: `magister` (core), `magister-data` and `magister-sdlc` (packs). They share a version,
and each pack depends on a compatible core (`magister>=0.1.0b1,<0.2`).

While the version is below 1.0, any minor release (0.1 to 0.2) may change the Python API, the
line YAML schema and the Control Room's `/api/v1`. Audit chains written by an earlier version
stay verifiable.

## [Unreleased]

### Added

- **`AuditStore` contract suite** (`tests/contracts/`, ADR 0019 rule 7, Proposed): one suite,
  run against every audit store implementation.
- **Experimental Postgres audit store**: `magister.postgres.PostgresAuditStore`, extra
  `magister[postgres]`, not part of the public API yet. It passes the same contract as SQLite in
  CI (`store-contracts` workflow, Postgres 14 and 17). No host can select it yet.

### Changed

- `MemoryAuditStore` now refuses an append whose `seq` is not the next one of its run
  (`AuditIntegrityError`), as the SQLite store already did. It lists run ids sorted and is
  thread-safe. Code that appended records out of order to a memory store now gets an error.

## [0.1.0b1] - 2026-12-17

First beta, and the first release published to PyPI. Before it, Magister was only available
from source (0.0.x, pre-alpha). Install with `pip install magister magister-data` (add
`magister-sdlc` for the SDLC demo, `magister[server]` for the Control Room, `magister[live]` for
real models).

### Added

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
- Further reference packs ship as separate `magister-<name>` distributions alongside these, at
  the same version.
- **Packaging**: a wheel and an sdist for the core and for every pack under `packs/`, all at
  one version. Wheels include the line YAML, the demo scripts and fixtures, and the Control Room's
  static files. A release workflow builds on a `v*` tag, attaches the files to the GitHub
  release, and publishes to TestPyPI and then PyPI through Trusted Publishing, with the PyPI
  step behind manual approval (see `docs/releasing.md`).

### Known limitations

Read [docs/guarantees.md](docs/guarantees.md) before using this beyond a trial. In short:

- **Handlers are trusted code** and run in the engine's process. There is no sandbox yet.
- **Identity comes from the caller** unless a directory of principals is configured. The
  Control Room uses tokens, and there is no OIDC/SSO yet.
- **Run state and the global Andon are kept in memory**: a restart loses live runs. Their audit
  chains and the spend ledger survive.
- **Truncation or rewrite of the audit database** cannot be detected without an external anchor
  for run heads, which is not implemented yet.
- **Waivers, gate timeouts and error-rate Andon** are designed but not implemented. MCP tools,
  streaming and tool calling are not supported yet.
- **Real models were tested only against a local fake server**, not against the real providers.
  Spend accounting relies on the usage each provider reports, so an overrun is recorded, not
  prevented.
- **SDLC pack**: the check is not an isolation boundary. The approved code runs as the engine's
  user and can read its environment, including API keys. The pack refuses live models until an
  out-of-process sandbox exists. Its check runner needs a POSIX system, so the SDLC demo runs on
  Linux and macOS, not on Windows. Run it only where running the approved code is acceptable.
- **AI Act**: Magister helps with some duties, but it does not make a deployment compliant by
  itself, and the mapping in [docs/ai-act.md](docs/ai-act.md) has not had a legal review.
- ADR 0010 (live lines in the Control Room) and ADR 0011 (SDLC pack) are still *Proposed*: their
  behaviour may change before 1.0.

[Unreleased]: https://github.com/ViciusLio/Magister/compare/v0.1.0b1...HEAD
[0.1.0b1]: https://github.com/ViciusLio/Magister/releases/tag/v0.1.0b1

# Production readiness checklist

*Italiano: [production-readiness.it.md](production-readiness.it.md)*

Status: living document, first written 2026-12-17 against `main` at `afbeb7f`, updated the same
day against `main` at `404f39d` (PRs #15, #16, #17, #22, #23, #24, #30, #31 merged). The rules that keep the
step from beta to production cheap are in
[ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) (Accepted 2026-12-17: they bind from
0.1.0b1). The services production
needs, and the interface each one plugs into, are in the
[target production architecture](architecture-production.md).

**The beta (0.1.0b1) is not production-ready.** This page says why, area by area, and what
would make each area ready. "Production-ready" means every acceptance criterion below is met
and checked, not that the system feels solid. Until then, read [guarantees](guarantees.md) and
the [threat model](security/threat-model.md) before any use with real data, real money or real
people.

## How to read this page

For each area:

- **Beta today**: what the code on `main` does, with the file or ADR that shows it. Work in an
  open pull request is named with its number and is not on `main` until merged.
- **Production requirement**: what a production deployment needs.
- **Acceptance criterion**: a check someone other than the author can run or read. An area is
  done when its criterion passes, not when its code exists.
- **Gap**: small (one focused change, no new design), medium (a design exists or is simple;
  several changes), large (needs a design decision, an ADR, or work outside engineering such as
  legal review or an external test). The reason is given in one line. No day estimates: nobody
  has measured how fast this project delivers work of each size.

A gap does not get smaller because a pull request is open. It changes when that pull request is
merged and its criterion is checked.

## Summary

| # | Area | Gap |
|---|---|---|
| 1 | State and storage | large |
| 2 | High availability and scaling | large |
| 3 | Isolation and agent identity | large |
| 4 | Authentication and authorisation | medium |
| 5 | Secrets | medium |
| 6 | Audit integrity: signing, anchoring, retention, redaction | large |
| 7 | Model providers | medium |
| 8 | Connectors and MCP | large |
| 9 | Observability and SLOs | medium |
| 10 | Backup and restore | medium |
| 11 | Supply chain: SBOM, pinning, signing, images | medium |
| 12 | Security testing | medium |
| 13 | Data protection and AI Act, per pack | large |
| 14 | Upgrade and migration | medium |
| 15 | Support policy | small |

## 1. State and storage

- **Beta today**: the audit chain is stored in SQLite (`src/magister/audit.py`,
  `SqliteAuditStore`) behind an `AuditStore` Protocol (`audit.py`, `class AuditStore`). The
  provider spend ledger is a second set of SQLite tables (`src/magister/live/ledger.py`,
  `_SCHEMA`) behind a `Ledger` Protocol. Run state and the global Andon are in memory by default
  ([guarantees](guarantees.md), "Not enforced today" 4); since PR #18 (ADR 0013, Accepted) the
  Control Room's `persist_runs` saves them through a `RunStateStore` Protocol (memory and SQLite
  stores) as a versioned document (`STATE_FORMAT = 1`).
  Tables are created with `CREATE TABLE IF NOT EXISTS` and carry no schema version; an
  `AuditRecord` has no format field (`audit.py`, `class AuditRecord`); the record fields FinOps
  reads are listed as a contract in [FinOps](finops.md#record-contract). ADR 0002 names Postgres
  as the production backend. A contract suite for `AuditStore`
  (`tests/contracts/test_audit_store.py`, ADR 0019 rule 7) passes on the memory store, SQLite and
  an experimental `PostgresAuditStore` (`src/magister/postgres.py`, extra `magister[postgres]`,
  with a schema version table), the last in CI only (`.github/workflows/store-contracts.yml`,
  Postgres 14 and 17). No host can select it yet: the CLI and the Control Room build
  `SqliteAuditStore` directly. Run state and the ledger each have a contract
  suite over memory and SQLite (`tests/contracts/`), but no Postgres store.
- **Production requirement**: a server-grade database (Postgres, as ADR 0002 decided) for audit,
  ledger and run state, each behind its Protocol; every stored format carries a version; schema
  changes go through numbered migrations that run forward and are tested.
- **Acceptance criterion**: (a) the full test suite passes against Postgres stores and against
  SQLite stores, from the same Protocol tests; (b) each store reports a schema version and
  `magister` refuses to start on an unknown or newer one with a clear message; (c) a migration
  test opens a database written by the previous minor release and upgrades it, and the chains
  in it still pass `magister audit verify --require-sealed`.
- **Gap**: large. The audit store interface is proven (criterion (a) met for audit only), but the
  ledger and run state have no second backend, SQLite stores have no schema versions, there is no
  migration tool, and the audit format itself is defined only by Python code (PR #13, ADR 0012,
  "Impact on the audit format").

## 2. High availability and scaling

- **Beta today**: one Control Room process per database (ADR 0006; PR #18's ADR 0013, "One
  process per database", not detected). Sessions and rate-limit counters are in memory
  ([threat model](security/threat-model.md) item 8). Live stations run in the request thread
  (ROADMAP, "background execution of live stations"). Ledger crash recovery relies on POSIX
  `flock` on a local filesystem (threat model item 7).
  A production image (`deploy/prod/Dockerfile`) and a Helm chart (`deploy/helm/magister/`) are
  built and installed in a kind cluster by CI (`.github/workflows/prod-image.yml`), see
  [production deployment](deploy-production.md). The chart is a single-replica Deployment
  (`Recreate`) on one volume, and its `database.type` accepts only `sqlite`.
- **Production requirement**: more than one server replica without double execution of a run;
  station work in workers apart from the web process; shared sessions and rate limits; a
  documented failure mode when the database is unavailable; a container image and a Helm chart
  built and tested in CI.
- **Acceptance criterion**: (a) a test with two server processes on one database shows that each
  run is executed by exactly one of them (a lease or lock in the store) and that a killed
  process's runs are taken over; (b) the image and chart are built in CI on every pull request
  and a chart install test (for example in kind) reaches the API (met for one replica:
  `prod-image.yml` installs the chart in kind and calls the authenticated `/api/v1/lines`); (c) a
  documented and measured capacity figure (runs, people, live calls) for one replica.
- **Gap**: large. Needs a decision on leases and workers (an ADR) on top of persistent run state;
  nothing exists for multi-process today.

## 3. Isolation and agent identity

- **Beta today**: handlers are trusted code in the engine's process (threat model item 1).
  `side_effect` is declared by the line author (item 9). The SDLC pack runs model-written,
  approved code as the engine's user (item 12, ADR 0011, Proposed); PR #19 (ADR 0014, Accepted)
  added a proven separate-OS-user boundary on Linux, and live models stay refused without it.
  Agents are principals of kind `agent` (`src/magister/principals.py`) that cannot decide at
  gates; there is no per-agent credential towards external systems.
- **Production requirement**: untrusted tools and model-written code run out of process behind
  an isolation provider (container, gVisor or VM class) chosen by configuration; each agent acts
  with its own least-privilege identity towards external systems; the boundary is proven at
  start, as PR #19 does for the separate user.
- **Acceptance criterion**: (a) the threat model's items 1 and 12 are rewritten from "not
  enforced" to "enforced when provider X is configured", with the attack probes of the SDLC
  review re-run against that provider and failing; (b) an isolation-provider interface with at
  least two implementations (separate user, container) and the same self-test; (c) audit
  records name the provider and the identity each tool call used.
- **Gap**: large. The process boundary is designed per pack (PR #19), not as a core provider;
  ADR 0012 (PR #13, Accepted) decides a versioned, language-neutral
  process boundary for pack handlers (workers) whose output is untrusted; it is not built yet.

## 4. Authentication and authorisation

- **Beta today**: the Control Room authenticates with bearer tokens stored as SHA-256 digests,
  cookie sessions with CSRF for humans (ADR 0006, `src/magister/server/auth.py`). The engine
  checks roles against a directory of principals when the host gives one. Every authenticated
  principal, agent tokens included, can read every run (threat model item 8). No OIDC/SSO
  ([guarantees](guarantees.md), "Not enforced today" 2). Starting a paid run needs
  `start_live_run` (managers, architects).
- **Production requirement**: people log in through the organisation's identity provider
  (OIDC); read permissions per role and per line; token issuance, expiry and revocation without
  editing a config file.
- **Acceptance criterion**: (a) an OIDC login test against a test identity provider maps groups
  to Magister roles; (b) tests show that an agent token and a validator without access to a line
  get 403 on that line's runs; (c) a revoked token is refused within a stated time.
- **Gap**: medium. The role model and the engine checks exist; OIDC and per-line read
  permissions are additions behind the existing authentication layer.

## 5. Secrets

- **Beta today**: provider keys come from environment variables or an owned `chmod 600` file and
  are kept out of logs, records, errors, telemetry and `repr` (ADR 0007, threat model item 7,
  `src/magister/live/adapters.py` `redact`). The audit HMAC key comes from an environment
  variable or a file (`src/magister/server/config.py`, `load_audit_key`). Anyone who can read the
  process environment has the keys. No secret-manager integration, no rotation.
- **Production requirement**: secrets read through a pluggable provider (environment and file
  for development; a secret manager such as Vault or a cloud KMS in production); rotation of
  provider keys without a restart; audit key rotation that keeps old chains verifiable.
- **Acceptance criterion**: (a) a secret-provider interface with an environment provider and one
  external provider, covered by the existing leak tests (`tests/live/`); (b) a documented and
  tested rotation of the audit key: chains written before and after verify with their key ids;
  (c) no secret value appears in a full test run's logs, database files or telemetry (the
  existing leak tests, extended to the new provider).
- **Gap**: medium. Redaction is strong and tested; what is missing is the provider interface and
  key ids for rotation.

## 6. Audit integrity: signing, anchoring, retention and redaction

- **Beta today**: SHA-256 chain per run, sealed on close, append-only SQLite triggers, optional
  HMAC per record, `--expect-head` and `--require-sealed` ([audit](audit.md), ADR 0002).
  Truncation or rewrite by someone with write access needs an external anchor, not implemented
  (threat model item 3). Ed25519 signing of chain heads is planned (ROADMAP Phase 1). ADR 0002
  decided a 90-day payload retention and a separate payload store with redaction, so erasure
  does not break the chain; neither is implemented (ROADMAP, "payload retention and redaction").
  PR #18's run-state documents hold artifact payloads of live runs in the database until the run
  ends (ADR 0013, "Payloads at rest").
- **Production requirement**: signed chain heads (Ed25519, key outside the database); heads
  anchored outside the database (WORM storage or another system) on a schedule; a payload store
  with retention and redaction that leaves the hash chain verifiable; a written specification of
  the record format, so a verifier does not depend on reading Python.
- **Acceptance criterion**: (a) a test rewrites a whole chain with full database access and
  `magister audit verify` fails against the anchor; (b) a payload erased under the retention
  policy leaves its chain verifying, and the erasure itself is a record; (c) an independent
  verifier written from the format specification (any language) agrees with `audit verify` on
  the test corpus.
- **Gap**: large. Three features plus a format specification; the anchor target needs a
  decision.

## 7. Model providers

- **Beta today**: OpenAI-compatible and native Anthropic adapters behind `magister[live]`,
  worst-case budget check before each call, per-provider caps in a persisted ledger (ADR 0007,
  ADR 0010 Proposed). Verified only against a local fake server (ROADMAP Phase 1). No streaming,
  no tool calling, no per-period budgets (ROADMAP). The ledger is per file: other software using
  the same key is not counted (guarantees 4).
- **Production requirement**: each supported provider exercised for real by a maintained
  conformance check; per-period budgets; provider failover rules declared per line; spend
  accounting shared by every replica.
- **Acceptance criterion**: (a) `magister models check` passes against each provider listed as
  supported, run by a person and recorded per release; (b) per-period budget tests (day, month)
  including a restart; (c) the ledger runs on the production database and the two-process test
  of area 2 shows one shared total.
- **Gap**: medium. The adapters and the budget design exist; real-provider checks and periods are
  additions.

## 8. Connectors and MCP

- **Beta today**: no MCP support (ROADMAP Phase 1, "MCP tool support"). Packs act on the world
  through local folders (`outbox`, `inbox`) and fixture repositories; the SDLC pack writes a PR
  file to an outbox, not to a real code host (ADR 0011). Tools declare their own side effect
  (threat model item 9).
- **Production requirement**: connectors to real systems (MCP servers and native clients) with
  per-connector credentials (area 5), side effects declared by the connector and checked by the
  engine, idempotent writes, and timeouts and retries recorded in the audit chain.
- **Acceptance criterion**: (a) one MCP client in the core, tested against a local MCP server,
  with its `read`/`write`/`external` classification fixed by configuration that the line author
  cannot override; (b) a write connector that is called twice with the same approved payload
  produces one effect; (c) every connector call is an audit record with the connector, the
  identity used and the payload hash.
- **Gap**: large. Not started, and it changes the trust model of `side_effect`.

## 9. Observability and SLOs

- **Beta today**: OpenTelemetry API only; spans per station and model call and six counters
  (`src/magister/telemetry.py`, [observability](observability.md)). ADR 0010's live lines add no
  span or metric yet. The demo stack has an optional collector and Jaeger (`deploy/compose.yaml`).
  The Control Room has `/healthz` (always `ok`: no check of the database) and an authenticated
  `/metrics` (`src/magister/server/app.py`); the Helm chart uses `/healthz` for its probes. No
  service-level objectives, alerts or dashboards are defined.
- **Production requirement**: documented SLOs (availability of the Control Room, gate page
  latency, time to Andon effect, audit append success); metrics and alerts that measure them;
  health and readiness endpoints for the orchestrator.
- **Acceptance criterion**: (a) an SLO document with each objective tied to a named metric;
  (b) an alert rule per objective, tested by injecting the failure (for example a locked
  database for audit append); (c) `/healthz` and `/readyz` that fail when the database or a
  required provider is unreachable.
- **Gap**: medium. The telemetry base exists; objectives, alerts and probes are to be added.

## 10. Backup and restore

- **Beta today**: SQLite files on local disk (audit, ledger, and with `persist_runs` run state);
  `magister audit verify` checks a database. No documented backup, restore or recovery test.
  Ledger recovery assumes a local filesystem (`flock`).
- **Production requirement**: documented backup of every store (online, consistent across audit,
  ledger and run state), a restore procedure, stated recovery point and recovery time
  objectives, and a regular restore test.
- **Acceptance criterion**: (a) a scripted restore test in CI: back up during a running demo,
  restore to a new database, every chain verifies against its anchored head (area 6) and
  restored runs resume or end as failed, never silently continue from an older state; (b) the
  runbook states RPO and RTO and how they were measured.
- **Gap**: medium. Mostly procedure and tests, once Postgres (area 1) and anchoring (area 6)
  exist; PR #18's fail-closed restore already refuses a state behind its chain.

## 11. Supply chain: SBOM, pinning, signing, images

- **Beta today**: dependencies have lower bounds only (`pyproject.toml`). The release workflow
  (`.github/workflows/release.yml`) is ready to publish to PyPI with Trusted Publishing and PEP
  740 attestations (ready, not published: the owner decided on 2026-12-17 not to publish for
  now), every action pinned to a commit SHA, and CI checks that packs pin the core within
  a minor range. The production image (`deploy/prod/Dockerfile`) is built from wheels, pins its
  base by digest and runs as a non-root user on a read-only root filesystem; CI produces an SPDX
  SBOM and scans it with Trivy, and installs the chart in kind (`prod-image.yml`). Keyless cosign
  signing and publishing to GHCR are written for `v*` tags but have not run yet. Dependencies are
  not hash-locked ([production deployment](deploy-production.md#what-is-still-missing)).
- **Production requirement**: a lock file for the server image; an SBOM per release (wheels and
  image); signed images with provenance; a dependency update policy.
- **Acceptance criterion**: (a) the release attaches an SBOM (CycloneDX or SPDX) for the wheels
  and the image; (b) the image is built from the released wheels with hashed requirements and
  signed (for example with Sigstore), and the signature is verified in a CI step; (c) a
  vulnerability scan of the image runs in CI and its policy (what blocks a release) is written
  down.
- **Gap**: medium. Publishing, attestation, a production image, an SBOM and a scan exist;
  signing has to run once on a real tag, and a lock file and a written scan policy are still
  missing.

## 12. Security testing

- **Beta today**: adversarial second-model reviews with reproducing probes, each fix covered by a
  regression test (`tests/test_security.py`, `tests/server/`, `tests/live/test_review_fixes.py`,
  `packs/sdlc/tests/test_review_fixes.py`; [threat model](security/threat-model.md)). Ruff runs
  the `S` (security) rules. No dependency vulnerability scan of the packages, no fuzzing, no
  external test. `SECURITY.md` calls the project a beta, not production-ready.
- **Production requirement**: a dependency and static scan in CI; fuzzing of the parsers that
  take untrusted input (line YAML, model output, the HTTP API); an external penetration test of
  the Control Room before the first production release; a disclosure process with response
  times.
- **Acceptance criterion**: (a) the CI scan runs on every pull request with a written failure
  policy; (b) fuzz targets for line loading, structured model output and the API, run for a
  stated time per release with no open crash; (c) a report from an external tester with every
  high finding fixed or accepted in writing by the Architect.
- **Gap**: medium. The internal review practice is strong; the external test and fuzzing need
  people and time outside this repository.

## 13. Data protection and AI Act, per pack

- **Beta today**: [AI Act](ai-act.md) maps engine features to articles, flagged for legal review,
  and says Magister does not make a deployment compliant by itself (guarantees 7). A per-pack
  mapping is on the ROADMAP (Phase 2, "`docs/ai-act/` mapping per pack"). PR #25 (HR pack,
  ADR 0017 Proposed) adds a mapping for recruitment, which the pack itself treats as high-risk
  (Annex III point 4(a), as cited there), flagged for legal review. Retention and erasure of
  payloads are not implemented (area 6). Packs run on synthetic data.
- **Production requirement**: for each pack used in production, a mapping reviewed by a
  qualified lawyer; a data protection impact assessment where personal data is processed;
  retention and erasure that work (area 6); instructions for use per pack.
- **Acceptance criterion**: (a) each pack's mapping cites its articles and carries the name and
  date of the legal review; (b) an erasure request for one person's data is executed in a test
  and leaves every chain verifiable; (c) the instructions for use of each pack list what the
  deployer must still do.
- **Gap**: large. Legal review is outside engineering, and erasure depends on area 6.

This page makes no legal claim of its own; it repeats where other documents cite articles. All
such statements need human legal review.

## 14. Upgrade and migration

- **Beta today**: `main` is at 0.1.0b1, with one version source per package and packs pinned to
  `magister>=0.1.0b1,<0.2`. FinOps, the spec pack and the PM pack write JSON with a `format`
  id; the audit chain and the stores do not. Lines carry a `version` and a fingerprint
  checked while a run is live (`src/magister/line.py`, `src/magister/engine.py`). Old chains
  must keep verifying (ADR 0008 pins demo heads). There is no migration tool, no deprecation
  policy and no stated compatibility for the API, the CLI or stored formats.
- **Production requirement**: the compatibility rules of ADR 0019: versioned stored formats with
  migrations, versioned pack and line contracts, a public API and CLI with a deprecation policy,
  and a tested upgrade path from each previous minor release.
- **Acceptance criterion**: (a) an upgrade test in CI installs the previous release, writes runs
  (ended, waiting at a gate, stopped by Andon), upgrades, and checks that chains verify and
  restored runs continue or end as failed with a record; (b) the changelog lists every
  deprecation with its removal release; (c) the documented public API is checked in CI against
  the previous release (for example by comparing `__all__` and the OpenAPI document).
- **Gap**: medium. Rules are cheap if adopted now (ADR 0019); expensive if each feature merges
  without them.

## 15. Support policy

- **Beta today**: `SECURITY.md` asks for private reports and aims to acknowledge within 5 working
  days, and calls the project a beta (0.1.0b1), not production-ready. There is no statement of supported versions, Python
  versions per release, or how long a release gets fixes. CI tests Python 3.10 to 3.13 on
  Ubuntu (plus Windows for some packs); [getting started](getting-started.md) documents
  platform limits (for example POSIX-only parts).
- **Production requirement**: a written support policy: which releases get security fixes and
  for how long, supported Python versions and operating systems, and the response times the
  maintainers can commit to.
- **Acceptance criterion**: a `SUPPORT.md` (or a section of `SECURITY.md`) approved by the
  owner, consistent with the CI matrix and the platform notes, and referenced from the README.
- **Gap**: small. A document; the hard part is the owner's commitment, not engineering.

## Keeping this page true

- Every feature pull request states its production gap (ADR 0019, rule 6) and, when it closes
  part of one, updates the area here with evidence.
- When an area's criterion is checked, record who checked it and when, and keep the check
  runnable.
- Do not change a gap size without a reason in the same line.

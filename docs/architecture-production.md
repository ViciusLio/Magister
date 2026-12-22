# Target production architecture

*Italiano: [architecture-production.it.md](architecture-production.it.md)*

Status: target, not built. Written 2026-12-17 against `main` at `404f39d`. The principle comes
from the owner: **the beta runs on home-made pieces** (SQLite, environment variables, the
Codespace container of the demo), **production already has in its architecture every service we
know it will need**. This page names those services and the Magister interface each one plugs
into. It also says plainly where that interface does not exist yet.

Related: [production readiness](production-readiness.md) (the checklist with acceptance
criteria) and [ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) (Accepted; rule 7
defines when an interface counts as swappable). How a run flows inside the engine is in
[architecture](architecture.md).

## Diagram

```mermaid
flowchart LR
  subgraph people["People"]
    browser["Validators, managers, architects<br/>(browser)"]
  end
  subgraph edge["Edge"]
    proxy["TLS proxy / ingress"]
    idp["Identity provider<br/>(OIDC)"]
  end
  subgraph cluster["Kubernetes (Helm chart, signed image)"]
    room["Control Room replicas<br/>magister serve"]
    workers["Station workers"]
    jobs["Check jobs<br/>(one container per run,<br/>no network, no secrets)"]
    otelcol["OpenTelemetry collector"]
  end
  subgraph data["Managed services"]
    pg[("Postgres<br/>audit, run state, ledger,<br/>sessions")]
    vault["Secret manager<br/>(provider keys, audit key)"]
    kms["Signing key<br/>(KMS / HSM)"]
    worm[("Immutable storage<br/>anchored chain heads")]
    obs["Traces, metrics, logs<br/>backend"]
  end
  subgraph outside["External systems"]
    llm["Model providers"]
    mcp["MCP servers<br/>(Git host, issue tracker, ...)"]
  end
  browser --> proxy --> room
  room -. login .-> idp
  room --> pg
  workers --> pg
  room --> workers
  workers --> jobs
  workers --> llm
  workers --> mcp
  room -. keys .-> vault
  workers -. keys .-> vault
  workers -. sign heads .-> kms
  workers -. anchor heads .-> worm
  room --> otelcol
  workers --> otelcol
  otelcol --> obs
```

Of this diagram, what exists today is `magister serve` as one process, the model provider
adapters, and an OpenTelemetry collector with Jaeger in the demo (`deploy/compose.yaml`). The
cluster box exists as a single-replica Helm chart with a production image, built and installed
in kind by CI only ([production deployment](deploy-production.md)).

## How to read the status

- **ready**: a Protocol (or an open standard) exists, and at least two implementations pass one
  contract suite that runs against every implementation, or one implementation plus a
  conformance fake that is not the reference implementation (ADR 0019, rule 7).
- **partial**: there is a seam in the code (a Protocol, a mapping, a callable), but no contract
  suite, only one implementation, or hosts that hard-wire the beta implementation.
- **missing interface**: the code calls the beta mechanism directly. Plugging in the production
  service means first adding the interface.

Gap sizes follow the checklist: small, medium or large, with a one-line reason and no day
estimates.

## Needs, one by one

### 1. Run state

- **Beta**: in memory in the engine by default; a restart loses live runs (threat model item 4).
  Since PR #18 (ADR 0013, Accepted) the Control Room's `persist_runs` saves it through
  `RunStateStore` in a SQLite store in the audit file.
- **Production service**: Postgres, shared by every replica, with a lease per run (checklist
  area 2).
- **Interface**: `RunStateStore`, `src/magister/state.py:37` (`MemoryRunStateStore`,
  `SqliteRunStateStore`).
- **Status**: partial: two implementations pass one contract suite
  (`tests/contracts/test_run_state_store.py`); no shared production store.
- **Gap**: medium. The Protocol is designed; what remains is a Postgres implementation (added
  to the suite) and leases for multi-replica execution.

### 2. Audit store

- **Beta**: SQLite with append-only triggers (`SqliteAuditStore`, `src/magister/audit.py:102`).
- **Production service**: Postgres (ADR 0002). The owning role runs
  `PostgresAuditStore.migrate` as a deployment step (all the DDL). The application opens the
  store with a role that has only `USAGE` on the schema, `SELECT, INSERT` on `audit` and `SELECT`
  on `magister_schema`. Opening runs no DDL; it checks the schema version and the guards.
- **Interface**: `AuditStore`, `src/magister/audit.py:63`. The contract suite is
  `tests/contracts/test_audit_store.py`. It runs against the memory store, SQLite and Postgres
  (`src/magister/postgres.py`, experimental, extra `magister[postgres]`). CI runs the Postgres
  cases in `.github/workflows/store-contracts.yml` on Postgres 14 and 17, opening the store as
  such a restricted role. A sequence violation is `AuditIntegrityError` in every backend.
- **What the Postgres guards stop, and what they only detect**: triggers refuse UPDATE, DELETE,
  TRUNCATE and out-of-sequence INSERTs. They are `ENABLE ALWAYS`, so `session_replication_role =
  replica` does not switch them off. The application role cannot alter or drop them. The owner
  (or a superuser) can still disable or drop a trigger, replace a guard function, or add a
  trigger, a rule or row-level security. These are **detected**: opening the store, or
  `verify_guards()` at any time, refuses them. They are **not prevented**, and a change made
  and undone between two checks is not seen. `OVERRIDING SYSTEM VALUE` does not apply (no
  identity columns). A superuser who edits rows and restores the guards is caught only by signed,
  externally anchored heads (need 7).
- **Status**: the interface is **ready** (three implementations pass one suite). Selection is
  missing: the CLI (`src/magister/cli.py:97`) and the Control Room
  (`src/magister/server/app.py:544`) build `SqliteAuditStore` directly, and there is no
  configuration key to choose Postgres (the Helm chart's `database.type` refuses anything but
  `sqlite`). The SQLite store has no schema version yet.
- **Gap**: small. A store section in the server config and the CLI, the SQLite schema version,
  and declaring the Postgres store stable.

### 3. Spend ledger

- **Beta**: SQLite tables next to the audit (`SqliteLedgerStore`,
  `src/magister/live/ledger.py:195`). Crash recovery relies on POSIX `flock` on a local
  filesystem.
- **Production service**: Postgres, one transaction per reservation, shared by every replica.
  Recovery uses the database (leases or advisory locks), not file locks.
- **Interface**: `Ledger` (per provider), `src/magister/live/ledger.py:63`. The store underneath
  (`SqliteLedgerStore`) is a concrete class with no Protocol.
- **Status**: partial. `Ledger` is under contract (`SpendLedger`, `SqliteSpendLedger`,
  `tests/contracts/test_ledger.py`): the same rules within one process. Cross-process locking
  and recovery of reservations left open by a dead process are SQLite's only, and the store
  is not under contract.
- **Gap**: medium. A store Protocol has to be extracted, and recovery redesigned without
  `flock`. Then a Postgres implementation, and a contract suite that includes the concurrency
  and crash cases already tested for SQLite (`tests/test_spend_ledger.py`).

### 4. Identity

- **Beta**: bearer tokens stored as SHA-256 digests in the server config (`TokenDirectory`,
  `src/magister/server/config.py:187`). Cookie sessions for humans are in memory
  (`SessionStore`, `src/magister/server/auth.py:33`).
- **Production service**: the organisation's OIDC identity provider for people; workload
  identity or short-lived tokens for agents and systems.
- **Interface**: the engine checks principals against `directory: Mapping[str, Principal]`
  (`src/magister/engine.py:470`). That seam is enough for the engine. The Control Room's
  authenticator (`TokenDirectory.lookup`) and session store are concrete classes.
- **Status**: partial. The engine side is fine. On the server side there is no authenticator
  Protocol and no session store Protocol, and sessions cannot be shared between replicas.
- **Gap**: medium. Two small Protocols, an OIDC authenticator, and a shared session store.

### 5. Secrets

- **Beta**: environment variables or owned `chmod 600` files. Provider keys are resolved from
  the environment in `resolve(config, env)`, `src/magister/live/config.py:306`, and wrapped in
  `Secret` (`src/magister/live/config.py:41`). The audit key comes from `MAGISTER_AUDIT_KEY` or a
  key file (`load_audit_key`, `src/magister/server/config.py:204`).
- **Production service**: a secret manager (Vault, a cloud secret manager, or Kubernetes Secrets
  mounted through a CSI driver), with rotation.
- **Interface**: none. `resolve` takes an `env` mapping, which a secret manager could fill once
  at start. There is no named-secret provider, no refresh and no key id.
- **Status**: missing interface.
- **Gap**: medium. A provider Protocol (get by name, with a key id) and an environment/file
  implementation that keeps today's behaviour. Then one external provider, and key ids in
  audit records so that a rotated key leaves old chains verifiable.

### 6. Check isolation

- **Beta**: SDLC checks run model-written, approved code as the engine's user, in a subprocess
  with rlimits (`run_check`, `packs/sdlc/src/magister_sdlc/checks.py:119`). The pack says this is
  not an isolation boundary. PR #19 (ADR 0014, Accepted) added a proven separate OS user on
  Linux. The demo's Codespace container isolates the whole demo from the presenter's machine,
  not one run from the engine.
- **Production service**: one short-lived container per check run, for example a Kubernetes Job
  with a sandboxed runtime (gVisor or Kata). It has no network, no service account token and no
  secrets, gets a read-only copy of the inputs, and returns its result through the job's output
  only.
- **Interface**: none in the core. Inside the SDLC pack the boundary is a closed set
  (`SeparateUser | NoBoundary`, `packs/sdlc/src/magister_sdlc/isolation.py`), and the handler accepts only the name `separate_user`.
- **Status**: missing interface.
- **Gap**: large. A core isolation Protocol is needed (prepare, run, prove). The separate user
  and a Kubernetes Job become two implementations of it, each with the same self-test. Every
  pack that runs untrusted code has to move to it. ADR 0012 (PR #13, Accepted) decides a versioned,
  language-neutral worker boundary for pack handlers; it is not built yet.

### 7. Audit integrity

- **Beta**: SHA-256 chain per run, sealed on close, optional HMAC per record (`compute_mac`,
  `src/magister/audit.py:175`). Verification against a head the operator kept elsewhere
  (`--expect-head`). No signing and no anchoring (threat model item 3).
- **Production service**: Ed25519 signatures on chain heads, with the key in a KMS or HSM.
  Heads are anchored on a schedule in immutable storage (object storage with a compliance-mode
  retention lock, or a transparency log).
- **Interface**: none. The HMAC key is a constructor argument (`audit_key: bytes`). There is no
  signer or anchor Protocol, and no record of which key signed what.
- **Status**: missing interface.
- **Gap**: large. A signer Protocol and an anchor Protocol, a format change for signed heads
  (with a format version, ADR 0019 rule 1), and a verifier that checks against the anchor.

### 8. Telemetry

- **Beta**: the OpenTelemetry API only (`src/magister/telemetry.py`). The host chooses SDK and
  exporter. The demo stack runs a collector and Jaeger (`deploy/compose.yaml`,
  `deploy/otel-collector.yaml`).
- **Production service**: an OpenTelemetry collector in the cluster that exports to the
  organisation's traces, metrics and logs backend.
- **Interface**: the OpenTelemetry API, an open standard. Any backend with an OTLP receiver
  plugs in without code changes.
- **Status**: ready for plumbing. What is missing is content: SLOs, alerts, a readiness probe
  that checks the database (`/healthz` always answers `ok`), and spans or metrics for live lines
  (checklist area 9).
- **Gap**: small for the plumbing. The SLO work is in checklist area 9 (medium).

### 9. Connectors

- **Beta**: tools are Python callables (`Handler`, `src/magister/engine.py:111`). Each declares
  a `side_effect` in the line (`src/magister/line.py:26`). Packs simulate Git hosts and issue
  trackers with local inbox and outbox folders.
- **Production service**: MCP servers for each external system (Git host, issue tracker,
  catalogue, ...), each with its own credentials (need 5) and declared side effects.
- **Interface**: missing. `Handler` is a function seam, not a connector contract. There is no MCP
  client, no connector identity, and no idempotency key.
- **Status**: missing interface.
- **Gap**: large. An MCP client in the core, a connector contract (side effect fixed by
  configuration rather than by the line author, idempotent writes, one audit record per call),
  and packs that move from outbox folders to connectors.
- **Design**: [ADR 0031](adr/0031-connector-contract.md), Accepted, not implemented yet. It puts
  the contract first, a folder adapter next, and MCP later as one adapter.

### 10. Distribution

- **Beta**: installed from the repository (`git clone`, `pip install -e .` and the packs in
  `packs/*`), or in the Codespace or devcontainer. `.github/workflows/release.yml` is ready to
  publish wheels to PyPI (Trusted Publishing, PEP 740 attestations), but nothing is published:
  the owner decided on 2026-12-17 not to publish on PyPI for now. A devcontainer for the Codespace demo (`.devcontainer/`). A demo image and
  Compose stack (`deploy/Dockerfile`, `deploy/compose.yaml`). A production image
  (`deploy/prod/Dockerfile`) and a single-replica Helm chart (`deploy/helm/magister/`), built,
  scanned (SPDX SBOM, Trivy) and installed in kind by `.github/workflows/prod-image.yml`.
- **Production service**: a signed production image built from the released wheels, with an
  SBOM, plus a Helm chart. Both are built and smoke-tested in CI (ADR 0019 rule 5) and published
  only on a release.
- **Interface**: not applicable (packaging).
- **Status**: partial. Image, chart, SBOM and scan exist and run in CI. Keyless cosign signing
  and publishing to GHCR are written for `v*` tags and have never run. Dependencies are not
  hash-locked. The chart is single-replica and SQLite-only, and has never run on a real cluster.
- **Gap**: small for packaging (run the signing once on a tag, add a lock file). Running more
  than one replica depends on needs 1, 3 and 4, not on packaging.

## Two more needs the list did not name

| Need | Beta | Production service | Interface | Status | Gap |
|---|---|---|---|---|---|
| Model providers | OpenAI-compatible and Anthropic adapters, simulator (ADR 0007) | The same providers, through an egress proxy | `LLMAdapter`, `src/magister/llm.py:30` | partial: three implementations, no shared contract suite (adapter tests run against a local fake server) | small: turn the existing fake-server tests into a contract suite |
| Sessions and rate limits | In memory (`SessionStore`, `src/magister/server/auth.py:33`; `FailureLimiter`, `:87`) | Postgres or a shared cache | none | missing interface | medium: needed before a second replica (checklist area 2) |

## What follows from this page

- **Ready today**: the audit store interface and telemetry plumbing.
- **Partial**: run state, spend ledger, identity, model providers, distribution
  (image and chart exist; signing not yet run, single replica).
- **Missing interface**: secrets, check isolation, audit integrity, connectors, sessions.

The ADR 0019 rules apply to each of these when they are written: a Protocol first, with the
beta mechanism as its first implementation, then a contract suite, then the production
implementation in CI. Each change updates the matching row here and in the checklist.

# ADR 0019 — Beta-to-production compatibility rules

- Status: **Accepted** (2026-12-17) by the Architect, after a second-model review that
  recommended acceptance with changes (made in the same pull request, #26). Decisions:
  - **(A)** The rules bind from 0.1.0b1, the beta, not from a later release.
  - **(B)** The "Production gap" section (rule 6) is mandatory now, in the pull request template
    (`.github/pull_request_template.md`).
- Date: 2026-12-17
- Depends on: ADR 0001 (foundations), ADR 0002 (engine, audit; "storage behind an interface"),
  ADR 0006 (Control Room), ADR 0007 (live adapters and ledger). Related, all Accepted on 2026-12-17 and
  merged: ADR 0012 (language and process boundaries, PR #13), ADR 0013 (persistent run state,
  PR #18), ADR 0014 (SDLC check isolation, PR #19).
- Numbering: 0015 to 0017 are not on `main` (open branches or claimed); renumber at merge if
  needed.

## Context

The owner's plan (2026-12-17): first a usable beta, 0.1.0b1, shown in a demo; then production,
with as little extra work as possible. The beta is not production-ready and must not be
presented as such. [Production readiness](../production-readiness.md) lists what is missing, area
by area, with acceptance criteria.

Most of that work is additive (a Postgres store, OIDC, signing, an isolation provider), and stays
cheap if the beta does not close the doors it needs. It becomes expensive when the beta ships:

- stored data with no version, so a later format change cannot tell old rows from new ones;
- a backend wired into callers (a SQLite path built inside a function), so a second backend
  means editing every caller;
- public names, CLI flags and output formats that change without notice, so every user of the
  beta breaks at each release;
- security mechanisms written as closed choices (one hard-coded boundary, one way to read a
  key), so the production option means rewriting the check, not adding a provider;
- features merged without saying what they lack for production, so the gap is found late.

Several beta features are being written in parallel (PRs #16 to #25). Rules agreed now cost
little in each of them; the same rules applied after the beta has users cost a migration.

## Decision

Seven rules apply to every change merged from 0.1.0b1 on. A change that cannot follow one says so
in its pull request and in its ADR, with the reason.

### 1. Stores behind Protocols, with versioned schemas and migrations

- Every durable store (audit, spend ledger, run state, and any later one) is used through a
  Protocol in the core. Callers receive a store object; they do not build one from a path.
  Opening a concrete store (SQLite file, Postgres URL) happens in one place per host (CLI,
  Control Room), selected by configuration.
- Each store records a **schema version** (for SQLite, `PRAGMA user_version` or a metadata table;
  the same table name in every backend). A store opened on an unknown or newer version refuses
  to start, with a message naming both versions.
- Every **stored document or record format** carries a version field (as ADR 0013's
  `STATE_FORMAT` does). Readers accept the current and the previous format, or refuse with a
  message; they never guess.
- Schema changes are numbered, forward-only migrations in the repository, each with a test that
  opens a database written by the previous release.
- The audit record format is a public contract: record types and the fields of `data` that other
  code reads (FinOps, verification, restore) are listed in [audit](../audit.md) with the format
  version. Adding fields is compatible; removing or changing the meaning of one needs a new
  format version, and old chains keep verifying with their original rules.

### 2. Versioned pack and line contracts

- A line keeps its `version` and fingerprint (ADR 0002). Any change to what a line reads, shows
  at a gate or writes is a new line version.
- Machine-readable outputs that a pack writes for other systems (outbox JSON files, PR payloads,
  decision records) carry a format identifier and version, for example
  `"format": "magister-spec.document/1"`. A consumer can then refuse what it does not know.
- What a pack offers other packs is declared: names exported in the pack's `__init__`
  (`__all__`) are its API; importing a pack's other modules (its demo, private helpers) is not
  supported. Code shared by several packs moves to the core or to a shared library with its own
  version.
- Packs pin the core within a minor range (`magister>=0.1.0b1,<0.2`), as PR #17's check enforces.

### 3. Public API and CLI stability, with a deprecation policy

- The **public surface** is: the names in `magister.__all__` and in each pack's `__all__`; the
  `magister` command, its subcommands, flags and exit codes; the HTTP API under `/api/v1` as
  described by its OpenAPI document; the server and models configuration files; the entry point
  groups `magister.lines` and `magister.demos`; and the machine-readable outputs of rule 2 and of
  CLI commands that offer `--format json` (which carry a format version too).
- From 0.1.0b1, a change that breaks the public surface is made only after a **deprecation**: the
  old form keeps working for at least one minor release, warns when used, and is listed in
  `CHANGELOG.md` with the release that removes it. Before 1.0 a minor release may remove what was
  deprecated in an earlier minor release; from 1.0, only a major release may.
- Security fixes may break the surface without deprecation when keeping the old behaviour is the
  vulnerability; the changelog says so.
- New CLI flags and configuration keys are additive and optional; a boolean switch that may later
  need a choice of backend (for example `persist_runs: true`) is accepted for the beta, with the
  production form (a store section) added beside it and the boolean kept as an alias.

### 4. Identity, secrets and isolation as pluggable providers

- **Identity**: the engine asks a directory of principals (it already does, ADR 0006). Token
  digests in the config file are one provider; OIDC is another, added later behind the same
  interface. No engine code reads a token or a header directly.
- **Secrets**: code that needs a secret (provider keys, the audit key) asks a secret provider by
  name. Environment variables and owned files are the first provider; a secret manager is added
  later behind the same interface. Keys carry an id, so a rotated audit key leaves old chains
  verifiable.
- **Isolation**: a boundary that runs untrusted or model-written code is an implementation of a
  core interface (prepare, run, prove) and is named in the audit record. Checks that require "a
  proven boundary" accept any configured provider whose proof passed, not one hard-coded name.
  The separate OS user of ADR 0014 is the first provider; a container or VM provider follows.

### 5. Container image and Helm chart built in CI

- A production server image (core with `magister[server,live]`, installed from the built wheels,
  non-root, base pinned by digest) and a Helm chart are built and smoke-tested in CI on every
  pull request, even though the owner's PC has no Docker: CI is where they are proven.
- Demo images may extend the production image; the production image contains no demo helpers,
  socat forwarders or generated credentials.
- Nothing is pushed to a registry by CI until a release decision (as PR #17 does for PyPI).

### 6. Every feature declares its production gap

- Each feature pull request has a "Production gap" section (mandatory, decision B; it is in
  `.github/pull_request_template.md`): which area of
  [production readiness](../production-readiness.md) it touches, what it leaves missing for
  production, and whether it follows rules 1 to 5 and 7 (or why not).
- Each new ADR has the same section.
- A pull request that closes part of a gap updates that area of the checklist with its evidence.

### 7. "Swappable" is proven by a contract suite, not claimed

*Added 2026-12-17 at the owner's request: the beta runs on home-made pieces; production must
already have in its architecture every service we know it will need
([target production architecture](../architecture-production.md)).*

- Every pluggable interface (a store, an identity, secret or isolation provider, a connector, a
  model adapter) has a **contract test suite** written against the Protocol, not against one
  implementation. The suite is parametrised by implementation and runs against **every**
  implementation in the repository.
- An interface counts as **swappable** only when at least two implementations pass the same
  suite, or one implementation plus a conformance fake that is not the reference implementation
  (a fake written to the contract, not a thin wrapper around the real one). Until then the docs
  call it "partial", whatever the code's shape.
- An implementation that needs an external service (Postgres, a secret manager, a container
  runtime) runs its contract cases in CI against that service, in a workflow that fails rather
  than skips when the service is missing. The owner's PC is not where this is proven.
- Behaviour that only some implementations can offer (durability, refusing rewrites in the
  backend) is a declared capability with its own cases, run against every implementation that
  claims it; it is never skipped silently.
- The first suite is `tests/contracts/test_audit_store.py`. It runs against the memory store,
  SQLite and an experimental Postgres store (`src/magister/postgres.py`), with Postgres in
  `.github/workflows/store-contracts.yml`. Writing it forced the memory store to refuse
  out-of-sequence appends and to sort run ids, as SQLite already did: an example of a difference
  the Protocol alone did not show. The same suite fixed the exception: a sequence violation is
  `AuditIntegrityError` in every backend (the `AuditStore` docstring says so), not a
  backend-specific error.
- **Under contract since**: `RunStateStore` (ADR 0013, `src/magister/state.py:37`; memory and
  SQLite, `tests/contracts/test_run_state_store.py`) and the adapter-facing spend `Ledger`
  (`src/magister/live/ledger.py:63`; `SpendLedger` and `SqliteSpendLedger`,
  `tests/contracts/test_ledger.py`). The ledger suite found a second difference: the memory
  ledger charged a reservation settled twice, and trusted the amount written on it. Both
  ledgers now follow the same rules within one process: a reservation is settled by id, once,
  for the amount the ledger recorded; a repeat settle of a remembered id (a bounded set) is
  ignored; any other id is charged what it cost and frees nothing, so spend is never
  under-counted. They are not identical: only the SQLite ledger locks across processes
  (`BEGIN IMMEDIATE`) and charges, as their worst case, reservations left open by a process
  that is gone (recovery); those cases stay in its own tests.
- **Open items under this rule** (not swappable until their suites pass):
  - The store under the ledger (`SqliteLedgerStore`, with crash recovery): no Protocol yet;
    first a store Protocol, then a suite with the recovery cases.
  - Postgres implementations of run state and the ledger: added to the existing suites.
  - `LLMAdapter` (`src/magister/llm.py:30`): the fake-server tests become a contract suite.
  - Signing and anchoring (ADR 0022): `CheckpointSigner` and `AnchorSink`
    (`src/magister/anchoring.py:140`, `:319`) have no contract suite of their own yet;
    `AnchoredAuditStore` already passes the `AuditStore` suite.
  - Isolation and connectors: no interface yet; each starts with a Protocol and its suite
    ([target production architecture](../architecture-production.md)).
  - (Identity and secrets have their own suites since ADR 0021:
    `tests/test_identity_contract.py`, `tests/test_secrets_contract.py`.)

## Alternatives considered

- **No rules until 1.0.** Cheapest now; every beta user and every stored database becomes a
  migration problem at the production step, and parallel branches choose different conventions.
  Rejected.
- **Freeze everything at 0.1.0b1 (no breaking change ever).** Too strong for a beta whose formats
  are still being designed (ADR 0013, 0014 are Proposed); it would block fixes. Rejected in favour
  of deprecation with a stated removal release.
- **Go straight to Postgres and drop SQLite.** SQLite is the zero-config default that makes the
  demo and local use work (ADR 0002). Keeping both behind one Protocol test suite is the cheaper
  path to prove the Protocols are real.
- **Version only the Python API, not stored formats.** The data outlives the code: a deployment
  keeps its audit chains for years (ADR 0002, retention). Stored formats need versions more than
  function signatures do.
- **Swappability by Protocol alone (rule 7's alternative).** A Protocol says what methods exist,
  not what they promise: ordering, refusals, durability, concurrency. Without a shared suite, a
  second backend passes its own tests and fails in production on a promise nobody wrote down.
- **Helm and image later, when someone has Docker.** The owner's PC is not where they would run;
  building them in CI from the start finds packaging problems (paths, users, file permissions)
  while the code is still small.

## Risks

- **Rules slow the beta.** Each rule is small per change, but a reviewer must check them. Mitigated
  by the pull request template section (rule 6) and by checks in CI where possible (schema version
  present, pack pins, image build).
- **Deprecation keeps old code alive**, including a weaker form of a feature. Security fixes are
  exempt (rule 3), and every deprecation has a removal release.
- **Provider interfaces designed too early** may not fit the second implementation. Each interface
  is kept to what the first implementation needs plus what the second is known to need; it is a
  Protocol, so it can grow by addition.
- **A format version without a migration** only turns a silent failure into a refusal; it does not
  move the data. Rule 1 requires the migration test, not just the version.
- **The checklist goes stale.** Rule 6 ties updates to the pull requests that change an area.
- **Contract suites that test too little** give false confidence. Each suite is reviewed like
  security code: what a caller relies on (the engine, the verifier, FinOps) must be in it.
- **CI services are not production services.** A Postgres container in CI proves the contract,
  not operations (backups, failover, roles); those stay in the checklist.

## Consequences

- Open pull requests are reviewed against these rules before merge; findings are marked "fix
  before merge" (cheap now, expensive later) or "can wait" (additive later).
- `docs/production-readiness.md` (+ `.it.md`) becomes the place where the production step is
  tracked; the ROADMAP links to it (to be done by the session that owns the ROADMAP).
- The pull request template carries the "Production gap" section (decision B).
- Code that comes with this ADR is only what proves rule 7 once: the audit store contract suite,
  the memory store brought to the contract, and the experimental Postgres store with its CI
  workflow. It changes no record format and no line fingerprint. Rule 5 (image and chart in CI)
  and the schema-version checks of rule 1 need their own changes, each with its own review.
- `docs/architecture-production.md` (+ `.it.md`) maps each production service to the interface it
  plugs into, with the status rule 7 defines.

## Production gap

The rules close nothing in the checklist by themselves; they make the gaps of areas 1, 3, 4, 5, 11
and 14 cheaper to close if they are followed. The audit store contract suite proves the audit
interface (area 1); the Postgres store stays experimental until hosts can select it from
configuration and its schema is declared stable.

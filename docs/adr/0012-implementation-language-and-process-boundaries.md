# ADR 0012 — Implementation language and process boundaries

- Status: **Accepted** (Architect, 2026-12-17; written 2026-12-04 as Proposed, after a
  second-model review). Documentation only: no code, record format or line fingerprint changes
  with this ADR. Decisions of 2026-12-17: (A) the engine stays Python, no rewrite; (B) output of
  worker-run `tool` stations is untrusted (decision 2, "Worker output is untrusted"); (C) an
  independent Go or Rust verifier is **not now** and is recorded as a declined open question.
- Date: 2026-12-04
- Depends on: ADR 0001 (foundations), ADR 0002 (engine, audit), ADR 0007 (live adapters),
  ADR 0010 (Control Room live lines and ledger, Proposed) and ADR 0011 (SDLC pack,
  Proposed); both are on `main`. Related (Proposed in open PRs when this was written, both
  Accepted on 2026-12-17): [ADR 0013](0013-persistent-run-state.md) (run state survives a
  restart, PR #18) and [ADR 0014](0014-sdlc-check-isolation-separate-user.md) (SDLC checks
  behind a separate-user boundary on Linux, PR #19)
- Origin: the Architect asked whether Python is the best language for Magister, and whether
  parts could be rewritten in another language and run in containers while staying modular.

## Context
[ADR 0001](0001-foundations.md) decision 3 says "Python for the engine, distributed via
`pip install magister`", without reasons or alternatives. Python was the default because the
AI tooling the project expected to use lives there and because `pip install` is the
distribution channel its users already have. This ADR records the reasons, checks them per
component and says what would change the answer.

The question "should Magister be rewritten in X?" mixes two different problems:

1. **Which language each component is written in.**
2. **Which code runs in which process, with which rights.**

The repository's own list of weak points is mostly about the second problem:

- **Handlers are trusted code in the engine's process**, and "Python cannot sandbox them"
  ([threat model](../security/threat-model.md), item 1; [guarantees](../guarantees.md),
  "Not enforced today" 1).
- The SDLC pack's review found that approved, model-written code run by `sandbox_test` can read
  the engine's environment through `/proc/<ppid>/environ`, API keys included, and read and write
  anything the engine's user can ([ADR 0011](0011-sdlc-pack-change-request-to-pr.md), "What this
  does not guarantee"; [threat model](../security/threat-model.md) item 12). The pack refuses live models until
  checks run in a container or VM.
- `side_effect` is self-declared by the line author and handlers are trusted, so a `read` tool
  can still exfiltrate (threat model item 9).
- Run state and the global Andon are in memory: a restart loses live runs (threat model item 4).
  [ADR 0013](0013-persistent-run-state.md) (PR #18) addresses this by persistence, and
  [ADR 0014](0014-sdlc-check-isolation-separate-user.md) (PR #19) gives the SDLC check
  a first, minimal boundary on Linux (a separate unprivileged OS user plus a firewall rule, not
  a container). Neither needs a language change,
  and neither replaces the out-of-process protocol below: ADR 0014 is the interim for one pack.

None of these is fixed by changing the language of the engine. A Go or Rust engine that loads
pack code into its own process has the same trust problem, and in-memory run state is a design
choice, not a language property. A **process boundary** with real isolation can fix the first
three for the stations that are moved behind it; handlers that stay in-process stay trusted, and
the entries in the threat model and guarantees stay as they are until a deployment can require
isolation. What fixes the fourth is persistence.

Where the language does matter:

- **Isolation inside one process.** Python has no supported way to confine code inside the
  interpreter. Even the subinterpreters of Python 3.14 ([PEP 734](https://peps.python.org/pep-0734/))
  share process-global state such as file descriptors, environment variables and process memory.
- **The audit format is defined by Python behaviour.** `canonical_json` is
  `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`;
  timestamps are `datetime.isoformat()`; costs are JSON floats. Today the only complete
  description of the chain format is the Python code. A verifier in another language would have
  to reproduce these rules exactly (see "Impact on the audit format").
- **Distribution.** `pip install` needs a Python 3.10+ on the host. A static binary or a
  container image does not.
- **Who writes packs.** Pack authors are expected to be the largest group of contributors.
  Python is the usual language of AI and data tooling; enterprise integration teams often work
  in Java or TypeScript. We have no survey of our own users.

### Performance
The workload is network-bound and human-bound: a station waits seconds for a model and a gate
waits minutes or days for a person. The engine's own work per station is validation, hashing of
canonical JSON and one SQLite insert per record. We have **no measurements** that show the
engine as a bottleneck, and this ADR does not claim any numbers. These measurements would show
otherwise, and should be taken before any performance argument is used:

1. engine overhead per station (time outside handler and model call) against model latency, on
   the demo lines and on a line with large artifacts;
2. time to canonicalise and hash the largest artifacts a real pack produces;
3. `magister audit verify` time and memory on a database with many runs;
4. Control Room latency under the expected number of concurrent people and live runs;
5. memory per live run, once run state is persisted;
6. cold start of one worker container per station execution (decision 2), against model
   latency, on the hosts we expect.

### Size and pace
Core modules are about 2,700 lines, the Control Room server about 2,000, the live adapters about
1,500, and the tests about 6,100 lines, many of them security regressions written by a second
model against the Python API. The repository's history is two days long (2026-12-03 and
2026-12-04) and the engine changed on both; ADRs 0008 to 0011 were all written on 2026-12-04,
and 0008, 0009 and 0010 change engine behaviour or audit records and are still Proposed.

## Evaluation

### Candidate languages
Short comparison. "Good" means good for this project, not in general.

| Criterion | Python (today) | Go | Rust | TypeScript / Node | JVM (Kotlin / Java) |
|---|---|---|---|---|---|
| LLM provider access | Official SDKs of major providers; Magister's adapters use plain HTTP (`httpx`) anyway | Official Anthropic SDK; plain HTTP is easy | Plain HTTP; no official Anthropic SDK | Official SDKs; plain HTTP | Official Anthropic Java SDK; plain HTTP |
| OpenTelemetry | Mature API and SDK | Mature | SDK exists; traces listed as Beta, metrics and logs Stable ([opentelemetry.io](https://opentelemetry.io/docs/languages/rust/)) | Mature | Mature |
| Web server for the Control Room | FastAPI today | Standard library is enough | Several frameworks, more code | Natural fit | Mature frameworks |
| Who writes packs | Usual language of AI and data work | Less common in AI work | Less common in AI work | Common, web-oriented | Common in enterprise integration |
| Correctness aids | Optional typing (`mypy --strict`, pydantic at boundaries); not enforced at run time | Static types, simple language, GC | Strong static types, memory safety without GC, no data races in safe code | Static types erased at run time | Static types, GC |
| Isolation of untrusted code inside the process | None | None | None (WASM embedding possible, see Alternatives) | None we could rely on (`node:vm` is documented as not a security mechanism) | None: Security Manager permanently disabled |
| Distribution | `pip install`; needs Python on the host | Single static binary | Single static binary | Needs Node, or a bundle | Needs a JVM, or a native image |
| Supply chain | PyPI; small core dependency set (pydantic, pyyaml, opentelemetry-api) | Go modules, small standard-library-heavy builds | crates.io, often many small crates | npm, typically large dependency trees | Maven Central |
| Cost of rewriting the engine now | None | High | Highest | High | High |

The JVM entry: the Security Manager is removed as a mechanism (deprecated for removal in
Java 17 by [JEP 411](https://openjdk.org/jeps/411), permanently disabled in JDK 24 by
[JEP 486](https://openjdk.org/jeps/486)). It is listed only to show that no mainstream runtime
offers in-process confinement we could rely on.

### Per component

| Component | Today | Recommendation | Why |
|---|---|---|---|
| (a) Engine core: line, gates, artifacts, Andon, budgets | Python, in-process | **Stay Python.** No rewrite | Changed on every day of its two-day history (ADRs 0008 to 0010 change engine behaviour or records and are still Proposed); its guarantees are pinned by Python tests; no measured bottleneck; the language does not fix its trust problems |
| (b) Audit chain writer and sealer | Python, same process and lock as the engine | **Stay Python, in the engine's process** | The engine writes the record before it changes a decision or a release; moving the writer to another process adds a failure mode between the two |
| (c) Audit verifier (`magister audit verify`) | Python, shares code with the writer | **Keep it; later add an independent verifier** (Go or Rust), see decision 3 | A verifier that shares code with the writer cannot catch a bug they share. A static binary lets an auditor check a chain without installing Magister |
| (d) Pack handlers (user and pack code, model-written code run by checks) | Python, in the engine's process, trusted | **Define a language-neutral process boundary** (decision 2); Python stays the default language for handlers | This is where untrusted code runs. The problem is the process, not the language |
| (e) Live LLM adapters and spend ledger | Python, in the engine's process; keys in the engine | **Stay Python, in the engine's process** | Plain HTTP; the engine meters every call. Keys stay in the engine; that process still runs in-process handlers and the Control Room, so this protects keys only from handlers that have been moved out |
| (f) Control Room server | Python (FastAPI) calling the engine in-process; browser code is plain JavaScript | **Stay Python** | It is a thin layer over the engine; a separate service in another language needs a stable engine API first |
| (g) CLI and Python SDK | Python | **Stay Python** | The SDK is the in-process handler API. Other languages get a small worker library for the handler protocol, not a second SDK |
| (h) Simulation and demos | Python | **Stay Python** | Tied to the engine and the packs; no reason to move |

## Decision (accepted by the Architect, 2026-12-17)

### 1. The engine stays Python; no rewrite
The engine core, audit writer, adapters, ledger, Control Room, CLI and simulator stay in Python
and in one process. ADR 0001 decision 3 stands, now with reasons. This is reviewed when a
trigger below fires, not on a schedule.

### 2. A versioned, language-neutral process boundary for pack handlers
- A handler may run **out of process**, as a worker (one isolated process per station
  execution; which runtime is open question 7), and talk to the engine over a small, versioned
  protocol. The worker can be written in any language that can speak the protocol; a Python
  worker library comes first.
- **What crosses the boundary** (details in the non-binding Appendix):
  - engine to worker: the station's inputs and the run's initial data as canonical JSON, each
    with its SHA-256; feedback notes; attempt number; limits (deadline, output size); the
    protocol version;
  - worker to engine: model calls (system, prompt, purpose), which the engine meters, checks
    against the budget and the Andon, records and answers. **The worker never holds a provider
    key**; only the engine's adapter does;
  - worker to engine: outputs as JSON, which the engine canonicalises, hashes, size-checks and
    stores. The engine validates form (size, canonical JSON, the protocol's message schema),
    not truth. **Worker output is untrusted** (Architect, 2026-12-17): output of a `tool`
    station that runs as a worker must be treated like agent output. It reaches a
    `write`/`external` station only through an earlier gate that reviews it, enforced by the line
    validator and the engine, and it is recorded as not trusted (like `ai_generated`, see
    below). Today the load-time rule does not do this: `line.py` `AI_KINDS` holds only `AGENT`
    and `INSPECTOR`, so a `tool` station's output needs no gate, and `engine.py` records
    `ai_generated=False` for it. That is correct while every handler is trusted in-process code
    and must change **before** the worker runner of Migration step 3 can be switched on. It is
    not implemented by this ADR (documentation only; which handlers run as workers is
    deployment configuration, not line YAML, so the check needs the deployment's list at start
    and cannot change line fingerprints). It is therefore a **condition of step 3** and open
    item 8: the validator rejects (at start, with the deployment's worker list) any line where
    worker-run output reaches `write`/`external` without an earlier reviewing gate; the artifact
    and `station.started` records carry the untrusted mark; tests cover the rejection, the
    accepted gated line and in-process lines staying unchanged. A pack author who wants a
    trusted result from an untrusted tool can still put a trusted in-process tool that
    re-derives it after the gate;
  - engine to worker: cancellation (Andon, deadline), followed by a kill after a short grace
    period. Outputs of a stopped station are discarded, as today.
- **No secrets by default.** The worker's environment is empty apart from the protocol's own
  settings. Credentials for a tool (for example a future MCP tool for a Git host) are an
  explicit, per-station grant in deployment configuration, recorded in the audit by name, never
  by value.
- **Profiles are deny-by-default** and set by the deployment per station: no network, no
  mounts, no credentials unless granted. `side_effect` only limits what may be granted (a `read`
  station never gets a writable mount outside scratch). Network for a `read` or `write` tool is
  an explicit grant, recorded by name. The worker cannot widen its profile. (Details and limits,
  such as egress for a Jira-read tool, in the Appendix.)
- **Isolation can be required, and fails closed.** A handler registration may declare that it
  must run out of process; the engine refuses to run it in-process, whatever the deployment
  flag says. A worker-only handler is told by the engine, not by its own environment, which
  profile it runs under. Turning the runner off makes such stations fail, not fall back.
- **The in-process handler API stays** as the default and as the compatibility layer. Existing
  packs, demos and tests keep working unchanged. A pack can ship a handler both ways, unless it
  declares it worker-only.
- **Fingerprints do not change.** Which handlers run out of process, and with which image, is
  deployment configuration, not part of the line YAML (adding a field with a default to the
  line model would change every line's fingerprint, because the fingerprint hashes
  `model_dump(mode="json")`, defaults included; see Alternatives). For out-of-process stations
  only, `station.started` records what the engine launched (image digest as pinned in
  deployment configuration, profile name, protocol version, grant names). A worker's
  self-description is never recorded as fact. In-process runs keep writing exactly the records
  they write today, as ADR 0008 required for its fields.

### 3. An independent audit verifier in Go or Rust: not now (declined)
The Architect declined this on 2026-12-17: **not now**, and it is not scheduled. The idea is
kept below as the design to use if a trigger in decision 4 fires and the Architect reopens it
(open question 2, declined). Only after the chain format is specified (see "What must be specified first"), consider a small
verifier written independently of the Python writer: a static binary that needs no Python,
reads the audit database or an export, and checks hashes, sequence, sealing, the expected head,
provenance consistency and, once implemented, Ed25519 head signatures
([ADR 0002](0002-engine-gates-audit-telemetry.md) decision 3; not implemented today). HMAC
verification needs the secret key and is for the operator only; an auditor without the key
relies on head signatures. It must pass the same conformance vectors as
`magister audit verify`. It is a way to build trust with auditors and operators, not a rewrite:
the Python verifier stays, and the two must agree on every vector. It comes after Ed25519 head
signing.

### 4. Triggers that reopen this decision
- A **measurement** (the list under "Performance") shows the engine, not the model or the
  people, limits throughput or cost.
- A **pack ecosystem in another language** appears: several real packs, or an adopter whose
  teams cannot ship Python workers.
- A **certification or procurement requirement** for a memory-safe implementation, a single
  binary, or an implementation independent of the writer, from a real adopter.
- The **engine API stabilises** (no record or API change across N tagged releases; there are no
  tags yet, and N is for the Architect to set), which lowers the cost of a second
  implementation.
- Python's own limits bite in production: for example packaging the engine for a target where
  installing Python is not acceptable.

## What must be specified first
Each as its own document with test vectors, before the step that depends on it (see Migration
for the order): the handler protocol before the general worker runner, the chain format before
the independent verifier.

1. **Chain format specification**: record fields, the canonical JSON rule exactly as the code
   applies it today, the hash and HMAC inputs, `GENESIS_HASH`, sealing record types, the
   control chain, and how provenance fields are read. An **internal draft with conformance
   vectors** until ADRs 0008 to 0010, which change records, are accepted; only then a
   **follow-up ADR** (next free number) makes it a public, versioned specification. The golden
   demo chains of ADR 0008 become its first conformance vectors.
2. **Artifact canonicalisation**: the same rule applied to the line fingerprint and to artifact
   content (hashed as first serialised, without the round trip records get: payloads with
   non-string keys or floats need explicit rules), including what is refused (NaN, infinity).
   Hashes are identical across the process boundary only for payloads that are JSON-round-trip
   stable; for example `{10: "a", 9: "b"}` from an in-process handler hashes with keys in
   integer order, the same object received as JSON in string order. The wire form (string keys
   only, number rules) belongs to the protocol specification.
3. **Handler protocol**: messages, versioning, errors, limits, cancellation, isolation profiles.
   Starts from the Appendix, and from what the first runner step taught (see Migration).

## Impact on the audit format and fingerprints
- This ADR changes no record, hash, HMAC or fingerprint. Existing chains verify as before.
- Writing the specification **documents** format version 1 as the code writes it; it does not
  redesign it. Python's encoding may differ from published canonical JSON schemes such as
  RFC 8785 (for example in how floating-point numbers are written and in the order of keys with
  characters outside the Basic Multilingual Plane). The specification work must find each
  difference with test vectors, not assume there is none. Moving to another canonical form
  would be a new format version with an explicit marker and a verifier that reads both; it is
  not proposed here.
- `station.started` of out-of-process stations gains fields for what the engine launched
  (decision 2). These are data fields inside the hashed body; no new record type and no change
  to verification. The record is appended before the handler runs (`engine.py`, `_execute`), so
  it can only hold what the engine chose, never what the worker reports.

## Migration, in small reversible steps
1. **Isolated runner for the SDLC check only.** The trusted in-process `sandbox_test` handler
   keeps the check file and the comparison and launches the model-written code in the sandbox
   instead of a local subprocess ([ADR 0011](0011-sdlc-pack-change-request-to-pr.md) decision
   4 unchanged, no new protocol). This is what lets that pack accept live models later.
   [ADR 0014](0014-sdlc-check-isolation-separate-user.md) (PR #19) is the first
   version of this step: a separate unprivileged OS user plus a firewall rule on Linux,
   proven before each run, explicitly *not* a container, namespace or VM. A container, namespace
   or VM profile stays the next version of this step. ADR 0013
   (persistent run state, PR #18) is independent of
   it and does not change the migration order.
2. Record what that taught, and only then write the handler protocol ADR, evaluating MCP
   (stdio transport, with sampling for model calls) first.
3. Worker runner in the engine behind a flag, off by default, with the fail-closed rule of
   decision 2 and one deny-by-default profile. In-process remains the default.
4. Move other untrusted or third-party handlers as packs choose to; the data pack can stay
   in-process.
5. Chain format draft and conformance vectors; test the Python verifier against them. Public
   (follow-up ADR) only after ADRs 0008 to 0010 are accepted.
6. The independent verifier (decision 3) is declined for now; it would come only after Ed25519
   head signing and a new decision by the Architect.

Each step can be reverted by turning the flag off or not taking the next step, and none
changes the in-process path. Reverting a step never moves a worker-only handler back
in-process: its stations fail instead.

## What stays unchanged
- The engine's gate, Andon, budget, separation-of-duties and audit rules, and where they are
  enforced (in the engine).
- `pip install magister`, the Python API, the in-process handler API, entry-point discovery of
  packs, the Control Room, the CLI and the demos.
- The record format and every existing chain; line fingerprints.

## Security consequences
What an out-of-process, containerised handler gives, compared with today:
- its own address space and process namespace: it cannot read the engine's memory or
  `/proc/<engine pid>/environ`, so it cannot read provider keys. This holds only with a private
  PID namespace, no host environment passed in, and no mount of the models file (the `0600`
  `magister.models.yaml` that may hold inline keys); each is a requirement of the profile, not a
  default to assume;
- only the files and network the profile grants;
- CPU, memory, process and time limits enforced from outside the process;
- a kill that does not depend on the handler's cooperation (Andon, deadline);
- its output becomes untrusted data that the engine validates, instead of trusted code acting
  inside the engine.

What it does **not** give:
- **A container is not a perfect sandbox.** Containers share the host kernel; a kernel bug or a
  misconfiguration (privileged mode, a mounted container-runtime socket, broad mounts) can let
  code escape. Escape and the shared kernel remain residual risks with any container profile.
  Stronger profiles (a user-space kernel such as gVisor, or a micro-VM) can be offered later for
  hostile code; which one is an open question.
- **More privilege for the engine.** To start containers, the engine (which is also the Control
  Room web server and holds the provider keys, the audit HMAC key and the ledger) needs access
  to a container runtime. Access to a Docker daemon is root on the host: Docker's own
  documentation says the `docker` group "grants root-level privileges to the user"
  ([post-installation steps](https://docs.docker.com/engine/install/linux-postinstall/)). An
  engine that itself runs in a container needs a pod API (with its own permissions) or a mounted
  runtime socket, which is exactly the misconfiguration listed above. A rootless or daemonless
  runtime reduces this; which one is an open question.
- **Still trusted:** the engine, its adapters, the container runtime and whoever configures it,
  the worker images and their supply chain, the deployment configuration that grants mounts,
  egress and credentials, and the check files and line definitions written by the architect.
- **The threat model and guarantees do not change with this ADR.** Threat model items 1 and 9
  and guarantees "Not enforced today" 1 stay as written until a deployment can require
  isolation (decision 2) and that is implemented and reviewed.
- **An `external` handler can still leak what it is given** through the egress it is allowed.
  The boundary limits what it is given and where it can send it; it does not make its output
  harmless. People at gates remain the control for what an external step does.
- **Provenance and `side_effect` are still declared by trusted configuration** (threat model
  items 9 and 10); the boundary enforces the declared profile, it does not check that the
  declaration is right.
- **Windows and macOS** hosts usually run Linux containers in a virtual machine; profiles and
  limits may behave differently there and must be tested before they are claimed.

## AI Act relevance
[ADR 0002](0002-engine-gates-audit-telemetry.md) maps the audit chain to Art. 12
(record-keeping) and gates and Andon to Art. 14 (human oversight), flagged for legal review.
This ADR adds no new legal claim. A public chain specification and an independent verifier may
make records easier for third parties to check; whether that helps an operator meet any
specific obligation is for legal review, not for this ADR.

## Consequences
- **ROADMAP**: add Proposed items for this ADR, the chain format specification, the handler
  protocol specification, the worker runner, and the optional independent verifier. The existing
  item "Out-of-process handlers (sandbox)" in Phase 1 is the same work and points here.
- **ADR 0011**: its next step "out-of-process sandbox first (container or VM per check, no
  network, no access to the engine's environment)" becomes step 1 of the migration above. For
  this case the boundary is the runner, not the handler: moving the whole `sandbox_test`
  handler into a worker would put the judge and the expected values next to hostile code, which
  ADR 0011 decision 4 exists to prevent. The rlimits stay as a defence-in-depth layer inside the
  sandbox, not as the boundary. The comparison with expected values stays in the engine's
  process; only the code under test runs in the sandbox.
- **Contributors**: Python remains the language to learn for the engine and for packs. A
  worker library in another language is welcome only once the protocol is specified.
- **Cost** (effort not sized): two specifications (chain format, handler protocol), a runner, and
  an image pipeline (build, registry, digest pinning, signature check, a cadence for CVE
  updates, egress control). The runner touches the engine and needs a second-model review
  (AGENTS.md). Also:
  - per-station container cold start, unmeasured (Performance, item 6);
  - protocol ownership and compatibility: protocol changes by ADR from the Architect, and a
    stated number of protocol versions the engine supports at once;
  - image licensing: published images that carry GPL or LGPL userland bring their obligations;
  - observability across processes: trace-context propagation into workers, and worker spans
    and metrics (AGENTS.md principle 4);
  - deployment grants (mounts, egress, credentials) shown to the person at the gate, as ADR 0009
    does for what side effects act on, not only recorded in `station.started`.
- **Python version**: `requires-python` is `>=3.10`, and Python 3.10 reached end of life on
  2026-10-01 ([status of Python versions](https://devguide.python.org/versions/)). Raising the
  floor is a separate change. The release process is in [releasing](../releasing.md); whether the `magister` name is free on PyPI has not been checked by this ADR.

## Open questions for the Architect
1. **Protocol**: MCP (stdio transport, with sampling for model calls; to be evaluated first,
   AGENTS.md principle 6), JSON-RPC 2.0 messages of our own over the worker's standard input and
   output (outlined in the Appendix), JSON over a Unix socket, HTTP, or gRPC?
2. **Verifier language**: Go (simpler, larger pool of reviewers) or Rust (stronger guarantees,
   smaller pool)? Or neither until a trigger fires? **Declined, 2026-12-17: not now.** No
   verifier is built and no language is chosen; reopen when a trigger in decision 4 fires.
3. **Are packs in other languages a goal**, or only a possibility the protocol allows? The answer
   decides how much effort goes into non-Python worker libraries.
4. **Windows support**: must out-of-process handlers work on Windows hosts, or is Linux (and
   Linux containers elsewhere) enough for now?
5. **Isolation levels**: is a container profile enough for the SDLC pack's model-written code,
   or must the first profile already be a stronger one (user-space kernel or micro-VM)?
   Partly answered for the beta by the Architect (2026-12-17) in
   ADR 0014 decision a: a separate OS user is
   enough for the beta live demo, said plainly as a minimal boundary; a container, namespace or
   VM profile remains the next step and this question stays open for it.
6. **Model calls from tools**: tools cannot call the model today (`write` and `external`
   stations are always tools, and tools get no model client). Should that stay true for worker
   tools? (proposed: yes)
7. **Runtime for the first profile**: rootless container, bubblewrap/nsjail, or a pod API when
   the engine itself runs in a container?
8. **Worker output rule (condition of Migration step 3)**: implement the start-time check,
   the untrusted mark in the records and their tests, described under decision 2 ("Worker
   output is untrusted"). Not done; the worker runner stays off until it is.

## Alternatives considered
- **Full rewrite in Go or Rust.** Gives static binaries, stronger types and, for Rust, memory
  safety without a GC. Rejected for now: it does not fix the trust problems above (handlers in
  the same process are trusted in any language), it would stop feature work while the engine
  still changes on every day of its two-day history (ADRs 0008 to 0010 change engine behaviour
  or records and are still Proposed), and it would have to re-establish every security
  regression test. The real cost is re-review: every guarantee that a second model attacked in
  Python would have to be attacked again in the new code. Pack language is not an argument
  either way: a language-neutral protocol (decision 2) decouples it from the engine's language.
  Kept as a trigger-based option.
- **Stay Python forever, all in one process.** Cheapest. Rejected because it leaves untrusted and
  model-written code able to read the engine's keys and files, which already blocks live models
  in the SDLC pack, and leaves the audit format defined only by code.
- **WebAssembly sandbox for handlers.** A WASM runtime gives an in-process boundary where the
  host grants each capability (files, network) explicitly, which is attractive. Not chosen as
  the first boundary: handlers are Python today, and running Python with its native extensions
  (pydantic's core is one) under WASM depends on WebAssembly builds of each extension, which we
  have not verified for the packs' dependencies; the runtime itself becomes trusted code; and
  checks that run a repository's own tests need a full language runtime. Worth revisiting for
  small, pure handlers written for it, as one more isolation profile behind the same protocol.
- **Python subinterpreters, or seccomp only.** Subinterpreters share process-global state,
  including environment variables and file descriptors (PEP 734), so they are not a boundary.
  seccomp (or similar system-call filters) applied to a child process reduces what it can call
  but does not by itself hide the user's files or the engine's environment, is Linux-only and is
  easy to get wrong; it is useful as one layer inside a worker, not as the boundary.
- **MCP as the worker protocol.** AGENTS.md principle 6 says "MCP for tools" and
  [ADR 0002](0002-engine-gates-audit-telemetry.md) decision 5 plans tools via MCP. An MCP server
  over stdio, launched by the engine as its client, with model calls as MCP sampling requests
  answered (and metered) by the engine, could replace a protocol of our own. Not decided here:
  migration step 2 evaluates it first, before any protocol of our own is written. Points to
  check then: how a station's inputs, attempt, feedback and cancellation map onto tool calls;
  whether sampling can carry `purpose` and be refused for tool stations; and how MCP's own
  version changes fit the compatibility policy (see Consequences, Cost).
- **Daemonless unprivileged sandbox** (bubblewrap, nsjail, Landlock, rootless podman). Avoids a
  root-equivalent daemon and may be enough for the SDLC check on Linux. Not excluded: it is one
  of the candidates for the first profile (open question 7). Linux-only; Landlock restricts
  file access (and, on recent kernels, some network operations) but is not a full sandbox on
  its own.
- **A line field for isolation that keeps old fingerprints.** A field omitted from the
  fingerprint's dump when it has its default (as ADR 0008 did for its record fields) would keep
  every existing fingerprint and put the requirement where the gate's reviewer sees the line.
  Not used here: where a handler runs (image, profile, grants) is deployment configuration, and
  the worker-only requirement belongs to the handler registration, the code that is untrusted,
  not to each line that uses it; and changing how the fingerprint is computed needs golden
  fingerprints of existing lines first. Kept as the likely form for the separate ADR that marks
  untrusted tool stations in the line (decision 2).
- **Move the LLM adapters to a separate "model gateway" process.** Would isolate provider keys
  from the engine as well. Not chosen now: once a handler is moved out, that handler's process
  holds no provider key, which is what decision 2 needs. The engine still holds the provider
  keys, the audit HMAC key and the spend ledger, and still runs in-process handlers and the
  Control Room web server; a gateway would separate provider keys from those, but not the audit
  key or the ledger. Can be revisited if the engine itself must run with fewer rights.

## Appendix: outline of the handler protocol (non-binding)
This outline is a starting point for the protocol specification. It is **not** part of the
decision and will change.

- **Transport**: one worker process per station execution; JSON-RPC 2.0 messages, one per line,
  over the worker's standard input and output (works in a container started with an attached
  input stream, and on every host operating system). A Unix socket or HTTP transport can carry
  the same messages when the worker runs elsewhere; gRPC is not proposed for now because it adds
  a large native dependency and code generation to the core for little gain at these message
  rates.
- **Handshake**: worker sends `hello` with the protocol versions it speaks and a
  self-description; engine answers with the chosen version or refuses. The self-description may
  go to telemetry and may be compared with what the engine launched, but it is never recorded
  as fact: `station.started` is appended before the handler runs (`engine.py`, `_execute`) and
  holds what the engine launched (image digest as pinned in deployment configuration, profile
  name, protocol version, grant names).
- **Engine to worker**: `station.run` with `run_id`, `station_id`, handler name, station kind
  and `side_effect`, principal id, `attempt`, `inputs` (id to canonical JSON and SHA-256),
  `initial` (and SHA-256), `feedback`, deployment-supplied handler configuration, trace context,
  the profile the worker runs under, `limits` (deadline, maximum output bytes, maximum model
  calls); `station.cancel` with a reason.
- **Worker to engine**: `llm.complete` (`system`, `prompt`, `purpose`) answered with text,
  `provider`, `model`, `model_version`, usage and cost, or with a refusal (budget, Andon,
  cancelled, or a tool station: tools get no model, as in-process); `station.result` with
  outputs; `log` with bounded, size-capped lines, never into prompts or the audit as content,
  and not exported to telemetry by default, because they may quote model output (the engine
  already keeps exception texts out of spans for that reason, `engine.py`, `_execute`).
- **Profiles**: deny-by-default; the deployment grants per station mounts, egress and
  credentials by name, within what `side_effect` allows. A read-only tool that calls a remote
  service (for example a Jira read) still needs an egress grant. Per-destination allow-lists
  need a proxy or firewall in front of the worker; that work is not sized.
- **Engine checks**: every message size-capped and schema-validated; outputs canonicalised and
  hashed by the engine (a hash sent by the worker is ignored or compared, never trusted); a
  result after cancellation is discarded; a worker that breaks the protocol fails the station.
- **Never sent**: provider keys, other runs' data, artifacts not listed as inputs, the audit key.

# Architecture

How Magister is built, how a run moves through it and where the trust boundaries are. Read
[Concepts](concepts.md) first for the vocabulary. Decisions and their reasons are in the
[ADRs](adr/); the limits are in the [threat model](security/threat-model.md).

## 1. The big picture

Four layers. Dependencies point downward only: the engine never imports the layers above it.

```mermaid
flowchart TB
  subgraph H["People"]
    A[Architect] ~~~ V[Validator] ~~~ M[Manager]
  end
  subgraph S["Access layer"]
    CR["Control Room<br/>magister serve (FastAPI, optional extra)"]
    CLI["CLI<br/>demo · audit verify · models · serve"]
    PY["Python API<br/>Engine, LineDef, Principal"]
  end
  subgraph E["Engine (domain-agnostic, the trusted core)"]
    L["Line<br/>validated, frozen, fingerprinted"]
    EN["Engine<br/>runs · gates · Andon · budget"]
    AR["Artifact store<br/>canonical JSON + hash"]
    AU["Audit log<br/>per-run SHA-256 chain, HMAC"]
    TE["Telemetry<br/>OpenTelemetry API"]
  end
  subgraph X["Plug-ins (installed separately)"]
    PK["Packs<br/>line + handlers + demo<br/>magister-data"]
    LLM["LLM adapters<br/>simulated · OpenAI-compatible · Anthropic<br/>magister[live]"]
  end
  subgraph B["Backends"]
    DB[("SQLite audit DB")]
    OT["OTel collector"]
    PR["Model providers"]
  end
  H --> S
  S --> EN
  EN --- L & AR & AU & TE
  EN --> PK
  EN --> LLM
  AU --> DB
  TE --> OT
  LLM --> PR
```

| Layer | Where | Rule |
|---|---|---|
| Engine | `src/magister/` (`engine.py`, `line.py`, `artifacts.py`, `audit.py`, `principals.py`) | Knows nothing about any business domain. Enforces gates, separation of duties, Andon, budget. |
| Plug-ins | packs (`packs/data`), `magister.live`, `magister.simulation` | Discovered through entry points (`magister.demos`, `magister.lines`). Handlers are trusted in-process code. |
| Access | `cli.py`, `server/` | Authenticates, translates requests into engine calls. All permission checks stay in the engine. |
| Backends | SQLite, OpenTelemetry, model APIs | Replaceable behind small interfaces (`AuditStore`, `LLMAdapter`). |

## 2. A line is data

A line is a YAML file, loaded into an immutable `LineDef` and checked at load time:

- station ids are unique and ordered; inputs refer to earlier stations;
- AI stations (`agent`, `inspector`) are read only; `tool` stations must declare `read`, `write` or `external`;
- no write or external station may depend, directly or transitively, on AI output that no gate reviewed;
- a gate reviews at least one station, has no handler and no side effect;
- a station cannot read a reviewed station before its gate.

When a run starts, the line is frozen and its fingerprint is stored in the audit chain; the engine
re-checks it while the run is live, so a handler cannot rewrite the line under the run.

```mermaid
flowchart LR
  I[ingest<br/>tool·read] --> P[profile<br/>agent]
  P --> G1{{gate_profile<br/>human}}
  G1 --> R[propose_rules<br/>agent]
  R --> G2{{gate_rules<br/>human}}
  G2 --> T[transform<br/>tool·write]
  T --> C[reconcile<br/>tool·read]
  C --> K[catalogue<br/>tool·write]
  T --> GT[generate_tests<br/>agent] --> IN[inspect<br/>inspector] --> G3{{gate_publish<br/>human}} --> K
```

## 3. Life of a run

```mermaid
sequenceDiagram
  participant U as Starter
  participant E as Engine
  participant S as Station handler
  participant L as LLM adapter
  participant V as Validator
  participant A as Audit log
  U->>E: start(line, principal)
  E->>A: run.started (line fingerprint)
  loop each station
    E->>A: station.started
    E->>S: handler(context: approved inputs only)
    S->>E: model call (metered)
    E->>E: budget check, worst case, before the call
    E->>L: complete()
    L-->>E: text, tokens, cost
    E->>A: llm.call
    S-->>E: artifact (proposed or released)
    E->>A: artifact.proposed, station.finished
  end
  E->>A: gate.requested
  E-->>V: awaiting_gate (status shown to the human)
  V->>E: decide(approve / reject+note / edit, seen_sha256)
  E->>E: checks: role, separation of duties, hash seen
  E->>A: gate.decided
  E->>E: next stations read only approved artifacts
  E->>A: run.ended (sealed)
```

Run states: `running` → `awaiting_gate` → `running` …, or `stopped` (Andon), and finally
`completed`, `rejected` or `failed`. Each run has one lock, so a decision and an Andon pull never
overlap with a station execution.

## 4. What the engine enforces, and where

```mermaid
flowchart LR
  subgraph W["Before a station runs"]
    W1["inputs must be approved or released"]
    W2["Andon flag checked"]
    W3["line fingerprint unchanged"]
  end
  subgraph M["On every model call"]
    M1["worst-case cost fits the line budget"]
    M2["and the provider cap (live)"]
    M3["call and cost written to the audit"]
  end
  subgraph D["On every human decision"]
    D1["principal is a human with role validator or higher"]
    D2["starter / editor cannot approve their own work"]
    D3["decision bound to the hash the person saw"]
    D4["audit record written before state changes"]
  end
```

The full list with tests is in [Guarantees](guarantees.md).

## 5. The audit chain

Each run owns a chain: record *n* stores the SHA-256 of record *n−1*. A closing record seals the
run. SQLite triggers refuse updates, deletes and out-of-sequence inserts. With an HMAC key, every
record is also signed. Global Andon events go to one engine-wide "control" chain. Artifacts are
stored as canonical JSON and referenced by hash, so a record proves which exact content was
decided on. See [Audit trail](audit.md).

## 6. Integration points

| Point | Mechanism | Used for |
|---|---|---|
| Packs | entry point groups `magister.demos`, `magister.lines` | add domains without touching the core |
| Models | `LLMAdapter` protocol (`complete`), optional `BudgetAware` | simulated, OpenAI-compatible, Anthropic, your own; see [Models](models.md) |
| Audit storage | `AuditStore` protocol | SQLite today, Postgres planned |
| Telemetry | OpenTelemetry API | any OTel backend; see [Observability](observability.md) |
| People | Control Room REST API under `/api/v1`, OpenAPI | web UI, scripts, other systems; see [Control Room](control-room.md) |
| Tools | handlers registered by name | MCP support planned |

## 7. Trust boundaries

```mermaid
flowchart TB
  subgraph TR["Trusted: same process"]
    EN2["Engine"] --- HD["Pack handlers (trusted code)"]
  end
  subgraph PA["Authenticated"]
    HU["Humans via Control Room tokens / sessions"]
  end
  subgraph UN["Untrusted"]
    MO["Model output"] 
    NET["Provider responses, network"]
    DBW["Anyone with write access to the audit DB"]
  end
  HU -->|"permission checks in the engine"| EN2
  MO -->|"validated, gated, never executes"| EN2
  NET -->|"size caps, redaction, strict parsing"| EN2
  DBW -.->|"tamper evident, not tamper proof"| EN2
```

- **Model output is data.** AI stations cannot act on the world; only gates and tools can.
- **Handlers are trusted code** in the engine's process. Untrusted tools need an out-of-process sandbox (planned; design and the language choice per component proposed in [ADR 0012](adr/0012-implementation-language-and-process-boundaries.md)).
- **Audit tamper-evidence** needs an HMAC key and an externally stored head to cover truncation.
- **Run state is in memory** today; the audit chains persist.

## 8. Repository map

```
src/magister/
  engine.py       runs, gates, Andon, budget, metered model calls
  line.py         YAML schema, load-time safety checks, fingerprint
  artifacts.py    canonical JSON artifacts, statuses, content hashes
  audit.py        hash chain, SQLite/memory stores, verification
  principals.py   humans, agents, systems and roles
  llm.py          LLMAdapter / BudgetAware protocols, LLMResponse
  structured.py   JSON extraction and audited repair
  simulation.py   simulated model, clock
  hosting.py      lines discovered for the Control Room
  telemetry.py    spans and metrics
  cli.py          magister demo / audit / serve / models
  server/         Control Room (extra: server)
  live/           real model adapters, config and spend ledgers (extra: live for HTTP)
packs/data/       the data pack: line, handlers, personas, demo, report
docs/             this documentation, ADRs, threat model
tests/            engine, security regressions, server, live (fake HTTP server)
```

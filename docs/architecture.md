# Architecture

*Italiano: [architecture.it.md](architecture.it.md)*

How Magister is built today, how a run moves through it and where the trust boundaries are.
Checked against the code on 2026-12-22. Read [Concepts](concepts.md) first for the vocabulary.
Decisions and their reasons are in the [ADRs](adr/); the limits are in the
[threat model](security/threat-model.md). What production will add, and what is still missing for
it, is in [Architecture in production](architecture-production.md).

Larger drawings, in Italian, are in the [Italian page](architecture.it.md) and in an editable
[draw.io file](images/architecture/magister-architettura.drawio).

## 1. The big picture

One process, one database file. The engine is the only way to a model, a gate decision or a saved
result. The layers above it are clients: the engine never depends on them for a rule.

```mermaid
flowchart TB
  subgraph H["People"]
    ST[Starter] ~~~ V[Validator] ~~~ M[Manager] ~~~ A[Architect]
  end
  subgraph S["Access"]
    CR["Control Room<br/>web page and REST API"]
    CLI["CLI<br/>check · run · demo · audit · costs"]
    PY["Python API"]
  end
  subgraph W["The work: what a line brings"]
    YL["YAML line<br/>built-in handlers"]
    PK["Packs<br/>line + Python handlers"]
  end
  subgraph E["Engine: the trusted core"]
    EN["Runs<br/>sequence, parallel, master and workers"]
    G["Gates<br/>roles, separation of duties, evaluator"]
    B["Budget and Andon<br/>worst case before each call"]
    AU["Audit<br/>one hash chain per run"]
  end
  subgraph O["Outside"]
    LLM["Model providers"]
    CN["Folder<br/>connector"]
    HK["Webhooks<br/>notifications"]
    OT["OpenTelemetry"]
  end
  DB[("SQLite file<br/>audit, run state, spend")]
  H --> S --> E
  W --> E
  E -->|"adapters"| LLM
  E -->|"approved bytes only"| CN
  E -.->|"ids and a link only"| HK
  E -.-> OT
  E --> DB
```

| Part | Where | What to know |
|---|---|---|
| Engine | `engine.py`, `line.py`, `artifacts.py`, `audit.py`, `principals.py` | Knows no business domain. Every permission check is here, not in the page or the CLI |
| Ways to run a line | `parallel.py`, `orchestrator.py`, `orchestration.py`, `evaluation.py` | Parallel stations (ADR 0016), a master with workers (ADR 0025), an automatic check before a gate (ADR 0027) |
| Lines | `yamlline.py`, `builtins.py`, `packs/` | A line needs only YAML (ADR 0028); a pack adds Python handlers, found through entry points |
| Documents in | `documents/` | Files uploaded to a run: text, Markdown and CSV read directly; xlsx, docx and pdf in a separate process with limits (ADR 0026) |
| Results out | `saving.py`, `connectors/` | An approved result is saved in a local folder (ADR 0031, first slice). No other destination exists yet |
| Models | `live/`, `simulation.py` | Simulated by default; real providers with your own API key, chosen by the host |
| Access | `server/`, `cli.py` | The Control Room signs people in with tokens. The CLI takes the names it is given: it is for trying a line |

## 2. A line is data

A line is a YAML file, loaded into an immutable `LineDef`. This one,
[document-brief](../examples/document-brief/document-brief.line.yaml), has no Python at all:

```mermaid
flowchart LR
  U[/"uploaded document"/] --> I["intake<br/>tool, read"]
  I --> B["brief<br/>agent"]
  B --> G{{"brief_review<br/>gate: a person"}}
  G -->|approve| S["save<br/>tool, external"]
  G -->|"reject with a note"| B
  S --> F[/"Markdown file"/]
```

It is refused when it loads if, among other rules:

- a write or external station depends, directly or not, on AI output that no earlier gate reviewed;
- a station reads a result before the gate that reviews it;
- a tool does not declare its side effect, or an agent or inspector declares any but `read`;
- an evaluated station has no gate after it, or a master has no end gate;
- a station saves through a connector and no gate reviews what it saves.

When a run starts, the fingerprint of the line goes into the audit chain. The engine checks it
again while the run is live, so nothing can change the line under a run.

## 3. Life of a run

```mermaid
sequenceDiagram
  participant P as Starter
  participant E as Engine
  participant S as Station
  participant L as Model
  participant V as Validator
  participant A as Audit chain
  P->>E: start, with documents
  E->>A: run.started (line fingerprint)
  loop each station
    E->>A: station.started
    E->>S: approved inputs only
    S->>E: asks for a model call
    E->>E: does its worst case fit the budget?
    E->>L: request
    L-->>E: answer, tokens
    E->>A: llm.call (cost, hashes)
    S-->>E: artifact
    E->>A: artifact.proposed
  end
  E->>A: gate.requested
  V->>E: approve, edit or reject, with the hash seen
  E->>E: role, separation of duties, hash
  E->>A: gate.decided
  Note over E,A: with a save station
  E->>A: connector.intent
  E->>E: writes the approved bytes, never over a file
  E->>A: connector.called (outcome)
  E->>A: run.completed (sealed)
```

A run is `running`, `awaiting_gate` or `stopped` (Andon), and ends `completed`, `rejected` or
`failed`. A rejection sends the work back to the station named by `on_reject`; without one it ends
the run.

**Restarts.** By default the state of live runs is only in memory and a restart loses them; their
audit chains remain. With `persist_runs: true` the Control Room saves the state next to the audit
and resumes the runs, after checking it against the chain (ADR 0013).

## 4. What the engine enforces, and when

```mermaid
flowchart LR
  subgraph W["Before a station"]
    W1["inputs approved or released"]
    W2["no Andon pulled"]
    W3["line unchanged"]
  end
  subgraph M["On each model call"]
    M1["worst case fits the run budget"]
    M2["and the provider cap, if live"]
    M3["call and cost recorded"]
  end
  subgraph D["On each decision"]
    D1["a person with the right role"]
    D2["not the starter, not an editor"]
    D3["bound to the hash they saw"]
  end
  subgraph C["On each save"]
    C1["that approval is in the chain"]
    C2["same bytes the gate showed"]
    C3["unknown outcome: Andon"]
  end
  W --> M --> D --> C
```

The full list, with the test behind each rule, is in [Guarantees](guarantees.md).

## 5. The audit chain

Each run has its own chain: record *n* holds the SHA-256 of record *n−1*, and a closing record
seals it. SQLite triggers refuse updates, deletes and out-of-sequence inserts; with an HMAC key
every record is also signed. Global Andon events and webhook deliveries go to the engine's control
chain. Chains hold hashes and ids, so a record proves which exact content was decided on.
See [Audit trail](audit.md).

Someone who can rewrite the whole database, and has the key, can still build a consistent false
chain. Signed checkpoints kept elsewhere detect that (ADR 0022, [anchoring](audit-anchoring.md));
none is published by default.

## 6. Where to plug something in

| Point | Mechanism | Today |
|---|---|---|
| A line without code | YAML, `line_files` in the server config | Built-in handlers: prompt agent, document reader, save |
| A line with code | entry points `magister.lines`, `magister.demos` | Seven packs in this repository |
| Models | `LLMAdapter`, `BudgetAware` | Simulated, Anthropic, any OpenAI-compatible endpoint: [Models](models.md) |
| Saving results | `Connector` | Local folder only: [Save approved results](save-results.md) |
| Notifications | observer hooks, signed webhooks | They only observe: [Notifications](hooks.md) |
| Audit storage | `AuditStore` | SQLite; Postgres is experimental and no host selects it from configuration |
| Run state | `RunStateStore` | Memory, SQLite |
| Sign-in | `IdentityProvider` | Tokens; no single sign-on yet |
| Secrets | `SecretsProvider` | Environment variables, mounted files (ADR 0021) |
| Telemetry | OpenTelemetry API | Any backend: [Observability](observability.md) |

There is no MCP client or server, and no SharePoint, OneDrive or cloud storage connector.

## 7. Trust boundaries

```mermaid
flowchart TB
  subgraph UN["Untrusted"]
    MO["Model output"]
    DOC["Uploaded documents"]
    NET["Provider responses"]
  end
  subgraph PA["Authenticated"]
    HU["People in the Control Room"]
  end
  subgraph TR["Trusted: the same process"]
    EN["Engine"] --- HD["Pack handlers"]
  end
  subgraph BE["Evident, not prevented"]
    DBW["Whoever can write the database"]
    FW["Whoever can write the folder"]
  end
  MO -->|"validated, then a gate"| EN
  DOC -->|"size limits, parsers apart"| EN
  NET -->|"size caps, strict parsing"| EN
  HU -->|"permission checks"| EN
  DBW -.->|"a changed chain does not verify"| EN
  FW -.->|"the hash in the chain differs"| EN
```

- **Model output is data.** An agent cannot act on the world: only tools do, after a gate.
- **Handlers are trusted code**, in the engine's process. Do not install a pack you would not run.
- **A side effect is what the line's author declares.** The engine does not detect a tool that
  writes while it says `read`.
- **The checks of the SDLC and SDD packs run model-written code**, after a gate and with limits,
  on Linux only. Read the [threat model](security/threat-model.md) before using them.

## 8. Repository map

```
src/magister/
  engine.py, line.py, artifacts.py, audit.py, principals.py    the core
  parallel.py, orchestrator.py, orchestration.py               stations together, master and workers
  evaluation.py                                                automatic check before a gate
  yamlline.py, builtins.py, prompt_spec.py, runline.py         lines in YAML only, magister run
  documents/                                                   reading uploaded files
  saving.py, save_spec.py, connectors/                         saving approved results
  hooks.py                                                     notifications
  state.py, restore.py                                         restarts
  anchoring.py, postgres.py (experimental), secrets.py         towards production
  budget.py, finops.py, telemetry.py                           worst case, costs, traces
  llm.py, structured.py, simulation.py, live/                  models, simulated and real
  hosting.py, server/, cli.py                                  Control Room and command line
packs/       data, dd, hr, pm, sdd, sdlc, spec
examples/    lines written only in YAML
deploy/      demo stack, production image, Helm chart
docs/        this documentation, ADRs, threat model
tests/       engine, contracts, security regressions, server, live (fake HTTP server)
```

# Packs

The engine knows nothing about any business domain. A **pack** is a separate Python package that
brings one: a line, its handlers, a demo and tests. Packs are found through entry points, so
installing one is `pip install -e packs/<name>` from a clone of this repository and nothing else
(Magister is not published on PyPI).

## Available and planned

| Pack | Status | What it does |
|---|---|---|
| `magister-data` | available | Retail sales consolidation: ingest, profile, propose rules, transform, reconcile, test, inspect, catalogue, with human gates |
| `magister-spec` | available | Change request to approved specification: clarifying questions, numbered requirements, Given/When/Then criteria, a deterministic consistency check that refuses to publish an incomplete spec, with human gates at each step |
| `magister-pm` | available (ADR 0018) | Weekly project status grounded in a Jira-like export: a report and a RAID log, a grounding check against the export, a person approves before anything is sent |
| `magister-sdd` | available, Linux (a Codespace elsewhere) ([ADR 0015](adr/0015-governed-sdd-pack.md)) | Governed spec-driven development: requirements, design, tasks and code, each approved by a person; published only when every acceptance criterion has a passing check. Builds on the SDLC pack. Real models refused today. See [SDD](sdd.md) and [packs/sdd](../packs/sdd/README.md) |
| `magister-dd` | available as a demo ([ADR 0016](adr/0016-parallel-stations-in-one-run.md)) | Vendor due diligence: legal, financial and technical reviewer agents **in parallel** in one run (mixed model tiers), a human gate, a citation check, an inspector, a second gate, a filed report. Synthetic dossier; `magister demo dd` ([packs/dd](../packs/dd/README.md), [use case](usecases/parallel-agents.md)) |
| `magister-hr` | available as a demo only ([ADR 0017](adr/0017-hr-pack-hiring-round.md)) | Hiring round, propose-only: job brief, screening notes, shortlist proposal, interview kit; the line cannot score, rank or reject, a person decides. Synthetic candidates only; high risk under the AI Act, mapping in [packs/hr](../packs/hr/README.md#ai-act-and-gdpr-mapping) |
| `magister-sdlc` | available, Linux (a Codespace elsewhere) (ADR 0011, Proposed) | Change request to pull request: spec, patch, checks run in a separate process on a throw-away copy and judged by the engine, exact PR reviewed at release, PR refused unless checks pass and the allowed files and the check file are unchanged. Real models only on Linux, opt-in, with checks run as a separate user with no network ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md)) |
| Commercial | planned | Request, quote, margin check, contract draft; a person approves discounts and terms before anything is sent |

## The data pack in one picture

```
ingest ─ profile ─ [gate_profile] ─ propose_rules ─ [gate_rules] ─ transform ─ reconcile
                                                                        │
         catalogue ◄─ [gate_publish] ◄─ inspect ◄─ generate_tests ◄─────┘
```

- `reconcile` is a deterministic tool that re-reads the raw exports with the pack's own known
  schemas and compares them with the clean data. `catalogue` refuses to publish on any mismatch,
  even if every gate was approved. It is only as good as those known schemas: an export it does
  not know fails it.
- The inspector (an AI check) is advisory: it informs the humans at the last gate and feeds no tool.

Run it with `magister demo data` (see [Getting started](getting-started.md)); the story and
the output files are in [packs/data/README.md](../packs/data/README.md).

## Writing a pack

1. A line file (`*.line.yaml`): stations, gates, budget. See `packs/data/src/magister_data/retail_sales.line.yaml`.
2. Handlers registered by name (for example `data.ingest`). Agents and inspectors get the model; tools get no model and must declare their side effect.
3. Optional entry points in `pyproject.toml`:

```toml
[project.entry-points."magister.demos"]
data = "magister_data.demo:main"          # magister demo data

[project.entry-points."magister.lines"]
retail_sales = "magister_data.hosted:retail_sales"   # appears in the Control Room
```

4. Test with `SimulatedLLM` (scripted answers, `When(...)` conditions, simulated clock) so tests
   run offline and deterministically.
5. A hosted line (`magister.lines`) must use a simulated model: the Control Room refuses to start
   a run whose adapter does not declare `simulated = True`, until it is decided who may start a
   paid run. Set `LineSpec.simulated` to match; it is what the lines page shows. A demo with personas starts its runs with
   `people_simulated=True`, so its records say so ([ADR 0008](adr/0008-run-provenance-model-and-people.md)).

## Use-case card for the guided demo

A pack may ship `magister_usecase.yaml` in its top-level package (next to its line files). The
Control Room's guided demo (`/visual#/guide`, [Control Room](control-room.md#guided-demo)) shows
it as a card, in plain language for people who are not developers, and adds the hints to its
coach when a run reaches that station. The file is optional, read without importing the pack,
validated (EN and IT required, at most 600 characters per text, no control characters) and
skipped with a log line if it is wrong. The Control Room's console also shows the card as the
line's story ("What this line is about") when a person picks a line to start, on the run page
and in the "What is happening" panel, with `gates` and `done` when the pack provides them. The
factory floor on the run page uses `roles` (and `gates`) to say what each station does.

```yaml
version: 1
pack: data
lines: [retail_sales, retail_sales_live]   # line keys it describes ([] for a CLI-only demo)
demo: magister demo data                  # optional: how to run it on the command line
docs: docs/use-cases.md                   # optional: a page of this repository
en:
  title: Daily sales consolidation
  problem: ...      # the business problem, one or two sentences
  agents: ...       # what the agents and tools do
  humans: ...       # where people decide
  simulated: ...    # what is simulated and what is real
  watch: ...        # what to watch for in the demo
  roles:            # optional, per station id: what that station does, one sentence
    profile: "AI agent: studies the data and lists the quality problems it finds."
  gates:            # optional, per gate id: what the person decides there, in plain words
    gate_rules: Are the cleaning rules right? ...
  done: ...         # optional: what a finished run looks like, and what stops it
  hints:            # optional, per station or gate id
    gate_rules: Find rule R5 ...
it:
  title: ...        # the same fields in Italian
```

The data, spec, PM and SDLC packs ship one. Packs still on their branches (SDD, HR) add theirs
when they merge.

## Gates that release a side effect

A gate placed before a `write` or `external` station is, in practice, the approval of that side
effect. Pack requirement ([ADR 0009](adr/0009-gates-bind-what-side-effects-act-on.md), Accepted):

- the gate should **review a deterministic, tool-made summary** of what the side effect will do
  (what, where, a content hash, counts), not only an AI verdict about it;
- the write tool should **refuse unless what it writes matches** the hash in the approved summary;
- keep a deterministic check that does not depend on the person (like the data pack's
  `reconcile`).

The engine helps without any pack change: the Control Room shows, at every gate, what the
`write`/`external` stations after it will read (as it exists now, followed through the stations
in between, full content up to 64 KiB of UTF-8, plus the run's initial data),
lists the inputs that will only be produced after the approval, and binds what it showed with
`seen_context_sha256`.

The data pack's `retail_sales` line v1 meets the requirement only partly: `gate_publish` reviews
the inspector verdict; the dataset `catalogue` publishes is shown and bound through the Control
Room as above, `catalogue` refuses a file whose hash differs from the one `transform` staged,
and `reconcile` blocks data that disagrees with the sources. The demo personas do not send
`seen_context_sha256`. A line v2 with a reviewed summary station is planned; it changes the line
fingerprint, so it will be a new line version rather than a silent edit.

Handlers run in the engine's process and are trusted code (see [Guarantees](guarantees.md)).
Contribution rules are in [CONTRIBUTING.md](../CONTRIBUTING.md) and [AGENTS.md](../AGENTS.md).

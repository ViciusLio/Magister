# Packs

The engine knows nothing about any business domain. A **pack** is a separate Python package that
brings one: a line, its handlers, a demo and tests. Packs are found through entry points, so
installing one is `pip install` and nothing else.

## Available and planned

| Pack | Status | What it does |
|---|---|---|
| `magister-data` | available | Retail sales consolidation: ingest, profile, propose rules, transform, reconcile, test, inspect, catalogue, with human gates |
| Commercial | planned | Request, quote, margin check, contract draft; a person approves discounts and terms before anything is sent |
| HR | planned | Job brief, screening, shortlist, interview kit; propose-only, a person decides. High risk under the AI Act, so its mapping ships with it |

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

Handlers run in the engine's process and are trusted code (see [Guarantees](guarantees.md)).
Contribution rules are in [CONTRIBUTING.md](../CONTRIBUTING.md) and [AGENTS.md](../AGENTS.md).

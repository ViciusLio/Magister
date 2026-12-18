# magister-data

The Magister **Data pack**: the reference line *Retail sales consolidation* from
[ADR 0003](../../docs/adr/0003-simulator-and-reference-use-case.md) plus a demo you can run
offline in one command, with no API keys, no accounts and no cost.

```bash
pip install -e . -e packs/data      # from the repository root
magister demo data                  # careful validator (default)
magister demo data --persona hasty
magister demo data --persona absent
magister demo data --persona rubberstamp   # approves everything; reconcile still blocks it
magister demo data --chaos          # cost spike -> automatic Andon -> manager releases it
magister demo data --out ./demo-run --seed 42
```

Each run prints a live timeline (stations, model calls with cost, gate requests and decisions
with notes, Andon events, final status, audit verification) and writes into the output folder
(a new temp folder unless you pass `--out`):

| Path | What it is |
|---|---|
| `incoming/` | the synthetic daily exports (9 CSV files) |
| `staging/sales_clean.csv` | the consolidated dataset, staged by `transform` |
| `published/` | the published dataset and `catalogue.json`, only when gate_publish approves and `reconcile` passed |
| `audit.db` | the SQLite audit chain: `magister audit verify --db audit.db` |
| `report.html` | a self-contained run report (one file, no external assets, light and dark) |

`--out` must be a new or empty folder, or one a previous demo run created: it carries a
`.magister-demo` marker and holds nothing but the demo's own entries (checked before anything
is deleted). Symbolic links in the folder are refused. The audit chain does not depend on the
folder: the same seed and persona give the same chain head anywhere. The exit code is 0 when the run ends the way the persona's story expects (with `--live`:
completed, or waiting at a gate), 1 if it does not or if the audit chain fails verification,
2 if the live model cannot be set up, and 3 if the Andon stopped the run (a budget or provider
cap, or a person): nothing was published and the run waits for a manager. With `--live` and no
`--budget-usd`, the run budget is the line's worst case with your model, printed at start
(`worst case for this line: $X`; 12 calls, $1.70 for a provider without prices).

## The data

`magister_data.generator` writes seeded, deterministic CSV exports from three branches
(Milano, Torino, Napoli) over three days. They are synthetic (products and receipt numbers,
no people) and carry the defects real exports have:

- encodings differ (Torino is Latin-1, the others UTF-8), as do delimiters and column names;
- dates are ISO (`2026-11-02`) or day-first (`02/11/2026`);
- Torino writes amounts with a decimal comma;
- export glitches repeat some rows exactly;
- **refunds are negative quantities and amounts, and they are legitimate.**

## The line

[`retail_sales.line.yaml`](src/magister_data/retail_sales.line.yaml):

```
ingest (tool, read) -> profile (agent)
  -> GATE gate_profile: a validator approves the data-quality report (reject -> end of run)
  -> propose_rules (agent, reads the approved profile)
  -> GATE gate_rules: a validator approves schema and rules (reject -> propose_rules)
  -> transform (tool, write) -> reconcile (tool, read)
  -> generate_tests (agent) -> inspect (inspector)
  -> GATE gate_publish: a validator approves publication (reject -> end of run)
  -> catalogue (tool, write; refuses to publish if reconcile failed)
```

- Tools are deterministic Python (`csv`, `decimal`); they get no model.
- Agents compute facts in Python, ask the model for **one JSON object**, and validate it
  (`schemas.py`). Rule and test kinds come from a closed list and are interpreted by code;
  model output is never executed. Malformed output fails the station cleanly
  (`station.failed`, `MalformedModelOutput`) and the run ends `failed` with a sealed audit chain.
- Exports are untrusted input: file size, rows, columns and field length are capped; amounts
  must be plain decimals within ±1,000,000 (no exponents, `Infinity` or `NaN`). Totals are
  computed before anything is written, staged and published files are written all-or-nothing,
  and every CSV written quotes all its cells. Text that would start a spreadsheet formula
  (`=`, `+`, `-`, `@` or their full-width forms, at the start, after blanks, TAB or CR, or after
  a `;`, `,` or line break inside the cell) gets a leading `'`; plain numbers are left alone.
- The inspector is a different agent from the producers. It recomputes revenue and row counts
  from the raw exports itself and runs the generated tests; the verdict is computed in code,
  the model only comments on it.
- `reconcile` is the structural control: a deterministic tool that re-reads the raw exports
  with the **pack's own known export schemas** (`KNOWN_EXPORTS`: header, delimiter, date
  format and decimal separator per branch), never with the rules an agent proposed. It
  compares row count, net revenue, quantity sum, the SKU and receipt multisets and the full
  rows with the clean dataset. `catalogue` reads its result and fails cleanly, publishing
  nothing, on any mismatch. It does not depend on a validator reading anything, but it is no
  better than those known schemas: an export with an unknown branch, header or delimiter
  fails it, and errors that the schemas cannot see (say, a wrong price in the source itself)
  pass it.
- Ambiguous numbers are refused, never guessed: an amount may only use its branch's known
  decimal separator and at most two decimals, so `1,234` fails in every export and sub-cent
  amounts such as `0.004` fail too. Duplicate source headers, and two columns mapped to the
  same target, are refused.
- The engine refuses any line where unreviewed AI output could reach a `write` station, even
  indirectly, and nothing can read an artifact still waiting at a gate. So the profile report
  passes `gate_profile` before `propose_rules` reads it, while the generated tests and the
  inspector verdict are **advisory**: they inform the humans at `gate_publish`, and
  `transform` and `catalogue` consume only tool output and human-approved artifacts.

The simulated model replays [`sim_script.yaml`](src/magister_data/sim_script.yaml). The same
script serves every persona; only the people behave differently. The revised rules are a
conditional entry (`magister.When`, scoped to the prompt's `feedback` section): the simulated
model produces them only if the validator's note about refunds is in that section. The agent
builds its prompt with `magister.compose_prompt`, which keeps the notes in their own section
and neutralises section markers everywhere else, so wording planted in the CSV data cannot
satisfy the condition. Without the note, or with an unrelated note, the
call fails with `SimulationError`, the station fails and nothing is published.

## The story

The first rules proposal contains a planted error: rule R5 drops every row with a negative
amount. Those rows are refunds, so dropping them overstates net revenue.

The run is started by `anna.architect`. Validators decide through `Engine.decide` as
different registered principals, binding each decision to the hashes they read.

| Persona | What happens | Final status |
|---|---|---|
| `careful` (`vera.careful`) | Approves the profile, then rejects the rules at `gate_rules` with a note explaining that negative amounts are refunds. The note reaches the agent through the engine's feedback mechanism; it revises (R5 becomes `flag_refunds`), `gate_rules` approves, `reconcile` and the inspector pass, `gate_publish` approves, the dataset is published. | `completed` |
| `hasty` (`hugo.hasty`) | Approves the profile and the rules without reading. The refunds are dropped, the advisory inspector flags the revenue and row-count mismatch, and the validator rejects publication at `gate_publish` with a note. Nothing is published. | `rejected` |
| `rubberstamp` (`rita.rubberstamp`) | Approves every gate without reading. The deterministic `reconcile` check against the pack's known schemas fails and `catalogue` refuses to publish: **defence in depth that does not depend on people**, within what those schemas can check. | `failed` (at `catalogue`) |
| `absent` (`ada.absent`) | Never decides. The run waits at the first gate, `gate_profile`: gates never auto-approve. | `awaiting_gate` |

`--chaos` makes the first `generate_tests` model call cost 40 times the normal price. The run
exceeds its budget and the engine pulls the Andon automatically (`budget_exceeded`); the
stopped station's output is discarded. `marco.manager` reviews it and releases the Andon with
extra budget, the station runs again and the story continues. With `--persona absent` the run
never reaches the spike, and the timeline says so.

Every path ends with the audit chain verified from the SQLite file on disk (sealed for runs
that ended, open for a run still waiting at a gate).

## Develop

```bash
cd packs/data
ruff check . && ruff format --check . && mypy && pytest
```

Telemetry: the engine emits a span per station and per model call; the demo wraps the run in
a `magister_data.demo` span.

## Licence

Apache-2.0, like the core.

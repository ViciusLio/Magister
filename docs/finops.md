# FinOps: cost and delivered output

*[Italiano](finops.it.md)*

`magister costs` is a technical and economic controller for your lines. It answers two questions
with evidence, not guesses:

- **Efficiency**: what did the work cost (model spend, tokens, calls, latency, failed calls)?
- **Effectiveness**: how much of that work left the line as a delivered output, and how much
  was rework, stopped by a check, or bought nothing?

It reads the [audit trail](audit.md) and nothing else. It is offline and read-only: it never
changes a run, a budget, a price or a model. Its recommendations are advice for the Manager and
the Architect; **a human decides, Magister applies nothing**.

```bash
magister costs report    --db audit.db [--db other.db ...] [--by run|line|station|provider|model]
                         [--run ID | --line NAME] [--since DATE] [--format table|json|csv]
magister costs recommend --db audit.db [...] [--min-reviews 5] [--min-runs 3]
                         [--expensive-usd-per-mtok 2.0] [--format table|json|csv]
```

`--db` can be repeated (each `magister demo data` folder has its own `audit.db`); without it,
`./magister.db` (the Control Room's default database) is read. `--since` takes `YYYY-MM-DD`
(midnight UTC) or an ISO 8601 date-time and compares it with the time in `run.started`.
`--key-file` also checks the HMAC signatures, as `magister audit verify` does.

## Evidence first: verify, then count

Every run is verified with the same check as `magister audit verify` before a single number is
read from it.

- A run whose chain **does not verify** (altered, reordered, wrong signature, unreadable row)
  contributes **no numbers at all**. It is listed as `UNTRUSTED` with the reason, its numbers
  are left out of every row and total, the JSON output says `"trustworthy": false`, and the
  command exits with status 2. Filters by line or date do not hide it: its line and start time
  cannot be trusted either.
- A run whose per-call records do not add up to the cost in its closing record is listed as
  `MISMATCH` (exit status 2). This should never happen; if it does, something wrote the chain
  outside the engine.
- A run with no closing record is listed as `OPEN` (still running, or cut off): its numbers so
  far are shown. Truncation is only provable with an externally stored head
  (`magister audit verify --expect-head`).

Exit status: 0 every run in scope verified and reconciled, 2 at least one did not, 1 bad input
(no audit database, no runs, a date that is not a date). The database is opened read-only: it is never
created or changed. If it is locked, or was left by a crash, see
[A database that cannot be read](audit.md#a-database-that-cannot-be-read).

## Definitions

All amounts are US dollars as recorded by the engine. "Spend" always includes the charges of
failed calls.

| Metric | Exact definition (audit records it is computed from) |
|---|---|
| `spend_usd` | sum of `llm.call.cost_usd` + sum of `llm.call_failed.charged_usd` + `station.failed.charged_usd` when no `llm.call_failed` just before it recorded the same charge (the engine writes both for one failure; the second alone means the call's own record could not be written) |
| `calls` | number of `llm.call` records (successful calls, `json_repair` calls included) |
| `failed_calls`, `failed_charged_usd` | failed calls that were charged and their charges |
| `tokens_in`, `tokens_out` | sums over `llm.call` |
| `avg_latency_ms` | mean `latency_ms` over `llm.call` |
| `usd_per_mtok` | observed blended price: successful-call spend / (tokens in + out) × 10^6 |
| `unknown_price_share` | spend of `llm.call` records with `cost_basis` other than `priced` (or `cost_known: false`) / spend. Those calls were charged `assume_price` or the per-call cap ([Real models](models.md)), not a known price |
| attempt | one `station.started` and everything up to the next start of the same station; `llm.call` records are assigned by their `station` field |
| `approvals`, `rejections`, `edits` | `gate.decided` records by decision, counted once per station whose artifacts the decision covered |
| `first_pass_rate` | of the attempts a gate reviewed, the share whose first decision was `approve` (an edit is not a pass) |
| delivered run | a run that ended with `run.completed` and delivered at least one output. A run that ended `failed`, `rejected` or not at all delivered nothing |
| delivered output | in a delivered run, an artifact that was approved at a gate (listed in `gate.decided.resulting`, not replaced by an edit) or released without a gate, that **no later station consumed** (`station.started.consumed`), and that no `inspector` station produced. It is what left the line: in the data, spec and pm demos, the one artifact of the final `catalogue` or `publish` station. Intermediate approvals are not outputs |
| `delivered_runs`, `delivery_rate` | delivered runs, and delivered runs / runs. For a station: runs it took part in that delivered |
| `delivered_outputs` | delivered outputs of the scope (for a station: those it produced) |
| `cost_per_output_usd` | `spend_usd` / `delivered_outputs`, for runs, lines and totals. **Empty when nothing was delivered**: a run that delivered nothing has no cost per output and ranks after every run that delivered |
| `failed_stations` | `station.failed` records: a deterministic check that refused (for example a publish step that will not publish inconsistent work) or an error |
| attempt bucket | every attempt's spend goes to exactly one of the four buckets below, so `useful + rework + prevented + no_output = spend` |
| `prevented_usd` | spend of attempts of `inspector` stations (`station.started.kind`) whose finding a gate rejected or that were redone after a rejection: the check found a problem and stopped bad work. That is value, not waste |
| `rework_usd` | spend of other attempts whose output a gate rejected, plus attempts redone because a rejection sent the line back (another attempt of the same station started after a rejection) |
| `no_output_usd` | spend that bought no delivered output: **every** remaining attempt of a run that delivered nothing, and attempts of a delivered run that produced no artifact (the Andon stopped them) |
| `useful_usd` | the rest: spend of delivered runs that went into what was delivered |
| `stopped_usd` | the part of `no_output_usd` spent on attempts that produced no artifact at all (stopped by the Andon, or failed) |
| `rework_share`, `waste_share` | `rework_usd` / spend, and (`rework_usd` + `no_output_usd`) / spend |
| `budget_utilisation` | spend / budget. The budget is `run.started.budget_usd`, replaced by `andon.released.budget_usd` when a manager granted extra budget. For a line, the sum of spend over the sum of budgets |
| `model_spend` | `simulated`, `live` or `mixed`: whether the model was simulated (from the run's provenance, [ADR 0008](adr/0008-run-provenance-model-and-people.md); for provider and model rows, the provider name) |

Dimensions: `run`, `line`, `station` (`line/station`), `provider`, `model` (`provider/model`).
Gate decisions and outputs belong to stations and runs, not to models, so provider and model
rows show spend, usage and the four spend buckets only. Run and line tables (and their JSON
`rows`) are ordered by efficiency: runs that delivered, by cost per output, then runs that
delivered nothing (`magister.finops.Report.ranking`). The engine's control chain (global Andon, refused starts)
has no spend and is skipped.

## JSON output and Python API

Both JSON outputs start with a `format` key: `magister.finops.report/2` for `costs report`,
`magister.finops.recommendations/2` for `costs recommend`. The number changes when a key is
removed or renamed or a meaning changes; new keys can be added within the same number. Read
`format` before anything else and refuse a number you do not know. CSV has no version: use JSON
for automation.

**Changes in /2** (from /1): `accepted_ai_artifacts` and `cost_per_accepted_usd` are removed.
They counted intermediate gate approvals, so a run that approved everything and then published
nothing looked cheapest. They are replaced by `delivered_runs`, `delivery_rate`,
`delivered_outputs` and `cost_per_output_usd`. `no_output_usd` now includes all spend of runs that
delivered nothing. Spend of `inspector` stations whose finding was rejected moves from
`rework_usd` to the new `prevented_usd`. New: `useful_usd`, `stopped_usd`, `waste_share`,
`failed_stations`. Run and line rows are ordered by efficiency. In recommendations,
`cheaper_model_candidate` now needs runs without quality problems, and there are new rules
`fix_process_first` and `low_delivery`.

From Python, `magister.finops.load_report(sources, run=, line=, since=, key=)` takes any
`AuditStore` (the caller keeps it open and closes it) or the path of a SQLite audit database
(opened and closed for you), so the same report works on any store that implements the
protocol. `recommend(report, Thresholds(...))` gives the advice; `render(...)` and
`render_recommendations(...)` give the outputs above.

## Record contract

The report depends on these audit records and fields, as the engine writes them
([Audit trail](audit.md)); anything else is ignored. Missing or wrongly typed values count as
zero or are skipped, never as money. A change to any of them must change this module and its
tests.

| Record | Fields read |
|---|---|
| every record | `seq`, `ts`, `run_id`, `type`, `actor`, `data`, `simulated`, `prev_hash`, `hash`, `mac` (verification and provenance) |
| `run.started` | `line`, `budget_usd`, `control`, `model_simulated`, `people_simulated` |
| `station.started` | `station`, `kind` (`inspector` marks a check), `attempt`, `consumed` |
| `llm.call` | `station`, `provider`, `model`, `cost_usd`, `tokens_in`, `tokens_out`, `latency_ms`, `cost_basis`, `cost_known` |
| `llm.call_failed` | `station`, `provider`, `charged_usd` |
| `station.failed` | `station` (a run stopped there), `charged_usd` |
| `artifact.proposed`, `artifact.released` | `artifact`, `ai_generated`; the producing station from `actor` (`agent:<id>` or `tool:<id>`) |
| `artifact.edited` | `artifact`, `replaces` |
| `gate.decided` | `decision`, `artifacts`, `resulting` |
| `andon.pulled` | `reason` |
| `andon.released` | `budget_usd` |
| `run.completed`, `run.ended` | `status` (`completed` is the only delivering end), `cost_usd` |

## Recommendations

`magister costs recommend` applies these rules to the verified runs. Each item names the rule,
the subject, the advice and **the numbers it rests on**. Items whose evidence is below the
minimum sample are printed separately as "signals with too little evidence".

| Rule | Fires when | Advice |
|---|---|---|
| `cheaper_model_candidate` | a station's `first_pass_rate` ≥ 0.9 and its `usd_per_mtok` ≥ `--expensive-usd-per-mtok`, **and every run it took part in delivered, with no rejection, failed station or prevented spend** (enough evidence from `--min-reviews` reviewed attempts) | try a cheaper model on a golden set of past inputs and compare approval before switching |
| `fix_process_first` | the same price and approval signals, but at least one of the station's runs had a quality problem (delivered nothing, a rejection, a failed station, a check that had to stop the work) | fix the process first; a cheaper model is not a decision to take on runs that do not deliver |
| `low_delivery` | some runs of a line delivered nothing | read why they ended (failed stations and checks, rejections, a validator who approves everything only for a check to refuse later) and fix the process before any change of model or budget |
| `high_rework` | `rework_share` ≥ 0.25 (enough evidence from `--min-reviews`) | read the rejection notes; fix the prompt or the spec before buying a bigger model |
| `spend_without_output` | a station's `stopped_usd` / spend ≥ 0.25 | look at the Andon reasons and failures before changing models or budgets |
| `budget_tight` | a run was stopped for `budget_exceeded`, or used ≥ 90% of its budget (enough evidence from one stop, or `--min-runs` runs) | find out why first; raise the budget only if the spend is the expected cost of the work |
| `budget_far_above_spend` | every run of a line with a budget used < 25% of it (`--min-runs` runs) | a budget closer to real spend stops a runaway run sooner; keep headroom |
| `unknown_prices` | a provider has calls charged without a known price | add the model's prices to the models config |
| `failed_call_charges` | ≥ 10% of a provider's spend was charged for failed calls | check timeouts, `max_tokens` and the provider's status before raising budgets |

The thresholds are starting points to tune with your own prices and volumes, not facts about
models (`magister.finops.Thresholds` in Python). In particular "expensive" depends on your
price list. A cheaper model is a hypothesis: validate it on a golden set with the same gates
before it replaces anything.

### The line patch of `cheaper_model_candidate`

A line can name a model tier per station ([Real models](models.md#a-model-per-station),
ADR 0023), so `cheaper_model_candidate` comes with the change to try, as YAML for the line
file. It is a **hypothesis**: Magister never applies it, and the JSON says so
(`status: hypothesis`, `applied: false`). For example (illustrative: the demo runs do not
fire this rule, since not every one of them delivered):

```text
* cheaper_model_candidate: retail_sales_consolidation/profile
  ...
  line patch to try (a hypothesis, not applied):
    # Hypothesis from `magister costs recommend` (cheaper_model_candidate): NOT applied.
    # Verify first: shadow-run 'profile' on the 'small' tier with past inputs and
    # compare its approval with the current model (docs/finops.md). If it holds, edit
    # line 'retail_sales_consolidation' by hand. If the station already uses 'small', try a smaller tier.
    stations:
      - id: profile
        model: small
```

With `--format json` the item has a `patch` object (`line`, `station`, `set: {model: small}`,
`yaml`, `status`, `applied`, `verify_with`); no other rule has one, so other items keep their
shape. To verify: map `small` in your models file (`tiers:`), run the line with the patched
copy on the same past inputs, under the same gates, and compare `first_pass_rate` and the
rejection notes of the two runs with `magister costs report --by station`. Applying it edits
the line file, which changes the line fingerprint: the runs before and after are told apart in
the audit.

## Limits

- **Simulated runs have simulated costs.** The simulator charges 0.01 USD per 1000 tokens and
  `--chaos` multiplies one call. They show the method, not real prices; every row and
  recommendation built on them says `simulated`.
- **Prices come from your config.** For real models the spend is what the engine charged, at
  the prices in your models config ([Real models](models.md)). It is not the provider's invoice;
  compare with the invoice and with the provider's console. Calls without a known price are
  counted at their assumed price or cap and flagged by `unknown_price_share`.
- **Attribution is per attempt.** A rejection sends work back; the spend of the rejected attempt
  is rework. Upstream stations that are not re-run are not counted as rework, even if their
  output led to the rejection.
- **Delivered is a fact about the run, not proof of quality.** A rubber-stamping validator makes
  every gate pass; the report counts an output only once it has left the line, so a later check
  that refuses (as in the data, spec and pm demos) shows up as a run that delivered nothing. A
  line with no such check can still deliver bad work cheaply: read the numbers together with
  the rejection notes and the validators' behaviour.
- **What a check is.** Only `inspector` stations count as checks for `prevented_usd`. A
  deterministic tool that refuses is free; it shows up as a `failed_stations` stop and as the
  whole run's `no_output_usd`. The report cannot tell a refusal from a crash; read the error in
  the run's `station.failed` record.
- **One audit database at a time is what the Control Room writes.** The per-provider spend
  ledger (`spend_ledger`) counts all runs that share it, across databases; this report counts
  the runs in the databases you pass.
- **No telemetry.** The report is an offline reading of records that already exist; it emits no
  spans or metrics. Live cost metrics are the engine's (`magister.llm.cost`, see
  [Observability](observability.md)).

## Demo

Two runs of the data demo with different validators, each in its own folder, then the report and
the recommendations:

```bash
magister demo data --persona careful --out demo-careful
magister demo data --persona hasty   --out demo-hasty
magister costs report    --db demo-careful/audit.db --db demo-hasty/audit.db --by run
magister costs report    --db demo-careful/audit.db --db demo-hasty/audit.db --by station
magister costs recommend --db demo-careful/audit.db --db demo-hasty/audit.db
```

What to look for:

- The careful validator rejects the first ruleset (it drops refunds). That attempt
  (0.00311 USD) is **rework**. The run delivers one output, the catalogue entry, so its cost per
  output is its whole spend, 0.01098 USD (useful 0.00787 + rework 0.00311).
- The hasty validator approves the faulty rules; the inspector flags them and the validator
  rejects at the publish gate. The run delivers nothing: no cost per output, the inspector's
  0.00144 USD is **prevented** (the check did its job), and the other 0.00583 USD is
  **no-output** spend. The careful run ranks first.
- `recommend` gives `low_delivery` on the line (1 of 2 runs delivered) and `fix_process_first` on
  `profile`. That station passes its gate every time on an "expensive" model, but its runs have
  problems, so a cheaper model is not offered. `high_rework` on `propose_rules` is a signal with
  too little evidence (3 reviewed attempts, below `--min-reviews 5`).
- Add `magister demo data --persona rubberstamp --out demo-rubberstamp`. It approves everything
  (first-pass rate 1.0), then the catalogue refuses to publish data that does not reconcile with
  the sources. The run delivers nothing, all 0.00727 USD is no-output, and it ranks last with
  the hasty run. The spec and pm demos behave the same way with `--persona rubberstamp`.
- Add a run with `--chaos` (`--out demo-chaos`): the cost spike shows up as `stopped_usd` and
  `no_output_usd` on `generate_tests` (the Andon stopped that attempt, it was not rejected), and
  `budget_tight` fires with `budget_stops=1`.
- Change one byte of a record in one database (for example with the `sqlite3` shell, after
  dropping the append-only trigger) and run the report again: that run becomes `UNTRUSTED`,
  its numbers disappear from the totals, and the command exits with status 2.

Next: [Audit trail](audit.md) · [Real models](models.md) · [Observability](observability.md)

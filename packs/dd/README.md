# Magister DD pack: vendor due diligence, three agents in parallel

*Italiano: see [docs/usecases/parallel-agents.it.md](../../docs/usecases/parallel-agents.it.md).*

The reference line for **parallel stations inside one run** ([ADR 0016](../../docs/adr/0016-parallel-stations-in-one-run.md)).
A company is about to sign a three-year contract with a software vendor. Three reviewer agents
read the same synthetic dossier **at the same time**: legal, financial and technical. A person
approves their reviews, a code check verifies that every finding cites a page that exists, an
inspector looks for contradictions between the reviews, a person approves the findings, and only
then is the report filed.

Synthetic data only: the vendor, its contract, its reports and its questionnaire are invented.
The subject is a company, not a person; the line does not score or rank natural persons. Whether
any AI Act obligation applies to a real deployment, and which, is for legal review.

## Run it

```powershell
pip install -e . -e packs/dd
magister demo dd                       # careful validator: reviews sent back once, report filed
magister demo dd --persona rubberstamp # approves everything: the citation check stops the line
magister demo dd --chaos               # cost spike mid-step: the Andon stops all three branches
```

The demo prints each parallel step as lanes: for every agent its attempt, start and end time,
model calls and cost. The intervals overlap: the three agents worked at the same time. Every
record is in one audit chain, in one total order; `llm.call` records of the three branches
interleave and each names its station.

With a real model (your key, billed calls; see [docs/models.md](../../docs/models.md)):

```powershell
magister demo dd --live --provider NAME
```

Legal and financial run on the `large` tier, technical and the inspector on `small`
([ADR 0023](../../docs/adr/0023-per-station-model-selection.md)). The run budget is the
owner's $3 ([ADR 0024](../../docs/adr/0024-live-run-budget-from-the-lines-worst-case.md),
`magister_dd.budget`); with the prices in [docs/models.md](../../docs/models.md) the worst case
on Anthropic is about $5.33 (input is counted twice there, for cache writes), so pass
`--budget-usd 5.34`. The demo never raises it silently: if the worst case is above
$3 it refuses to start until you pass `--budget-usd`, and it refuses any budget above the
owner's $7 a run. The provider's cap (`budget_usd` in the models config) must also have at least
the worst case left, or the demo refuses to start. In the Control Room (`live_lines`) a cap below
the worst case is not refused: the server logs ADR 0024's warning at startup, and a run may stop
at the cap halfway (Andon `provider_budget_exceeded`). The intake refuses a dossier above 300 pages or 3 MB, and a reviewer's section
above its limit (legal and financial 150 KB, technical 60 KB; the inspector reads at most
40 KB): nothing is cut silently.

## The line

| Station | Kind | What it does |
|---|---|---|
| `intake` | tool | splits the dossier into documents and pages, hashes every page |
| `ratios` | tool | margin, current ratio, debt to equity, computed in code |
| `legal_review` | agent, `large`, **parallel: reviews** | liability, termination, data processing, litigation |
| `financial_review` | agent, `large`, **parallel: reviews** | trend, margins, liquidity, leverage, provisions |
| `technical_review` | agent, `small`, **parallel: reviews** | certifications, incidents, sub-processors |
| `gate_reviews` | gate | a person approves, edits or sends back the three reviews (the whole group runs again, every member gets the note); next to each review its own citation check, computed in code, shows a page that does not exist before anyone decides |
| `check_citations` | tool | every citation must name a page the dossier has and quote a passage that is on it, verbatim, or the line stops (it does not prove the claim is right: the gates do) |
| `cross_check` | inspector, `small` | contradictions and gaps between the approved reviews |
| `gate_findings` | gate | a person approves the inspector's findings |
| `compile_report` | tool, `write` | files the approved findings; never overwrites a report |

## What the engine guarantees here (ADR 0016)

- **Opt-in.** Only stations that name the same `parallel` group run together; the members are
  contiguous, none reads another, none is a gate, all are side-effect `read`.
- **Budget.** Before the three reviewers start, one share each (its worst case for one
  execution, from the per-station table `magister_dd.budget.station_bounds`) is reserved against
  the run budget: if the shares do not fit, none starts (automatic Andon). Each call is checked
  against its own reviewer's remaining share, so concurrent calls never overspend the run; the
  provider ledger still bounds every call. The reviewers' handlers are registered
  `parallel_safe`.
- **Andon.** A stop (a person, or the budget) stops every branch at its next check; a call
  already sent is recorded and charged. A released stop runs only the members that had not
  finished.
- **Fail fast.** A failing reviewer cancels the others (`station.cancelled`,
  `sibling_failed:<id>`) and fails the run: the gate never reviews an incomplete set.
- **Restart.** A branch that was running when the process died is never run again; the run ends,
  failed, with one `station.interrupted` per branch.
- **Separation of duties** is unchanged: the gate opens only after the join; the person who
  started the run cannot approve it.

## Tests

```powershell
cd packs/dd; pytest
```

Golden chains (the rehearsals are reproducible: the simulated model's branches take turns in a
fixed order), the line's live worst case, the use-case card, the demo personas and a live run
with a fake model that proves the three calls are in flight at once.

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
([ADR 0023](../../docs/adr/0023-per-station-model-selection.md)). The run budget defaults to the
line's worst case with those models ([ADR 0024](../../docs/adr/0024-live-run-budget-from-the-lines-worst-case.md),
`magister_dd.budget`).

## The line

| Station | Kind | What it does |
|---|---|---|
| `intake` | tool | splits the dossier into documents and pages, hashes every page |
| `ratios` | tool | margin, current ratio, debt to equity, computed in code |
| `legal_review` | agent, `large`, **parallel: reviews** | liability, termination, data processing, litigation |
| `financial_review` | agent, `large`, **parallel: reviews** | trend, margins, liquidity, leverage, provisions |
| `technical_review` | agent, `small`, **parallel: reviews** | certifications, incidents, sub-processors |
| `gate_reviews` | gate | a person approves, edits or sends back the three reviews (the whole group runs again, every member gets the note) |
| `check_citations` | tool | every citation must name a page the dossier has, or the line stops |
| `cross_check` | inspector, `small` | contradictions and gaps between the approved reviews |
| `gate_findings` | gate | a person approves the inspector's findings |
| `compile_report` | tool, `write` | files the approved findings; never overwrites a report |

## What the engine guarantees here (ADR 0016)

- **Opt-in.** Only stations that name the same `parallel` group run together; the members are
  contiguous, none reads another, none is a gate, all are side-effect `read`.
- **Budget.** Before the three reviewers start, their worst case (one execution each) is
  reserved against the run budget: if it does not fit, none starts (automatic Andon). Every
  model call also reserves its own worst case, so concurrent calls never overspend the run; the
  provider ledger still bounds every call.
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

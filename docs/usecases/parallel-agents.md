# Use case: parallel agents in one run (multi-reviewer due diligence)

*Italiano: [parallel-agents.it.md](parallel-agents.it.md)*

- Status: **implemented** in the DD pack ([packs/dd](../../packs/dd/README.md),
  `magister demo dd`), on the engine's `parallel:` groups of
  [ADR 0016](../adr/0016-parallel-stations-in-one-run.md) (Accepted 2026-12-18; in review in
  [#60](https://github.com/ViciusLio/Magister/pull/60)).
- Purpose: show several agents working **at the same time on one case**, under the same gates,
  budget and audit as every other Magister line.

## The choice

Two candidates were considered.

| | Multi-branch consolidation | Multi-reviewer due diligence |
|---|---|---|
| Shape | one analyst agent per branch file, then a merger agent, then a gate | legal, financial and technical reviewers in parallel, a human gate, an inspector, a second human gate |
| Number of agents | known only at run time (one per file) | fixed by the line (three) |
| Engine feature needed | **dynamic fan-out**, designed in ADR 0025 (orchestrated lines), on top of ADR 0016 | **static groups**, the first version of ADR 0016 |
| Worst-case budget before the run (ADR 0024) | depends on the data; needs declared bounds (ADR 0025: `max_workers`, `max_tasks`) | computed from the line, as today |
| What the audience sees | the same agent several times | three different roles, prompts and models side by side |
| Overlap with existing packs | close to the data pack's retail consolidation | new (the planned commercial pack) |

**Chosen: the multi-reviewer due diligence.** It needs only the static groups ADR 0016 proposes
first, its worst case is known before the run starts, and it shows what the Architect asked for:
distinct agents, each with its own role and model tier, visibly working at once, then a human
validator, a code check and an inspector. The consolidation case fits ADR 0025 (a master that
dispatches one analyst per file); the flagship for that ADR is
[the factory that built Magister](factory-that-built-magister.md).

## The scenario

A company is about to sign a multi-year contract with a new supplier (a software vendor). The
procurement team sends a **dossier**: the draft contract, the last two annual reports, and the
vendor's security questionnaire and certifications. Three reviews are independent of each other:

- **legal**: liability caps, termination, data-processing terms, governing law, pending
  litigation mentioned in the reports;
- **financial**: revenue trend, margins, liquidity, going-concern notes, from the reports and
  from ratios computed in code;
- **technical**: certifications and their dates, answers to the security questionnaire,
  sub-processors, incident history.

Today a reviewer would do them one after the other. With the parallel group, the three agents
read the same intake at the same time. A human **validator** then approves, edits or sends back
the three reviews. On the approved reviews, a code check verifies that every finding cites a
real page of the dossier, and an inspector looks for contradictions between them (for example:
legal finds a pending lawsuit, financial finds no provision for it); the validator decides on
those at a second gate. Only approved findings reach the report that is filed.

The subject is a company, not a person: the line does not score or rank natural persons. The
documents may contain personal data (names of directors and signatories), which the deployment
must handle under its own data-protection rules. Whether any AI Act obligation applies, and
which, is **for legal review**; this document claims no risk class.

## The line (YAML sketch)

Proposed home: the planned commercial pack, as `vendor_due_diligence`. The core stays
domain-agnostic: the words "legal" or "supplier" appear only in the pack.

```yaml
name: vendor_due_diligence
version: 1
budget_usd: 0.05            # simulator budget (ADR 0024: a live run uses the line's worst case)
separation_of_duties: true
model: small                # line default tier (ADR 0023)
stations:
  - id: intake
    kind: tool
    handler: dd.intake            # splits the dossier into sections, hashes each page
    side_effect: read
  - id: ratios
    kind: tool
    handler: dd.ratios            # liquidity, margins, leverage, computed in code
    inputs: [intake]
    side_effect: read

  # ---- parallel step: three reviewers at once (ADR 0016, `parallel:` group) ----
  - id: legal_review
    kind: agent
    handler: dd.legal_review
    inputs: [intake]
    parallel: reviews
    model: large                  # long contract language, judgement on clauses
    max_tokens: 3000
  - id: financial_review
    kind: agent
    handler: dd.financial_review
    inputs: [intake, ratios]
    parallel: reviews
    model: large                  # reads the notes to the accounts, not only the numbers
    max_tokens: 3000
  - id: technical_review
    kind: agent
    handler: dd.technical_review
    inputs: [intake]
    parallel: reviews
    model: small                  # checklist-shaped: certifications, questionnaire answers
    max_tokens: 4096
  # ---- join: nothing below runs until all three have finished ----

  - id: gate_reviews
    kind: gate
    reviews: [legal_review, financial_review, technical_review]
    on_reject: legal_review       # first member: the whole group runs again (ADR 0016, rule 5)
    max_retries: 1
  - id: check_citations
    kind: tool
    handler: dd.check_citations   # cited pages exist, quotes appear on them (not: claims are right)
    inputs: [intake, legal_review, financial_review, technical_review]
    side_effect: read
  - id: cross_check
    kind: inspector
    handler: dd.cross_check       # contradictions and gaps between the three reviews
    inputs: [legal_review, financial_review, technical_review, check_citations]
    model: small
    max_tokens: 2048
  - id: gate_findings
    kind: gate
    reviews: [cross_check]
    on_reject: cross_check
    max_retries: 1
  - id: compile_report
    kind: tool
    handler: dd.compile_report    # files the approved findings with their citations
    inputs: [intake, legal_review, financial_review, technical_review, cross_check]
    side_effect: write
```

Why it is valid:

- **Checked today:** the same line without the `parallel:` fields loads under the current
  validator (`LineDef`), and `magister.budget.runs_per_station` gives 2 runs for each AI station,
  16 model calls in all (2026-12-18).
- **ADR 0016 rules:** the three members are contiguous, none reads another, all are `read`, no
  gate is among them, and `gate_reviews` sends rejections to the first member.
- **Why a gate right after the join.** A station may not read a station reviewed by a later gate
  (its artifacts stay `proposed`). `check_citations` and `cross_check` must read the reviews, so
  the reviews are approved first, at `gate_reviews`. The alternative (one gate at the end that
  vouches for the reviews through the inspector) would need ADR 0005, which is deferred.
- **The citation check, before and after that gate.** No station can check the reviews before
  `gate_reviews`, since nothing reads a proposed artifact. So each reviewer's handler also files
  its own citation check next to its review (a `report` artifact computed in code from the
  parsed answer, not by the model): the person at the gate sees a page that does not exist
  before deciding, and the Control Room's simulated careful person sends the reviews back over
  it. `check_citations` repeats the check after the gate and stops the line if a person
  approved anyway.
- **Side effects:** `compile_report` (`write`) has four AI ancestors (the three reviewers and
  `cross_check`). Each is reviewed by a gate placed before it, so the strict per-ancestor check
  holds whatever the fan-out (ADR 0016, section 6).

## Agents, roles and models

| Station | Kind | Role | Tier (ADR 0023) | Why that tier |
|---|---|---|---|---|
| `legal_review` | agent | reads the contract and the reports' litigation notes; lists clause risks with page citations | `large` | long legal text, judgement |
| `financial_review` | agent | reads the reports and the computed ratios; lists financial risks with citations | `large` | notes to the accounts need reading, not only numbers |
| `technical_review` | agent | checks certifications, questionnaire answers, sub-processors | `small` | checklist-shaped |
| `cross_check` | inspector | finds contradictions and gaps between the approved reviews; reviewed at `gate_findings` | `small` | compares short structured findings |
| `intake`, `ratios`, `check_citations` | tools | deterministic preparation and checks | none | code |
| `compile_report` | tool (`write`) | files the approved findings | none | code, after a human gate |

Every reviewer answers in the same structured shape (`findings: [{id, area, severity, claim,
citations: [{document, page, quote}]}]`), checked by the pack's schema, so the inspector and the
citation check compare like with like. The three reviewer handlers are registered
`parallel_safe=True` (ADR 0016, rule 6).

**Intake limits.** `intake` refuses a dossier above 300 pages or 3 MB of extracted text, and
builds each reviewer's request from its own sections with a fixed byte limit: legal 150 KB (the
contract and the reports' litigation notes, about a 75-page contract), financial 150 KB (statements
and notes of two annual reports), technical 60 KB (questionnaire and certificates), and
`cross_check` reads at most 40 KB of structured findings. A section above its limit stops the run
at `intake` with a message naming it; nothing is cut silently, because a reviewer that did not see
a clause would not say so. These limits are what the worst case below is computed from.

**What `check_citations` proves, and what it does not.** It proves that every cited document and
page exists in the intake and that each quoted passage appears verbatim on that page. It does
**not** prove that the passage supports the claim, that the claim is right, or that the review
found everything that matters: that is what the validator at the gates is for, and the gate page
says so next to the check's result.

## Gates and people

- **`gate_reviews`** (validator): the three reviews side by side, each with its model and cost.
  Approve, edit one finding (a second person must approve the edit, as today), or reject with a
  note: the whole group runs again, the note goes to the first member (ADR 0016, rule 5).
- **`gate_findings`** (validator): the inspector's contradictions and the citation check's
  result. Approve, or send `cross_check` back.
- Separation of duties: the procurement person who starts the run cannot approve it.
- The Manager can pull the Andon at any time: all three reviewers stop at their next check.

## Budget worst case

The owner allows a live demo up to $3 a run (and up to $7 if that makes it work well). The room is
used for what makes the demo meaningful: the legal and financial reviewers on the `large` tier,
and a rich, realistic dossier within the intake limits above. On Anthropic the worst case is
$5.33 (the table below), so a live run there needs the $7 allowance: `--budget-usd 5.34` for
`magister demo dd`, or no `budget_usd` in the Control Room's `live_lines` (the worst case is
then the budget). A real run costs cents ([first real-provider test](../real-provider-test.md)).

Prices as recorded in [Models](../models.md) (USD per 1M tokens, standard tier, read on
2026-12-17; they change): `large` = `claude-sonnet-5-5` **2 in / 10 out**, `small` =
`claude-haiku-5-5` **0.10 / 0.50**. As ADR 0024 counts, one token per byte
of the largest request, input counted twice on Anthropic (a cache write costs up to twice the
input price, `AnthropicAdapter.input_multiplier`), every answer as long as `max_tokens`, each AI
station run twice (once,
plus one retry from its gate), each run making two calls (one ask, one JSON repair). The largest
request is the intake limit plus the system message (instructions and the answer's JSON Schema)
and 4 KB for the reviewers' notes (`magister_dd.budget.station_prompt_bytes`, checked by
`packs/dd/tests/test_dd_line.py`).

| Station | Largest request | `max_tokens` | Per call | Calls | Worst case |
|---|---|---|---|---|---|
| `legal_review` (`large`) | 156 KB | 3000 | $0.6538 | 4 | $2.6153 |
| `financial_review` (`large`) | 156 KB | 3000 | $0.6541 | 4 | $2.6164 |
| `technical_review` (`small`) | 66 KB | 4096 | $0.0152 | 4 | $0.0609 |
| `cross_check` (`small`) | 46 KB | 2048 | $0.0102 | 4 | $0.0409 |
| **Line** | | | | 16 | **$5.33** |

- **Live run budget: the worst case, $5.33 on Anthropic.** The demo's default stays the owner's
  $3 (`magister_dd.budget.LIVE_BUDGET_USD`), which is below it: the demo refuses to start until
  you pass `--budget-usd` (at most $7). With the budget at the worst case no `allow_low_budget` is
  needed, and the run cannot stop at the Andon for budget unless a provider charges more than its
  own estimate.
- **Output limits.** `technical_review` had 1500 and `cross_check` 800 output tokens until a real
  run on claude-haiku-5-5 used all 1500 twice and failed on a cut JSON answer (first
  real-provider test, run 6); they are now 4096 and 2048.
- **Step admission** (ADR 0016, section 3): before the three reviewers start, one share per
  member is reserved: $1.31 + $1.31 + $0.03 = **$2.65**. If it does not fit, none of the three
  starts (Andon `budget_exceeded`).
- **Each call** is checked against its own member's remaining share; at most $0.65 + $0.65 +
  $0.02 = **$1.32** is in flight at once, each call also reserved atomically in the provider
  ledger.
- The line's total ($5.33) is the same as if the reviewers ran one after another: parallelism
  changes how much is reserved at once, not how much can be spent. A normal run costs far less
  (real requests are a fraction of a token per byte, answers shorter than `max_tokens`).
- The simulator budget in the YAML ($0.05) stays for rehearsals (ADR 0024, item 4).

## What the Control Room shows

The factory-floor view (being built in another session from existing data) gets lanes for a
parallel step. During the step:

```
 run dd-7f3a  vendor_due_diligence                      spent $0.031 / $3.00
 ─────────────────────────────────────────────────────────────────────────────
 [intake ✓] [ratios ✓]
            ┌──────────────────────────────┐
            │ legal_review      ● working  │  large · 1 call · $0.012
 reviews ═══│ financial_review  ● working  │  large · 1 call · $0.015    ← three cards
            │ technical_review  ✓ done     │  small · 1 call · $0.004       lit at once
            └──────────────────────────────┘
 [gate_reviews ⏸] [check_citations …] [cross_check …] [gate_findings ⏸] [compile_report …]
```

- three cards lit at the same time, each with its model tier, calls and cost so far;
- a timeline under them with three overlapping bars (from `station.started` to
  `station.finished`) and a tick per `llm.call`, rebuilt from the chain;
- the join: the next cards stay grey until all three are done;
- an Andon pulled during the step turns all three cards red at their next check;
- the audit viewer shows the interleaved records, each `llm.call` labelled with its station.

## Demo stories (rehearsal, simulated model and people)

1. **Clean run:** three reviews in parallel, no contradiction, both gates approved by the
   scripted validator, report filed. The rehearsal's chain head is reproducible (the
   deterministic scheduler of ADR 0016, section 5).
2. **Reviews sent back:** at `gate_reviews` the validator sees that legal cites a pending
   lawsuit and financial says nothing about a provision for it; the validator rejects with a
   note; the group runs again (three cards lit again, attempt 2) and the financial review now
   addresses it. At `gate_findings`, `cross_check` reports no contradiction left.
3. **Chaos:** a cost spike on `financial_review` makes the next call exceed the run budget: the
   automatic Andon stops all three branches at their next check; the Manager releases it with
   extra budget, and only the branches that had not finished run again.

## What is not decided here

The engine semantics (groups, budget reservation, audit records, failure, restore) are in
ADR 0016 and its questions to the Architect. The pack itself (prompts, schemas, scripts, the
Control Room lanes) is built only after the ADR is accepted.

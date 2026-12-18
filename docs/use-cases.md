# Use cases

[Italiano](use-cases.it.md)

Magister fits work where AI agents **propose**, a person **decides** before anything is
written or sent, and someone needs a record of who decided what on which evidence. The engine
knows no domain; each use case is a pack with its own line. This page maps the perimeter: for
each use case, the shape of its line, what is real today, what is planned, and what is out of
scope.

"Today" means **on `main`** when this page was written (2026-12-17), checked against the code
and [Guarantees](guarantees.md). Words you may not know are in the
[Glossary](glossary.md).

Notation: `[gate]` is a human decision; `(tool)` is deterministic code; other stations are AI
agents or inspectors, which can only read.

## Summary

| Use case | Pack | Status | Real model | Runs on |
|---|---|---|---|---|
| Retail sales consolidation (Data Factory) | `magister-data` | on `main` | yes, opt-in, your key | Windows, macOS, Linux |
| Change request to pull request | `magister-sdlc` | on `main`, ADR 0011 Proposed | opt-in on Linux behind a minimal separate-user boundary ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Accepted); refused otherwise | Linux, macOS (POSIX checks) |
| Change request to approved specification | `magister-spec` | on `main` | yes, opt-in, your key | Windows, macOS, Linux |
| Weekly status and RAID log | `magister-pm` | on `main`, ADR 0018 Proposed | yes, opt-in, your key | Windows, macOS, Linux |
| Governed spec-driven development | `magister-sdd` | on `main`, ADR 0015 Accepted | refused (checks not yet behind a proven boundary) | Linux, macOS, Codespace |
| Hiring round, propose-only | `magister-hr` | on `main`, ADR 0017 Accepted; demo only | yes, opt-in, your key; synthetic candidates only | Windows, macOS, Linux |
| Cost per delivered output (FinOps) | core command `magister costs` | on `main` | n/a (reads the audit trail) | any |
| Request to quote to contract draft | Commercial | planned ([Packs](packs.md)) | | |
| Multi-reviewer due diligence (agents in parallel) | `magister-dd` | on `main` ([#60](https://github.com/ViciusLio/Magister/pull/60)), [ADR 0016](adr/0016-parallel-stations-in-one-run.md); synthetic dossier | yes, opt-in, your key | Windows, macOS, Linux |
| The factory that built Magister (master and workers) | `magister-sdlc` | on `main`, [ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md): deterministic master, simulated only, tests written not run | no | Windows, macOS, Linux |

## Retail sales consolidation (data pack)

```
ingest (tool) ─ profile ─ [gate_profile] ─ propose_rules ─ [gate_rules] ─ transform (tool)
  ─ reconcile (tool) ─ generate_tests ─ inspect ─ [gate_publish] ─ catalogue (tool, write)
```

**Today.** Synthetic daily exports from three branches with real-world defects; agents compute
facts in Python and ask the model for one JSON object, validated against a closed schema (model
output is never executed). `reconcile` re-reads the raw exports with the pack's known schemas
and `catalogue` refuses to publish on any mismatch, even if every gate was approved. Runs
offline on the simulator with personas (`magister demo data`), on a real model with your key
(`--live`, run budget, provider cap, persistent ledger), and in the Control Room with real
people (`retail_sales`, and `retail_sales_live` when the server config opts it in; ADR 0010).
Audit chain verified at the end of every run; HTML report.

**Planned.** Line v2, where `gate_publish` reviews a tool-made summary of the dataset and
`catalogue` checks its hash ([Roadmap](ROADMAP.md)); MCP tools to read real sources.

**Out of scope.** Data the pack's known schemas cannot describe (an unknown branch or format
fails `reconcile` by design); errors in the sources themselves (a wrong price passes
`reconcile`).

## Change request to pull request (SDLC pack)

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test (tool) ─ review
  ─ change_summary ─ [gate_release] ─ open_pr (tool, external)
```

**Today.** A validated ticket (allowed paths, hashes of those files and of the check file);
patches limited to allowed files; checks run in a separate Python process and judged by the
engine (exiting early or faking equality fails); `gate_release` approves the exact PR payload
and its hash, and `open_pr` rebuilds it and refuses any difference or a failed check. The PR is
written to a local outbox standing in for Bitbucket. `magister demo sdlc` (careful and
rubberstamp personas), simulated model only.

**By default** the check is **not a sandbox**: the approved code runs as your user and can read
files, the environment and the network; only the person at `gate_code` stops a malicious patch.
So, by default, the pack **refuses real models**. POSIX only.

**Opt-in on Linux** ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Accepted 2026-12-17): the checks run as a separate, unprivileged OS
user with no network, and then a real model is allowed. It is a **minimal boundary**, not a
container, a namespace or a VM: code under check can still read files any user may read, write
in `/tmp`, see the process list and reach abstract Unix sockets
([what it does not stop](adr/0014-sdlc-check-isolation-separate-user.md#what-this-guarantees-and-what-it-does-not);
how to set it up: [the SDLC pack README](../packs/sdlc/README.md#run-it-with-a-real-model-linux-opt-in)).
The boundary is proven before any key is loaded and again right before `open_pr`. Without the
firewall rule, live runs are always refused: there is no override.

**Planned.** An out-of-process sandbox first; only then MCP tools with real credentials (issue
tracker, code host, CI), real models and a hosted line ([Roadmap](ROADMAP.md)).

**Out of scope.** Merging or deploying: the line ends at a PR that people review in their own
code host.

## Change request to approved specification (spec pack)

```
request (tool) ─ clarify ─ [gate_clarify] ─ spec ─ [gate_requirements] ─ acceptance
  ─ [gate_criteria] ─ consistency (tool) ─ [gate_spec] ─ publish (tool, write)
```

**Today.** A change request (Jira-like JSON, Markdown or text) becomes a spec with numbered
requirements and Given/When/Then acceptance criteria. The product owner answers each open
question by editing it, and a second person approves the edit. `consistency` checks
deterministically that every question is resolved, ids are unique, every requirement has a
criterion and no `TODO`/`TBD` marker is left; `publish` re-checks and refuses any difference.
**No model-written code is ever executed**, so it runs on a real model today (`--live`, your
key, run budget) on Windows, macOS and Linux. `magister demo spec` (careful and rubberstamp,
an English and an Italian sample). Details: [the spec pack README](../packs/spec/README.md).

**Out of scope.** A complete but wrong spec: every check green and the wrong business rule.
Only a person who reads it stops that.

## Governed spec-driven development (SDD pack)

```
request ─ steering ─ requirements ─ [gate_requirements] ─ design ─ [gate_design] ─ tasks
  ─ [gate_tasks] ─ implement ─ [gate_code] ─ checks ─ traceability ─ [gate_release] ─ publish
```

**Today.** A feature request becomes EARS requirements, a design, tasks and code, each approved
by a person, and is published only when every acceptance criterion has a passing check:
`publish` recomputes the traceability matrix and refuses otherwise, whatever the gates said.
It builds on the SDLC pack (same path rules, patch format and check runner).
`magister demo sdd` (careful and rubberstamp personas), simulated model only, Linux, macOS or
a Codespace ([ADR 0015](adr/0015-governed-sdd-pack.md), Accepted; comparison with Kiro and Spec
Kit in [docs/sdd.md](sdd.md); details in [the SDD pack README](../packs/sdd/README.md)).

**Not today.** `--live` is refused: the checks run model-written code as your user, so a real
model waits for the checks to run behind the ADR 0014 boundary.

## Hiring round (HR pack)

**Today.** A propose-only hiring round on **synthetic, pseudonymised** candidates: agents draft
the job description and its criteria, quote evidence from profiles and draft an interview kit;
people approve the criteria, write the shortlist (a second person approves it) and approve the
kit. **No ranking, no score and no automatic rejection**: the line has no way to do them.
`magister demo hr` (careful and rubberstamp, `--lang it` for Italian data) on Windows, macOS
and Linux; `--live` with your key ([ADR 0017](adr/0017-hr-pack-hiring-round.md), Accepted).
**Demo only in 0.1.0b1: not to be used on real candidates.** Employment uses are high-risk
under the EU AI Act (Annex III, point 4(a)); the pack's
[AI Act and GDPR mapping](../packs/hr/README.md#ai-act-and-gdpr-mapping) needs review by
counsel. See also [AI Act](ai-act.md).

**Out of scope.** Any automated decision about a person.

## Weekly status and RAID log (PM pack)

```
tickets (tool) ─ metrics (tool) ─ status_draft ─ raid ─ [gate_report] ─ grounding_check (tool)
  ─ stakeholder_report ─ [gate_send] ─ publish (tool, write)
```

**Today.** A Jira-like export (JSON or CSV) becomes a weekly status report and a RAID log
(risks, assumptions, issues, dependencies). `metrics` computes throughput, overdue and blocked
tickets, scope change and a forecast without any model. Agents must cite ticket keys and declare
every number they quote. `grounding_check` recomputes every number and ticket key from the
export and stops the line if anything is not grounded, whatever the gate decided; `publish`
checks again before writing Markdown, HTML and JSON to a local outbox. `magister demo pm`
(careful, rubberstamp and absent personas, JSON or CSV export), and `--live` with your key
([ADR 0018](adr/0018-pm-pack-weekly-status.md), Proposed). Details:
[the PM pack README](../packs/pm/README.md).

**Out of scope.** Sending the report: the outbox stands in for e-mail or a wiki.

## Cost per delivered output (FinOps)

**Today.** `magister costs report|recommend` reads the audit trail and nothing else: spend,
tokens, failed calls, first-pass approval rate, how many runs delivered an output, cost per
delivered output, and spend split into useful, rework (attempts a gate rejected or redid),
prevented (a check stopped bad work) and no output, by run, line, station, provider or model
(report format `/2`). Every run is
verified before a number is read from it; an altered chain contributes nothing and makes the
command exit 2. Recommendations are advice with their evidence and thresholds; a person
decides, Magister applies nothing. See [FinOps](finops.md).

## Agents in parallel

Stations of one run can run at the same time when the line puts them in a `parallel` group
([ADR 0016](adr/0016-parallel-stations-in-one-run.md), Accepted 2026-12-18), under the same
gates, budget and audit. Orchestrated lines (a deterministic master) are implemented; an AI master is not:

- [Multi-reviewer due diligence](usecases/parallel-agents.md): `(intake)` → legal, financial and
  technical reviewers **at the same time** → `[gate]` → `(citations)` → inspector → `[gate]` →
  `(report)`. Static parallel groups, [ADR 0016](adr/0016-parallel-stations-in-one-run.md):
  `magister demo dd` ([packs/dd](../packs/dd/README.md); `--chaos` stops all three agents at the
  budget Andon mid-step, `--persona rubberstamp` is stopped by the citation check).
- [The factory that built Magister](usecases/factory-that-built-magister.md): a master agent
  plans a software change in rounds and dispatches spec, coder, test and review workers in
  parallel, a supervisor checks each wave, an Architect decides, then the sdlc pack's sandbox and
  pull request. Orchestrated lines, [ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md) (Accepted).

Both run today with a simulated model. An AI master (ADR 0025, phase 2b) is not built.

## Commercial (planned)

Request → quote → margin check → contract draft; a person approves discounts and terms before
anything is sent ([Packs](packs.md)). No branch yet.

## What Magister is not for

- Work with no person accountable for the result: gates never auto-approve.
- Real-time decisions: a line waits for people, by design.
- Running untrusted code safely: handlers are trusted code, and the SDLC check is not a
  sandbox ([Guarantees](guarantees.md#not-enforced-today)).
- Making a deployment legally compliant on its own ([AI Act](ai-act.md)).

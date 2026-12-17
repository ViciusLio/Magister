# Use cases

[Italiano](use-cases.it.md)

Magister fits work where AI agents **propose**, a person **decides** before anything is
written or sent, and someone needs a record of who decided what on which evidence. The engine
knows no domain; each use case is a pack with its own line. This page maps the perimeter: for
each use case, the shape of its line, what is real today, what is planned, and what is out of
scope.

"Today" means **on `main`** when this page was written (2026-12-17), checked against the code
and [Guarantees](guarantees.md). Packs being built for the beta live on their own branches and
are marked as such: their description is the brief they are built from, not a claim about
working code. The orchestrating session updates this page as branches merge.

Notation: `[gate]` is a human decision; `(tool)` is deterministic code; other stations are AI
agents or inspectors, which can only read.

## Summary

| Use case | Pack | Status | Real model | Runs on |
|---|---|---|---|---|
| Retail sales consolidation (Data Factory) | `magister-data` | on `main` | yes, opt-in, your key | Windows, macOS, Linux |
| Change request to pull request | `magister-sdlc` | on `main`, ADR 0011 Proposed | refused on `main`; opt-in behind a minimal separate-user boundary in PR #19 (ADR 0014) | Linux, macOS (POSIX checks) |
| Request to specification | `packs/spec` | in progress, branch `feat/spec-pack` | intended | Windows (intended) |
| Governed spec-driven development | `packs/sdd` | in progress, branch `feat/sdd-pack` | to be decided | Linux, Codespace |
| Hiring round, propose-only | `packs/hr` | in progress, branch `feat/hr-pack` | to be decided | |
| Weekly status and RAID log | `packs/pm` | in progress, branch `feat/pm-pack` | to be decided | |
| Cost per accepted artifact (FinOps) | core command | in progress, branch `feat/finops` | n/a | any |
| Request to quote to contract draft | Commercial | planned ([Packs](packs.md)) | | |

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

**Not today.** The check is **not a sandbox**: the approved code runs as your user and can read
files, the environment and the network; only the person at `gate_code` stops a malicious patch.
So the pack **refuses real models**. POSIX only.

**In this beta, PR #19** ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Proposed,
not on `main` yet): an opt-in for Linux in which the checks run as a separate, unprivileged OS
user with no network, and then a real model is allowed. It is a **minimal boundary**, not a
container, a namespace or a VM: code under check can still read files any user may read, write
in `/tmp`, see the process list and reach abstract Unix sockets
([what it does not stop](adr/0014-sdlc-check-isolation-separate-user.md#what-this-guarantees-and-what-it-does-not)).
The boundary is proven before any key is loaded and again right before `open_pr`. Without the
firewall rule, live runs are always refused: there is no override.

**Planned.** An out-of-process sandbox first; only then MCP tools with real credentials (issue
tracker, code host, CI), real models and a hosted line ([Roadmap](ROADMAP.md)).

**Out of scope.** Merging or deploying: the line ends at a PR that people review in their own
code host.

## Request to specification (spec pack, in progress)

Branch `feat/spec-pack`, not on `main` yet. Intended line: request → clarifications → spec →
acceptance criteria → `[gate]`, on a real model, on Windows. The demo has a slot for it.

## Governed spec-driven development (SDD pack, in progress)

Branch `feat/sdd-pack`, not on `main` yet. Intended line: EARS requirements → design → tasks →
implement → checks linked to the acceptance criteria → a traceability matrix reviewed at the
release gate, with a comparison to Kiro and Spec Kit in `docs/sdd.md`. Linux or Codespace only
(it runs code, like the SDLC pack).

## Hiring round (HR pack, in progress)

Branch `feat/hr-pack`, not on `main` yet. Intended: a propose-only hiring round on synthetic
data; agents prepare material, people decide. **No ranking and no automatic rejection**, by
design. Employment uses are high-risk under the EU AI Act (Annex III, point 4(a)); the mapping
ships with the pack and is flagged for legal review. See [AI Act](ai-act.md).

**Out of scope.** Any automated decision about a person.

## Weekly status and RAID log (PM pack, in progress)

Branch `feat/pm-pack`, not on `main` yet. Intended: a weekly status report and a RAID log
(risks, assumptions, issues, dependencies) from a ticket export, with a deterministic check
that every statement is grounded in the export, and a person approving before it is sent.

## Cost per accepted artifact (FinOps, in progress)

Branch `feat/finops`, not on `main` yet. Intended: `magister costs report|recommend`, reading
the audit trail to report cost per accepted artifact, the cost of rework (work sent back at a
gate) and savings backed by evidence. Today the same facts are in the audit chain and in each
run's cost per station and model (Control Room run detail, HTML report).

## Commercial (planned)

Request → quote → margin check → contract draft; a person approves discounts and terms before
anything is sent ([Packs](packs.md)). No branch yet.

## What Magister is not for

- Work with no person accountable for the result: gates never auto-approve.
- Real-time decisions: a line waits for people, by design.
- Running untrusted code safely: handlers are trusted code, and the SDLC check is not a
  sandbox ([Guarantees](guarantees.md#not-enforced-today)).
- Making a deployment legally compliant on its own ([AI Act](ai-act.md)).

# Magister

> **Agents run the line. Humans hold the cord.**

Magister is an open-source Python engine for **agent-factory lines**: you describe the work as a
line of stations (code, AI agents, inspectors, gates), and several agents can work at once.

- **People decide at gates.** The engine stops at a gate until a person approves, edits or sends
  the work back. No AI output that a gate has not approved can reach a step that writes or sends.
- **Separation of duties.** Whoever starts a run cannot approve it; nobody approves their own edit.
- **Worst-case budgets.** The engine works out the most a run can cost before it starts, and its
  Andon stops the run before a model call could exceed the budget.
- **A hash-chained audit.** Every step, model call and decision is in a tamper-evident record
  that `magister audit verify` checks.
- **Observable and mapped to the EU AI Act** (a mapping, not a certification, and without a
  legal review: [AI Act](docs/ai-act.md)).

🇮🇹 [Leggi in italiano](README.it.md) · 🎞️ [Presentation for non-developers (EN/IT)](https://viciuslio.github.io/Magister/) · 📖 [Glossary](docs/glossary.md) · 🧭 [Documentation index](docs/README.md)

> **Status: beta (0.1.0b1). It is not production-ready.** Magister is **not on PyPI** and no
> release is planned yet: install it from this repository, as below, or open it in a GitHub
> Codespace. **The model is simulated by default**: every demo below runs offline with a
> simulated model and simulated people. Real providers are supported with your own key (opt-in,
> billed); real-provider tests so far are the data demo and the due diligence line, on
> Anthropic only ([report](docs/real-provider-test.md)). What the engine enforces, and what it does not, is in
> [Guarantees](docs/guarantees.md); what is missing before production is in the
> [production-readiness checklist](docs/production-readiness.md).

## Write your own line, in 10 minutes

The newest way in: describe a line in YAML, with no Python and no pack, and run it on the
simulated model.

```
magister new line greet
magister check greet.line.yaml
magister run greet.line.yaml --as alice --input request="Plan the team offsite"
```

A person decides at the gate, the engine checks the line when it loads, and every step goes to
the audit trail. [Your first line in 10 minutes](docs/first-line.md) walks through it
([Italiano](docs/first-line.it.md)). A line can also take files at the start of a run (text,
Markdown, CSV, xlsx, docx, pdf): [Run inputs](docs/run-inputs.md), and a YAML-only example that
triages an uploaded document, [examples/document-triage](examples/document-triage/README.md).

## Four demos to see first

Install once (see [Quick start](#quick-start-the-guided-demo-10-minutes-offline-no-api-key)), then:

| Demo | Command | What you see |
|---|---|---|
| **Vendor due diligence**: three agents in parallel | `magister demo dd` | Legal, financial and technical reviewers read one synthetic dossier **at the same time**; a person approves their reviews, a code check verifies every citation, and only then is the report filed. Use case: [parallel agents](docs/usecases/parallel-agents.md) · [pack](packs/dd/README.md) |
| **The same, with an automatic check before the human** | Control Room, line `vendor_due_diligence_evaluated` | Before the gate opens, code checks each review's citations and sends a bad one back to its reviewer once, with notes. The person sees every attempt. It filters; it never approves, and it is code, not an AI judge. [The evaluator](docs/evaluator.md) |
| **The factory that built Magister**: a master and waves of workers | `magister demo factory` | A master plans a software change in rounds; spec, coder, test and review workers run in parallel waves; a supervisor checks each wave; an Architect decides at the gates. **The line writes tests but does not run them**, and ends in a pull-request proposal in a local outbox, not a real pull request. Use case: [the factory](docs/usecases/factory-that-built-magister.md) · [pack](packs/sdlc/README.md#the-factory-that-built-magister-orchestrated_change) |
| **Retail data**: daily sales consolidation | `magister demo data` | The first line, with a validator who can be careful or careless (`--persona rubberstamp`): a planted error is caught by a deterministic check and the last step refuses to publish. Use case: [retail sales](docs/use-cases.md#retail-sales-consolidation-data-pack) · [pack](packs/data/README.md) |

Each command prints its result and writes an audit trail you can check with `magister audit verify`.
The same lines run in the Control Room, in your browser, with the people at the gates, who can
be told that a gate waits for them by a signed webhook ([Notifications](docs/hooks.md)).

## Quick start: the guided demo (10 minutes, offline, no API key)

You need Python 3.10 or later and git. The guided demo is the Control Room in your browser, with
a coach that explains each step in plain words (10 minutes, offline, no API key).

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/dd -e packs/sdlc
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
.venv\Scripts\python deploy\magister_demo.py config
.venv\Scripts\python deploy\magister_demo.py tokens
.venv\Scripts\magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

**Linux and macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/dd -e packs/sdlc
export MAGISTER_DEMO_DATA="$PWD/demo-data"
python deploy/magister_demo.py config
python deploy/magister_demo.py tokens
magister serve --demo --demo-tokens demo-data/identities/tokens.json --config demo-data/config/server.yaml --db demo-data/magister.db
```

`config` writes a server config for four demo people (anna, architect; vera and hugo,
validators; marco, manager), and `tokens` prints their sign-in tokens. The last command starts
the **Control Room** on your machine only, in demo mode: a red *DEMO, not for real use* banner
is always shown.

Then open <http://127.0.0.1:8000/visual#/guide>, paste anna's token, choose the scenario
**Alone at the keyboard**, start a run from the Runs page and follow the coach. At each gate,
press **Let vera decide (simulated)**: you cannot approve your own run, so a simulated second
person decides, and the audit chain records that she was simulated.

Command line only, no browser (5 minutes): the demos in the table above, then

```powershell
magister audit verify --db demo-run/audit.db
```

after `magister demo data --persona rubberstamp --out demo-run`. (On Windows, call
`.venv\Scripts\magister` if the environment is not activated.) The run ends as `failed`, the
expected outcome for that persona, so the command exits 0.

**Where the docs are:** the [documentation index](docs/README.md) is organised by reader (first
visit, demo presenter, pack author, operator, security and compliance reviewer).
[Getting started](docs/getting-started.md) has every install and every command; the
[demo runbook](docs/demo.md) ([Italiano](docs/demo.it.md)) is the script for presenting it;
[Real models](docs/models.md) shows how to use your own API key;
[Your first line in 10 minutes](docs/first-line.md) builds a line in YAML, with no Python. Evaluating Magister for your
team? Start with the [Guide for evaluators](docs/evaluate.md) ([Italiano](docs/evaluate.it.md)).

## Not built yet

- An **AI master** for orchestrated lines (the factory's master is deterministic code) and an
  **AI judge** for the evaluator ([ADR 0025](docs/adr/0025-orchestrated-lines-master-and-workers.md),
  [ADR 0027](docs/adr/0027-automatic-evaluator-before-the-gate.md)).
- Running the factory's tests in a sandbox, and a live-model variant of the factory.
- Chat adapters for notifications (Slack, Teams) and approver identity in them
  ([ADR 0029](docs/adr/0029-observer-hooks.md)); retention of uploaded files
  ([ADR 0026](docs/adr/0026-run-inputs-and-document-triage.md)), so upload only synthetic
  documents or your own for now.

The full list is in the [roadmap](docs/ROADMAP.md).

## How it works, in one picture

```
ingest ─ profile ─ [ GATE ] ─ propose rules ─ [ GATE ] ─ transform ─ reconcile ─ … ─ [ GATE ] ─ publish
  tool    agent      human       agent          human       tool       tool                human    tool
```

- **Gates are structural.** The engine refuses a line that lets unapproved AI output reach a
  step that writes or sends, when it loads the line.
- **Parallel stations** ([ADR 0016](docs/adr/0016-parallel-stations-in-one-run.md)): members of a
  group run at once, each with its own share of the budget, in one audit chain.
- **Orchestrated lines** ([ADR 0025](docs/adr/0025-orchestrated-lines-master-and-workers.md)): a
  master dispatches workers of declared kinds under declared bounds; they talk only through the
  master. See [Orchestrated lines](docs/orchestration.md).
- **Andon.** A person can stop one run or all of them; the engine also stops a run by itself on budget.
- **Tamper-evident audit** and **OpenTelemetry** traces and metrics.

The words in bold are explained in the [Glossary](docs/glossary.md).

## Use cases today

The engine knows no business domain. Each use case is a **pack** with its own line.

| Use case | Pack | Status | In the demo | With a real model |
|---|---|---|---|---|
| Vendor due diligence, three agents in parallel | `packs/dd` | on `main`; synthetic dossier | simulated model and people | opt-in with your key (`--live`); worst case about $5.33 on Anthropic |
| The factory that built Magister (master and workers) | `packs/sdlc`, line `orchestrated_change` | on `main`; deterministic master; tests written, not run | simulated model and people | not available yet |
| Daily sales consolidation (data) | `packs/data` | on `main` | simulated model and people | opt-in with your key (`--live`) |
| Change request to approved specification | `packs/spec` | on `main` | simulated model and people | opt-in with your key (`--live`) |
| Weekly project status and RAID log | `packs/pm` | on `main` | simulated model and people | opt-in with your key (`--live`) |
| Change request to pull request (SDLC) | `packs/sdlc` | on `main`; Linux only (a Codespace on other hosts) | simulated model and people | Linux opt-in: checks run as a separate user with no network ([ADR 0014](docs/adr/0014-sdlc-check-isolation-separate-user.md)) |
| Cost per delivered output (FinOps) | core: `magister costs` | on `main` | reads the audit trail | not applicable |
| [Vital signs of a line](docs/vitals.md): ends, open runs, gate waits, stops | core: `magister vitals` | on `main` | reads the audit trail | not applicable |
| Governed spec-driven development (SDD) | `packs/sdd` | on `main`; Linux only (a Codespace on other hosts) | simulated model and people | refused today |
| Hiring round, propose-only (HR) | `packs/hr` | on `main`; demo only, synthetic candidates | simulated model and people | opt-in with your key (`--live`); not for real candidates |
| Request to quote to contract draft | commercial | planned, not started | | |

"Opt-in with your key" means the code path exists and its tests run against a local fake
server; apart from the data demo and the due diligence line, nobody has run these lines against a
real provider in this project. In every demo the people at the gates are scripted personas; in the
[Control Room](docs/control-room.md) they are real. Details: [Use cases](docs/use-cases.md).

## Documentation

| | |
|---|---|
| [Documentation index](docs/README.md) | by reader: first visit, demo, pack author, operator, security |
| [Your first line](docs/first-line.md) · [Run inputs](docs/run-inputs.md) · [Evaluator](docs/evaluator.md) · [Notifications](docs/hooks.md) | the newest features |
| [Coming from Kiro or Claude Code](docs/coming-from-kiro-or-claude-code.md) | how the ideas map; where they are better |
| [Glossary](docs/glossary.md) · [Concepts](docs/concepts.md) | the words Magister uses, in plain language |
| [Getting started](docs/getting-started.md) | install, every demo, every command |
| [Your first line in 10 minutes](docs/first-line.md) | a line in YAML, run from the command line |
| [Guarantees](docs/guarantees.md) | what the engine enforces, and what it does not |
| [Architecture decisions](docs/adr/) | why each design decision was taken |
| [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md) | where it stands and where it goes |

## Develop

```bash
pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/sdlc
pip install pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML httpx
ruff check . && ruff format --check . && mypy && pytest
```

On Windows, tests that need POSIX or Linux (the SDLC checks, ledger crash recovery) are skipped with a
reason, and `mypy --platform linux` checks the code as CI does (plain `mypy` there reports
POSIX-only calls such as `fcntl.flock`); see [Getting started](docs/getting-started.md#supported-platforms). Rules for every
contributor, human or AI model: [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md),
[SECURITY.md](SECURITY.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE). The core and the reference packs are open source; enterprise
modules, if any, are distributed separately.

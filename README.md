# Magister

> **Agents run the line. Humans hold the cord.**

Magister is an open-source Python framework for running **factories of AI agents under human
control**: you describe the work as a production line, agents do the steps, and the engine stops
at **gates** where a person must decide before anything is written or sent. Every step, model
call and decision goes into a tamper-evident audit trail that you can check with one command.

**Who it is for:** teams that want AI agents to do real work but need a person to approve the
results, a hard spending limit, and a record that shows who decided what and on which evidence.
That covers engineering leads, data and operations teams, and the people who answer for
compliance (EU AI Act, audits).

🇮🇹 [Leggi in italiano](README.it.md) · 🎞️ [Presentation for non-developers (EN/IT)](https://viciuslio.github.io/Magister/) · 📖 [Glossary](docs/glossary.md)

**Evaluating Magister for your team?** Start with the [Guide for evaluators](docs/evaluate.md)
([Italiano](docs/evaluate.it.md)): a 30-minute path through the demo, what to look for, and a
[feedback form](https://github.com/ViciusLio/Magister/issues/new?template=evaluation-feedback.yml).

> **Status: beta (0.1.0b1). It is not production-ready.** Magister is not published on PyPI:
> install it from this repository, as below, or open the repository in a GitHub Codespace or
> its devcontainer. Real model providers are supported, but they have been
> tested only against a local fake server, not against a real provider. Every demo below runs
> offline with a simulated model and simulated people. What the engine enforces today, and what
> it does not, is in [Guarantees](docs/guarantees.md); what is missing before production is in
> the [production-readiness checklist](docs/production-readiness.md).

## Quick start: the guided demo (10 minutes, offline, no API key)

The first thing to try is the **guided demo**: the Control Room in your browser, with a coach
that explains each step in plain words. You need Python 3.10 or later and git.

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[server]" -e packs/data -e packs/spec -e packs/pm
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
.venv\Scripts\python deploy\magister_demo.py config
.venv\Scripts\python deploy\magister_demo.py tokens
.venv\Scripts\magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

**Linux and macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[server]" -e packs/data -e packs/spec -e packs/pm
export MAGISTER_DEMO_DATA="$PWD/demo-data"
python deploy/magister_demo.py config
python deploy/magister_demo.py tokens
magister serve --demo --demo-tokens demo-data/identities/tokens.json --config demo-data/config/server.yaml --db demo-data/magister.db
```

`config` writes a server config for four demo people (anna, architect; vera and hugo,
validators; marco, manager), and `tokens` prints their sign-in tokens. The last command starts
the Control Room on your machine only, in demo mode: a red *DEMO, not for real use* banner is
always shown.

Then:

1. Open <http://127.0.0.1:8000/visual#/guide> and paste anna's token.
2. Choose the scenario **Alone at the keyboard** (in Italian, *Da solo alla tastiera*).
3. Start a run of a line from the Control Room's Runs page. At each gate, press
   **Let vera decide (simulated)**: you cannot approve your own run, so a simulated second
   person decides, and the audit chain records that she was simulated.
4. Follow the coach. The other scenarios show a rejection and rework, separation of duties,
   a careless validator stopped by a deterministic check, the Andon and a tampered audit trail.

The full script for presenting it to others: [demo runbook](docs/demo.md)
([Italiano](docs/demo.it.md)).

### Or on the command line only (5 minutes)

```powershell
.venv\Scripts\magister demo data --persona rubberstamp --out demo-run
.venv\Scripts\magister audit verify --db demo-run/audit.db
```

(On Linux and macOS: `magister demo data --persona rubberstamp --out demo-run`, then
`magister audit verify --db demo-run/audit.db`.) A careless validator (`rubberstamp`) approves
every gate without reading. The data has a planted error, so a deterministic check
(`reconcile`) finds mismatches and the last step refuses to publish. The run ends as `failed`,
the expected outcome for this persona, so the command exits 0. `audit verify` checks the run's
hash chain. Open `demo-run/report.html` for the full story.

Next steps:

- Try the other validators: `magister demo data --persona careful`, `hasty`, `absent`, or
  `--chaos` for a cost spike that stops the line, and the other demos (`magister demo spec`,
  `magister demo pm`). See [Getting started](docs/getting-started.md).
- Use a real model with your own API key: [Real models](docs/models.md).
- Build your own line, YAML only, no Python: [Your first line in 10 minutes](docs/first-line.md).

## How it works, in one picture

```
ingest ─ profile ─ [ GATE ] ─ propose rules ─ [ GATE ] ─ transform ─ reconcile ─ … ─ [ GATE ] ─ publish
  tool    agent      human       agent          human       tool       tool                human    tool
```

- **Gates are structural.** No AI output that a gate has not approved can reach a step that
  writes or sends. The engine refuses such a line when it loads it.
- **Separation of duties.** The person who starts a run cannot approve it, and nobody approves
  their own edit.
- **Andon.** A person can stop one run or all of them at any time. The engine also stops a run
  by itself before a model call could exceed the budget.
- **Tamper-evident audit.** A hash chain of every step, verifiable with `magister audit verify`.
- **Observable.** OpenTelemetry traces and metrics.
- **AI Act oriented.** Features map to human-oversight, record-keeping and transparency duties.
  This is a mapping, not a certification, and it has not had a legal review ([AI Act](docs/ai-act.md)).

The words in bold are explained in the [Glossary](docs/glossary.md).

## Use cases today

The engine knows no business domain. Each use case is a **pack** with its own line.

| Use case | Pack | Status | In the demo | With a real model |
|---|---|---|---|---|
| Daily sales consolidation (data) | `packs/data` | on `main` | simulated model and people | opt-in with your key (`--live`) |
| Change request to approved specification | `packs/spec` | on `main` | simulated model and people | opt-in with your key (`--live`) |
| Weekly project status and RAID log | `packs/pm` | on `main` | simulated model and people | opt-in with your key (`--live`) |
| Change request to pull request (SDLC) | `packs/sdlc` | on `main`; Linux and macOS only | simulated model and people | Linux opt-in: checks run as a separate user with no network ([ADR 0014](docs/adr/0014-sdlc-check-isolation-separate-user.md)) |
| Cost per delivered output (FinOps) | core: `magister costs` | on `main` | reads the audit trail | not applicable |
| Governed spec-driven development (SDD) | `packs/sdd` | on `main`; Linux and macOS only | simulated model and people | refused today |
| Hiring round, propose-only (HR) | `packs/hr` | on `main`; demo only, synthetic candidates | simulated model and people | opt-in with your key (`--live`); not for real candidates |
| Request to quote to contract draft | commercial | planned, not started | | |

"Opt-in with your key" means the code path exists and its tests run against a local fake
server; nobody has yet run these lines against a real provider in this project. In every demo the people
at the gates are scripted personas; in the [Control Room](docs/control-room.md) they are real.
Details per use case: [Use cases](docs/use-cases.md).

## Documentation

Start at the [documentation index](docs/README.md): it is organised by reader (first-time
visitor, demo presenter, pack author, operator, security and compliance reviewer).

| | |
|---|---|
| [Glossary](docs/glossary.md) · [Concepts](docs/concepts.md) | the words Magister uses, in plain language |
| [Getting started](docs/getting-started.md) | install, every demo, every command |
| [Guarantees](docs/guarantees.md) | what the engine enforces, and what it does not |
| [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md) | where it stands and where it goes |

## Develop

```bash
pip install -e ".[server]" -e packs/data -e packs/spec -e packs/pm -e packs/sdlc
pip install pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML httpx
ruff check . && ruff format --check . && mypy && pytest
```

On Windows, tests that need POSIX (the SDLC checks, ledger crash recovery) are skipped with a
reason, and `mypy --platform linux` checks the code as CI does (plain `mypy` there reports
POSIX-only calls such as `fcntl.flock`); see [Getting started](docs/getting-started.md#supported-platforms). Rules for every
contributor, human or AI model: [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md),
[SECURITY.md](SECURITY.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE). The core and the reference packs are open source; enterprise
modules, if any, are distributed separately.

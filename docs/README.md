# Magister documentation

> Status: beta (0.1.0b1), **not production-ready**. These pages describe what is on `main`
> today. Planned work is
> marked as planned and listed in the [roadmap](ROADMAP.md). Pages with an Italian version link
> to it at the top.

Pick the row that describes you. Each page stands on its own.

## I am new here

| I want to… | Read |
|---|---|
| Evaluate Magister for my team and send feedback | [Guide for evaluators](evaluate.md) · [Guida per chi valuta](evaluate.it.md) |
| Understand Magister without reading code (slides, EN/IT) | [Presentation](https://viciuslio.github.io/Magister/) ([source](presentation/index.html)) |
| Write my first line in YAML and run it, with no Python | [Your first line in 10 minutes](first-line.md) · [Italiano](first-line.it.md) |
| Try it in the browser, guided, in ten minutes | [README quick start](../README.md#quick-start-the-guided-demo-10-minutes-offline-no-api-key) · [Italiano](../README.it.md#avvio-rapido-la-demo-guidata-10-minuti-offline-senza-chiavi-api) |
| Learn the words: gate, station, Andon, audit chain… | [Glossary](glossary.md) · [Glossario](glossary.it.md) · [Concepts](concepts.md) |
| Install it and run every demo on the command line | [Getting started](getting-started.md) |
| Build my own line in ten minutes, YAML only or as a library | [Your first line](first-line.md) · [La tua prima linea](first-line.it.md) |
| See which use cases exist today and which are simulated | [Use cases](use-cases.md) · [Italiano](use-cases.it.md) |
| Read the hard questions and honest answers | [FAQ and objections](faq.md) |
| Compare it with another agent tool | [Magister and Orca](comparisons/orca.md) · [Italiano](comparisons/orca.it.md) · [Coming from Kiro or Claude Code](coming-from-kiro-or-claude-code.md) · [Italiano](coming-from-kiro-or-claude-code.it.md) |
| Read how it was built, and the retrospective | [The making of Magister](making-of.md) · [Italiano](making-of.it.md) |

## I am running the demo

| I want to… | Read |
|---|---|
| Present Magister live: the guided demo, the data line on Windows, the SDLC line and traces in a Codespace | [Demo runbook](demo.md) · [Italiano](demo.it.md) |
| Follow the guided, visual demo inside the Control Room | [Control Room: guided demo](control-room.md#guided-demo) |
| Give validators and managers a web page with real people at the gates | [Control Room](control-room.md) |
| Let people supply files (text, CSV, xlsx, docx, pdf) when they start a run | [Run inputs](run-inputs.md) ([Italiano](run-inputs.it.md)) |
| Save an approved result as a file in a folder, from a YAML-only line | [Save approved results](save-results.md) ([Italiano](save-results.it.md)) |
| Tell people when a gate waits for them (signed webhooks, Slack-compatible text) | [Notifications](hooks.md) ([Italiano](hooks.it.md)) |
| Show what a line costs per delivered output, and what was rework or thrown away | [FinOps](finops.md) · [Italiano](finops.it.md) |
| Run a demo on a real model with my own API key | [Real models](models.md) · [Modelli per stazione](models.it.md) |

## I am writing a pack

| I want to… | Read |
|---|---|
| Understand the building blocks | [Concepts](concepts.md) · [Architecture](architecture.md) · [Italiano](architecture.it.md) |
| Write a line without a pack: YAML, built-in prompt agent, `magister run` | [Your first line](first-line.md) · [Italiano](first-line.it.md) |
| Write a pack: line YAML, handlers, entry points, demo, use-case card | [Packs](packs.md) |
| Copy from a working pack | [data](../packs/data/README.md) · [dd](../packs/dd/README.md) · [spec](../packs/spec/README.md) · [pm](../packs/pm/README.md) · [sdlc](../packs/sdlc/README.md) · [sdd](../packs/sdd/README.md) ([comparison with Kiro and Spec Kit](sdd.md)) · [hr](../packs/hr/README.md) |
| Pick a model per station, with tiers | [Real models](models.md) · [Modelli per stazione](models.it.md) |
| Know which rules the engine enforces on my line | [Guarantees](guarantees.md) |
| Take uploaded files (text, csv, xlsx, docx, pdf) when a run starts | [Run inputs](run-inputs.md) · [Italiano](run-inputs.it.md) · [YAML-only document triage](../examples/document-triage/README.md) ([Italiano](../examples/document-triage/README.it.md)) |
| Check an agent's output with code before a person sees it | [The evaluator](evaluator.md) · [Italiano](evaluator.it.md) |
| Have a master agent plan rounds and dispatch work to worker agents | [Orchestrated lines](orchestration.md) ([Italiano](orchestration.it.md)) |
| Run several agents at the same time in one run | [Use case: parallel agents](usecases/parallel-agents.md) ([Italiano](usecases/parallel-agents.it.md)) · [ADR 0016](adr/0016-parallel-stations-in-one-run.md) · [dd pack](../packs/dd/README.md) |
| See the flagship line, a master with waves of workers | [Use case: the factory that built Magister](usecases/factory-that-built-magister.md) ([Italiano](usecases/factory-that-built-magister.it.md)) · [sdlc pack](../packs/sdlc/README.md) |
| Contribute back | [AGENTS.md](../AGENTS.md) · [CONTRIBUTING.md](../CONTRIBUTING.md) · [Architecture decisions](adr/) |

## I am operating it

| I want to… | Read |
|---|---|
| Host the Control Room behind a reverse proxy, with tokens and roles | [Control Room](control-room.md) |
| Sign people in through single sign-on, and read keys from a vault | [Identity and secrets](security/identity-and-secrets.md) |
| Configure model providers, keys, prices, caps and the spend ledger | [Real models](models.md) |
| Tell people that a gate waits for them (signed webhooks) | [Notifications: observer hooks](hooks.md) · [Italiano](hooks.it.md) |
| Send traces and metrics to my monitoring | [Observability](observability.md) |
| Operate the telemetry: SLOs, alerts, dashboard, runbooks | [Observability in production](observability-production.md) · [Italiano](observability-production.it.md) |
| Verify an audit trail and keep its head somewhere safe | [Audit trail](audit.md) · [Signed checkpoints and anchors](audit-anchoring.md) ([Italiano](audit-anchoring.it.md)) |
| Read cost reports and recommendations | [FinOps](finops.md) |
| See where runs stop, which gates wait and what needs someone today | [Vital signs of a line](vitals.md) · [Italiano](vitals.it.md) |
| Know the platforms each part supports | [Getting started: supported platforms](getting-started.md#supported-platforms) |
| Deploy the image and the Helm chart (tested in CI only) | [Deploying to production](deploy-production.md) · [Italiano](deploy-production.it.md) |
| See which production service replaces each beta piece | [Architecture in production](architecture-production.md) · [Italiano](architecture-production.it.md) |
| Know what is missing before production | [Production readiness](production-readiness.md) · [Italiano](production-readiness.it.md) · [ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) |
| Cut a release | [Releasing](releasing.md) · [Changelog](../CHANGELOG.md) |
| Know what CI runs, skips and caches | [CI cost](ci-cost.md) |

## I am reviewing security or compliance

| I want to… | Read |
|---|---|
| Know exactly what the engine enforces, and what it does not | [Guarantees](guarantees.md) |
| See trust boundaries and known limits | [Threat model](security/threat-model.md) |
| Check how the audit chain works and what it cannot detect | [Audit trail](audit.md) · [Signed checkpoints and anchors](audit-anchoring.md) |
| Review identity, single sign-on and secrets | [Identity and secrets](security/identity-and-secrets.md) |
| See how features map to the EU AI Act (not legal advice; no legal review yet) | [AI Act](ai-act.md) · [HR pack mapping](../packs/hr/README.md#ai-act-and-gdpr-mapping) |
| Know what the beta lacks for production, area by area | [Production readiness](production-readiness.md) |
| Read why each design decision was taken | [Architecture decisions](adr/) and the [evaluation of ADRs 0004-0007](adr/EVALUATION-2026-12-04.md) |
| Report a vulnerability | [SECURITY.md](../SECURITY.md) |

## Architecture decisions

ADRs live in [adr/](adr/). On `main` today: 0001 to 0029, 0031 and 0032 (0030 is
reserved for retention of documents). Their status is in each file and
summarised in the [roadmap](ROADMAP.md#decisions). 0010, 0011 and 0018
are Proposed; 0005 is Deferred; the rest are Accepted. The ones from 2026-12-18 on:

| ADR | Subject | State |
|---|---|---|
| [0016](adr/0016-parallel-stations-in-one-run.md) | Parallel stations inside one run | implemented |
| [0024](adr/0024-live-run-budget-from-the-lines-worst-case.md) | Live run budget from the line's worst case | implemented |
| [0025](adr/0025-orchestrated-lines-master-and-workers.md) | Orchestrated lines: a master and workers ([guide](orchestration.md)) | tool master and the flagship line implemented; AI master not built |
| [0026](adr/0026-run-inputs-and-document-triage.md) | Run inputs and document triage ([guide](run-inputs.md)) | implemented; retention of uploaded files not decided |
| [0027](adr/0027-automatic-evaluator-before-the-gate.md) | Automatic evaluator before the gate ([guide](evaluator.md)) | phase 1 (code check) implemented; AI judge not built |
| [0028](adr/0028-lines-without-a-pack.md) | Lines without a pack ([guide](first-line.md)) | implemented |
| [0029](adr/0029-observer-hooks.md) | Observer hooks: notifications ([guide](hooks.md)) | implemented |
| [0031](adr/0031-connector-contract.md) | Connector contract: saving an approved result ([guide](save-results.md)) | first slice implemented: a folder; no remote system, no MCP |
| [0032](adr/0032-vital-signs-of-a-line.md) | `magister vitals`: read-only vital signs of a line | accepted, first slice built ([guide](vitals.md)) |

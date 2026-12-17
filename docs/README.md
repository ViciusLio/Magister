# Magister documentation

> Status: beta (0.1.0b1), **not production-ready**. These pages describe what is on `main`
> today. Work that waits for an open pull request is marked "coming in PR #N"; planned work is
> marked as planned and listed in the [roadmap](ROADMAP.md). Pages with an Italian version link
> to it at the top.

Pick the row that describes you. Each page stands on its own.

## I am new here

| I want to… | Read |
|---|---|
| Understand Magister without reading code (slides, EN/IT) | [Presentation](https://viciuslio.github.io/Magister/) ([source](presentation/index.html)) |
| Learn the words: gate, station, Andon, audit chain… | [Glossary](glossary.md) · [Glossario](glossary.it.md) · [Concepts](concepts.md) |
| Install it and see a line run, offline, in five minutes | [README quick start](../README.md#quick-start-5-minutes-offline-no-api-key) · [Getting started](getting-started.md) |
| See which use cases exist today and which are simulated | [Use cases](use-cases.md) · [Italiano](use-cases.it.md) |
| Read the hard questions and honest answers | [FAQ and objections](faq.md) |
| Compare it with another agent tool | [Magister and Orca](comparisons/orca.md) · [Italiano](comparisons/orca.it.md) |

## I am running the demo

| I want to… | Read |
|---|---|
| Present Magister live: the data line on Windows, the SDLC line and traces in a Codespace | [Demo runbook](demo.md) · [Italiano](demo.it.md) |
| Follow a guided, visual demo inside the Control Room | coming in [PR #28](https://github.com/ViciusLio/Magister/pull/28) |
| Give validators and managers a web page with real people at the gates | [Control Room](control-room.md) |
| Show what a line costs and how much of its output people accepted | [FinOps](finops.md) · [Italiano](finops.it.md) |
| Run a demo on a real model with my own API key | [Real models](models.md) |

## I am writing a pack

| I want to… | Read |
|---|---|
| Understand the building blocks | [Concepts](concepts.md) · [Architecture](architecture.md) |
| Write a pack: line YAML, handlers, entry points, demo | [Packs](packs.md) |
| Copy from a working pack | [data](../packs/data/README.md) · [spec](../packs/spec/README.md) · [pm](../packs/pm/README.md) · [sdlc](../packs/sdlc/README.md) |
| Know which rules the engine enforces on my line | [Guarantees](guarantees.md) |
| Contribute back | [AGENTS.md](../AGENTS.md) · [CONTRIBUTING.md](../CONTRIBUTING.md) · [Architecture decisions](adr/) |

## I am operating it

| I want to… | Read |
|---|---|
| Host the Control Room behind a reverse proxy, with tokens and roles | [Control Room](control-room.md) |
| Configure model providers, keys, prices, caps and the spend ledger | [Real models](models.md) |
| Send traces and metrics to my monitoring | [Observability](observability.md) |
| Verify an audit trail and keep its head somewhere safe | [Audit trail](audit.md) |
| Read cost reports and recommendations | [FinOps](finops.md) |
| Know the platforms each part supports | [Getting started: supported platforms](getting-started.md#supported-platforms) |
| Cut a release | [Releasing](releasing.md) · [Changelog](../CHANGELOG.md) |
| Know what is missing before production | [Production readiness](production-readiness.md) · [Italiano](production-readiness.it.md), with the rules in [ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) (Proposed) |
| See which production service replaces each beta piece, and through which interface | [Target production architecture](architecture-production.md) · [Italiano](architecture-production.it.md) |

## I am reviewing security or compliance

| I want to… | Read |
|---|---|
| Know exactly what the engine enforces, and what it does not | [Guarantees](guarantees.md) |
| See trust boundaries and known limits | [Threat model](security/threat-model.md) |
| Check how the audit chain works and what it cannot detect | [Audit trail](audit.md) |
| See how features map to the EU AI Act (not legal advice; no legal review yet) | [AI Act](ai-act.md) |
| Read why each design decision was taken | [Architecture decisions](adr/) and the [evaluation of ADRs 0004-0007](adr/EVALUATION-2026-12-04.md) |
| Report a vulnerability | [SECURITY.md](../SECURITY.md) |

## Architecture decisions

ADRs live in [adr/](adr/). On `main` today: 0001 to 0011 and 0018. Their status is in each file
and summarised in the [roadmap](ROADMAP.md#decisions). ADRs 0012, 0013, 0014, 0015, 0017, 0019 and
0020 are in open pull requests and wait for the Architect's decision.

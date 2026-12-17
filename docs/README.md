# Magister documentation

Start here. Each page stands on its own; read in this order if you are new.

| I want to… | Read |
|---|---|
| See Magister explained for non-developers, in English or Italian | [Presentation](presentation/index.html) (on [GitHub Pages](https://viciuslio.github.io/Magister/) once published) |
| Understand what Magister is and the words it uses | [Concepts](concepts.md) |
| Install it and see a factory run in a minute | [Getting started](getting-started.md) |
| See how it is built and how a run flows | [Architecture](architecture.md) |
| Know exactly what the engine enforces (and what it does not) | [Guarantees](guarantees.md) |
| Check or understand the audit trail | [Audit trail](audit.md) |
| Send traces and metrics to my monitoring | [Observability](observability.md) |
| See how it maps to the EU AI Act | [AI Act](ai-act.md) |
| Use or write a domain pack | [Packs](packs.md) |
| Give validators and managers a web page | [Control Room](control-room.md) |
| Run a line on a real model with my own API key | [Real models](models.md) |
| See what my lines cost and how much of their output people accepted | [FinOps](finops.md) |
| See which use cases it covers today, in progress and planned | [Use cases](use-cases.md) · [Italiano](use-cases.it.md) |
| Present it live: Windows for the data line, a Codespace for the SDLC line and traces | [Demo runbook](demo.md) · [Italiano](demo.it.md) |
| Answer the hard questions from sceptics and lawyers | [FAQ and objections](faq.md) |
| Know where the project is going | [Roadmap](ROADMAP.md) |

For contributors and reviewers:

- [Architecture decisions](adr/): why things are the way they are (ADR 0001 to 0010; 0010 is
  Proposed, 0005 is Deferred), and the [evaluation of ADRs 0004-0007](adr/EVALUATION-2026-12-04.md).
- [Threat model](security/threat-model.md): trust boundaries and known limits. Read before production.
- [Production readiness](production-readiness.md) ([IT](production-readiness.it.md)): what the beta
  lacks for production, area by area, with acceptance criteria; the rules that keep that step
  cheap are in [ADR 0019](adr/0019-beta-to-production-compatibility-rules.md) (Proposed).
- [Target production architecture](architecture-production.md) ([IT](architecture-production.it.md)):
  the services production needs, the interface each one plugs into, and which interfaces are
  still missing.
- [AGENTS.md](../AGENTS.md): rules for every contributor, human or model.
- [Releasing](releasing.md): how a tag becomes a GitHub release and a PyPI upload, and the
  owner's one-time setup. What changed in each version: [CHANGELOG](../CHANGELOG.md).

> Status: beta (0.1.0b1). Docs describe what exists today; planned work is marked as such and
> lives in the [roadmap](ROADMAP.md).

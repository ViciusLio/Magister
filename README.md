# Magister

> **Agents run the line. Humans hold the cord.**

Magister is an open-source Python framework for running **factories of AI agents under human control**.
Agents produce; people stay in charge as **Architect** (designs the line), **Validator** (approves at gates)
and **Manager** (watches cost, stops the line).

🇮🇹 [Leggi in italiano](README.it.md)

> **Status: pre-alpha (0.0.x).** Not yet on PyPI; the [guarantees page](docs/guarantees.md) lists what is
> enforced today and what is not.

## What it is, in 30 seconds

You describe a production line as data: stations done by AI agents or deterministic tools, and **gates**
where a person decides. The engine enforces the rules; they are not prompts the model may ignore.

```
ingest ─ profile ─ [ GATE ] ─ propose rules ─ [ GATE ] ─ transform ─ reconcile ─ … ─ [ GATE ] ─ publish
  tool    agent      human       agent          human       tool       tool                human    tool
```

- **Gates are structural.** A station whose output a gate reviews cannot be read downstream until a human approves it, and no unreviewed AI output can reach a station that writes or sends.
- **Separation of duties.** The starter cannot approve; an editor cannot approve their own edit.
- **Andon.** Stop one run or all, by hand or automatically when the budget would be exceeded.
- **Tamper-evident audit.** A hash-chained record of every step, model call and decision, verifiable with a command.
- **Observable.** OpenTelemetry spans and metrics.
- **AI Act oriented.** Features map to oversight, record-keeping and transparency duties (a mapping, not a certification).
- **Modular.** A domain-agnostic engine plus installable packs (data today; commercial and HR planned).

## Try it

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
pip install -e . -e packs/data
magister demo data --persona rubberstamp   # a careless validator approves everything; wrong data is still blocked
```

No API keys, no cost: a simulated model and synthetic retail data. More in [Getting started](docs/getting-started.md).
To use a real model with your own API key (OpenAI, Anthropic, Gemini, Groq, OpenRouter, local Ollama and more), see [Real models](docs/models.md).

## Documentation map

| | |
|---|---|
| [Concepts](docs/concepts.md) | line, station, gate, artifact, Andon, roles, pack |
| [Architecture](docs/architecture.md) | layers, a run step by step, trust boundaries (diagrams) |
| [Getting started](docs/getting-started.md) | install, demo, audit check, commands |
| [Guarantees](docs/guarantees.md) | what the engine enforces, and what it does not |
| [Audit trail](docs/audit.md) | the hash chain, how to verify it, its limits |
| [Observability](docs/observability.md) | spans, metrics, OpenTelemetry setup |
| [AI Act](docs/ai-act.md) | mapping to articles, dates, GDPR Art. 22 |
| [Packs](docs/packs.md) | the data pack and how to write one |
| [Control Room](docs/control-room.md) | web page for validators and managers |
| [Real models](docs/models.md) | providers, API keys, prices, budgets, `magister models check` |
| [FAQ and objections](docs/faq.md) | hard questions, honest answers |
| [Roadmap](docs/ROADMAP.md) · [ADRs](docs/adr/) · [Threat model](docs/security/threat-model.md) | where it goes and why |

Full index: [docs/README.md](docs/README.md).

## Develop

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[server]" -e packs/data pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML
ruff check . && mypy && pytest
```

Contributor rules: [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE). The core and reference packs are open source; enterprise modules are distributed separately.

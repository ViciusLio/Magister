# Magister

> **Agents run the line. Humans hold the cord.**

Magister is an open-source framework for running **factories of AI agents under human control**.
Agents do the production work; people stay in charge as **Architect** (designs the line and the rules),
**Validator** (approves at gates) and **Manager** (monitors, stops and restarts).

🇮🇹 [Leggi in italiano](README.it.md)

> **Status: pre-alpha (0.0.x).** The foundations are in place; the engine is under active development.
> See the [roadmap](docs/ROADMAP.md).

## Why Magister

- **Human gates are structural.** An agent cannot skip an approval step.
- **Domain-agnostic engine.** Domains (data, commercial, HR) are installable *packs*.
- **Auditable.** Every artifact records who or what made it, with which inputs and model, and who approved it.
- **Observable.** OpenTelemetry traces, metrics and logs by default.
- **EU AI Act by design.** Human oversight, record-keeping and transparency are built into the engine.
- **Open standards.** MCP for tools, OpenTelemetry for telemetry, OpenAPI for the API, and model-agnostic LLM adapters.

## Install

```bash
pip install magister
```

## Demo

See a whole factory run in a minute, offline, with no API keys: a simulated model, simulated
validators and synthetic retail sales data with a planted error.

```bash
pip install -e . -e packs/data
magister demo data                       # careful validator: the rules gate catches the error
magister demo data --persona hasty       # the inspector flags it, publication is stopped
magister demo data --persona absent      # nobody decides: the run waits at the gate
magister demo data --persona rubberstamp # approves everything: a deterministic check still blocks it
magister demo data --chaos               # cost spike: automatic Andon, manager releases it
```

Each run prints a live timeline, writes a self-contained HTML report and an audit database you
can check with `magister audit verify --db <folder>/audit.db`. The story is told in
[packs/data/README.md](packs/data/README.md).

## Control Room

A web page where the people work, from a phone too: validators decide gates (seeing exactly
what they approve, with its hash), managers watch cost and pull or release the Andon,
architects see the lines. English and Italian, light and dark.

```bash
pip install -e ".[server]" -e packs/data
magister serve --hash-token            # prints a new token and its SHA-256 for the config
magister serve --config server.yaml    # http://127.0.0.1:8000
```

Live run state is kept in memory in this version (a restart loses runs in progress; the audit
trail stays). Setup, roles, screens and the security model: [docs/control-room.md](docs/control-room.md).

## Develop

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python -m venv .venv && source .venv/bin/activate
pip install -e . pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML
ruff check . && mypy && pytest
```

## Project docs

- [AGENTS.md](AGENTS.md): rules for every contributor, human or model
- [Roadmap](docs/ROADMAP.md)
- [Architecture decisions](docs/adr/)
- [Control Room](docs/control-room.md)
- [Threat model](docs/security/threat-model.md)

## Licence

Apache-2.0. See [LICENSE](LICENSE). The core and reference packs are open source; enterprise modules are distributed separately.

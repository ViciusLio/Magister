# ADR 0001 — Foundations

- Status: Accepted
- Date: 2026-12-03

## Context
Magister must be a production-ready, installable framework for human-supervised
agent factories, reusable across domains and compliant with the EU AI Act.

## Decisions
1. **Own lightweight engine** built on open standards (MCP, OpenTelemetry,
   OpenAPI) rather than wrapping LangGraph or Temporal. Adapters may integrate
   with them later without coupling the core.
2. **Model-agnostic**: LLM access through adapters (Claude, OpenAI, local models).
3. **Python** for the engine, distributed via `pip install magister`.
4. **Domain-agnostic core; domains as packs** (data, commercial, HR).
5. **Open-core, Apache-2.0**: core and reference packs open; enterprise modules separate.
6. **Docs in English**, with an Italian README.
7. **Human gates are structural** and every artifact carries an audit record.

## Consequences
- More initial work than adopting an existing orchestrator, in exchange for
  control over gates, audit and compliance.
- Packs must remain independent from each other and from enterprise modules.

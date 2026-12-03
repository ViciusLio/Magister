# Roadmap

Status legend: [ ] todo · [~] in progress · [x] done

## Design (pending Architect approval)
- [~] ADR 0002 engine, gates, audit, telemetry
- [~] ADR 0003 simulator and reference use case

## Phase 0 — Foundations
- [x] Repo governance: AGENTS.md, CLAUDE.md, ADR 0001
- [x] Licence (Apache-2.0), NOTICE, CONTRIBUTING, SECURITY, CODE_OF_CONDUCT
- [x] `pyproject.toml`, `src/` layout, lint/type/test tooling, CI
- [x] README (EN) and README.it.md

## Phase 1 — Engine + Data line
- [ ] Line definition schema (YAML) and validation
- [ ] Engine: stations, agents, tools, state, retries, cost limits
- [ ] Human gates (approve / reject with notes / edit) with Architect, Validator, Manager roles
- [ ] Audit log (append-only, tamper-evident) and provenance per artifact
- [ ] OpenTelemetry traces, metrics, logs
- [ ] LLM adapters: Claude, OpenAI, local; MCP tool support
- [ ] Data pack: ingest, profile, transform, test, catalogue
- [ ] Simulator: simulated LLM, personas, chaos injections, dry-run (ADR 0003)
- [ ] Reference use case: retail sales Data Factory, `magister demo data`
- [ ] HTML run report and OTel docker-compose demo

## Phase 2 — More packs
- [ ] Commercial pack: request → quote → margin check → contract draft
- [ ] HR pack: job brief → screening → shortlist → interview kit (propose-only, human decides)
- [ ] `docs/ai-act/` mapping per pack, flagged for legal review

## Phase 3 — Control Room and hardening
- [ ] Control Room dashboard: approvals queue, cost, quality, incidents
- [ ] OpenAPI service, authentication, multi-tenant considerations
- [ ] Helm chart, release automation, PyPI publishing

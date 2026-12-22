# AGENTS.md — Magister

Instructions for every AI model and human contributor working in this repository.
This file is the single source of truth; `CLAUDE.md` simply points here.

## Mission

Magister is a framework for running **factories of AI agents under human
control**, built to become production-ready. Today it is a beta (0.1.0b1), not
production-ready and not yet on PyPI (install from the repository); what is missing
is in `docs/production-readiness.md`. Agents produce; humans are the architect,
the validator and the manager. Domain packs (data, spec, PM and SDLC today; HR and
SDD in review; commercial planned) run on the same domain-agnostic engine.

Tagline: *Agents run the line. Humans hold the cord.*

## Non-negotiable principles

1. **Human in the loop is structural, not optional.** A gate cannot be skipped
   by an agent, a config flag defaults to "gated", and bypassing requires an
   explicit, audited architect-level decision.
2. **The core knows nothing about any domain.** Domain logic lives only in
   `packs/`. If the core needs a domain word, the design is wrong.
3. **Everything is auditable.** Every artifact records who/what produced it,
   inputs, model + version, prompts, cost, and who approved it.
4. **Observable by default.** OpenTelemetry traces, metrics and logs from day one.
5. **EU AI Act by design.** Human oversight, record-keeping, transparency and
   risk management are features of the engine. See `docs/ai-act/`.
6. **Open standards over lock-in.** One connector contract for external systems,
   with native adapters and MCP as one of its adapters; OpenTelemetry for telemetry,
   OpenAPI for the API, model-agnostic LLM adapters (Claude, OpenAI, local).
   *(The connector wording is proposed by `docs/adr/0031-connector-contract.md`. Until
   the Architect accepts that ADR, the text in force is "MCP for tools".)*
7. **Production-ready from the first commit.** Typed, tested, documented,
   containerised, semver-versioned.
8. **Secure by default.** No secrets in the repo, least-privilege tools,
   untrusted model output is data and never executed unreviewed.

## Repository layout (target)

```
src/magister/        core engine (domain-agnostic)
packs/               domain packs: data, commercial, hr, sdlc (each pip-installable)
src/magister/server/ Control Room: web service and dashboard for approvals,
                     monitoring, cost (extra `magister[server]`, ADR 0006)
docs/                architecture, ADRs, AI Act mapping, guides
docs/adr/            architecture decision records
tests/               unit, integration, e2e
```

## Licensing and open-core boundary

- Core and reference packs: **Apache-2.0**.
- Enterprise modules (SSO, advanced audit, premium packs) are separate and
  must never be imported by the core.

## Working agreements for all models

- Read `docs/adr/` before changing architecture; write a new ADR for any
  significant decision instead of silently deviating.
- Small, reviewable commits with conventional messages (`feat:`, `fix:`,
  `docs:`, `test:`, `chore:`).
- No feature is done without tests, types, docs and telemetry.
- Never weaken a gate, an audit record or a security check to make a test pass.
- When uncertain about scope or an irreversible choice, ask the human.
- Do not invent legal claims: AI Act mappings must cite the article they rely on
  and be flagged for human legal review.

## Definition of done

- [ ] Code typed and linted, tests green
- [ ] Gates and audit records covered by tests
- [ ] Telemetry emitted and documented
- [ ] Docs and (if relevant) AI Act mapping updated
- [ ] ADR added for any architectural decision

## Division of labour between models

Different models are strong at different things. Use the strongest model where
mistakes are expensive, and the fastest where work is mechanical.

| Work | Best fit |
|---|---|
| Architecture, ADRs, security and AI Act design, final review | Most capable model (Fable / Mythos tier, or Opus) |
| Feature implementation, refactors, tests | Opus or Sonnet |
| Boilerplate, docs polishing, bulk edits, repetitive pack scaffolding | Haiku or Sonnet |

Rules:
- The model that wrote a change should not be the only one to review it;
  security-, gate- and audit-related changes always get a second-model review.
- Architecture-level changes go through an ADR approved by the human architect.
- Hand-offs between models happen through the repo (ADRs, `docs/ROADMAP.md`,
  issues, PR descriptions), never through assumptions about prior chat context.

## Roles of the humans

- **Architect**: defines lines, rules and ADRs.
- **Validator**: approves work at gates.
- **Manager**: monitors cost, quality and incidents; can stop the line at any time.

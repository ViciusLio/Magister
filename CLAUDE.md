# CLAUDE.md

Follow everything in [AGENTS.md](AGENTS.md). It is the single source of truth for
this repository.

Claude-specific notes:
- Use plan mode for any change touching gates, audit records, or the AI Act mapping.
- Prefer the most capable available model for architecture and review, and
  faster models for mechanical work, as described in AGENTS.md.
- Keep sessions resumable: record decisions in `docs/adr/` and progress in
  `docs/ROADMAP.md` before ending a session.

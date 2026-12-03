# Contributing to Magister

Thanks for helping. Read [AGENTS.md](AGENTS.md) first: it applies to humans and AI models alike.

1. Open an issue before large changes; add an ADR in `docs/adr/` for architectural ones.
2. Branch from `main`, keep commits small, use conventional messages (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
3. Before opening a PR run: `ruff check . && ruff format --check . && mypy && pytest`.
4. Anything touching gates, audit records or security needs tests and a second reviewer.
5. By contributing you agree your work is licensed under Apache-2.0.

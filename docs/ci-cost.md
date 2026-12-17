# CI cost

How the workflows keep the cost of a push low without checking less. Numbers are in the pull
request that introduced this page.

| Measure | Where | Why it loses no coverage |
|---|---|---|
| `concurrency` per pull request, `cancel-in-progress` for pull requests only | every workflow | A newer push to the same pull request supersedes the old one. Main and tags are keyed on the commit and never cancelled. |
| A `changes` job classifies the files (`.github/scripts/ci_scope.py`) | `ci.yml` | A change that only touches `docs/**` (except `docs/presentation/**`, which a test reads) or root Markdown runs the `changes` job and nothing else; the Docs links workflow still checks the links. A README that ends up in a distribution runs the `build` job (`twine check --strict`). Any other file, including Markdown inside `packs/` or `src/`, runs everything. The other jobs are skipped with `if:`, so a skipped job reads as passed if it is ever made a required check. |
| `paths:` on the pack workflows | `spec-pack.yml`, `pm-pack.yml` | They run when the pack, the core (`src/**`, `pyproject.toml`) or the workflow changes. None of them is a required check today (no branch protection; the ruleset is disabled). If one is made required, give it the `changes` pattern of `ci.yml` instead. |
| Lowest and highest Python on pull requests | `ci.yml` `test`, `spec-pack.yml` | Main, the nightly run (03:17 and 03:37 UTC) and a manual run use 3.10-3.13. A bug that hits only 3.11 or 3.12 is caught after the merge, not before; the bounds catch removed and added standard-library behaviour. `live`, `server` and `pm` already ran only the bounds. The Windows runs are unchanged. |
| pip cache | `.github/actions/setup-python-cached` | Keyed on every `pyproject.toml` (core and packs), so a new pack needs no edit. |
| Docker, Codespace and devcontainer jobs only on image inputs | `ci.yml` | They run when `src/`, `packs/` (except `packs/*/tests/`), `deploy/`, `.devcontainer/`, `pyproject.toml`, `.dockerignore`, README, LICENSE, NOTICE or a workflow/action file change, and always on main and nightly. A tests-only change cannot alter the images. |
| Playwright browser cache | `ci.yml` `server` | Keyed on the installed Playwright version. The system libraries are still installed each run (apt packages). |

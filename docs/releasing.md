# Releasing

> **Status: ready, not published.** On 2026-12-17 the owner decided that Magister is not going
> on PyPI for now; it may be published later. Until then, install from the repository
> (`git clone`, then `pip install -e .` and the packs in `packs/*`), or open it in a Codespace or
> the devcontainer. The release workflow and this page stay, so that publishing is one tag away
> when the owner decides; do not push a `v*` tag before that decision.

Magister ships its distributions together, all with the same version: `magister` (the core)
and one distribution per reference pack under `packs/` (`magister-data`, `magister-spec`,
`magister-pm`, `magister-sdlc`, `magister-sdd`, `magister-hr`, and every pack added later). A release starts when someone pushes a tag
`v<version>`. The workflow [`.github/workflows/release.yml`](../.github/workflows/release.yml)
then does the rest. No PyPI token or other secret is stored in the repository or in GitHub:
uploads use [Trusted Publishing](https://docs.pypi.org/trusted-publishers/), where PyPI trusts
a short-lived OIDC identity that GitHub issues to that workflow and environment, and nothing
else.

## What the workflow does

| Job | What | Gate |
|---|---|---|
| `build` | Builds an sdist and a wheel for the core and for every `packs/*/pyproject.toml` ([`build-all.sh`](../.github/scripts/build-all.sh)). [`check_dists.py`](../.github/scripts/check_dists.py) then reads the wheels' metadata and checks five things: each project has exactly one wheel and one sdist; each pack is named `magister-<name>`; all of them carry the tag's version in canonical PEP 440 form; a requirement on another distribution of the release admits this version and excludes the next minor; every git-tracked file under a project's `src/` is inside its wheel. Also checks that `CHANGELOG.md` has a section for the version, and runs `twine check --strict`. Finally it installs all the wheels in a fresh venv outside the checkout, loads every `magister.demos` and `magister.lines` entry point, and runs `magister demo data`, `magister audit verify --require-sealed` and `magister demo sdlc` | none |
| `github-release` | Creates the GitHub release for the tag (marked as a pre-release for `a`/`b`/`rc` versions), with that version's changelog section as notes and every built file attached. If the release already exists, it uploads the files to it | `contents: write` for this job only |
| `publish-testpypi` | Uploads to TestPyPI | environment `testpypi` |
| `verify-testpypi` | Downloads each of our wheels from TestPyPI (`--no-deps`), checks that they are byte-identical to the built ones, then runs the same wheel smoke test on them, taking dependencies from PyPI only, so a look-alike package on TestPyPI is never used | none |
| `publish-pypi` | Uploads the same files to PyPI | environment `pypi`, **which needs a person to approve it** |

PyPI only receives files that were built once, checked and smoke-tested, after TestPyPI has
been shown to serve exactly the same files. The CI `build` job runs the same build, checks and
smoke test on every pull request. The action also publishes [PEP 740](https://peps.python.org/pep-0740/) attestations,
so anyone can check that a file on PyPI was built by this workflow.

## One-time setup (owner)

Do this once, before the first tag. Every step is in a web UI; nothing goes into the repository.

### 1. PyPI and TestPyPI: pending trusted publishers

The projects do not exist yet, so register a *pending* publisher for each of them. The first
successful upload creates the project. A pending publisher does **not** reserve the name: until
that first upload, someone else can still register it.

On **PyPI** (<https://pypi.org/manage/account/publishing/>, account with 2FA), add a pending
GitHub publisher for every distribution in the release. Today those are these seven (for a new
pack, see [Adding a pack](#adding-a-pack)). A name missing here is refused at upload, possibly after the
others are already up:

| PyPI project name | Owner | Repository | Workflow | Environment |
|---|---|---|---|---|
| `magister` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-data` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-spec` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-pm` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-sdlc` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-sdd` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-hr` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |

On **TestPyPI** (<https://test.pypi.org/manage/account/publishing/>, a separate account), add
the same ones, with the environment set to **`testpypi`**.

The environment name is part of the trust: an upload from any other job or workflow in the
repository is refused.

### 2. GitHub: the two environments

In *Settings → Environments* of `ViciusLio/Magister`:

- **`testpypi`**: under *Deployment branches and tags*, choose *Selected branches and tags* and
  add the tag rule `v*`.
- **`pypi`**: the same tag rule `v*`, and also:
  - *Required reviewers*: the people who may release (at least the owner).
  - Leave *Allow administrators to bypass* off.
  - With two or more maintainers, turn on *Prevent self-review*, so the person who pushed the
    tag cannot also approve the upload. With a single maintainer this cannot work, and the
    approval is a pause to check TestPyPI first.

### 3. GitHub: who may create release tags

In *Settings → Rules → Rulesets*, add a tag ruleset for `v*` that restricts creation, update
and deletion to the maintainers. Otherwise anyone with write access could start a release. They
still could not publish to PyPI without the `pypi` approval, but they could create a GitHub
release.

### 4. Check

The first tag is the test. Before pushing it, check that `CHANGELOG.md` has the section and that
the CI `build` job is green on `main`. The release runs the same checks and refuses otherwise.

## Cutting a release

1. Set the same version in the core and in every pack. Each has one source of truth: for the
   core, `data` and `sdlc` it is `__version__` in the package's `__init__.py`, which
   `pyproject.toml` reads; a pack may instead write `version` in its `pyproject.toml`. If the
   core's minor version changes, also move every pack's `magister>=X,<Y` range. `check_dists.py`
   names anything you missed.
2. In `CHANGELOG.md`, move the *Unreleased* entries under `## [<version>] - <date>` and update
   the links at the bottom.
3. Merge that through a pull request with green CI. The CI `build` job builds the same files
   and runs the same checks and wheel smoke test as the release.
4. Tag the merge commit on `main` and push the tag:

   ```bash
   git tag -a v0.1.0b1 -m "Magister 0.1.0b1"   # -s to sign it
   git push origin v0.1.0b1
   ```

5. Wait for `verify-testpypi`. Check <https://test.pypi.org/project/magister/> if you like,
   then approve the `pypi` deployment in the workflow run.
6. Check: `pip install magister==0.1.0b1 magister-data==0.1.0b1` in a fresh venv, then run
   `magister demo data`. pip installs a pre-release only when you name it, or with `--pre`.

## Adding a pack

A new folder `packs/<name>/` with a `pyproject.toml` joins the release automatically. The
workflows list no packs: `build-all.sh` builds every `packs/*/pyproject.toml`, `check_dists.py`
checks every one, the smoke test installs every wheel and loads every entry point, and the
upload jobs publish whatever was built. The pack must meet these rules, which CI enforces on
the pull request that adds it:

- **Distribution name `magister-<name>`**, with the same version as the core.
- **A bounded core range**: `magister>=<this version>,<<next minor>` (today
  `magister>=0.1.0b1,<0.2`), and the same kind of range on any other pack it builds on.
- **Package data under `src/<package>/` and tracked in git**: every tracked file there must be
  in the wheel. Prefer an explicit sdist `include` list (as `data` and `sdlc` do), so untracked
  files in the folder never reach the sdist.

One step is not automatic: **before the next tag, the owner adds the new name as a pending
trusted publisher on PyPI and on TestPyPI** (step 1 above, same values). If one is missing, the
upload of that project is refused, and the other projects of the same release may already be
up. The fix is to add the publisher and re-run the failed job. If the new pack must not ship in
the next release, keep it out of `packs/` until it should.

## When something fails

- **Before `publish-pypi`**: fix the cause on `main`, delete the tag (locally and on GitHub) and
  the GitHub release if one was made, then tag again. TestPyPI keeps the files it already has
  (`skip-existing` lets the re-run carry on). If the fix changed the files, bump to the next
  version, because TestPyPI will not accept new files under the same name.
- **After `publish-pypi`**: PyPI never accepts the same file name twice, even after a delete.
  Yank the broken version on PyPI (the files stay downloadable for pinned installs) and release
  the next one (`0.1.0b2`).
- **A job failed for a transient reason** (network, index lag): *Re-run failed jobs*. The upload
  jobs are safe to re-run: TestPyPI skips files it has, and the PyPI job runs only after
  approval.

## Distribution names

On 2026-12-17, `https://pypi.org/pypi/<name>/json` and the same URL on TestPyPI returned 404
for `magister`, `magister-data`, `magister-spec`, `magister-pm` and `magister-sdlc`, so they were not registered (a control
request for an existing project returned 200). PyPI can still refuse a free name when it
registers it, for example if the name is too close to an existing project. The first upload
settles it. If PyPI refuses `magister`, the release stops at `publish-testpypi` or
`publish-pypi`, nothing is published under another name, and the Architect chooses the
fallback.

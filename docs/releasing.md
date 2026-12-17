# Releasing

Magister ships three distributions together, all with the same version: `magister` (the core),
`magister-data` and `magister-sdlc` (the packs). A release starts when someone pushes a tag
`v<version>`. The workflow [`.github/workflows/release.yml`](../.github/workflows/release.yml)
then does the rest. No PyPI token or other secret is stored in the repository or in GitHub:
uploads use [Trusted Publishing](https://docs.pypi.org/trusted-publishers/), where PyPI trusts
a short-lived OIDC identity that GitHub issues to that workflow and environment, and nothing
else.

## What the workflow does

| Job | What | Gate |
|---|---|---|
| `build` | Checks that the tag, the core and both packs carry the same canonical PEP 440 version and that `CHANGELOG.md` has a section for it. Builds the 3 sdists and 3 wheels and runs `twine check --strict`. Installs the wheels in a fresh venv outside the checkout and runs `magister demo data`, `magister audit verify --require-sealed` and `magister demo sdlc` from them | none |
| `github-release` | Creates the GitHub release for the tag (marked as a pre-release for `a`/`b`/`rc` versions), with that version's changelog section as notes and the 6 files attached. If the release already exists, it uploads the files to it | `contents: write` for this job only |
| `publish-testpypi` | Uploads to TestPyPI | environment `testpypi` |
| `verify-testpypi` | Installs the three packages from TestPyPI (dependencies from PyPI only, so a look-alike package on TestPyPI is never used) and runs the data demo | none |
| `publish-pypi` | Uploads the same files to PyPI | environment `pypi`, **which needs a person to approve it** |

PyPI only receives files that were built once, checked, smoke-tested and installed from
TestPyPI. The action also publishes [PEP 740](https://peps.python.org/pep-0740/) attestations,
so anyone can check that a file on PyPI was built by this workflow.

## One-time setup (owner)

Do this once, before the first tag. Every step is in a web UI; nothing goes into the repository.

### 1. PyPI and TestPyPI: pending trusted publishers

The projects do not exist yet, so register a *pending* publisher for each of them. The first
successful upload creates the project. A pending publisher does **not** reserve the name: until
that first upload, someone else can still register it.

On **PyPI** (<https://pypi.org/manage/account/publishing/>, account with 2FA), add three
pending GitHub publishers with these values:

| PyPI project name | Owner | Repository | Workflow | Environment |
|---|---|---|---|---|
| `magister` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-data` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |
| `magister-sdlc` | `ViciusLio` | `Magister` | `release.yml` | `pypi` |

On **TestPyPI** (<https://test.pypi.org/manage/account/publishing/>, a separate account), add
the same three, with the environment set to **`testpypi`**.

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

The first tag is the test. Before pushing it, check that `CHANGELOG.md` has the section and the
three `__version__` strings agree (the `build` job refuses otherwise).

## Cutting a release

1. Set the version in the three places that hold it (each package has one source of truth;
   `pyproject.toml` reads it):
   - `src/magister/__init__.py`
   - `packs/data/src/magister_data/__init__.py`
   - `packs/sdlc/src/magister_sdlc/__init__.py`

   If the core's minor version changes, also move the packs' `magister>=X,<Y` range in
   `packs/*/pyproject.toml`.
2. In `CHANGELOG.md`, move the *Unreleased* entries under `## [<version>] - <date>` and update
   the links at the bottom.
3. Merge that through a pull request with green CI. The CI `build` job builds the same 6 files
   and runs the same wheel smoke test as the release.
4. Tag the merge commit on `main` and push the tag:

   ```bash
   git tag -a v0.1.0b1 -m "Magister 0.1.0b1"   # -s to sign it
   git push origin v0.1.0b1
   ```

5. Wait for `verify-testpypi`. Check <https://test.pypi.org/project/magister/> if you like,
   then approve the `pypi` deployment in the workflow run.
6. Check: `pip install magister==0.1.0b1 magister-data==0.1.0b1` in a fresh venv, then run
   `magister demo data`. pip installs a pre-release only when you name it, or with `--pre`.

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
for `magister`, `magister-data` and `magister-sdlc`, so they were not registered (a control
request for an existing project returned 200). PyPI can still refuse a free name when it
registers it, for example if the name is too close to an existing project. The first upload
settles it. If PyPI refuses `magister`, the release stops at `publish-testpypi` or
`publish-pypi`, nothing is published under another name, and the Architect chooses the
fallback.

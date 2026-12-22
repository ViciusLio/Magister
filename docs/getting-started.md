# Getting started

Magister needs Python 3.10 or later. Version 0.1.0b1 (beta, not production-ready) is not
published on PyPI: install it from the repository, as below, or open the repository in a GitHub
Codespace or its devcontainer (`.devcontainer/`). Unfamiliar words are in the
[Glossary](glossary.md).

## Supported platforms

| Platform | Status |
|---|---|
| Linux | Supported: everything, including the SDLC and SDD packs' checks and spend-ledger crash recovery. CI runs on Linux. |
| macOS | Everything except the SDLC and SDD packs' checks, which refuse to run (see below). CI runs the colleagues' local path on macOS. |
| Windows | The core and the data, spec and PM packs, including their demos. The SDLC pack's acceptance checks and the spend ledger's crash recovery are **not available**. |

On Windows, use WSL, Docker or a GitHub Codespace for anything beyond that. What is missing, and
what happens instead:

- **SDLC checks.** The checks run model-written code in a child process confined with process
  groups and rlimits. That confinement is proven on Linux only: on macOS its limits did not hold
  when tried in CI. On any host other than Linux the runner refuses with
  `check runs need a Linux host`; it never runs the code unconfined. So the SDLC and SDD lines
  fail at their check station on Windows and macOS, by design.
- **Ledger crash recovery.** Recovering the reservations of a crashed process needs POSIX
  advisory locks (`fcntl`). Without them nothing is recovered, and a reservation left open by a
  crash keeps counting against the provider's cap: the ledger may over-count, never under-count.
- **Tests.** On Windows the test suites skip, with a stated reason, what needs POSIX (SDLC line
  tests, ledger recovery, file permissions and ownership, FIFOs) and, in the data pack, the
  tests that create symbolic links when the account lacks that privilege (Windows needs
  Developer Mode or an elevated shell). Skips state their reason; no refusal, gate or
  security check is relaxed on any platform.

## 1. Install

Linux and macOS:

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e . -e packs/data          # engine + the data pack
```

Windows (PowerShell). If your execution policy blocks `.venv\Scripts\Activate.ps1`, call the
programs in `.venv\Scripts\` directly, as here:

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e . -e packs/data
.venv\Scripts\magister demo data
```

The other packs install the same way: add `-e packs/spec`, `-e packs/pm` or `-e packs/sdlc`.
Add the web service (and the readers for uploaded xlsx, docx and pdf, the `documents` extra) with `pip install -e ".[server,documents]"` and real models with
`pip install -e ".[live]"`.

## 2. Watch a factory run (about a minute, offline)

The demo uses a simulated model and simulated validators on synthetic retail sales data with a
planted error. No API keys, no cost.

```bash
magister demo data                        # careful validator: the rules gate catches the error
magister demo data --persona hasty        # the inspector flags it, publication is stopped
magister demo data --persona absent       # nobody decides: the run waits at the gate
magister demo data --persona rubberstamp  # approves everything: a deterministic check still blocks it
magister demo data --chaos                # cost spike: automatic Andon, manager releases it
magister demo data --live --provider groq # a real model with your own key: see docs/models.md
```

Each run prints a timeline and writes a self-contained `report.html` and an `audit.db` into a
new temporary folder; pass `--out FOLDER` to choose it. The exit code is 0 when the run ends the
way the persona's story expects (for `rubberstamp`, that means `failed`), 1 if it does not, and
2 if the audit chain fails verification.

### The other demos

Every pack ships a demo. `magister demo` with no name lists the installed ones.

```bash
magister demo spec                          # change request to approved specification (packs/spec)
magister demo spec --persona rubberstamp    # approves everything; publish refuses (exit 1)
magister demo spec --sample CRM-58          # the same story in Italian
magister demo pm                            # weekly project status and RAID log (packs/pm)
magister demo pm --persona rubberstamp      # approves everything; grounding_check stops the line
magister demo sdlc                          # change request to pull request (packs/sdlc; Linux)
```

On Windows and macOS, `magister demo sdlc` stops at `sandbox_test` with `check runs need a Linux host`, by
design (see above). The pack READMEs explain each story:
[data](../packs/data/README.md), [spec](../packs/spec/README.md), [pm](../packs/pm/README.md),
[sdlc](../packs/sdlc/README.md).

## 3. Verify the audit trail

```bash
magister audit verify --db <demo folder>/audit.db
```

Add `--key-file` for HMAC-signed logs, `--run` for one run, `--require-sealed` to refuse runs
that were not closed. See [Audit trail](audit.md).

## 4. Give people a web page

```bash
pip install -e ".[server,documents]"
magister serve --hash-token          # prints a new token and its SHA-256 for the config
magister serve --config server.yaml  # http://127.0.0.1:8000
```

See [Control Room](control-room.md) for roles, screens and the security model. `--hash-token` makes a new token when run in a terminal, or hashes a token read from standard
input. On Windows PowerShell 5.1, do not pipe a token into it: the pipe can add an invisible
byte-order mark, and the digest no longer matches the token. Run it without a pipe and copy the
`token_sha256` line it prints.

## 5. See what the runs cost

```bash
magister costs report --db <demo folder>/audit.db       # spend, usage, rework per station
magister costs recommend --db <demo folder>/audit.db    # explained advice; nothing is applied
```

`--db` can be repeated to read several runs. See [FinOps](finops.md).

## 6. Command reference

| Command | Purpose |
|---|---|
| `magister version` | print the version |
| `magister demo [name]` | run a demo shipped by an installed pack (no name: list them): `data`, `spec`, `pm`, `sdlc` |
| `magister audit verify` | verify the hash chain of one or all runs |
| `magister costs report` / `magister costs recommend` | cost, usage and outcomes from verified audit chains; explained advice ([FinOps](finops.md)) |
| `magister vitals` | how the runs of a line end, what is open, gate waits and stops, from verified audit chains ([Vital signs](vitals.md)) |
| `magister models list` / `magister models check` | configured providers and whether a key is present; one tiny real call per provider ([Real models](models.md)) |
| `magister serve` | start the Control Room (needs the `server` extra) |

Every command has `--help`.

## 7. Use the engine from Python

The public API is in `magister`: `Engine`, `LineDef`, `load_line`, `Principal`, `Role`,
`Decision`, `SimulatedLLM`, `AuditLog`, `verify_records` and the error types. The data pack
(`packs/data/src/magister_data`) is the worked example: read its `retail_sales.line.yaml` and
`handlers.py` first.

Next: [Concepts](concepts.md) · [Packs](packs.md)

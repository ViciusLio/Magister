# Getting started

Magister needs Python 3.10 or later. It is not yet published on PyPI, so install from the
repository.

## Supported platforms

| Platform | Status |
|---|---|
| Linux, macOS | Supported: everything, including the SDLC pack and spend-ledger crash recovery. CI runs on Linux. |
| Windows | For development of the core and the data pack only. The SDLC pack's acceptance checks and the spend ledger's crash recovery are **not available**. |

On Windows, use WSL, Docker or a GitHub Codespace for anything beyond that. What is missing, and
what happens instead:

- **SDLC checks.** The checks run model-written code in a child process confined with process
  groups and rlimits, which only POSIX has. On any other host the runner refuses with
  `check runs need a POSIX host`; it never runs the code unconfined. So the SDLC line fails at
  `sandbox_test` on Windows, by design.
- **Ledger crash recovery.** Recovering the reservations of a crashed process needs POSIX
  advisory locks (`fcntl`). Without them nothing is recovered, and a reservation left open by a
  crash keeps counting against the provider's cap: the ledger may over-count, never under-count.
- **Tests.** On Windows the test suites skip, with a stated reason, what needs POSIX (SDLC line
  tests, ledger recovery, file permissions and ownership, FIFOs) and, in the data pack, the
  tests that create symbolic links when the account lacks that privilege (Windows needs
  Developer Mode or an elevated shell). Skips state their reason; no refusal, gate or
  security check is relaxed on any platform.

## 1. Install

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python -m venv .venv && source .venv/bin/activate
pip install -e . -e packs/data          # engine + the data pack
```

Add the web service with `pip install -e ".[server]"`.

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

Each run prints a timeline and writes a self-contained `report.html` and an `audit.db`.

## 3. Verify the audit trail

```bash
magister audit verify --db <demo folder>/audit.db
```

Add `--key-file` for HMAC-signed logs, `--run` for one run, `--require-sealed` to refuse runs
that were not closed. See [Audit trail](audit.md).

## 4. Give people a web page

```bash
pip install -e ".[server]"
magister serve --hash-token          # prints a new token and its SHA-256 for the config
magister serve --config server.yaml  # http://127.0.0.1:8000
```

See [Control Room](control-room.md) for roles, screens and the security model.

## 5. Command reference

| Command | Purpose |
|---|---|
| `magister version` | print the version |
| `magister demo [name]` | run a demo shipped by an installed pack (no name: list them) |
| `magister audit verify` | verify the hash chain of one or all runs |
| `magister serve` | start the Control Room (needs the `server` extra) |

## 6. Use the engine from Python

The public API is in `magister`: `Engine`, `LineDef`, `load_line`, `Principal`, `Role`,
`Decision`, `SimulatedLLM`, `AuditLog`, `verify_records` and the error types. The data pack
(`packs/data/src/magister_data`) is the worked example: read its `retail_sales.line.yaml` and
`handlers.py` first.

Next: [Concepts](concepts.md) · [Packs](packs.md)

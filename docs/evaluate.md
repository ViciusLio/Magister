# Guide for evaluators

*Italiano: [Guida per chi valuta](evaluate.it.md).*

You have been asked to try Magister and say whether it is useful. This page gets you from
nothing to an informed opinion in about 30 minutes, offline, with no API key, and ends with the
questions we would like you to answer.

## What Magister is, in five lines

1. A Python framework that runs AI agents as a **production line**: each step is a station.
2. At **gates**, the line stops and a person approves, rejects with a note, or edits.
3. The person who starts a run cannot approve it (**separation of duties**), and a manager can stop
   one run or every line at once (the **Andon**).
4. Every step, model call and decision goes into an **audit chain** that one command verifies.
5. It is a **beta** (0.1.0b1): good enough to judge the idea, not to run real work.

Words you do not know are in the [glossary](glossary.md).

### What an agent is here, and what it is not

In Magister an **agent** is one station of a line with its own job: a role in one sentence, a
fixed contract for what it reads and what it must hand over (checked against a schema), a model
chosen per station (a tier such as `small`, or the line's default) and a cap on the length of
its answer; what it spends counts against the run's one budget. It works under the gates and every call it makes goes into the audit chain. It is
**not** an autonomous loop that picks its own tools, runs code or acts in the world on its own:
an agent writes a draft, plain code checks and writes, and people decide. Inside one run the
stations work one after another; several runs can work at the same time. The Control Room's
**Factory floor** (on each run page) and **At work now** (on the Runs page) show exactly this.

## The fastest way to try it

Magister is not published on PyPI: you install it from this repository. You need Python 3.10 or
later and git. Pick one of the three paths below; all of them end with the guided demo.

**Windows (PowerShell)**

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/hr
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
.venv\Scripts\python deploy\magister_demo.py config
.venv\Scripts\python deploy\magister_demo.py tokens
.venv\Scripts\magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

**Linux and macOS**

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[server,documents]" -e packs/data -e packs/spec -e packs/pm -e packs/hr -e packs/sdlc -e packs/sdd
export MAGISTER_DEMO_DATA="$PWD/demo-data"
python deploy/magister_demo.py config
python deploy/magister_demo.py tokens
magister serve --demo --demo-tokens demo-data/identities/tokens.json --config demo-data/config/server.yaml --db demo-data/magister.db
```

**GitHub Codespace.** On the repository page: **Code → Codespaces → Create codespace on main**.
The container installs the core with the data and SDLC packs (about 3 minutes); in its terminal,
add the others with `pip install -e packs/spec -e packs/pm -e packs/hr -e packs/sdd`, then run
the Linux commands from `export MAGISTER_DEMO_DATA=...` on. The Control Room accepts only a
`localhost` address, so open the Codespace in **VS Code desktop** to reach port 8000; the
browser-only Codespace cannot show it.

`config` writes a server configuration for four demo people: **anna** (architect), **vera** and
**hugo** (validators) and **marco** (manager). `tokens` prints their sign-in tokens: keep that
terminal output at hand. The server listens on your machine only and always shows a red
*DEMO, not for real use* banner.

Then open <http://127.0.0.1:8000/visual#/guide>, paste anna's token, and choose the scenario
**Alone at the keyboard: a simulated second person decides** (*Da solo alla tastiera* in
Italian). Start a run from the Control Room's **Runs** page; at each gate press **Let vera decide
(simulated)** and choose how she decides: careful, rubber stamp, or reject with a note. You
cannot approve your own run, so a simulated person decides, and the audit chain records that she
was simulated. The guide has a coach that explains each step in plain words.

More detail, and a script for showing it to others: [demo runbook](demo.md).

## A 30-minute path through five scenarios

All five are in the guide (`/visual#/guide`), which ticks the steps as they happen. For the ones
that need a second real person, sign in again in a private browser window with another token.

| # | Scenario in the guide | What you do | What to look for |
|---|---|---|---|
| 1 | **Happy path** | Start a run as anna; approve each gate (as vera in a private window, or with *Let vera decide*, careful) | The run reaches the end. Each gate shows what the person is approving. The run's audit chain verifies (**Audit log**). |
| 2 | **Reject and rework** | At a gate, reject with a note that says what is wrong | The agent runs again with your note; you approve the revised work at the same gate. The note is in the record. |
| 3 | **Separation of duties** | Start a run as anna, then open its gate as anna | The buttons are off and the page says why. A different person (vera) decides. An attempt through the API is refused and recorded. |
| 4 | **Andon and budget stop** | Sign in as marco (manager); pull the Andon on the run or on every run; release it with a reason | The line stops; nothing moves until the release; the reason is recorded; the run then goes on. |
| 5 | **Tampered audit detected** | On the command line (below): run a demo, make a tampered copy of its database, verify both | The original verifies; the copy fails and the output names the broken record. The Control Room's database is never touched. |

Scenario 5, on Windows (in a second terminal, in the repository folder):

```powershell
.venv\Scripts\magister demo data --out demo\careful
.venv\Scripts\python deploy\magister_tamper_demo.py demo\careful\audit.db demo\tampered.db
.venv\Scripts\magister audit verify --db demo\careful\audit.db
.venv\Scripts\magister audit verify --db demo\tampered.db
```

On Linux and macOS, the same commands with `/` instead of `\` and without `.venv\Scripts\`.

The guide has two more scenarios if you have time: **The validator rubber-stamps: the check
still stops it** (approve everything on the spec line and watch a deterministic check refuse to
publish) and the one you started with.

## The command-line demos, one per pack

Each runs offline in seconds with a simulated model and simulated people and prints the story
as it happens: every station, gate and decision. The data demo also writes a `report.html` in
its output folder. Prefix with `.venv\Scripts\` on Windows.

| Pack | Command | What it shows |
|---|---|---|
| data | `magister demo data --persona rubberstamp` | A careless validator approves everything; the reconcile check still blocks publication. |
| spec | `magister demo spec --persona rubberstamp` | Every gate approved; the consistency check refuses an incomplete specification. |
| pm | `magister demo pm` | The validator rejects an ungrounded first draft of a status report; the revision ships. |
| sdlc | `magister demo sdlc --persona careful` | A change request becomes a pull request; a patch that drops rounding is rejected first. Linux only (a Codespace elsewhere). |
| sdd | `magister demo sdd --persona careful` | Spec-driven development: published only when every acceptance criterion has a passing check. Linux only (a Codespace elsewhere). |
| hr | `magister demo hr` (`--lang it` for Italian data) | A propose-only hiring round on synthetic candidates: no score, no ranking, a person decides. |

`magister demo` with no name lists the demos you have installed. Every pack's story is in its
README under [packs/](../packs/) and in [Use cases](use-cases.md).

## Optional: a run with a real model

Only if you want to, with **your own API key**. It costs real money, although little. The
adapters were built against a local fake server; only Anthropic has been called for real, and
the data demo completes end to end with it ([first real-provider test](real-provider-test.md)).
Every other provider is unverified, so this is where your feedback is most valuable.

```powershell
.venv\Scripts\python -m pip install -e ".[live]"
copy magister.models.example.yaml magister.models.yaml   # Linux and macOS: cp; the file is git-ignored
# uncomment one provider in magister.models.yaml, set its budget_usd and prices, then set its key:
$env:GROQ_API_KEY = "..."
.venv\Scripts\magister models list                        # is the key there? (never prints it)
.venv\Scripts\magister models check --provider groq       # one tiny real call: ok or fail, latency, cost
.venv\Scripts\magister demo data --live --provider groq   # run budget: the line's worst case
```

Two caps protect you: `budget_usd` per provider in the models file, and `--budget-usd` per run.
Before every call the engine computes the call's worst case and pulls the Andon instead of
exceeding the budget, so a run budget below what the line needs stops the run early, by design.
Without `--budget-usd`, the run budget is the line's worst case with that model, printed at
start; a lower `--budget-usd` is refused unless you pass `--allow-low-budget`. A model without a price in your file is never treated as free. Details:
[Real models](models.md).

## What is beta, and what is not

Ready to judge: gates, separation of duties, the Andon, budgets, the audit chain and its
verification, the deterministic checks, the Control Room and its guided demo, the six reference
packs, cost reports (`magister costs report`).

Keep in mind that on a demo server separation of duties is shown, not provided: every demo
person's token is on the page, so one presenter can act as anyone, and runs there are marked
*DEMO run*, never evidence ([Guarantees](guarantees.md), item 10). The engine lets a simulated
person decide only in a demo run with a simulated model.

Not ready for real work: no sandbox for handlers, no native single sign-on, run state in memory
unless you turn persistence on, an experimental Postgres store, Kubernetes artefacts tested in
CI only, real providers not yet exercised, and no legal review of the AI Act mapping. The full
list, area by area: [Production readiness](production-readiness.md). What the engine enforces
today, and what it does not: [Guarantees](guarantees.md).

## Your feedback

Please answer in the [evaluation feedback form](https://github.com/ViciusLio/Magister/issues/new?template=evaluation-feedback.yml)
(a GitHub issue; it asks the same questions). Short answers are fine.

- [ ] **Is the value clear?** After 30 minutes, could you explain to a colleague what Magister
      is for?
- [ ] **Would you use it?** Yes, no, or under which conditions.
- [ ] **For which process?** A real process in your team where agents plus human gates would
      help.
- [ ] **What is missing?** For that process to work.
- [ ] **What confused you?** Words, steps, screens, errors.
- [ ] **What blocks adoption in your company?** Security, legal, cost, or something else.
- [ ] Your operating system, and how you ran it (Windows, Linux, macOS, Codespace).

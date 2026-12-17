# The making of Magister

*Italiano: [making-of.it.md](making-of.it.md)*

> **Status as of 17 December 2026, 18:20 CET.** The beta sprint is still running and is planned
> to close around 05:00 on 18 December. Everything below comes from what is merged on `main` or
> open as a pull request at that time. Numbers and outcomes will be updated at the end of the
> sprint; until then, read open work as open.

This page describes how Magister was built: the process, not every detail. It also serves as
the project's retrospective, so it records what went wrong next to what went well. Every
fact here can be checked in the git history, the ADRs in [`docs/adr/`](adr/) and the pull
requests on GitHub.

## 1. The idea

Magister started from one question: what would a factory of AI agents look like if people
stayed in charge of it, and not only in theory?

The model is a production line. Stations do the work: some are AI agents, some are
deterministic tools. Between them sit **gates**, where a person with the right role approves,
rejects with notes or edits. Anyone can pull the **Andon cord** and stop a run, or all runs.
Every artifact carries an audit record: who or what made it, from which inputs, with which
model, at what cost, and who approved it. The tagline came early and has not changed:
*agents run the line, humans hold the cord.*

Two decisions from the start shaped everything else ([ADR 0001](adr/0001-foundations.md),
3 December 2026). First, the core knows nothing about any domain: data, software delivery or
hiring live in separate packs. Second, human control is structural. A gate is not a prompt
asking a model to wait for approval; it is a state in the engine that a model cannot get
past.

## 2. From idea to ground: verify before planning

The first two working days (3 and 4 December) produced the engine, the data pack, the
Control Room, live model adapters and the SDLC reference pack: pull requests #1 to #12.
By the evening of 4 December the project had 742 collected tests and a green CI.

The plan for the beta did not start from that picture. On 16 and 17 December, before any new
code, a production plan was written first, and then checked in a **requirements matrix
against the code** of 70 rows. Each of the 29 rows marked covered or partial was verified with a
file and a line number as evidence: 26 held, and 3 were corrected (two downgraded from covered
to partial, one note substantially changed). The rows marked absent were confirmed by spot
checks in the code. The result was uncomfortable: **3 covered, 26 partial, 41 absent**. Run
state lived only in memory, identities were static tokens, the audit chain was not signed, and
nothing had been run against a real AI provider. The check also found something nobody had
planned for: Windows was supported only in part (fixed in
[#15](https://github.com/ViciusLio/Magister/pull/15)).

That result reshaped the plan, and on 17 December it fixed the goal. Instead of calling the
project "production-ready", the target
became a **beta, 0.1.0b1**, with a guided demo that shows the real engine with simulated
models and people. Production comes later, by plugging real services (identity, secrets,
storage, signing) in behind interfaces that the beta already defines. ADR 0019, proposed in
[#26](https://github.com/ViciusLio/Magister/pull/26), writes this down as six compatibility
rules; the production-readiness checklist in the same PR counts 6 large gaps, 8 medium and 1
small, and says plainly that 0.1.0b1 is not production-ready.

## 3. The approach

Three habits carried the project.

**Decisions are written down before they are coded.** Every significant choice is an ADR. At
the time of writing, ADRs 0001 to 0011 and 0018 are on `main`, and 0012 to 0015, 0017, 0019
and 0020 are proposed in open pull requests. An ADR stays *Proposed* until the Architect (the
project owner) decides. Not every proposal survives: ADR 0005, which would have relaxed a
check, was **Deferred** after an independent evaluation found the safer direction
([EVALUATION-2026-12-04](adr/EVALUATION-2026-12-04.md)).

**Guarantees live in the engine, not in prompts.** A model is never asked to behave; the
engine refuses. Separation of duties, budgets that fail closed, gates that bind the exact
content a reviewer saw (by hash), audit chains that verify: each is code with tests. The
[guarantees page](guarantees.md) states what each one covers and what it does not.

**Humans decide.** [AGENTS.md](../AGENTS.md) applies to every model that works in the
repository. Changes to security, gates and audit get a review by a second, independent model.
Nobody weakens a gate, an audit record or a security check to make a test pass. When scope or
an irreversible choice is unclear, the model asks the human.

## 4. The factory that built the factory

The beta sprint used the same idea Magister sells: many agents producing, one person deciding.

- **One orchestrator session** held the plan, assigned work and numbers, and kept a single list
  of the actions only the owner could take (accounts, secrets, publishing settings), so the
  owner did not have to hunt for them across sessions.
- **Many executor sessions ran in parallel**, each in its own git worktree and branch. Each one
  delivered a **draft pull request** with CI. Parallel sessions never shared a working copy, so
  they could not overwrite each other.
- **CI judged every pull request.** On `main` at the time of writing it runs 23 checks: tests on
  Linux and Windows across Python 3.10 to 3.13, the server and live-model suites, the Control
  Room browser tests, the demos on Windows and in a Codespace, the demo stack, the devcontainer,
  the build and the presentation site.
- **Independent reviewers** read ADRs and security-relevant changes, separately from the
  sessions that wrote them.
- **The owner, as Architect, decided.** Merges happened only on the owner's word. Open ADR questions were collected
  into one structured brief, and the owner decided 16 of them in a single message. With Remote
  Control, the owner could read a pull request and approve from a phone.

The executors covered the packs (data, spec, SDLC with a real model in a sandbox, SDD with
phases inspired by Kiro, project management, HR, FinOps) and the platform work (packaging,
supported platforms, persistence, the demo, the visual Control Room and guided demo, the
presentation, the documentation, production readiness). Later in the day further sessions
started on identity and secrets, audit signing, a production image with a Helm chart, and
observability. Around them sat a controller (technical and FinOps), an independent ADR
security reviewer, a project supervisor, a dress rehearsal of the demo, and this
retrospective.

## 5. Models per role, and why

Choosing the model per role is part of the cost discipline, and it follows the table in
AGENTS.md: the strongest model where mistakes are expensive, the fastest where work is
mechanical.

| Role | Model | Why |
|---|---|---|
| Orchestration, most executors | Claude Opus 5.5 | Design work and code where a wrong turn costs hours |
| Independent ADR security review (with a second pass on the Postgres store); well-defined work: the PR #13 CI fix, the dress rehearsal, the production image and Helm chart, observability | Claude Sonnet 5.5 | A second model with a different view for reviews; cheaper and faster for well-defined tasks |
| Technical and FinOps controller; project supervisor checking coherence across PRs in batches | Claude Fable 5.2 | The most capable model for judging the whole: what no single PR shows |

The review rule only works if the reviewer is not the author. On 4 December the evaluation of
ADRs 0004 to 0007 was done by a second model independent of the authors; in the sprint, ADR
reviews went to a different model from the one that wrote the ADR.

The roles above the executors found things no executor could see. The controller found that the
FinOps metric rewarded rubber-stamping: a validator who approves everything made the numbers look
better. The supervisor, reading open PRs in batches, found a guarantee hole that appears only
when two PRs are combined and is invisible in either one alone. And two independent models,
Sonnet and Fable, found the same two guarantee issues separately: agreement between reviewers
who did not talk to each other is what makes a finding worth acting on.

## 6. Timeline of the sprint

Times are CET. Pull requests are on
[github.com/ViciusLio/Magister](https://github.com/ViciusLio/Magister/pulls?q=is%3Apr).

| When | What |
|---|---|
| 3 Dec, 20:56 | First commit: governance, roadmap, [ADR 0001](adr/0001-foundations.md) |
| 3-4 Dec | Engine, data pack, Control Room, live adapters, SDLC pack ([#1](https://github.com/ViciusLio/Magister/pull/1)-[#12](https://github.com/ViciusLio/Magister/pull/12)) |
| 16-17 Dec | Planning: a production plan, then a 70-row requirements matrix against the code (3 covered, 26 partial, 41 absent); on 17 Dec, beta 0.1.0b1 fixed as the goal |
| 17 Dec, 15:04 | First executor PR opened: honest tests per platform ([#15](https://github.com/ViciusLio/Magister/pull/15)) |
| 15:04-15:43 | Packaging [#17](https://github.com/ViciusLio/Magister/pull/17), demo [#16](https://github.com/ViciusLio/Magister/pull/16), persistence [#18](https://github.com/ViciusLio/Magister/pull/18), SDLC live [#19](https://github.com/ViciusLio/Magister/pull/19), SDD [#21](https://github.com/ViciusLio/Magister/pull/21), spec [#22](https://github.com/ViciusLio/Magister/pull/22), FinOps [#23](https://github.com/ViciusLio/Magister/pull/23), PM [#24](https://github.com/ViciusLio/Magister/pull/24), HR [#25](https://github.com/ViciusLio/Magister/pull/25) opened |
| 15:37 | Red `main` fixed first: [#20](https://github.com/ViciusLio/Magister/pull/20) merged |
| 16:01-16:26 | Production readiness [#26](https://github.com/ViciusLio/Magister/pull/26), Orca comparison [#27](https://github.com/ViciusLio/Magister/pull/27), visual Control Room [#28](https://github.com/ViciusLio/Magister/pull/28) opened |
| 16:28-16:42 | Owner merges [#15](https://github.com/ViciusLio/Magister/pull/15), [#17](https://github.com/ViciusLio/Magister/pull/17), [#22](https://github.com/ViciusLio/Magister/pull/22), [#23](https://github.com/ViciusLio/Magister/pull/23), [#27](https://github.com/ViciusLio/Magister/pull/27), [#16](https://github.com/ViciusLio/Magister/pull/16), [#24](https://github.com/ViciusLio/Magister/pull/24) |
| 17:17 | Presentation and demonstration site merged ([#29](https://github.com/ViciusLio/Magister/pull/29)) |
| 18:03 | Documentation refresh opened ([#30](https://github.com/ViciusLio/Magister/pull/30)) |
| evening | Identity and secrets, audit signing, production image and Helm, observability, controller, supervisor and dress rehearsal sessions at work |
| ~05:00, 18 Dec | Planned end of the sprint *(to be updated)* |

## 7. What went wrong, and how we corrected it

- **A "client" that did not exist.** Early on, the orchestrator assumed the work was for a
  client and started planning around that client's needs. The owner corrected it: there is no
  client, and the only test is what serves the library. The plan was rewritten around that.
- **Docker on a PC that has none.** The orchestrator assumed Docker would be available
  locally. The owner said there is none on this PC. Containers moved to GitHub Codespaces and CI, and the demo got a
  Docker-free path for Windows ([#16](https://github.com/ViciusLio/Magister/pull/16)). CI now
  runs both paths, so the runbook cannot drift from reality.
- **A red `main`.** A new mypy release broke the type check of the data pack, so every pull
  request started red. Instead of piling fixes into feature branches, a small PR
  ([#20](https://github.com/ViciusLio/Magister/pull/20)) fixed it first, with no behaviour
  change, and the other branches rebased onto a green `main`. The same thing had happened on 4
  December with an OpenTelemetry release; that pin
  ([#14](https://github.com/ViciusLio/Magister/pull/14)) was closed when it was no longer needed.
- **Tests that lied about platforms.** On Windows some tests failed for reasons unrelated to
  Magister (symlink privileges, no `fcntl`, no POSIX sandbox). They now skip with a stated
  reason, and new tests prove the refusal on unsupported hosts
  ([#15](https://github.com/ViciusLio/Magister/pull/15)).
- **ADR numbers colliding.** Parallel sessions picked the next free ADR number at the same time.
  It had already happened on 4 December (the SDLC ADR was renumbered to 0011). In the sprint
  the orchestrator assigned numbers; 0016 stayed free because a session might have claimed it.
- **A demo that confused a first-time user.** In a trial run, a separation-of-duties refusal
  (the person who started a run cannot approve it) and a deterministic publish refusal were
  correct, but they looked like failures, the second as a raw error. That became a guided mode
  with hover tips in the visual Control Room
  ([#28](https://github.com/ViciusLio/Magister/pull/28)).
- **Formats without versions, pins without bounds.** Review before merge caught JSON outputs with
  no format id and a dependency with no upper bound. The spec, PM and FinOps packs got versioned
  format ids, and the PM pack a bounded pin (`magister>=0.1.0b1,<0.2`), before they were merged.

## 8. What we measured

Computed with `gh` and `pytest --collect-only` at the time stated above. Nothing here is
estimated.

| Measure | Value |
|---|---|
| Pull requests in total | 30: 19 merged, 8 open, 3 closed without merging |
| Pull requests opened in the sprint (17 Dec) | 16 (#15 to #30): 9 merged, 7 open as drafts |
| Commits dated 17 Dec in the history of `main` | 52 |
| CI checks on `main` (commit `1234e8f`) | 23, all passing; 9 on 4 December |
| CI on open sprint PRs | all checks passing except one failure on [#28](https://github.com/ViciusLio/Magister/pull/28), still to fix |
| Tests collected on `main` | 894 (core 564, data 116, SDLC 93, spec 67, PM 54) |
| Tests collected on 4 December (`1fd688e`) | 742 (core 536, data 115, SDLC 91) |
| ADRs | 12 on `main`, 7 more proposed in open PRs |

Tests added by the open pull requests are not counted until they merge.

## 9. Lessons, and what we would do differently

- **Verifying first was worth it.** The requirements matrix took time, and it changed the goal.
  Without it the sprint would have chased a "production-ready" label the code could not support.
- **Claims are hypotheses, including ours.** Other people's descriptions of tools, and our own
  first assumptions (a client, Docker), were treated as things to verify. The Orca comparison
  ([#27](https://github.com/ViciusLio/Magister/pull/27)) cites evidence for each claim for the
  same reason.
- **"Swappable" means two implementations.** An interface counts as swappable only when contract
  tests pass on two implementations. One implementation behind a Protocol is a hope.
- **Write predictions before results.** The working rule was to write down the expected number
  (tests, a cost, a refusal) before running, so the result could disagree. Next time it should
  be written into every executor's brief, so it does not depend on habit.
- **Assign shared numbers centrally from the start.** ADR numbers, ports and file names that
  several sessions touch should be handed out by the orchestrator before work begins, not fixed
  after a collision.
- **Fix `main` before fanning out.** A red `main` multiplies its cost by the number of parallel
  branches. Next time CI on `main` is checked, and fixed, before the first executor starts.
- **Test the demo on someone who has not seen it.** The guided mode came from one first-time
  run. That run should come earlier.
- **Draft PRs and one owner list scale; attention does not.** Many PRs at once is cheap for the
  agents and expensive for the reviewer. Batching merges by risk helped; fewer, larger
  reviewable units in some areas would have helped more.

## 10. What comes next

The beta is a demonstration on a real engine, with simulated models and people by default. The
way to production is in [#26](https://github.com/ViciusLio/Magister/pull/26): keep the
interfaces, replace what sits behind them. The order follows the size of the gaps: persistent
state ([#18](https://github.com/ViciusLio/Magister/pull/18)), real identity and secrets
providers, signed audit chain heads, a production image and Helm chart kept apart from the demo
images, observability with service levels, and running the live adapters against real
providers. Each step goes through the same loop as the beta: an ADR, a draft PR, CI, an
independent review, and the owner's decision.

*To be updated at the end of the sprint with the final numbers and the outcome.*

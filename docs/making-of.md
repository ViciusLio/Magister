# The making of Magister

*Italiano: [making-of.it.md](making-of.it.md)*

> **Status as of 18 December 2026, 04:15 CET, at the end of the beta sprint.** `main` is at
> `09ed206`. A first version of this page was written mid-sprint (17 December, 18:20) and
> updated with the final numbers and outcome.

How Magister was built: the process, not every detail. It is also the project's retrospective,
so it records what went wrong next to what went well. Every fact can be checked in the git
history, the [ADRs](adr/) and the pull requests.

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
storage, signing) in behind interfaces that the beta already defines. ADR 0019, accepted with
[#26](https://github.com/ViciusLio/Magister/pull/26), writes this down as six compatibility rules; the
[production-readiness checklist](production-readiness.md) in the same PR counts 6 large gaps,
8 medium and 1 small, and says plainly that 0.1.0b1 is not production-ready.

## 3. The approach

Three habits carried the project.

**Decisions are written down before they are coded.** Every significant choice is an ADR. At the
end of the sprint `main` holds 22 ADRs (0001 to 0023; 0016 was never used): 18 Accepted, 3 still
Proposed (0010, 0011, 0018) and 1 Deferred. An ADR stays *Proposed* until the Architect (the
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
- **CI judged every pull request.** On the final `main` 42 checks passed: tests on Linux and
  Windows across Python 3.10 to 3.13, the server and live-model suites, contract suites, the
  Control Room browser tests, the demos on Windows and in a Codespace, the demo stack, the
  devcontainer, the build, the links and the presentation site. Midway, [#40](https://github.com/ViciusLio/Magister/pull/40) made pull
  requests run only the jobs their changes can affect.
- **Independent reviewers** read ADRs and security-relevant changes, separately from the
  sessions that wrote them.
- **The owner, as Architect, decided.** Merges happened only on the owner's word. Open ADR questions were collected
  into one structured brief, and the owner decided 16 of them in a single message. With Remote
  Control, the owner could read a pull request and approve from a phone.

Executors built the packs (spec, SDLC with a real model behind an isolation boundary, SDD with
phases inspired by Kiro, project management, HR, FinOps) and the platform: packaging,
persistence, the guided demo, identity and secrets, audit signing, a production image and Helm
chart, observability, documentation. Around them sat a controller, an independent ADR security
reviewer, a project supervisor, a dress rehearsal of the demo, and this retrospective.

## 5. Models per role, and why

Choosing the model per role is part of the cost discipline, and it follows the table in
AGENTS.md: the strongest model where mistakes are expensive, the fastest where work is
mechanical.

| Role | Model | Why |
|---|---|---|
| Orchestration, most executors | Claude Opus 5.5 | Design work and code where a wrong turn costs hours |
| Independent ADR security review (with a second pass on the Postgres store); well-defined work: the PR #13 CI fix, the dress rehearsal, the production image and Helm chart, observability | Claude Sonnet 5.5 | A second model with a different view for reviews; cheaper and faster for well-defined tasks |
| Technical and FinOps controller; project supervisor checking coherence across PRs in batches | Claude Fable 5.2 | The most capable model for judging the whole: what no single PR shows |

The review rule only works if the reviewer is not the author: ADR reviews went to a different
model from the one that wrote the ADR.

The roles above the executors found things no executor could see. The controller found that the
FinOps metric rewarded rubber-stamping: a validator who approves everything made the numbers look
better. [#38](https://github.com/ViciusLio/Magister/pull/38) changed the report to count what was delivered, not what was approved. The supervisor, reading open PRs in batches, found a guarantee hole that appears only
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
| 18:31-19:02 | Production image and Helm [#31](https://github.com/ViciusLio/Magister/pull/31), this making-of [#33](https://github.com/ViciusLio/Magister/pull/33), observability [#32](https://github.com/ViciusLio/Magister/pull/32) merged |
| 19:17-20:14 | FinOps counts deliveries [#38](https://github.com/ViciusLio/Magister/pull/38); identity and secrets [#35](https://github.com/ViciusLio/Magister/pull/35) and signed checkpoints [#37](https://github.com/ViciusLio/Magister/pull/37), with ADRs 0021 and 0022 accepted; per-station models [#44](https://github.com/ViciusLio/Magister/pull/44) |
| 19:44 | Live budgets default to the computed worst case: [#45](https://github.com/ViciusLio/Magister/pull/45) opened, still waiting for the Architect at the end |
| 23:18-23:55 | Last batch: presentation [#46](https://github.com/ViciusLio/Magister/pull/46), contract suites [#43](https://github.com/ViciusLio/Magister/pull/43), simulated person enforced by the engine [#49](https://github.com/ViciusLio/Magister/pull/49), final docs sweep with the evaluator guide [#48](https://github.com/ViciusLio/Magister/pull/48), last fix [#51](https://github.com/ViciusLio/Magister/pull/51) |
| 18 Dec, 04:15 | Final state: `main` at `09ed206`, green on every workflow |

## 7. What went wrong, and how we corrected it

- **A "client" that did not exist.** Early on, the orchestrator assumed the work was for a
  client and started planning around that client's needs. The owner corrected it: there is no
  client, and the only test is what serves the library. The plan was rewritten around that.
- **Docker on a PC that has none.** The orchestrator assumed Docker locally; the owner said
  there is none. Containers moved to Codespaces and CI, the demo got a Docker-free Windows path
  ([#16](https://github.com/ViciusLio/Magister/pull/16)), and CI runs both paths.
- **A red `main`.** A new mypy release broke the data pack's type check, so every pull request
  started red. A small PR ([#20](https://github.com/ViciusLio/Magister/pull/20)) fixed it first,
  with no behaviour change, and the other branches rebased onto a green `main`.
- **Tests that lied about platforms.** Windows-only failures (symlink privileges, no `fcntl`, no
  POSIX sandbox) now skip with a stated reason, and new tests prove the refusal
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
- **Holes found late, closed before the end.** Overnight the reviews closed an unauthenticated
  pointer to the global Andon, a demo marker lost when a run was restored, a duplicate secrets
  provider, the SDD pack importing internals of the SDLC pack, and a simulated demo person that
  only the interface, not the engine, kept inside demo runs ([#49](https://github.com/ViciusLio/Magister/pull/49)).
- **This retrospective broke CI too.** Its first push added a deck to the presentation checker
  and turned eight test jobs red, because a test built a site without the new pages. The fix
  ([#33](https://github.com/ViciusLio/Magister/pull/33)) went in before the merge.
- **The overseers were wrong as well.** The supervisor's first two batch reports had wrong clock
  times, and a later one said the HR pack had no Guide card when it had one ([#47](https://github.com/ViciusLio/Magister/pull/47) now tests
  it). Reports about the work get checked like the work.

## 8. What we measured

Computed with `gh` and `pytest --collect-only` on `main` at `09ed206`, compared with the end of
4 December (`1fd688e`) and the mid-sprint snapshot (`1234e8f`, 17 December 18:20). Nothing here
is estimated.

| Measure | 4 Dec | 17 Dec, 18:20 | End of sprint |
|---|---|---|---|
| Pull requests in total | 14 | 30 | 51: 46 merged, 4 closed without merging, 1 open |
| Opened in the sprint (#15 onwards) | - | 16 | 37: 35 merged, 1 closed (a CI cost probe), 1 open ([#45](https://github.com/ViciusLio/Magister/pull/45)) |
| Commits dated 17 Dec in the history of `main` | - | 52 | 212 |
| CI checks on `main` | 9 | 23 | 42 passed, 1 skipped |
| Tests collected | 742 | 894 | 1,840 |
| Packs | 2 | 4 | 6 (data, SDLC, spec, PM, SDD, HR) |
| ADRs on `main` | 11 | 12 | 22 (18 Accepted, 3 Proposed, 1 Deferred) |

Tests at the end, per suite: core 1,285, data 125, SDLC 129, HR 103, SDD 74, spec 69, PM 55.

## 9. Lessons, and what we would do differently

- **Verifying first was worth it.** The matrix took time and changed the goal; without it the
  sprint would have chased a "production-ready" label the code could not support.
- **Claims are hypotheses, including ours.** Other people's descriptions of tools and our own
  first assumptions (a client, Docker) were treated as things to verify; the Orca comparison
  ([#27](https://github.com/ViciusLio/Magister/pull/27)) cites evidence for each claim.
- **"Swappable" means two implementations.** An interface counts as swappable only when contract
  tests pass on two implementations. One implementation behind a Protocol is a hope. The audit
  store ([#26](https://github.com/ViciusLio/Magister/pull/26)), run state and ledger ([#43](https://github.com/ViciusLio/Magister/pull/43)) now have such suites.
- **Write predictions before results**, so the result can disagree. Next time this goes into
  every executor's brief instead of depending on habit.
- **Assign shared numbers before work begins**, not after a collision: ADR numbers, ports, file
  names that several sessions touch.
- **Fix `main` before fanning out.** A red `main` multiplies its cost by the number of parallel
  branches.
- **Test the demo on someone who has not seen it.** The guided mode came from one first-time
  run. That run should come earlier. The final rehearsal ran the guided demo end to end on
  `main`: a manager starts the run, a simulated rubber stamp is refused at publish, the audit
  chain verifies, the cost and overview views read the same records.
- **Check the checkers.** Supervisor and controller reports contained errors too. A review is
  one more claim to verify, not a verdict.
- **Draft PRs scale; attention does not.** Many PRs at once are cheap for the agents and
  expensive for the reviewer. Batching merges by risk helped; fewer, larger reviewable units
  would have helped more.

## 10. Outcome, and what comes next

**Outcome.** Beta 0.1.0b1 is feature-complete on `main`: six packs, the Control Room with the
guided demo, an [evaluator guide](evaluate.md) and an issue template for evaluation feedback.
The packaging is ready, but **publication on PyPI is on hold** by the owner's decision, until it
has been discussed with colleagues: Magister is installed from the repository, and there is no
release tag. One pull request is still open: [#45](https://github.com/ViciusLio/Magister/pull/45), which makes every live entry point default
its budget to the line's computed worst case. It is green and waits for the Architect's decision.

**Next.** The beta is a demonstration on a real engine, with simulated models and people by
default. The way to production is in the [checklist](production-readiness.md): keep the
interfaces, replace what sits behind them, largest gaps first. Several pieces now exist behind
those interfaces (persistent run state, identity and secrets providers, signed checkpoints and
external anchors, a production image and Helm chart tested in CI, observability as code); none
has run in production, and no live line has yet been run against a real provider in this
project. Each step goes through the same loop as the beta: an ADR, a draft PR, CI, an independent
review, and the owner's decision.

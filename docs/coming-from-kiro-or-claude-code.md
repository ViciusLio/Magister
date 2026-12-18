# Coming from Kiro or Claude Code

[Italiano](coming-from-kiro-or-claude-code.it.md)

*Written on 18 December 2026 from the public documentation of each product, as it read that
day. Products change quickly: check their documentation before relying on a detail here. Where
this page says something was "not found in their docs", it means the author did not find it,
not that it does not exist. This page is not a ranking.*

Kiro and Claude Code are coding assistants. They help a developer write, test and change
software, and they are good at it. Magister is not a coding assistant. It runs a process made of
AI steps and human decisions, in any domain, and keeps a record of who decided what.

If you already use one of them, this table maps what you know.

| You know | Kiro | Claude Code | Magister |
|---|---|---|---|
| Unit of work | a spec and its tasks | a session | a **line** (stations in a YAML file) and its **runs** |
| Human approval | between spec phases; diff review in supervised mode | per action, by permission mode; approval of a plan | a **gate**: a named person approves, rejects or edits specific artifacts |
| Skipping approval | possible (Quick Spec, Autopilot) | possible (permission modes, allow rules) | not for a step that writes or sends: the line is refused when it loads |
| Who may approve | the user of the IDE | the user of the session | checked by role; the person who started a run cannot approve it |
| Automatic checks | hooks, which can block a tool call | hooks, which can block a tool call | inspectors, tool stations and the [evaluator](evaluator.md) (a code check before the gate) |
| Hooks | triggered by editor and agent events | triggered by agent events | [observer hooks](hooks.md): a signed webhook when a gate waits; they only observe and cannot block |
| Parallel agents | subagents | subagents, worktrees | [parallel groups](usecases/parallel-agents.md) and [a master with waves of workers](usecases/factory-that-built-magister.md) |
| Standing instructions | steering files | `CLAUDE.md` | the line and its prompts, hashed into every run |
| Emergency stop | stop the agent | interrupt | the **Andon** cord: anyone stops, a manager releases, both recorded |
| Budget | usage limits of the plan | a per-run spend cap, analytics | a worst case computed before the run starts |
| Record | chat and spec files | transcript, telemetry | a hash-chained audit trail you can verify with one command |

Not found in their docs: a rule that the person who starts a piece of work may not approve it,
and a tamper-evident (signed or hash-chained) record. That is not proof that either is absent.

**Where they are clearly better.** Writing code. Editor integration. Tools and connectors
(Magister has none yet). Maturity, documentation and community. Real models in daily production
use: Magister is a beta, runs on a simulated model by default, and has been tested with a real
provider only on the data demo and the due diligence line, on Anthropic.

**Where Magister is different.** Approval is a rule of the engine, not a setting. The person who
approves is identified and checked. The audit trail shows tampering. The budget is a bound known
before the run, and the Andon stops a run before a model call could pass it.

**Using them together.** A Magister station can be code, so in principle it could call another
tool. No shipped Magister line does that with a coding agent, so treat it as an idea, not a
feature. What Magister adds around any station is the gate, the audit record and the budget.

Sources (read 18 December 2026): [Kiro specs](https://kiro.dev/docs/specs/),
[Kiro hooks](https://kiro.dev/docs/hooks/),
[Kiro privacy and security](https://kiro.dev/docs/privacy-and-security/),
[Claude Code hooks](https://code.claude.com/docs/en/hooks),
[Claude Code permission modes](https://code.claude.com/docs/en/permission-modes),
[Claude Code subagents](https://code.claude.com/docs/en/sub-agents),
[Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference).

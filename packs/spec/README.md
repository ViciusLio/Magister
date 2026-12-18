# magister-spec

The Magister **Spec pack**: the reference line *Change request to approved specification*. A
change request (a Jira-like JSON export, or a Markdown or text file) becomes a specification
with numbered requirements and Given/When/Then acceptance criteria. People answer the open
questions and approve each step, and a deterministic check refuses to publish an incomplete
spec.

**No model-written code is ever executed.** Agents write text (questions, requirements,
criteria); tools only read, parse, check and write files. So the line is safe to run with a
real model today, on Linux, macOS and Windows.

```bash
pip install -e . -e packs/spec                       # from the repository root
magister demo spec                                   # careful people (default), exit 0
magister demo spec --persona rubberstamp             # approves everything; publish refuses, exit 1
magister demo spec --sample CRM-58                   # the same story in Italian
magister demo spec --workdir ./spec-run              # keep the outputs somewhere you choose
```

Each run prints a timeline (stations, model calls and their cost, gates, edits and decisions
with their notes, refusals) and writes to the work folder (a new temp folder unless you pass
`--workdir`):

| Path | What it is |
|---|---|
| `inbox/` | the request the line reads |
| `outbox/KEY.spec.md`, `outbox/KEY.spec.json` | the approved spec, only when every check passed. The outbox stands in for a tracker or a wiki. The JSON starts with `"format": "magister-spec/spec@1"`, a versioned id that is part of the approved hash |
| `audit.db` | the SQLite audit chain: `magister audit verify --db audit.db` |

## The line

[`change_request_spec.line.yaml`](src/magister_spec/change_request_spec.line.yaml):

```
request (tool, read: one file from the inbox, hashed)
  -> clarify (agent: ambiguities, missing information, proposed assumptions)
  -> GATE gate_clarify: the product owner answers or accepts each item BY EDITING it;
                        a second person approves the edit             (reject -> clarify)
  -> spec (agent: functional spec, numbered requirements R1, R2, ...)
  -> GATE gate_requirements                                           (reject -> spec)
  -> acceptance (agent: Given/When/Then criteria AC1, AC2, ... each naming a requirement)
  -> GATE gate_criteria                                               (reject -> acceptance)
  -> consistency (tool, read: deterministic checks + the exact document to publish, hashed)
  -> GATE gate_spec: people review the report and the document        (reject -> end)
  -> publish (tool, write: re-checks, rebuilds, refuses any difference; Markdown + JSON)
```

Why four gates and not two: the engine lets nothing read an AI artifact before the gate that
reviews it has approved it, and lets no AI output reach a `write` step without an earlier gate
(see [Guarantees](../../docs/guarantees.md)). `acceptance` needs the approved spec, and the
consistency report needs the approved criteria, so each agent has its own gate, and the final
gate reviews the deterministic report and the exact document. One gate over spec and criteria
together is refused by the engine at load time (a test shows it).

### What `consistency` checks

All deterministic, no model, the same inputs give the same report:

- every clarification item is resolved: answered, or its assumption accepted (a blank answer
  is no answer);
- requirement ids are unique, criterion ids are unique;
- every requirement has at least one criterion, and every criterion names an existing
  requirement;
- no open marker is left in the title, summary, requirements, out-of-scope list or criteria:
  `TODO`, `TBD`, `FIXME`, `DA DEFINIRE`, `DA CHIARIRE` (whole words, any case).

Every problem is listed, not only the first one, so a person sees them all at `gate_spec`.
`publish` runs the same checks again on the approved artifacts. Editing the report to say
"passed" changes nothing.

## The demo story

Request `SHOP-311` (English, Jira-like JSON) asks for an order history download.
`CRM-58` (Italian, a Jira export with one issue) asks for reminders for overdue invoices. Both
follow the same script:

| Step | careful | rubberstamp |
|---|---|---|
| `clarify` | four items: two ambiguities or missing facts, two assumptions | same |
| `gate_clarify` | `giulia.owner` answers Q1 and Q3 and accepts Q2 and Q4 **by editing**; `paolo.lead` approves the edit (an editor cannot approve their own edit) | approves without answering |
| `spec` | the simulated model gives the full spec **only if** the owner's answers reached it (the script checks the prompt section that holds people's words only) | questions still open: the model writes `TODO`/`TBD` into R2 and R4 |
| `gate_criteria` | the first criteria leave R4 untested: sent back with a note naming R4; the revised criteria appear only if that note reached the agent | approves R4 untested |
| `consistency` + `gate_spec` | green report, approved | red report (open questions, open markers, R4 uncovered), approved anyway |
| `publish` | writes `SHOP-311.spec.md` and `.json` | **refuses**: nothing is published, the run fails, exit 1 |

`HR-12` (English, Markdown) has no script: run it with `--live`.

## Live: a real model with your own key

The same line, the same personas, a real model. You pay the provider. The run budget defaults
to the line's worst case with your model, printed at start: the most model calls the line can
make (3 agents x up to 3 runs each, as their gates may send them back twice, x 2 with one JSON
repair = 18) times the most one call can be charged. With a provider that has no prices, as
in [the demo runbook](../../docs/demo.md), each call is charged its cap (0.05 USD by default),
so the default is 0.90 USD. The provider cap in your models config also applies. Set up a
provider as in [Real models](../../docs/models.md), then:

```bash
pip install -e '.[live]' && pip install --no-deps -e packs/spec
magister models check --provider groq                 # one tiny real call first
magister demo spec --live --provider groq             # SHOP-311, careful people
magister demo spec --live --provider groq --sample HR-12
magister demo spec --live --provider groq --request ./PAY-31.md --budget-usd 0.05 --allow-low-budget
```

- With a real model the agents send the JSON Schema of the answer and may ask once to repair
  an invalid one (an extra, budget-checked, audited call).
- Exit codes: 0 published; 1 failed or rejected (or the audit chain failed verification);
  2 the live model could not be set up; **3 the Andon stopped the run** (run budget, provider
  cap or a person): nothing was published and the run waits for a manager. A `--budget-usd`
  below the worst case is refused (exit 2) unless you pass `--allow-low-budget`; the run may
  then end with exit 3.
- A real model asks its own questions, so the careful persona cannot know the business answers:
  it **accepts every proposed assumption** and says so in its edit note. It still sends back
  requirements with `TODO` and requirements without a criterion, and approves the final gate
  only with a green report. A real model need not follow the script; the checks are the same.
- `--request FILE`: your own request. `.json` is a Jira-like issue (`key`, `fields.summary`,
  `fields.description` as plain text; the Atlassian Document Format is not read), `.md` or
  `.txt` is named after its key (`PAY-31.md`) with the title on the first line. At most 64 kB.
- The run is recorded with `model_simulated: false` and `people_simulated: true` (ADR 0008).

## In the Control Room

The pack registers two lines under `magister.lines`:

- `change_request_spec`: simulated model, sample `SHOP-311`, real people at the gates. At
  `gate_clarify`, edit the artifact: write an `answer` or set `accept_assumption` to `true` for
  each item; a second validator approves the edit. To get the full spec from the simulated
  model, answer Q1 starting with `The last 36 months` and Q3 starting with `Yes`.
- `change_request_spec_live` (ADR 0010): the same line with the real model the server's
  configuration gives it, hosted only when `live_lines` names it:

```yaml
live_lines:
  change_request_spec_live:
    provider: groq
    budget_usd: 0.95   # the line's worst case unpriced (docs/models.md, "Line budgets")
```

## Telemetry

The engine's OpenTelemetry spans and metrics cover every station, model call, gate decision
and run end ([Observability](../../docs/observability.md)); `magister demo spec` wraps the run
in a `magister_spec.demo` span with the persona and whether the model is live. Exception texts
(which may quote model output) are never put in spans.

## What is guaranteed

Independent of the people at the gates:

| Guarantee | How |
|---|---|
| No model output is executed | Agents' answers are parsed as JSON and validated with strict pydantic models; nothing is evaluated or run |
| Every step reads what was approved | The engine's rules ([Guarantees](../../docs/guarantees.md)); every step re-validates the approved artifacts, so an invalid edit fails the next step instead of being repaired |
| An incomplete spec is never published | `publish` re-runs the consistency checks on the approved artifacts and refuses on any problem, whatever the gates and the report say |
| What is published is what was approved | `gate_spec` reviews the exact document and its hash; `publish` rebuilds it and refuses any difference, so an edit at `gate_spec` that changes the document fails the run |
| The source is the one that was read | `request` records the SHA-256 of the file; `publish` refuses if it changed |
| Nothing is overwritten | `publish` creates both files exclusively and removes the first one if the second cannot be written |
| Input is bounded | one regular file directly in the inbox, no links, at most 64 kB, UTF-8; texts without control or invisible characters; at most 30 items, requirements or criteria per answer, 90 criteria |
| Published Markdown is inert | HTML and Markdown syntax in model or request text is escaped, links become code spans, `@mentions` are neutralised; the JSON keeps the text as written |

## What is not guaranteed

- **A complete spec is not a correct spec.** The checks are about form: every requirement has a
  criterion, no TODO is left. A wrong business rule with a matching criterion passes them all.
  Only a person who reads the requirements stops that; `magister demo spec --persona
  rubberstamp` shows what the checks catch, not what they cannot.
- **Criteria are not run.** The criteria are text for people and testers; the line does not
  check that they test what the requirement says.
- **The open markers are a fixed list.** "to be decided later" passes; write TODO.
- **Prompt injection is mitigated, not prevented.** Request text goes to the model inside
  delimited data blocks with an instruction to treat it as data; a model may still follow it.
  Whatever it writes is still only text, reviewed at the gates and checked by `publish`.
- **The live careful persona accepts every assumption.** It is a demo persona, not a product
  owner: with a real model, decide at the gates yourself in the Control Room.
- **The outbox is a folder**, not a tracker or a wiki. A real adapter must escape on its side
  too and must not overwrite pages.

See also the engine's [Guarantees](../../docs/guarantees.md), what they do not cover, and the
[threat model](../../docs/security/threat-model.md).

# Your first line in 10 minutes

🇮🇹 [Italiano](first-line.it.md)

A **line** is a list of stations: agents that ask a model, tools that run code, and **gates**
where a person approves or rejects. Magister checks the line when it loads (for example: no
AI answer can reach a tool that writes without a gate first), runs it, stops it when it would
pass its budget, and writes every step to a hash-chained audit trail.

You can build a line two ways. Both get exactly the same checks.

1. **YAML only**: the agent's instructions and answer format are written in the line file
   ([ADR 0028](adr/0028-lines-without-a-pack.md)). No Python.
2. **As a library**: a YAML line plus a Python function for each station.

Everything below runs on the **simulated model**: no API key, nothing billed. The code blocks
on this page are run by the test suite (`tests/test_first_line_docs.py`), so they work.

Install: `pip install -e .` from a checkout (Python 3.10 or later).

## 1. YAML only (about 5 minutes)

Start from a working template instead of a blank file:

```
magister new line greet
```

This writes `greet.line.yaml` and `greet.answers.yaml`. The line looks like this:

<!-- doc-test: greet.line.yaml -->
```yaml
name: greet
version: 1
budget_usd: 1.0
max_tokens: 800            # the most an agent may answer (needed for the worst-case budget)
stations:
  - id: draft
    kind: agent
    handler: builtin.prompt_agent
    prompt:
      system: You write short, plain answers for a busy team.
      instructions: |
        Answer the request in the section "request" in at most three sentences.
        Then list up to three open questions.
      data:
        request: {path: initial.request, max_bytes: 4000}
      output: answer
      output_schema:
        type: object
        properties:
          text: {type: string, maxLength: 1000}
          questions: {type: array, maxItems: 3, items: {type: string, maxLength: 200}}
        required: [text, questions]

  - id: review              # a person approves, or rejects with a note the agent reads
    kind: gate
    reviews: [draft]
    on_reject: draft
    max_retries: 2
```

What each part does:

- `instructions` are sent to the model exactly as written. **Data never goes inside them**:
  each entry of `data` is sent in its own labelled section after the instructions, so a
  document cannot pretend to be an instruction. Paths are `initial.KEY` (what the run starts
  with) or `inputs.STATION.ARTIFACT.FIELD` (what an earlier station released; list the station
  in `inputs:`).
- `output_schema` is the shape of the answer (a small part of JSON Schema: object, array,
  string, number, integer, boolean, enum). Every string gets a length limit and every list a
  size limit, so the largest answer, and so the worst-case cost, can be computed. An answer that
  does not match is sent back once (`repairs: 1`); then the station fails.
- The prompt and the schema are part of the line's **fingerprint**: change a word and it is a
  new version of the line in the audit trail.

Check it without running it:

```
magister check greet.line.yaml
```

Run it. At the gate you are asked to approve or reject and who you are (someone other than
the person who started the run: **separation of duties**):

```
magister run greet.line.yaml --as alice --input request="Plan the team offsite"
```

Without `--answers`, every agent gets a generic answer that matches its schema. With the
answers file, the simulated agent can react to your note:

<!-- doc-test: greet.answers.yaml -->
```yaml
draft:
  - {text: "A first draft.", questions: ["Who is the audience?"]}
  - when: ["shorter"]
    section: feedback
    answer: {text: "A shorter draft.", questions: []}
```

For scripts and CI, give the decisions in a file:

<!-- doc-test: decisions.yaml -->
```yaml
- {gate: review, by: vera, decision: reject, note: make it shorter}
- {gate: review, by: vera, decision: approve}
```

<!-- doc-test: run -->
```
magister run greet.line.yaml --as alice --input request="Plan the team offsite" --answers greet.answers.yaml --decisions decisions.yaml --db audit.db
magister audit verify --db audit.db
```

The names you type in the CLI are **not checked**: the CLI is for trying a line. For real
decisions by real people, host the line in the [Control Room](control-room.md):

```yaml
# server config (magister serve --config server.yaml)
line_files:
  - file: greet.line.yaml
    title: Team answers
    initial: {request: "Plan the team offsite"}
```

The line then appears as `greet` (simulated) and, when every request it can send has a bound,
`greet_live`, which runs only if `live_lines` names it ([Real models](models.md)). Every run
started in the Control Room begins with the `initial:` data written in this entry: people do
not type their own. With a real
model, `magister run --live --provider NAME` and the server both use the line's computed worst
case as the run budget unless you give one.

## 2. As a library (about 5 minutes)

When a station needs code, write it in Python. A whole line in about 15 lines:

<!-- doc-test: hello.py -->
```python
from magister import Engine, LineDef, Principal, Role, SimulatedLLM, StationContext

LINE = LineDef.from_yaml("""
name: hello
version: 1
budget_usd: 1.0
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: review, kind: gate, reviews: [draft]}
""")


def draft(ctx: StationContext) -> dict:
    return {"text": ctx.llm.complete(system="You draft.", prompt=ctx.initial["topic"]).text}


engine = Engine({"draft": draft}, llm=SimulatedLLM({"draft": ["Hello, line."]}), simulated=True)
run = engine.start(LINE, triggered_by=Principal.human("bob", Role.MANAGER), initial={"topic": "hi"})
print(run.status)  # RunStatus.AWAITING_GATE
```

The run waits at the gate: gates never approve themselves. A person decides, and must not be
the one who started the run:

<!-- doc-test: hello.py (continued) -->
```python
gate = run.pending_gate
engine.decide(
    run,
    gate.id,
    principal=Principal.human("vera", Role.VALIDATOR),
    decision="approve",
    seen_sha256=dict(gate.content_sha256),  # binds the decision to what vera saw
)
print(run.status)  # RunStatus.COMPLETED
print(run.audit.verify()[:16])  # the head of the audit chain
```

To save the approved result as a file in a folder, still without Python, see
[Save approved results](save-results.md).

You can mix the two: a YAML line with built-in agents and your own Python tools. Put them in a
file that defines `HANDLERS = {"name": function}` and pass it with `--handlers my_tools.py`
(or `handlers:` in `line_files`). Tools that write or call out must say so
(`side_effect: write` or `external`), and the line is refused at load if an AI answer could
reach them without a gate. Those declarations are trusted: a tool that says `read` and writes
is outside what Magister can see. When the YAML and the handlers file come from different
people, whoever hosts the line should review the handlers file before using it.

`magister run` and the Control Room **import** the handlers file, so its code runs: use only a
file you trust. `magister check` runs nothing. It reads the names in `HANDLERS` without
importing the file, so there `HANDLERS` must be a dict literal at the top level of the
file.

The same YAML line from Python:

<!-- doc-test: yaml-in-python.py -->
```python
from magister import Engine, Principal, Role
from magister.builtins import builtin_handlers, simulated_model
from magister.line import load_line

line = load_line("greet.line.yaml")
engine = Engine(builtin_handlers(line), llm=simulated_model(line), simulated=True)
run = engine.start(
    line, triggered_by=Principal.human("alice", Role.MANAGER), initial={"request": "hi"}
)
print(run.status)  # RunStatus.AWAITING_GATE
```

## Next

- [Document triage](../examples/document-triage/README.md): a YAML-only line that reads an
  uploaded document with `builtin.document_reader`, has a person answer the agent's questions
  at a gate, then runs two workers at the same time.
- [Concepts](concepts.md): stations, gates, Andon, audit.
- [Guarantees](guarantees.md): what the engine enforces, and what it does not.
- [Real models](models.md): providers, keys and budgets.
- [Packs](packs.md): when a line needs its own Python package (data generators, demos).

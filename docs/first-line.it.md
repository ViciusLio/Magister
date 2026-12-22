# La tua prima linea in 10 minuti

🇬🇧 [English](first-line.md)

Una **linea** è una sequenza di stazioni: agenti che interrogano un modello, strumenti che
eseguono codice e **gate** dove una persona approva o respinge. Magister controlla la linea
quando la carica (per esempio: nessuna risposta di un'AI può arrivare a uno strumento che scrive
senza passare prima da un gate), la esegue, la ferma quando supererebbe il budget e scrive ogni
passo in un registro di audit con catena di hash.

Una linea si costruisce in due modi. Entrambi passano esattamente gli stessi controlli.

1. **Solo YAML**: le istruzioni dell'agente e il formato della risposta sono scritti nel file
   della linea ([ADR 0028](adr/0028-lines-without-a-pack.md)). Niente Python.
2. **Come libreria**: una linea YAML più una funzione Python per ogni stazione.

Tutto quello che segue usa il **modello simulato**: nessuna chiave API, niente fatturato. I
blocchi di codice di questa pagina sono eseguiti dai test (`tests/test_first_line_docs.py`),
quindi funzionano.

Installazione: `pip install -e .` da un checkout (Python 3.10 o successivo).

## 1. Solo YAML (circa 5 minuti)

Parti da un modello funzionante invece che da un file vuoto:

```
magister new line greet
```

Il comando scrive `greet.line.yaml` e `greet.answers.yaml`. La linea è questa:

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

Cosa fa ogni parte:

- `instructions` arriva al modello esattamente come è scritto. **I dati non finiscono mai
  dentro le istruzioni**: ogni voce di `data` è inviata in una sua sezione etichettata dopo le
  istruzioni, così un documento non può fingersi un'istruzione. I percorsi sono `initial.CHIAVE`
  (i dati con cui parte l'esecuzione) oppure `inputs.STAZIONE.ARTEFATTO.CAMPO` (quello che una
  stazione precedente ha rilasciato; la stazione va elencata in `inputs:`).
- `output_schema` è la forma della risposta (una piccola parte di JSON Schema: object, array,
  string, number, integer, boolean, enum). Ogni stringa ha un limite di lunghezza e ogni lista
  un limite di elementi, così si può calcolare la risposta più grande e quindi il costo nel caso
  peggiore. Una risposta che non rispetta lo schema viene rimandata una volta (`repairs: 1`);
  poi la stazione fallisce.
- Il prompt e lo schema fanno parte dell'**impronta** (fingerprint) della linea: cambi una
  parola ed è una nuova versione della linea nel registro di audit.

Controllala senza eseguirla:

```
magister check greet.line.yaml
```

Eseguila. Al gate ti viene chiesto se approvi o respingi e chi sei (una persona diversa da chi
ha avviato l'esecuzione: **separazione dei compiti**):

```
magister run greet.line.yaml --as alice --input request="Plan the team offsite"
```

Senza `--answers` ogni agente riceve una risposta generica che rispetta il suo schema. Con il
file delle risposte, l'agente simulato può reagire alla tua nota:

<!-- doc-test: greet.answers.yaml -->
```yaml
draft:
  - {text: "A first draft.", questions: ["Who is the audience?"]}
  - when: ["shorter"]
    section: feedback
    answer: {text: "A shorter draft.", questions: []}
```

Per script e CI, scrivi le decisioni in un file:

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

I nomi che scrivi nella CLI **non sono verificati**: la CLI serve a provare una linea. Per
decisioni vere prese da persone vere, ospita la linea nella [Control Room](control-room.md):

```yaml
# configurazione del server (magister serve --config server.yaml)
line_files:
  - file: greet.line.yaml
    title: Team answers
    initial: {request: "Plan the team offsite"}
```

La linea compare come `greet` (simulata) e, quando ogni richiesta che può inviare ha un limite,
come `greet_live`, che parte solo se `live_lines` la nomina ([Modelli reali](models.it.md)).
Ogni esecuzione avviata nella Control Room parte con i dati `initial:` scritti in questa voce:
le persone non li inseriscono.
Con un modello reale, `magister run --live --provider NOME` e il server usano come budget
dell'esecuzione il caso peggiore calcolato dalla linea, se non ne indichi uno.

## 2. Come libreria (circa 5 minuti)

Quando una stazione ha bisogno di codice, la scrivi in Python. Una linea intera in circa 15 righe:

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

L'esecuzione si ferma al gate: un gate non si approva mai da solo. Decide una persona, che non
deve essere quella che ha avviato l'esecuzione:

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

Per salvare il risultato approvato come file in una cartella, sempre senza Python, vedi
[Salvare i risultati approvati](save-results.it.md).

Puoi mescolare i due modi: una linea YAML con agenti integrati e strumenti Python tuoi. Mettili
in un file che definisce `HANDLERS = {"nome": funzione}` e passalo con
`--handlers my_tools.py` (oppure `handlers:` in `line_files`). Gli strumenti che scrivono o
chiamano l'esterno devono dichiararlo (`side_effect: write` o `external`), e la linea viene
rifiutata al caricamento se una risposta di un'AI può raggiungerli senza un gate. Quelle
dichiarazioni sono date per vere: uno strumento che dice `read` e invece scrive è fuori da
quello che Magister può vedere. Quando il YAML e il file degli handler sono scritti da persone
diverse, chi ospita la linea dovrebbe esaminare il file degli handler prima di usarlo.

`magister run` e la Control Room **importano** il file degli handler, quindi il suo codice
viene eseguito: usa solo un file di cui ti fidi. `magister check` non esegue nulla. Legge i
nomi in `HANDLERS` senza importare il file, quindi lì `HANDLERS` deve essere un dizionario
letterale al livello più alto del file.

La stessa linea YAML da Python:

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

## Prossimi passi

- [Triage di documenti](../examples/document-triage/README.md): una linea solo YAML che legge
  un documento caricato con `builtin.document_reader`, fa rispondere a una persona alle domande
  dell'agente a un gate, poi esegue due worker in parallelo.
- [Glossario](glossary.it.md): stazioni, gate, Andon, audit.
- [Guarantees](guarantees.md): cosa il motore garantisce e cosa no.
- [Modelli reali](models.it.md): provider, chiavi e budget.
- [Packs](packs.md): quando una linea ha bisogno di un suo pacchetto Python (generatori di dati,
  demo).

# Triage di un documento, solo YAML

[English](README.md)

Una linea scritta solo in YAML (ADR 0028) che prende un documento caricato (ADR 0026). Non c'è
nessun pack Python e nessun codice Python.

1. **intake**: `builtin.document_reader` ricontrolla il file caricato e ne rilascia il testo come
   artefatto `document`.
2. **triage**: `builtin.prompt_agent` propone fino a cinque attività, ciascuna con un ruolo
   responsabile, ed elenca le domande aperte.
3. **plan_review**: una persona risponde alle domande rifiutando con una nota. L'agente
   ripianifica con quella nota. Quando il piano è giusto, la persona lo approva.
4. **brief** e **checklist** girano nello stesso momento (`parallel: workers`), entrambi sul
   piano approvato e sul documento.
5. **final_review**: una persona rivede entrambi gli output prima che la run finisca.

Nessuna stazione di questa linea scrive o chiama l'esterno: ogni output resta nella run, a
disposizione delle persone.

[supplier-onboarding-request.md](supplier-onboarding-request.md) è un documento sintetico:
ogni azienda, persona, data e importo è inventato. Il simulatore segue
[triage.answers.yaml](triage.answers.yaml). Il primo piano pone due domande. Quando la nota del
revisore nomina Finance, il secondo piano la usa.

## Da riga di comando

Dalla radice del repository:

```powershell
magister check examples/document-triage/triage.line.yaml
```

```powershell
magister run examples/document-triage/triage.line.yaml --as alice --file examples/document-triage/supplier-onboarding-request.md --answers examples/document-triage/triage.answers.yaml
```

La run chiede nel terminale ogni decisione di gate. Deve decidere una persona diversa da
`alice`. Per una run senza presidio, passa `--decisions` con un elenco YAML di
`{gate, by, decision, note}`. `tests/test_document_reader.py` la esegue così in CI.

Con `--live --provider NOME` il testo del documento viene inviato a quel provider di modelli.
Usa solo documenti che puoi condividere con lui. Solo documenti sintetici, o tuoi, finché la
conservazione dei file non è decisa ([Input di una run](../../docs/run-inputs.it.md)).

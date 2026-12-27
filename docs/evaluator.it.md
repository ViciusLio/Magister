# Il controllo automatico prima della persona (valutatore, fase 1)

[English](evaluator.md)

Un gate è il punto in cui decide una persona. Il **valutatore** rende quella decisione più
facile: prima che il gate si apra, l'output di una stazione può essere controllato da **codice**
e, se il controllo fallisce, rimandato alla stazione con le note del controllo. La persona
guarda così un lavoro che ha già superato le prove più ovvie. Progetto e decisioni:
[ADR 0027](adr/0027-automatic-evaluator-before-the-gate.md) (in inglese).

**Cosa non è.** Nella fase 1 il controllo è codice deterministico, non un modello. Il controllo
filtra; non approva mai. L'ultimo tentativo arriva sempre al gate e decide sempre una persona.
Un giudice AI (un modello che valuta il lavoro) è la fase 2 e non è costruito.

## Cosa succede

1. Una stazione `agent` o `inspector` rivista da un gate dichiara un blocco `evaluate:`.
2. Quando la stazione finisce, il motore esegue sul suo output il controllo indicato.
3. Se il controllo fallisce, il tentativo è segnato `returned` e la stazione riparte con le note
   del controllo, fino a `max_auto_retries` volte (da 1 a 3).
4. Il ciclo si ferma se il controllo passa, se i tentativi sono finiti, se un tentativo non
   migliora, se il valutatore dà errore o se un tentativo è troppo grande per essere rimandato.
   In ogni caso l'ultimo tentativo va al gate.
5. La pagina del gate mostra ogni tentativo, il verdetto del controllo e le differenze. La
   decisione della persona registra l'hash di ciò che ha visto, e il motore rifiuta una
   decisione con un hash diverso.

```yaml
stations:
  - id: legal_review
    kind: agent
    handler: dd.legal_review
    evaluate:
      max_auto_retries: 1          # obbligatorio, da 1 a 3
      max_attempt_bytes: 16000     # obbligatorio: il tentativo più grande rimandato alla stazione
      check: dd.citations_check    # un handler registrato e deterministico
```

Un controllo dentro un gruppo parallelo deve essere dichiarato sicuro per il parallelo.

`magister run` stampa nel terminale gli stessi tentativi e verdetti prima di chiedere la decisione.

## Da vedere: la due diligence con il controllo delle citazioni

Il pack `packs/dd` contiene la linea `vendor_due_diligence_evaluated`: le stesse stazioni della
linea di due diligence, con il controllo delle citazioni su ciascuno dei tre revisori. Una
revisione che cita una pagina che il fascicolo non ha, o una citazione che non è in quella
pagina, torna una volta al suo revisore, dentro il suo ramo, prima che la persona a
`gate_reviews` la veda.

Gira nella Control Room con il modello simulato (la linea è ospitata quando `magister-dd` è
installato; vedi [Control Room](control-room.md)). Non esiste una demo da riga di comando. Il
controllo prova solo che le pagine citate esistono e contengono le citazioni; se
un'affermazione sia giusta resta una decisione della persona, e `check_citations` ferma comunque
la linea dopo il gate davanti a una citazione sbagliata.

## Costo e registri

- Il budget nel caso peggiore conta `1 + max_auto_retries` tentativi per una stazione valutata,
  quindi il limite è noto prima della run.
- FinOps riporta la rilavorazione automatica come `auto_rework_usd` ([FinOps](finops.it.md)).
- Nuovi record di audit: `evaluation.recorded`, `artifact.returned`, `evaluation.ended`. Le
  catene delle linee senza `evaluate:` restano identiche byte per byte
  ([Audit](audit.md#automatic-evaluation-before-a-gate-adr-0027), in inglese).

## Non ancora costruito

Il giudice AI (fase 2). Vedi la [roadmap](ROADMAP.md).

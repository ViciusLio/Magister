# Caso d'uso: la fabbrica che ha costruito Magister (modifica software orchestrata)

*English: [factory-that-built-magister.md](factory-that-built-magister.md)*

- Stato: **solo progetto**, per l'[ADR 0025](../adr/0025-orchestrated-lines-master-and-workers.md)
  (Proposed), che si appoggia all'[ADR 0016](../adr/0016-parallel-stations-in-one-run.md)
  (Accepted il 2026-12-18, non implementato). Niente di questo gira finché l'Architetto non
  accetta l'ADR 0025 e il motore non li supporta entrambi.
- Scopo: la demo di punta. Un agente master pianifica una modifica software, assegna compiti a
  worker di specifica, codice, test e revisione che lavorano in parallelo, un supervisore li
  controlla e un Architetto umano decide. È il modo in cui è stato costruito Magister stesso,
  trasformato in una linea governata.

## Come è stato costruito Magister, e come la linea lo rispecchia

| Nella costruzione di Magister (dicembre 2026) | Nella linea |
|---|---|
| Una sessione orchestratore pianificava il lavoro e lo divideva in compiti | la stazione **master** (agente AI, livello `large`) restituisce un piano a ogni round |
| Sessioni worker (persistenza, packaging, pack, viste, ...) lavoravano in contemporanea | i compiti dei **worker**, di tipi dichiarati, girano in parallelo in un'**ondata** |
| I worker riferivano all'orchestratore | ogni compito e ogni risultato è un artefatto che passa dal master; nessun canale diretto |
| Un agente supervisore controllava i worker | l'ispettore **supervisor**, eseguito dal motore dopo ogni ondata, consultivo |
| Un secondo modello rivedeva ciò che toccava gate, audit o budget | il tipo **reviewer**, che deve usare un modello diverso da quello del coder (`different_model_from`) |
| L'Architetto umano decideva | il gate sul piano e il **gate finale**, decisi da una persona |
| Le pull request si aprivano su GitHub, mai unite da un agente | `open_pr` dopo il gate di rilascio, come nel pack sdlc |
| Le sessioni condividevano anche una cartella di note | **non** nella linea: un canale fra pari nasconderebbe influenze all'audit (ADR 0025, sezione 3) |

## La linea

Collocazione proposta: il **pack sdlc** esistente (`magister-sdlc`, ADR 0011), come seconda linea
`orchestrated_change` accanto a `change_request_to_pr`. Riusa del pack `ticket` (perimetro e
percorsi ammessi presi dal ticket, non dal modello), `sandbox_test` (controlli dietro il confine a
utente separato dell'ADR 0014), `change_summary` e `open_pr`.

La bozza YAML è nella [versione inglese](factory-that-built-magister.md#the-line-yaml-sketch)
(identificativi e commenti in inglese, come in ogni linea del repository). In sintesi:

| Stazione | Tipo | Cosa fa |
|---|---|---|
| `ticket` | tool (`read`) | ticket validato, percorsi ammessi, hash di base (ADR 0011) |
| `master` | agent `large` con blocco `orchestrates:` | pianifica i round, assegna compiti, raccoglie, decide |
| `gate_architect` | gate | gate finale: la modifica e ogni artefatto AI non ancora approvato nella sua chiusura `derived_from`; `on_reject: master`, `max_retries: 1` |
| `sandbox_test` | tool (`external`) | esegue i test approvati sulla patch approvata (ADR 0014) |
| `change_summary` | tool (`read`) | riassunto per il rilascio |
| `gate_release` | gate | rivede il riassunto prima della PR |
| `open_pr` | tool (`external`) | apre la pull request |

Il blocco `orchestrates:` del master: `max_workers: 4`, `max_rounds: 4`, `max_tasks: 10`,
`plan_gate: every_round`, `results_gate: false`, `on_worker_failure: report_to_master`,
`supervisor: supervisor`, e i tipi di worker:

| Tipo | Stazione | Livello | Tetto compiti |
|---|---|---|---|
| `spec_writer` | agent | `large` | 2 |
| `coder` | agent | `large` | 4 |
| `test_writer` | agent | `small` | 2 |
| `reviewer` | agent | `review` (un altro provider), `different_model_from: [coder]` | 2 |
| `supervisor` | inspector | `small` | uno per ondata |

- Il livello `review` è mappato nella configurazione dei modelli su un provider diverso da
  `large`; se i due finiscono sullo stesso modello, la run è rifiutata all'avvio.
- I worker leggono e propongono soltanto. I test sono **scritti** dai worker ed **eseguiti** solo
  da `sandbox_test`, dopo l'approvazione dell'Architetto: il codice scritto da un modello non gira
  mai prima che una persona l'abbia visto.
- `sandbox_test` e `open_pr` leggono `master`, che `gate_architect` rivede prima di loro: la regola
  statica sugli effetti collaterali regge, e la chiusura del gate finale copre ciò che hanno fatto
  i worker.

## Una run, round per round (la storia della prova generale)

Ticket: "aggiungere l'esportazione CSV al modulo report", percorsi ammessi `report/export.py`,
`report/cli.py`, `tests/test_export.py`.

| Round | Piano del master (approvato al gate sul piano) | Ondata (in parallelo) | Verdetto del supervisore |
|---|---|---|---|
| 1 | dividere la specifica: formato di esportazione, opzione da riga di comando | `spec_writer` x2 | specifiche coerenti |
| 2 | scrivere il codice delle due parti e i test per entrambe | `coder` x2, `test_writer` x2: **quattro schede accese** | a un test manca il caso del report vuoto |
| 3 | rivedere le due patch (altro modello); un `coder` aggiunge il test del report vuoto | `reviewer` x2, `coder` x1 | nessun problema aperto |
| 4 | `done`: il pacchetto finale della modifica | — | — |

Compiti usati: 2 + 4 + 3 = 9 su 10; `coder` 3 dei suoi 4. Al round 3 il master non ha chiesto un
terzo compito `test_writer`: il tetto di quel tipo (2) era esaurito, e un piano oltre un limite
viene rifiutato e fa fallire la run (ADR 0025, sezione 4; storia di caos 1).

A `gate_architect` l'Architetto vede il pacchetto finale e, espansi, le due specifiche, le tre
patch, i due test, le due revisioni e i tre verdetti del supervisore, ognuno con modello, costo e
hash, più il grafo dei messaggi (chi ha mandato cosa a chi). Se approva: la sandbox esegue i test,
il gate di rilascio mostra il riassunto, `open_pr` apre la pull request.

## Gate e persone

- **Gate sul piano** a ogni round (Validatore o Architetto): approva, modifica o rifiuta un piano
  prima che parta qualsiasi worker.
- **`gate_architect`** (Architetto): l'intera modifica e tutto ciò che i worker hanno prodotto.
- **`gate_release`** (Validatore): i risultati dei test e il riassunto, prima di aprire la PR.
- Chi ha aperto il ticket (e avvia la run) non può approvare alcun gate. Con
  `distinct_approvers: [plan, end]` l'Architetto al gate finale deve essere diverso da chi ha
  approvato i piani (facoltativo).
- Supervisore e revisori sono agenti: informano, non decidono mai.

## Budget del caso peggiore

Limiti per chiamata a titolo d'esempio: **large $0,10**, **review $0,10**, **small $0,005**; una
richiesta e una riparazione del JSON per chiamata (x2), come conta l'ADR 0024.

| Chi | Limite | Chiamate | Caso peggiore |
|---|---|---|---|
| master | (4 round + 1 finale) x 2 | 10 | $1,00 |
| `spec_writer` | 2 compiti x 2 | 4 | $0,40 |
| `coder` | 4 compiti x 2 | 8 | $0,80 |
| `test_writer` | 2 compiti x 2 | 4 | $0,02 |
| `reviewer` | 2 compiti x 2 | 4 | $0,40 |
| supervisore | 4 ondate x 2 | 8 | $0,04 |
| **Una orchestrazione** | | 38 | **$2,66** |
| **Linea** (`gate_architect` può rimandarla indietro una volta) | x 2 | 76 | **$5,32** |

- Ondata più grande, prenotata prima che parta (ADR 0016): 4 compiti x 2 x $0,10 = **$0,80**.
- Il limite live del pack sdlc di 1 USD per run (ADR 0024, punto 5) rifiuta questo caso peggiore
  senza `--allow-low-budget`: una delle decisioni per l'Architetto (ADR 0025, conseguenze).
- Una run normale costa molto meno: i limiti contano ogni riparazione e ogni nuovo tentativo.

## Cosa mostra la Control Room

Una stella, non una catena: il master al centro, il contatore dei round, i worker dell'ondata in
corso intorno, ogni messaggio come una freccia che passa **dal** master.

```
 run oc-21b9  orchestrated_change   round 2/4   compiti 6/10   speso $0.21 / $5.32
 ───────────────────────────────────────────────────────────────────────────────
                       ┌────────── master (large) ──────────┐
                       │ piano r2 ✓ approvato dall'architetto│
                       └──┬──────────┬──────────┬────────┬──┘
                  compito │  compito │  compito │compito │
            ┌─────────────▼┐ ┌───────▼──────┐ ┌─▼──────────┐ ┌▼───────────┐
            │ coder t3   ● │ │ coder t4   ● │ │ tests t5 ● │ │ tests t6 ✓ │   ← quattro schede
            │ large $0.04  │ │ large $0.05  │ │ small      │ │ small      │     accese insieme
            └──────────────┘ └──────────────┘ └────────────┘ └────────────┘
            supervisore: attende l'ondata   ·   prossimo: gate sul piano r3
```

- la scheda del master, i contatori di round e compiti rispetto ai limiti, il budget rispetto al
  caso peggiore;
- una scheda per ogni worker al lavoro, con tipo, livello e costo; il verdetto del supervisore
  dopo ogni ondata;
- il grafo dei messaggi ricostruito dalla catena (`message.sent`), così il pubblico vede che non
  esiste un canale laterale;
- l'Andon fa diventare rossi il master e tutti i worker al loro prossimo controllo.

## Storie di caos

1. **Piano oltre i limiti:** il master chiede un quinto compito in parallelo (o un terzo compito
   `test_writer`); il piano è rifiutato, viene scritto `orchestration.refused`, la run fallisce.
   Il limite ha retto.
2. **Guasto di un worker, riferito al master:** la risposta di un coder viola lo schema; con
   `report_to_master` il master vede un risultato fallito e riassegna il compito al round
   successivo (conta in `max_tasks`); il gate finale elenca il compito fallito.
3. **Stesso modello:** la configurazione dei modelli mappa `review` sullo stesso modello di
   `large`; la run è rifiutata prima di qualsiasi record (`different_model_from`).
4. **Budget:** un picco di costo nell'ondata dei coder ferma tutti i worker e il master al loro
   prossimo controllo; il Manager rilascia con budget aggiuntivo; ripartono solo i worker che non
   avevano finito.

## Confronto con la due diligence, e ordine di costruzione

| | [Due diligence](parallel-agents.it.md) | La fabbrica che ha costruito Magister |
|---|---|---|
| Motore | solo ADR 0016 (gruppo statico) | ADR 0016 + ADR 0025 (master, round, messaggi) |
| Agenti | 3 revisori fissi, 1 ispettore | 1 master, fino a 4 worker per ondata, 4 tipi, un supervisore |
| Chi decide il lavoro | l'autore della linea | il master, entro i limiti e con un gate sul piano |
| Caso peggiore (esempio) | $2,36 (budget demo live $3) | $5,32 |
| Decisioni umane | 2 gate | un gate sul piano per round, il gate finale, il gate di rilascio |
| Effetti collaterali | archiviare un rapporto | eseguire test, aprire una pull request (confine ADR 0014) |
| Storia per il pubblico | "tre specialisti insieme" | "come è stato costruito questo prodotto, sotto governo" |

**Ordine di costruzione raccomandato:**

1. **ADR 0016 e la due diligence.** La modifica più piccola del motore contiene le parti difficili
   che servono a entrambi: l'esecutore dei passi, la prenotazione del budget della run, lo
   scheduler deterministico, l'annullamento e i record di audit. La demo è pronta presto ed è
   facile da seguire.
2. **ADR 0025 sopra, e questa linea di punta** nel pack sdlc, prima con un **master tool
   deterministico** (un piano fisso in codice: specifiche, poi codice e test, poi revisioni), che
   mette alla prova round, messaggi, limiti e chiusura del gate finale senza un pianificatore AI.
3. **Poi il master AI** (`kind: agent`), con il gate sul piano a ogni round.

## Cosa non si decide qui

La semantica del motore è negli ADR 0025 e 0016 e nelle loro domande all'Architetto. Il codice del
pack (prompt, schemi, script, viste della Control Room) si costruisce solo dopo che entrambi sono
accettati.

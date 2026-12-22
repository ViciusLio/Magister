# FinOps: costi e output consegnato

*[English](finops.md)*

`magister costs` è un controllore tecnico ed economico delle linee. Risponde a due domande con
prove, non con stime:

- **Efficienza**: quanto è costato il lavoro (spesa sui modelli, token, chiamate, latenza,
  chiamate fallite)?
- **Efficacia**: quanta parte di quel lavoro è uscita dalla linea come output consegnato, e
  quanta è stata rilavorazione, fermata da un controllo, o non ha comprato nulla?

Legge il [registro di audit](audit.md) e nient'altro. Lavora offline e in sola lettura: non
cambia mai una run, un budget, un prezzo o un modello. Le raccomandazioni sono consigli per il
Manager e l'Architetto; **decide una persona, Magister non applica nulla**.

```bash
magister costs report    --db audit.db [--db altro.db ...] [--by run|line|station|provider|model]
                         [--run ID | --line NOME] [--since DATA] [--format table|json|csv]
magister costs recommend --db audit.db [...] [--min-reviews 5] [--min-runs 3]
                         [--expensive-usd-per-mtok 2.0] [--format table|json|csv]
```

`--db` si può ripetere (ogni cartella di `magister demo data` ha il suo `audit.db`); senza,
legge `./magister.db` (il database predefinito della Control Room). `--since` accetta
`AAAA-MM-GG` (mezzanotte UTC) o una data-ora ISO 8601 e la confronta con l'ora di
`run.started`. `--key-file` controlla anche le firme HMAC, come `magister audit verify`.

## Prima le prove: verificare, poi contare

Ogni run viene verificata con lo stesso controllo di `magister audit verify` prima di leggerne
un solo numero.

- Una run la cui catena **non si verifica** (record alterati, riordinati, firma sbagliata, riga
  illeggibile) **non contribuisce alcun numero**. È elencata come `UNTRUSTED` con il motivo, i
  suoi numeri restano fuori da ogni riga e totale, il JSON dice `"trustworthy": false` e il
  comando esce con stato 2. I filtri per linea o data non la nascondono: anche la sua linea e
  la sua ora di inizio non sono affidabili.
- Una run i cui record per chiamata non sommano al costo del record di chiusura è elencata come
  `MISMATCH` (stato 2). Non dovrebbe mai succedere; se succede, qualcosa ha scritto la catena
  fuori dal motore.
- Una run senza record di chiusura è elencata come `OPEN` (ancora in corso, o interrotta): si
  mostrano i numeri fin lì. Il troncamento si può dimostrare solo con una testa conservata
  altrove (`magister audit verify --expect-head`).

Stato di uscita: 0 ogni run verificata e riconciliata, 2 almeno una no, 1 input errato (nessun
database di audit, nessuna run, una data che non è una data). Il database è aperto in sola lettura: non
viene mai creato né modificato. Se è bloccato, o lasciato a metà da un crash, vedi
[A database that cannot be read](audit.md#a-database-that-cannot-be-read) (in inglese).

## Definizioni

Gli importi sono dollari USA come registrati dal motore. La "spesa" comprende sempre gli
addebiti delle chiamate fallite.

| Metrica | Definizione esatta (record di audit da cui si calcola) |
|---|---|
| `spend_usd` | somma di `llm.call.cost_usd` + somma di `llm.call_failed.charged_usd` + `station.failed.charged_usd` quando nessun `llm.call_failed` subito prima ha registrato lo stesso addebito (il motore li scrive entrambi per un solo errore; il secondo da solo vuol dire che il record della chiamata non si è potuto scrivere) |
| `calls` | numero di record `llm.call` (chiamate riuscite, comprese le `json_repair`) |
| `failed_calls`, `failed_charged_usd` | chiamate fallite addebitate e i loro addebiti |
| `tokens_in`, `tokens_out` | somme su `llm.call` |
| `avg_latency_ms` | media di `latency_ms` su `llm.call` |
| `usd_per_mtok` | prezzo medio osservato: spesa delle chiamate riuscite / (token in + out) × 10^6 |
| `unknown_price_share` | spesa dei `llm.call` con `cost_basis` diverso da `priced` (o `cost_known: false`) / spesa. Quelle chiamate sono state addebitate a `assume_price` o al tetto per chiamata ([Modelli reali](models.md)), non a un prezzo noto |
| tentativo | un `station.started` e tutto ciò che segue fino al successivo avvio della stessa stazione; i `llm.call` sono assegnati in base al campo `station` |
| `approvals`, `rejections`, `edits` | record `gate.decided` per decisione, contati una volta per ogni stazione i cui artefatti la decisione riguardava |
| `first_pass_rate` | fra i tentativi esaminati a un gate, la quota la cui prima decisione è stata `approve` (una modifica non è un passaggio) |
| run consegnata | una run finita con `run.completed` che ha consegnato almeno un output. Una run finita `failed`, `rejected` o non finita non ha consegnato nulla |
| output consegnato | in una run consegnata, un artefatto approvato a un gate (in `gate.decided.resulting`, non sostituito da una modifica) o rilasciato senza gate, che **nessuna stazione successiva ha consumato** (`station.started.consumed`) e che non è prodotto da una stazione `inspector`. È ciò che è uscito dalla linea: nelle demo data, spec e pm, l'unico artefatto della stazione finale `catalogue` o `publish`. Le approvazioni intermedie non sono output |
| `delivered_runs`, `delivery_rate` | run consegnate, e run consegnate / run. Per una stazione: le run a cui ha partecipato che hanno consegnato |
| `delivered_outputs` | output consegnati nell'ambito (per una stazione: quelli che ha prodotto) |
| `cost_per_output_usd` | `spend_usd` / `delivered_outputs`, per run, linee e totali. **Vuoto quando nulla è stato consegnato**: una run che non ha consegnato nulla non ha costo per output e viene dopo ogni run che ha consegnato |
| `failed_stations` | record `station.failed`: un controllo deterministico che ha rifiutato (per esempio un passo di pubblicazione che non pubblica lavoro incoerente) o un errore |
| categoria di un tentativo | la spesa di ogni tentativo va in esattamente una delle quattro categorie qui sotto, quindi `useful + rework + prevented + no_output = spesa` |
| `prevented_usd` | spesa dei tentativi di stazioni `inspector` (`station.started.kind`) il cui rilievo è stato respinto a un gate o che sono stati rifatti dopo un rifiuto: il controllo ha trovato un problema e ha fermato lavoro sbagliato. È valore, non spreco |
| `rework_usd` | spesa degli altri tentativi il cui output è stato respinto a un gate, più i tentativi rifatti perché un rifiuto ha rimandato indietro la linea (un altro tentativo della stessa stazione avviato dopo un rifiuto) |
| `no_output_usd` | spesa che non ha comprato alcun output consegnato: **tutti** i tentativi restanti di una run che non ha consegnato nulla, e i tentativi di una run consegnata che non hanno prodotto artefatti (li ha fermati l'Andon) |
| `useful_usd` | il resto: spesa delle run consegnate andata in ciò che è stato consegnato |
| `stopped_usd` | la parte di `no_output_usd` spesa in tentativi che non hanno prodotto alcun artefatto (fermati dall'Andon, o falliti) |
| `rework_share`, `waste_share` | `rework_usd` / spesa, e (`rework_usd` + `no_output_usd`) / spesa |
| `budget_utilisation` | spesa / budget. Il budget è `run.started.budget_usd`, sostituito da `andon.released.budget_usd` quando un manager ha concesso budget extra. Per una linea, somma delle spese su somma dei budget |
| `model_spend` | `simulated`, `live` o `mixed`: se il modello era simulato (dalla provenienza della run, [ADR 0008](adr/0008-run-provenance-model-and-people.md); per le righe provider e modello, dal nome del provider) |

Dimensioni: `run`, `line`, `station` (`linea/stazione`), `provider`, `model`
(`provider/modello`). Le decisioni ai gate e gli output appartengono a stazioni e run, non ai
modelli: le righe provider e modello mostrano solo spesa, uso e le quattro categorie di spesa.
Le tabelle per run e per linea (e le `rows` del JSON) sono ordinate per efficienza: prima le run
che hanno consegnato, per costo per output, poi quelle che non hanno consegnato nulla
(`magister.finops.Report.ranking`). La catena di
controllo del motore (Andon globale, avvii rifiutati) non ha spesa e viene saltata.

## Output JSON e API Python

Entrambi gli output JSON iniziano con la chiave `format`: `magister.finops.report/2` per
`costs report`, `magister.finops.recommendations/2` per `costs recommend`. Il numero cambia
quando una chiave viene tolta o rinominata o cambia un significato; nuove chiavi si possono
aggiungere a parità di numero. Leggere `format` prima di tutto e rifiutare un numero che non si
conosce. Il CSV non ha versione: per l'automazione usare il JSON.

**Novità della /2** (rispetto alla /1): `accepted_ai_artifacts` e `cost_per_accepted_usd` sono
tolti. Contavano le approvazioni intermedie ai gate, quindi una run che approvava tutto e poi
non pubblicava nulla sembrava la più economica. Al loro posto ci sono `delivered_runs`,
`delivery_rate`, `delivered_outputs` e `cost_per_output_usd`. `no_output_usd` ora comprende tutta
la spesa delle run che non hanno consegnato nulla. La spesa delle stazioni `inspector` il cui
rilievo è stato respinto passa da `rework_usd` al nuovo `prevented_usd`. Nuovi: `useful_usd`,
`stopped_usd`, `waste_share`, `failed_stations`. Le righe per run e per linea sono ordinate per
efficienza. Nelle raccomandazioni, `cheaper_model_candidate` ora richiede run senza problemi di
qualità, e ci sono le nuove regole `fix_process_first` e `low_delivery`.

Da Python, `magister.finops.load_report(sources, run=, line=, since=, key=)` accetta qualunque
`AuditStore` (lo apre e lo chiude chi chiama) o il percorso di un database di audit SQLite
(aperto e chiuso qui), quindi lo stesso report funziona su ogni store che implementa il
protocollo. `recommend(report, Thresholds(...))` dà i consigli; `render(...)` e
`render_recommendations(...)` danno gli output qui sopra.

## Contratto sui record

Il report dipende da questi record e campi di audit, così come li scrive il motore
([Registro di audit](audit.md)); tutto il resto è ignorato. Valori mancanti o di tipo sbagliato
contano come zero o vengono saltati, mai come denaro. Una modifica a uno di essi deve cambiare
questo modulo e i suoi test.

| Record | Campi letti |
|---|---|
| ogni record | `seq`, `ts`, `run_id`, `type`, `actor`, `data`, `simulated`, `prev_hash`, `hash`, `mac` (verifica e provenienza) |
| `run.started` | `line`, `budget_usd`, `control`, `model_simulated`, `people_simulated` |
| `station.started` | `station`, `kind` (`inspector` indica un controllo), `attempt`, `consumed` |
| `llm.call` | `station`, `provider`, `model`, `cost_usd`, `tokens_in`, `tokens_out`, `latency_ms`, `cost_basis`, `cost_known` |
| `llm.call_failed` | `station`, `provider`, `charged_usd` |
| `station.failed` | `station` (una run si è fermata lì), `charged_usd` |
| `artifact.proposed`, `artifact.released` | `artifact`, `ai_generated`; la stazione che lo produce da `actor` (`agent:<id>` o `tool:<id>`) |
| `artifact.edited` | `artifact`, `replaces` |
| `gate.decided` | `decision`, `artifacts`, `resulting` |
| `andon.pulled` | `reason` |
| `andon.released` | `budget_usd` |
| `run.completed`, `run.ended` | `status` (`completed` è l'unica fine che consegna), `cost_usd` |

## Raccomandazioni

`magister costs recommend` applica queste regole alle run verificate. Ogni voce indica la regola,
il soggetto, il consiglio e **i numeri su cui si basa**. Le voci con prove sotto il campione
minimo sono stampate a parte come "segnali con troppe poche prove".

| Regola | Scatta quando | Consiglio |
|---|---|---|
| `cheaper_model_candidate` | `first_pass_rate` di una stazione ≥ 0,9 e `usd_per_mtok` ≥ `--expensive-usd-per-mtok`, **e ogni run a cui ha partecipato ha consegnato, senza rifiuti, stazioni fallite né spesa prevenuta** (prove sufficienti da `--min-reviews` tentativi esaminati) | provare un modello più economico su un golden set di input passati e confrontare le approvazioni prima di cambiare |
| `fix_process_first` | gli stessi segnali di prezzo e approvazione, ma almeno una run della stazione ha avuto un problema di qualità (nulla consegnato, un rifiuto, una stazione fallita, un controllo che ha dovuto fermare il lavoro) | correggere prima il processo; un modello più economico non è una decisione da prendere su run che non consegnano |
| `low_delivery` | alcune run di una linea non hanno consegnato nulla | leggere perché sono finite (stazioni e controlli falliti, rifiuti, un validatore che approva tutto e poi un controllo rifiuta) e correggere il processo prima di cambiare modello o budget |
| `high_rework` | `rework_share` ≥ 0,25 (prove sufficienti da `--min-reviews`) | leggere le note di rifiuto; correggere il prompt o la specifica prima di comprare un modello più grande |
| `spend_without_output` | `stopped_usd` / spesa di una stazione ≥ 0,25 | guardare i motivi dell'Andon e i fallimenti prima di cambiare modelli o budget |
| `budget_tight` | una run fermata per `budget_exceeded`, o che ha usato ≥ 90% del budget (prove sufficienti da un arresto, o da `--min-runs` run) | capire prima il perché; alzare il budget solo se la spesa è il costo atteso del lavoro |
| `budget_far_above_spend` | ogni run di una linea con budget ne ha usato < 25% (`--min-runs` run) | un budget più vicino alla spesa reale ferma prima una run fuori controllo; lasciare margine |
| `unknown_prices` | un provider ha chiamate addebitate senza prezzo noto | aggiungere i prezzi del modello alla configurazione dei modelli |
| `failed_call_charges` | ≥ 10% della spesa di un provider addebitata per chiamate fallite | controllare timeout, `max_tokens` e lo stato del provider prima di alzare i budget |

Le soglie sono punti di partenza da tarare con i propri prezzi e volumi, non fatti sui modelli
(`magister.finops.Thresholds` in Python). In particolare "costoso" dipende dal proprio listino.
Un modello più economico è un'ipotesi: va validato su un golden set con gli stessi gate prima
di sostituire qualcosa.

### La patch di linea di `cheaper_model_candidate`

Una linea può indicare un livello di modello (tier) per stazione
([Modelli per stazione](models.it.md), ADR 0023), quindi `cheaper_model_candidate` arriva con la
modifica da provare, in YAML per il file della linea. È un'**ipotesi**: Magister non la applica
mai, e il JSON lo dice (`status: hypothesis`, `applied: false`). Un esempio (illustrativo: le
run della demo non fanno scattare questa regola, perché non tutte hanno consegnato):

```text
  line patch to try (a hypothesis, not applied):
    # Hypothesis from `magister costs recommend` (cheaper_model_candidate): NOT applied.
    ...
    stations:
      - id: profile
        model: small
```

Con `--format json` la voce ha un oggetto `patch` (`line`, `station`, `set: {model: small}`,
`yaml`, `status`, `applied`, `verify_with`); nessun'altra regola ce l'ha, quindi le altre voci
non cambiano forma. Per verificarla: definire `small` nel file dei modelli (`tiers:`), eseguire
la copia modificata della linea sugli stessi input passati, con gli stessi gate (una *shadow
run*), e confrontare `first_pass_rate` e note di rifiuto delle due run con
`magister costs report --by station`. Applicarla vuol dire modificare il file della linea, il
che ne cambia l'impronta: nell'audit le run di prima e di dopo restano distinguibili.

## Limiti

- **Le run simulate hanno costi simulati.** Il simulatore addebita 0,01 USD ogni 1000 token e
  `--chaos` moltiplica una chiamata. Mostrano il metodo, non prezzi reali; ogni riga e
  raccomandazione basata su di esse lo dice (`simulated`).
- **I prezzi vengono dalla configurazione.** Per i modelli reali la spesa è quella addebitata dal
  motore ai prezzi della configurazione dei modelli ([Modelli reali](models.md)). Non è la
  fattura del provider: va confrontata con la fattura e con la console del provider. Le chiamate
  senza prezzo noto sono contate al prezzo presunto o al tetto e segnalate da
  `unknown_price_share`.
- **L'attribuzione è per tentativo.** Un rifiuto rimanda indietro il lavoro; la spesa del
  tentativo respinto è rilavorazione. Le stazioni a monte che non vengono rieseguite non sono
  contate come rilavorazione, anche se il loro output ha portato al rifiuto.
- **Consegnato è un fatto sulla run, non una prova di qualità.** Un validatore che approva tutto
  fa passare ogni gate; il report conta un output solo quando è uscito dalla linea, quindi un
  controllo successivo che rifiuta (come nelle demo data, spec e pm) si vede come una run che
  non ha consegnato nulla. Una linea senza un controllo così può comunque consegnare lavoro
  sbagliato a basso costo: leggere i numeri insieme alle note di rifiuto e al comportamento dei
  validatori.
- **Che cos'è un controllo.** Solo le stazioni `inspector` contano come controlli per
  `prevented_usd`. Uno strumento deterministico che rifiuta è gratuito; compare come arresto in
  `failed_stations` e come `no_output_usd` di tutta la run. Il report non distingue un rifiuto da
  un crash: leggere l'errore nel record `station.failed` della run.
- **Il report conta i database che gli si passano.** Il registro di spesa per provider
  (`spend_ledger`) conta tutte le run che lo condividono, anche in altri database.
- **Nessuna telemetria.** Il report è una lettura offline di record già esistenti; non emette
  span né metriche. Le metriche di costo in tempo reale sono quelle del motore
  (`magister.llm.cost`, vedi [Osservabilità](observability.md)).

## Demo

Due run della demo dati con validatori diversi, ciascuna nella sua cartella, poi il report e le
raccomandazioni:

```bash
magister demo data --persona careful --out demo-careful
magister demo data --persona hasty   --out demo-hasty
magister costs report    --db demo-careful/audit.db --db demo-hasty/audit.db --by run
magister costs report    --db demo-careful/audit.db --db demo-hasty/audit.db --by station
magister costs recommend --db demo-careful/audit.db --db demo-hasty/audit.db
```

Cosa guardare:

- Il validatore attento respinge il primo insieme di regole (scarta i rimborsi). Quel tentativo
  (0,00311 USD) è **rilavorazione**. La run consegna un output, la voce di catalogo, quindi il
  costo per output è tutta la spesa, 0,01098 USD (utile 0,00787 + rilavorazione 0,00311).
- Il validatore frettoloso approva le regole sbagliate; l'ispettore le segnala e il validatore
  respinge al gate di pubblicazione. La run non consegna nulla: nessun costo per output, gli
  0,00144 USD dell'ispettore sono **prevenzione** (il controllo ha fatto il suo lavoro) e gli
  altri 0,00583 USD sono spesa **senza output**. La run attenta è prima in classifica.
- `recommend` dà `low_delivery` sulla linea (1 run su 2 ha consegnato) e `fix_process_first` su
  `profile`. Quella stazione passa sempre il gate su un modello "costoso", ma le sue run hanno
  problemi, quindi non si propone un modello più economico. `high_rework` su `propose_rules` è un
  segnale con troppe poche prove (3 tentativi esaminati, sotto `--min-reviews 5`).
- Aggiungere `magister demo data --persona rubberstamp --out demo-rubberstamp`. Approva tutto
  (tasso di primo passaggio 1,0), poi il catalogo rifiuta di pubblicare dati che non tornano con
  le fonti. La run non consegna nulla, tutti gli 0,00727 USD sono senza output, ed è ultima
  insieme alla run frettolosa. Le demo spec e pm si comportano allo stesso modo con
  `--persona rubberstamp`.
- Aggiungere una run con `--chaos` (`--out demo-chaos`): il picco di costo compare come
  `stopped_usd` e `no_output_usd` su `generate_tests` (l'Andon ha fermato quel tentativo, non è
  stato respinto) e scatta `budget_tight` con `budget_stops=1`.
- Cambiare un byte di un record in un database (per esempio con la shell `sqlite3`, dopo aver
  eliminato il trigger di sola aggiunta) e rilanciare il report: quella run diventa
  `UNTRUSTED`, i suoi numeri spariscono dai totali e il comando esce con stato 2.

Avanti: [Registro di audit](audit.md) · [Modelli reali](models.md) · [Osservabilità](observability.md)

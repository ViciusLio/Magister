# Osservabilità in produzione: inventario, SLO, allarmi

Inglese: [observability-production.md](observability-production.md). Questa pagina trasforma la telemetria
descritta in [observability.md](observability.md) in qualcosa che un team può gestire. Tutto ciò che descrive è
fornito come codice in [`deploy/observability/`](../deploy/observability/README.md). I numeri di riga sono quelli
di `main` al momento della scrittura e si spostano quando cambiano server e motore.

## 1. Che cosa emette oggi Magister

### Metriche (strumenti OpenTelemetry)

Definite in [`src/magister/telemetry.py:12-19`](../src/magister/telemetry.py). L'ultima colonna è il nome che
Prometheus vede attraverso l'esportatore del collector (i punti diventano underscore, i contatori ricevono
`_total`, si aggiunge l'unità `USD`). La CI verifica questi nomi con un collector vero.

| Strumento | Attributi | Emesso in | Nome Prometheus |
|---|---|---|---|
| `magister.runs.started` | `line` | `engine.py:721` | `magister_runs_started_total` |
| `magister.runs.ended` | `line`, `status` (`completed`, `failed`, `rejected`) | `engine.py:1296` | `magister_runs_ended_total` |
| `magister.gate.decisions` | `gate`, `decision` | `engine.py:1039` | `magister_gate_decisions_total` |
| `magister.andon.pulled` | `automatic`, `reason` | `engine.py:1131` (automatico), `:1162` (una run), `:1215` (globale) | `magister_andon_pulled_total` |
| `magister.llm.cost` (USD) | `station`, `model` | `engine.py:268`; chiamate fallite ma addebitate `:343` con `model="unknown"` | `magister_llm_cost_USD_total` |
| `magister.llm.tokens` | `station`, `model`, `direction` (`in`, `out`) | `engine.py:269-270` | `magister_llm_tokens_total` |

### `GET /metrics` della Control Room (testo Prometheus, autenticato)

Gauge calcolati alla richiesta, `server/app.py:423-441`. Non sono OpenTelemetry. Solo conteggi aggregati.

| Serie | Significato |
|---|---|
| `magister_live_runs{status}` | run tenute in memoria da questo processo |
| `magister_pending_gates` | richieste di gate in attesa di una persona |
| `magister_global_andon` | 1 finché l'Andon dell'intera linea è tirato |

### Span

| Span | Tipo | Attributi | Emesso in |
|---|---|---|---|
| `HTTP <metodo>`, rinominato `<metodo> <template della route>` | server | `http.request.method`, `http.route`, `http.response.status_code`; stato ERROR se 5xx | `server/middleware.py:216-239` |
| `magister.run.advance` | interno | `magister.run_id`, `magister.line` | `engine.py:730` |
| `magister.station <id>` | interno | `magister.run_id`, `magister.station`, `magister.station.kind`, `magister.attempt` | `engine.py:788` |
| `magister.llm.call` | interno | `magister.station`; a buon fine `gen_ai.system`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`; in caso di errore `error.type` | `engine.py:218`, `:232`, `:253-256` |

Nessuno span porta prompt, risposta, header, query string o chiavi. Le eccezioni non sono registrate negli span
(`record_exception=False`), perché il loro testo può citare l'output del modello.

### Da sapere prima di costruirci sopra

1. **Non esiste nessuna metrica HTTP, di attesa dei gate o di chiamata al modello.** Disponibilità, latenza ed
   errori del modello si possono misurare comunque, perché gli span portano i dati: il collector li trasforma in
   metriche (`spanmetrics`). Per questo la configurazione del collector fa parte del disegno degli SLO.
2. **Una chiamata al modello fallita non è uno span ERROR.** Lo stato dello span non è impostato di proposito; il
   fallimento è l'attributo `error.type` (`engine.py:232`). Le regole contano quindi `error_type!=""`.
   `gen_ai.system` manca nelle chiamate fallite, quindi oggi gli errori non si dividono per fornitore.
3. **`reason` di un Andon manuale è testo libero scritto da una persona** (`engine.py:1162`, `:1215`). Come
   etichetta di metrica è illimitato e può contenere nomi. La configurazione del collector lo riduce a `manual`.
4. **Un Andon globale e uno su una run hanno gli stessi attributi** in `magister.andon.pulled`. Lo stato globale
   si vede solo nel gauge `magister_global_andon` della Control Room: per questo la pagina allarma su quello.
5. **`/metrics` richiede un token**, cosa che `observability.md` non dice. Il job di scraping ha bisogno di un bearer token.
6. **`magister.run_id` è su due span.** Non deve mai diventare una dimensione di metrica (una serie per run).
   La configurazione del collector lo esclude di proposito.
7. La telemetria è un aiuto al monitoraggio, non una prova: il [registro di audit](audit.md) è il documento.

## 2. Obiettivi di livello di servizio (SLO)

Finestra: 30 giorni mobili. Il «budget di errore» è la quota di eventi che può mancare l'obiettivo. Gli obiettivi
sono punti di partenza: il responsabile di ogni installazione li fissa in base a ciò a cui serve la fabbrica.

| # | SLO | SLI (che cosa si conta) | Obiettivo | Budget di errore | Basta quello che c'è oggi? |
|---|---|---|---|---|---|
| 1 | Disponibilità della Control Room | 1 − (span server 5xx ÷ tutti gli span server) | 99,5% | 0,5% (circa 3,6 h di blocco totale al mese) | Sì, con le metriche da span del collector |
| 2 | Latenza di lettura della Control Room | quota di richieste `GET` sotto 500 ms | 95% | 5% | Sì, stessa fonte. Le scritture (avvio run, decisione di gate) possono attendere un modello: sono nel grafico, senza obiettivo |
| 3 | Attesa del gate: una persona decide | tempo dalla richiesta alla decisione, p50 e p95 | p50 ≤ 4 h, p95 ≤ 8 h (un giorno lavorativo); lo fissa il responsabile | 5% dei gate oltre 8 h | **No.** Esiste solo un surrogato (`magister_pending_gates` fermo per un'ora). Nuova metrica proposta |
| 4 | Successo delle run | completate ÷ (completate + fallite). Le run rifiutate o fermate sono decisioni umane e non contano | 90% | 10% | Sì (`magister_runs_ended_total`) |
| 5 | Andon avviato dal motore | Andon automatici con motivo diverso dal tetto di budget | 0 | nessuno: ognuno si indaga | In parte: contato, ma globale e su-una-run non si distinguono. Un Andon manuale non è un evento SLO |
| 6 | Rifiuti per budget | run fermate da un tetto ÷ run avviate | ≤ 2% | 2% | In parte: gli stop sono contati (`reason=budget_exceeded`, `provider_budget_exceeded`); gli avvii rifiutati per budget prima che esista una run no |
| 7 | Verifiche di audit fallite | catene che non superano `magister audit verify` | **0** | nessuno | **Nessuna metrica nell'app.** `probes/audit_verify_probe.py` la rende misurabile subito; metrica interna proposta |
| 8 | Spesa contro budget | spesa proiettata a 30 giorni ÷ budget mensile; ritmo orario ÷ ritmo uniforme | ≤ 100%; ritmo ≤ 3× | 100% del budget | Sì per l'organizzazione (`magister_llm_cost_USD_total`); la cifra si imposta in `rules/budget.yaml`. Il consumo per singola run non è esportato |
| 9 | Errori delle chiamate al modello | chiamate con `error.type` ÷ chiamate (simulatore escluso) | 99% senza errore | 1% | Sì, dagli span `magister.llm.call` |
| 10 | Latenza delle chiamate al modello | quota di chiamate sotto 30 s | 95% | 5% | Sì, stessa fonte. I 30 s sono una stima: fissateli sulla latenza reale del vostro fornitore |

Le query degli SLI sono le regole di registrazione in [`rules/recording.yaml`](../deploy/observability/rules/recording.yaml)
(`magister:http_error_ratio:*`, `magister:http_read_slow_ratio:*`, `magister:llm_error_ratio:*`,
`magister:llm_slow_ratio:*`, `magister:run_failure_ratio:*`, `magister:budget_burn:*`).
Gli allarmi sul consumo del budget usano due finestre (una lunga e una corta devono superare entrambe la soglia):
14,4× su 1 h e 5 min per il consumo rapido, 3× su 1 g e 2 h per quello lento, come nel workbook SRE di Google.

### Chi viene avvisato, e come

| Gravità | Allarmi | Destinazione |
|---|---|---|
| **page** | `MagisterAuditVerificationFailed`, `MagisterGlobalAndonPulled` | una persona, a qualsiasi ora. Un runbook ciascuno |
| notify | tutti gli altri (consumo SLO, Andon automatico, stop per budget, gate in attesa oltre 1 h o 8 h, spesa, e tre che segnalano che il monitoraggio stesso è muto) | un canale di chat o una coda di ticket |

Un test di lint fa fallire la CI se un terzo allarme riceve `severity: page` o se un allarme che chiama una persona
non ha runbook. La pagina dell'Andon globale non significa che qualcosa si è rotto: chiede a qualcuno di assumersi
la decisione di ripartire. Gli allarmi «il monitoraggio è muto» esistono perché una pagina che non può scattare è
peggio di nessuna pagina.

Runbook: [verifica di audit fallita](../deploy/observability/runbooks/audit-verification-failed.md),
[Andon globale](../deploy/observability/runbooks/global-andon.md) (in inglese).

## 3. Metriche mancanti: una proposta

Non realizzate qui. `engine.py` e `server/app.py` sono toccati da lavoro aperto (persistenza dello stato delle
run e server), quindi questa pagina propone e non li modifica. Ognuna è una modifica piccola; le regole sopra
nominano già le serie, quindi funzionano il giorno in cui la metrica compare.

| Proposta | Tipo e attributi | Dove | Sblocca |
|---|---|---|---|
| `magister.gate.wait` (s) | istogramma; `gate`, `decision` | alla decisione, `engine.py` vicino a `:1039`, dall'istante di creazione della richiesta (che `GateRequest`, `engine.py:77`, oggi non conserva) | SLO 3: p50 e p95 veri |
| `magister_gate_oldest_pending_seconds` | gauge in `GET /metrics` | `server/app.py:_metrics` | un allarme sull'attesa senza finestra |
| `magister.audit.verification` | contatore; `result` (`ok`, `fail`, `error`) più gauge `magister_audit_verification_failed_chains` | verificatore periodico nella Control Room, `server/` | SLO 7 senza la sonda |
| attributo `scope` su `magister.andon.pulled` | `run` o `global` | `engine.py:1131`, `:1162`, `:1215` | SLO 5, distinto senza il gauge |
| `magister.refusals` | contatore; `kind` (`budget`, `provider_cap`, `permission`, `limit`) | dove avvii e chiamate vengono rifiutati | SLO 6 per intero |
| `magister.run.budget_used` | istogramma di costo ÷ budget a fine run; `line` | `_finish`, `engine.py:1296` | consumo per run |
| `gen_ai.system` e `gen_ai.request.model` anche sulle chiamate fallite | attributi dello span | `engine.py:231-232` | errori del modello per fornitore |
| un codice motivo al posto del testo libero per l'Andon manuale | attributo | `engine.py:1162`, `:1215` | elimina la regola del collector |

## 4. Messa in esercizio

1. **Collector.** Eseguite [`otel-collector.yaml`](../deploy/observability/otel-collector.yaml) (distribuzione contrib,
   stessa versione di `deploy/compose.yaml`) con `MAGISTER_TRACES_ENDPOINT` impostata. Puntate Control Room e CLI al
   collector con `OTEL_EXPORTER_OTLP_ENDPOINT`. Le metriche compaiono su `:8889`.
2. **Prometheus.** Fate lo scraping del collector, di `/metrics` della Control Room (bearer token in sola lettura) e
   dell'output della sonda ([`prometheus-scrape.example.yaml`](../deploy/observability/prometheus-scrape.example.yaml)).
   Caricate `rules/*.yaml`. **Modificate `rules/budget.yaml`**: i 1000 USD sono un segnaposto.
3. **Sonda di audit.** Pianificate `probes/audit_verify_probe.py` ogni 5-15 minuti con database e file chiave di audit,
   scrivendo nella cartella textfile di node_exporter.
4. **Alertmanager.** Instradate `severity="page"` verso un pager e `severity="notify"` verso una chat
   ([`alertmanager-routes.example.yaml`](../deploy/observability/alertmanager-routes.example.yaml)). Provate la pagina
   da capo a fondo prima di fidarvene.
5. **Grafana.** Importate `dashboards/magister-ops.json` e scegliete la sorgente dati Prometheus.

## 5. Che cosa è verificato, e che cosa no

La CI ([`observability.yml`](../.github/workflows/observability.yml)) esegue: `promtool check rules`; 13 test delle regole
con `promtool test rules` (le due pagine scattano e rientrano, i 4xx non pesano sulla disponibilità, il simulatore è
escluso, un gate deciso non genera allarme, e così via); `amtool check-config`; `otelcol-contrib validate`; un
**collector vero** che riceve una run di demo e una Control Room sintetica e deve esporre esattamente le serie e le
etichette usate dalle regole, senza etichette di testo libero né id di run; la sonda su un vero database di demo,
integro, manomesso e assente.

Non verificato, perché la CI non ha quei sistemi: la dashboard in un Grafana vero (è controllata come JSON e ogni query è
confrontata con i nomi di metrica noti); la consegna di una pagina a un pager vero; lo scraping di una Control Room
viva (i nomi dei gauge sono confrontati con il suo sorgente); il comportamento sotto carico. Gli span HTTP sintetici
imitano ciò che emette `TelemetryMiddleware`; una prima prova su una Control Room vera può mostrare differenze di
etichette, e il controllo di CI serve a renderle visibili. Gli obiettivi SLO sono proposte, non misure di
un'installazione.

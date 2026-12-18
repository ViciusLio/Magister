# Linee orchestrate: un master e i suoi worker

*English: [orchestration.md](orchestration.md)*

Una linea può contenere una stazione **master** che pianifica il lavoro a round e lo affida ad
agenti **worker**, che lavorano in parallelo in un'**ondata** per round. Un **supervisore**
controlla ogni ondata, e le persone decidono ai **gate del piano** e al **gate finale**. È lo schema
con cui è stato costruito Magister stesso. Il progetto è
[ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md) (accettato il 18/12/2026); le ondate
riusano i passi paralleli di [ADR 0016](adr/0016-parallel-stations-in-one-run.md).

**Oggi è implementata la fase 2, il master tool.** Il master è codice deterministico
(`kind: tool`). Un master AI (`kind: agent`) è la fase 2b; fino ad allora è rifiutato al
caricamento.

## La linea

Il blocco `orchestrates:` è descritto, campo per campo, nella
[versione inglese](orchestration.md#the-line). In sintesi:

- limiti obbligatori: `max_workers` (task in un'ondata, al massimo 8), `max_rounds` (al massimo 6),
  `max_tasks` (task di tutta l'orchestrazione, risposte comprese, al massimo 24),
  `max_plan_attempts` (piani per round, al massimo 3), `max_task_bytes`, `max_attachment_bytes`,
  `max_result_bytes` (al massimo 200.000 ciascuno);
- `max_input_bytes` (facoltativo): il limite agli input del master e ai dati iniziali del run;
- `plan_gate` (`every_round` o `first_round`), `results_gate`, `on_worker_failure` (`fail_run` o
  `report_to_master`), `supervisor`, `distinct_approvers`;
- `workers`: i tipi di worker dichiarati, ciascuno con il suo handler, il tipo di stazione
  (`agent`, `inspector` o un `tool` in sola lettura), il modello, `max_tokens`, il suo `max_tasks`,
  e facoltativamente `different_model_from` o `different_provider_from`.

Rifiutato al caricamento: un limite mancante o oltre il limite del motore; un master che non è un
`tool`, che scrive o chiama all'esterno, o che sta in un gruppo parallelo; un worker con effetti
diversi da `read`; un supervisore che non è un `inspector` dichiarato; un master **senza un gate
che lo rivede**. Il master conta come AI nel controllo degli effetti collaterali, qualunque sia il
suo tipo, perché il suo pacchetto finale porta ciò che hanno scritto i worker AI.

Rifiutato all'avvio, prima di ogni record: due tipi tenuti separati (`different_model_from`,
`different_provider_from`) che risolvono allo stesso modello o provider nella configurazione dei
modelli; un handler non registrato con `magister.parallel_safe`; con un modello reale, una voce
mancante nella tabella dei limiti per tipo. Questi controlli provano solo che i **nomi configurati**
sono diversi: non che il revisore sia indipendente, né che sia bravo.

## Il contratto del master

A ogni round il motore chiama il master con `ctx.orchestration`: il round e il tentativo, un
riepilogo di tutti i task (con l'id e lo `sha256` di ogni risultato), i risultati completi
dell'ultima ondata soltanto, i verdetti del supervisore, le note dei piani respinti, le domande
aperte e ciò che i limiti consentono ancora. Il master restituisce un piano
(`{"plan": [{"kind", "instructions", "attach", "reply_to"}]}`) oppure il pacchetto finale
(`{"done": {...}}`), che cita gli artefatti dei worker con `ref(id, sha256)` invece di copiarne il
testo. Le stazioni dopo il gate finale leggono quegli artefatti in `ctx.attachments`, per id,
approvati, con l'hash citato.

**Un piano oltre un limite è rifiutato, mai accorciato:** il motore scrive
`orchestration.refused` con un `code` e il run fallisce.

## Il contratto dei worker

Un worker riceve solo il suo task (`ctx.task`) e i suoi allegati (`ctx.attachments`): né i dati
iniziali del run né gli input del master. Restituisce un risultato strutturato,
`{"status": "done" | "question", "summary": "...", ...}`, con un riassunto di al massimo 1.000
caratteri e il tutto entro `max_result_bytes`. Un messaggio più grande è un fallimento del worker,
mai troncato. Una domanda non blocca nulla: chiude il task, e il master può rispondere con un task
di risposta. Il supervisore è consultivo: non approva, non respinge, non ferma nulla, e il suo
verdetto arriva alle persone sempre accanto ai risultati grezzi.

## Round, gate e persone

Il master pianifica; un gate del piano (per ogni round, o solo il primo con `first_round`) lo
approva, lo modifica o lo respinge. Un piano modificato è ricontrollato contro tutti i limiti e una
seconda persona approva la modifica. L'ondata gira con una quota di budget per task, riservata
prima che parta (tutto o niente). Il supervisore controlla; con `results_gate` le persone rivedono
i risultati. Quando i round finiscono, il master deve restituire il pacchetto. Il **gate finale**
riceve il pacchetto e **tutti i messaggi della sua chiusura `derived_from`**: la decisione li lega
tutti, approvati o respinti insieme. `decide(opened=[...])` dice quali artefatti la persona ha
aperto; gli altri sono registrati come `unopened`. Con `distinct_approvers`, chi ha approvato un
piano non può decidere il gate finale. Un rinvio al master dal gate finale fa ripartire
l'orchestrazione con i contatori azzerati.

Non esiste un canale diretto tra worker: ogni messaggio è un artefatto del run, e la chiusura al
gate finale trova ogni influenza.

## Budget, audit, ripristino

Il caso peggiore conta il master (zero per un master tool), ogni tipo di worker fino al suo tetto,
e il supervisore per ogni ondata possibile, per ogni orchestrazione, moltiplicato per i rinvii del
gate finale: la tabella è nella [versione inglese](orchestration.md#budget) e la calcola
`magister.budget.orchestration_table`. `max_input_bytes` è il limite agli input per run: i
documenti caricati di un ADR successivo si agganceranno qui senza cambiare la formula.

I nuovi record sono in [Audit](audit.md#orchestrations-adr-0025). Lo stato si salva a ogni confine
di round (formato 3, migrato dal formato 2). Dopo un riavvio, un run fermo a un gate è ripristinato;
un master o un worker con record dopo la posizione salvata non viene mai rieseguito, e il run
termina.

## La linea di punta

`orchestrated_change` nel pack sdlc è una linea intera costruita così: la
[fabbrica che ha costruito Magister](usecases/factory-that-built-magister.it.md). Si prova offline
con `magister demo factory` (e `--persona rubberstamp`), oppure si avvia nella Control Room con il
modello simulato: il reparto disegna ogni ondata di worker sotto il master, con il verdetto del
supervisore e i contatori di round e compiti; il gate finale mostra chiusi i messaggi della
chiusura e registra come `unopened` quelli che la persona non ha aperto.

Cosa vuol dire "aperto": al gate finale la Control Room mostra il pacchetto per intero e ogni
messaggio chiuso; un messaggio conta come aperto quando la persona lo espande nella pagina, cosa
che registra che le è stato mostrato, non che l'ha letto. Il pacchetto, mostrato per intero,
conta sempre come aperto lì, quindi la pagina può registrare come non aperti al massimo i 24
messaggi. La demo da riga di comando non ha una pagina: la persona `careful` dichiara aperti
tutti gli artefatti e `rubberstamp` nessuno, quindi `rubberstamp` ne registra 25, pacchetto
compreso.

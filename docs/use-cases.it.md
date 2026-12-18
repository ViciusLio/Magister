# Casi d'uso

[English](use-cases.md)

Magister è adatto al lavoro in cui gli agenti AI **propongono**, una persona **decide** prima
che qualcosa venga scritto o inviato, e serve una traccia di chi ha deciso cosa e su quali
evidenze. Il motore non conosce nessun dominio; ogni caso d'uso è un pack con la sua linea.
Questa pagina disegna il perimetro: per ogni caso d'uso, la forma della linea, cosa è reale
oggi, cosa è pianificato e cosa è fuori ambito.

"Oggi" vuol dire **su `main`** quando questa pagina è stata scritta (17-12-2026), verificato sul
codice e su [Garanzie](guarantees.md). Le parole meno note sono nel [Glossario](glossary.it.md).

Notazione: `[gate]` è una decisione umana; `(tool)` è codice deterministico; le altre stazioni
sono agenti o ispettori AI, che possono solo leggere.

## Sintesi

| Caso d'uso | Pack | Stato | Modello reale | Gira su |
|---|---|---|---|---|
| Consolidamento vendite retail (Data Factory) | `magister-data` | su `main` | sì, su abilitazione, con la tua chiave | Windows, macOS, Linux |
| Dalla richiesta di modifica alla pull request | `magister-sdlc` | su `main`, ADR 0011 Proposed | abilitabile su Linux dietro un confine minimo con utente separato ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Accepted); altrimenti rifiutato | Linux, macOS (check POSIX) |
| Dalla richiesta di modifica alla specifica approvata | `magister-spec` | su `main` | sì, su abilitazione, con la tua chiave | Windows, macOS, Linux |
| Stato settimanale e registro RAID | `magister-pm` | su `main`, ADR 0018 Proposed | sì, su abilitazione, con la tua chiave | Windows, macOS, Linux |
| Sviluppo guidato dalle specifiche, governato | `magister-sdd` | su `main`, ADR 0015 Accepted | rifiutato (i check non sono ancora dietro un confine dimostrato) | Linux, macOS, Codespace |
| Selezione del personale, solo proposte | `magister-hr` | su `main`, ADR 0017 Accepted; solo demo | sì, su abilitazione, con la tua chiave; solo candidati sintetici | Windows, macOS, Linux |
| Costo per output consegnato (FinOps) | comando del core `magister costs` | su `main` | n/a (legge il registro di audit) | ovunque |
| Dalla richiesta al preventivo alla bozza di contratto | Commercial | pianificato ([Packs](packs.md)) | | |
| Due diligence con più revisori (agenti in parallelo) | `magister-dd` | in revisione ([#60](https://github.com/ViciusLio/Magister/pull/60)), [ADR 0016](adr/0016-parallel-stations-in-one-run.md) Accepted; dossier sintetico | sì, su abilitazione, con la tua chiave | Windows, macOS, Linux |
| La fabbrica che ha costruito Magister (master e worker) | `magister-sdlc` | solo progetto, [ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md) Accepted, non implementato | | |

## Consolidamento vendite retail (data pack)

```
ingest (tool) ─ profile ─ [gate_profile] ─ propose_rules ─ [gate_rules] ─ transform (tool)
  ─ reconcile (tool) ─ generate_tests ─ inspect ─ [gate_publish] ─ catalogue (tool, write)
```

**Oggi.** Export giornalieri sintetici di tre filiali con difetti realistici; gli agenti
calcolano i fatti in Python e chiedono al modello un solo oggetto JSON, validato contro uno
schema chiuso (l'output del modello non viene mai eseguito). `reconcile` rilegge gli export
grezzi con gli schemi noti del pack e `catalogue` rifiuta di pubblicare a ogni discrepanza,
anche se tutti i gate sono stati approvati. Gira offline sul simulatore con i personaggi
(`magister demo data`), su un modello reale con la tua chiave (`--live`, budget del run, tetto
del provider, registro della spesa persistente) e nella Control Room con persone reali
(`retail_sales`, e `retail_sales_live` quando la configurazione del server lo abilita; ADR
0010). Catena di audit verificata alla fine di ogni run; report HTML.

**Pianificato.** Linea v2, in cui `gate_publish` revisiona un riepilogo del dataset prodotto da
un tool e `catalogue` ne controlla l'hash ([Roadmap](ROADMAP.md)); tool MCP per leggere fonti
reali.

**Fuori ambito.** Dati che gli schemi noti del pack non sanno descrivere (una filiale o un
formato sconosciuti fanno fallire `reconcile`, per scelta); errori nelle fonti stesse (un prezzo
sbagliato passa `reconcile`).

## Dalla richiesta di modifica alla pull request (SDLC pack)

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test (tool) ─ review
  ─ change_summary ─ [gate_release] ─ open_pr (tool, external)
```

**Oggi.** Un ticket validato (percorsi ammessi, hash di quei file e del file di check); patch
limitate ai file ammessi; check eseguiti in un processo Python separato e giudicati dal motore
(uscire prima o falsare l'uguaglianza fa fallire il check); `gate_release` approva il contenuto
esatto della PR e il suo hash, e `open_pr` lo ricostruisce e rifiuta ogni differenza o un check
fallito. La PR viene scritta in una cartella locale al posto di Bitbucket. `magister demo sdlc`
(personaggi careful e rubberstamp), solo modello simulato.

**Di base** il check **non è una sandbox**: il codice approvato gira come il tuo utente e può
leggere file, ambiente e rete; solo la persona a `gate_code` ferma una patch malevola. Per questo,
di base, il pack **rifiuta i modelli reali**. Solo POSIX.

**Abilitazione esplicita su Linux** ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Accepted il 17-12-2026): i check girano come
un utente del sistema operativo separato, senza privilegi e senza rete, e allora un modello reale
è ammesso. È un **confine minimo**, non un container, un namespace o una VM: il codice sotto
check può ancora leggere i file leggibili da qualunque utente, scrivere in `/tmp`, vedere
l'elenco dei processi e raggiungere i socket Unix astratti
([cosa non ferma](adr/0014-sdlc-check-isolation-separate-user.md#what-this-guarantees-and-what-it-does-not);
come attivarla: [il README dell'SDLC pack](../packs/sdlc/README.md#run-it-with-a-real-model-linux-opt-in), in inglese).
Il confine viene dimostrato prima di caricare qualsiasi chiave e di nuovo subito prima di
`open_pr`. Senza la regola del firewall i run dal vivo vengono sempre rifiutati: non c'è nessun
override.

**Pianificato.** Prima una sandbox fuori processo; solo dopo tool MCP con credenziali reali
(issue tracker, hosting del codice, CI), modelli reali e una linea ospitata
([Roadmap](ROADMAP.md)).

**Fuori ambito.** Merge e deploy: la linea finisce con una PR che le persone revisionano nel loro
sistema di hosting del codice.

## Dalla richiesta di modifica alla specifica approvata (spec pack)

```
request (tool) ─ clarify ─ [gate_clarify] ─ spec ─ [gate_requirements] ─ acceptance
  ─ [gate_criteria] ─ consistency (tool) ─ [gate_spec] ─ publish (tool, write)
```

**Oggi.** Una richiesta di modifica (JSON in stile Jira, Markdown o testo) diventa una specifica
con requisiti numerati e criteri di accettazione Given/When/Then. Il product owner risponde a
ogni domanda aperta modificandola, e una seconda persona approva la modifica. `consistency`
controlla in modo deterministico che ogni domanda sia risolta, che gli id siano unici, che ogni
requisito abbia un criterio e che non resti nessun `TODO`/`TBD`; `publish` ricontrolla e rifiuta
ogni differenza. **Il codice scritto dal modello non viene mai eseguito**, quindi oggi gira su un
modello reale (`--live`, la tua chiave, budget del run) su Windows, macOS e Linux.
`magister demo spec` (careful e rubberstamp, un esempio in inglese e uno in italiano). Dettagli:
[il README dello spec pack](../packs/spec/README.md).

**Fuori ambito.** Una specifica completa ma sbagliata: tutti i controlli verdi e la regola di
business sbagliata. La ferma solo una persona che la legge.

## Sviluppo guidato dalle specifiche, governato (SDD pack)

```
request ─ steering ─ requirements ─ [gate_requirements] ─ design ─ [gate_design] ─ tasks
  ─ [gate_tasks] ─ implement ─ [gate_code] ─ checks ─ traceability ─ [gate_release] ─ publish
```

**Oggi.** Una richiesta di funzionalità diventa requisiti EARS, un design, task e codice, ognuno
approvato da una persona, e viene pubblicata solo quando ogni criterio di accettazione ha un
check che passa: `publish` ricalcola la matrice di tracciabilità e altrimenti rifiuta,
qualunque cosa abbiano detto i gate. Si basa sull'SDLC pack (stesse regole sui percorsi, formato
delle patch ed esecutore dei check). `magister demo sdd` (personaggi careful e rubberstamp),
solo modello simulato, su Linux, macOS o in un Codespace
([ADR 0015](adr/0015-governed-sdd-pack.md), Accepted; confronto con Kiro e Spec Kit in
[docs/sdd.md](sdd.md); dettagli nel [README dell'SDD pack](../packs/sdd/README.md), in inglese).

**Non oggi.** `--live` è rifiutato: i check eseguono codice scritto dal modello come il tuo
utente, quindi un modello reale aspetta che i check girino dietro il confine dell'ADR 0014.

## Selezione del personale (HR pack)

**Oggi.** Un giro di selezione, solo proposte, su candidati **sintetici e pseudonimizzati**: gli
agenti scrivono la descrizione del ruolo e i suoi criteri, citano evidenze dai profili e
preparano un kit di colloquio; le persone approvano i criteri, scrivono la rosa (che una
seconda persona approva) e approvano il kit. **Niente classifiche, punteggi o scarti
automatici**: la linea non ha modo di farli. `magister demo hr` (careful e rubberstamp,
`--lang it` per i dati in italiano) su Windows, macOS e Linux; `--live` con la tua chiave
([ADR 0017](adr/0017-hr-pack-hiring-round.md), Accepted). **Solo demo nella 0.1.0b1: da non
usare su candidati veri.** Gli usi nel lavoro sono ad alto rischio secondo l'AI Act (Allegato
III, punto 4(a)); la [mappatura AI Act e GDPR](../packs/hr/README.md#ai-act-and-gdpr-mapping)
del pack va rivista da un legale. Vedi anche [AI Act](ai-act.md).

**Fuori ambito.** Qualsiasi decisione automatica su una persona.

## Stato settimanale e registro RAID (PM pack)

```
tickets (tool) ─ metrics (tool) ─ status_draft ─ raid ─ [gate_report] ─ grounding_check (tool)
  ─ stakeholder_report ─ [gate_send] ─ publish (tool, write)
```

**Oggi.** Un export in stile Jira (JSON o CSV) diventa un rapporto di stato settimanale e un
registro RAID (rischi, ipotesi, problemi, dipendenze). `metrics` calcola throughput, ticket
scaduti e bloccati, variazione di perimetro e una previsione senza alcun modello. Gli agenti
devono citare le chiavi dei ticket e dichiarare ogni numero che riportano. `grounding_check`
ricalcola ogni numero e ogni chiave di ticket dall'export e ferma la linea se qualcosa non è
fondato, qualunque cosa abbia deciso il gate; `publish` ricontrolla prima di scrivere Markdown,
HTML e JSON in una outbox locale. `magister demo pm` (personaggi careful, rubberstamp e absent,
export JSON o CSV), e `--live` con la tua chiave
([ADR 0018](adr/0018-pm-pack-weekly-status.md), Proposed). Dettagli:
[il README del PM pack](../packs/pm/README.md) (in inglese, con una sezione in italiano).

**Fuori ambito.** Inviare il rapporto: la outbox sostituisce l'e-mail o una wiki.

## Costo per output consegnato (FinOps)

**Oggi.** `magister costs report|recommend` legge il registro di audit e nient'altro: spesa,
token, chiamate fallite, quota di approvazioni al primo passaggio, quante run hanno consegnato
un output, costo per output consegnato, e la spesa divisa in utile, rilavorazione (tentativi
rifiutati o rifatti a un gate), prevenuta (un controllo ha fermato un lavoro sbagliato) e senza
output, per run, linea, stazione, provider o modello (formato del rapporto `/2`). Ogni run viene verificato prima di leggerne un numero; una catena
alterata non contribuisce nulla e fa uscire il comando con 2. Le raccomandazioni sono consigli
con le loro evidenze e soglie; decide una persona, Magister non applica nulla. Vedi
[FinOps](finops.it.md).

## Agenti in parallelo

Le stazioni di una run possono girare nello stesso momento quando la linea le mette in un gruppo
`parallel` ([ADR 0016](adr/0016-parallel-stations-in-one-run.md), Accepted il 18/12/2026), con
gli stessi gate, budget e audit. Le linee orchestrate sono accettate ma non ancora implementate:

- [Due diligence con più revisori](usecases/parallel-agents.it.md): `(intake)` → revisori legale,
  finanziario e tecnico **nello stesso momento** → `[gate]` → `(citazioni)` → ispettore → `[gate]`
  → `(rapporto)`. Gruppi paralleli statici, [ADR 0016](adr/0016-parallel-stations-in-one-run.md):
  `magister demo dd` ([packs/dd](../packs/dd/README.md); `--chaos` ferma i tre agenti all'Andon
  del budget a metà passo, `--persona rubberstamp` viene fermato dal controllo delle citazioni).
- [La fabbrica che ha costruito Magister](usecases/factory-that-built-magister.it.md): un agente
  master pianifica una modifica software a round e assegna compiti in parallelo a worker di
  specifica, codice, test e revisione, un supervisore controlla ogni ondata, un Architetto decide,
  poi la sandbox e la pull request del pack sdlc. Linee orchestrate,
  [ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md) (Accepted).

La due diligence gira già (in revisione); poi viene la fabbrica con un master deterministico,
poi un master AI (ADR 0025).

## Commerciale (pianificato)

Richiesta → preventivo → controllo del margine → bozza di contratto; una persona approva sconti e
condizioni prima che parta qualcosa ([Packs](packs.md)). Nessun branch per ora.

## Per cosa Magister non è fatto

- Lavoro senza una persona responsabile del risultato: i gate non si approvano mai da soli.
- Decisioni in tempo reale: una linea aspetta le persone, per scelta.
- Eseguire codice non fidato in sicurezza: gli handler sono codice fidato, e il check dell'SDLC
  non è una sandbox ([Garanzie](guarantees.md#not-enforced-today)).
- Rendere un'installazione conforme alla legge da solo ([AI Act](ai-act.md)).

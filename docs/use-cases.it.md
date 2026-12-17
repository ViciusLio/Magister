# Casi d'uso

[English](use-cases.md)

Magister è adatto al lavoro in cui gli agenti AI **propongono**, una persona **decide** prima
che qualcosa venga scritto o inviato, e serve una traccia di chi ha deciso cosa e su quali
evidenze. Il motore non conosce nessun dominio; ogni caso d'uso è un pack con la sua linea.
Questa pagina disegna il perimetro: per ogni caso d'uso, la forma della linea, cosa è reale
oggi, cosa è pianificato e cosa è fuori ambito.

"Oggi" vuol dire **su `main`** quando questa pagina è stata scritta (17-12-2026), verificato sul
codice e su [Garanzie](guarantees.md). I pack in costruzione per la beta stanno sui loro branch
e sono indicati come tali: la loro descrizione è il mandato da cui vengono costruiti, non
un'affermazione su codice funzionante. La sessione che coordina il lavoro aggiorna questa
pagina man mano che i branch vengono integrati.

Notazione: `[gate]` è una decisione umana; `(tool)` è codice deterministico; le altre stazioni
sono agenti o ispettori AI, che possono solo leggere.

## Sintesi

| Caso d'uso | Pack | Stato | Modello reale | Gira su |
|---|---|---|---|---|
| Consolidamento vendite retail (Data Factory) | `magister-data` | su `main` | sì, su abilitazione, con la tua chiave | Windows, macOS, Linux |
| Dalla richiesta di modifica alla pull request | `magister-sdlc` | su `main`, ADR 0011 Proposed | rifiutato su `main`; abilitabile dietro un confine minimo con utente separato nella PR #19 (ADR 0014) | Linux, macOS (check POSIX) |
| Dalla richiesta di modifica alla specifica approvata | `magister-spec` | su `main` | sì, su abilitazione, con la tua chiave | Windows, macOS, Linux |
| Sviluppo guidato dalle specifiche, governato | `packs/sdd` | in corso, branch `feat/sdd-pack` | da decidere | Linux, Codespace |
| Selezione del personale, solo proposte | `packs/hr` | in corso, branch `feat/hr-pack` | da decidere | |
| Stato settimanale e registro RAID | `packs/pm` | in corso, branch `feat/pm-pack` | da decidere | |
| Costo per artefatto accettato (FinOps) | comando del core `magister costs` | su `main` | n/a (legge il registro di audit) | ovunque |
| Dalla richiesta al preventivo alla bozza di contratto | Commercial | pianificato ([Packs](packs.md)) | | |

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

**Non oggi.** Il check **non è una sandbox**: il codice approvato gira come il tuo utente e può
leggere file, ambiente e rete; solo la persona a `gate_code` ferma una patch malevola. Per questo
il pack **rifiuta i modelli reali**. Solo POSIX.

**In questa beta, PR #19** ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md),
Proposed, non ancora su `main`): un'abilitazione esplicita per Linux in cui i check girano come
un utente del sistema operativo separato, senza privilegi e senza rete, e allora un modello reale
è ammesso. È un **confine minimo**, non un container, un namespace o una VM: il codice sotto
check può ancora leggere i file leggibili da qualunque utente, scrivere in `/tmp`, vedere
l'elenco dei processi e raggiungere i socket Unix astratti
([cosa non ferma](adr/0014-sdlc-check-isolation-separate-user.md#what-this-guarantees-and-what-it-does-not)).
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

## Sviluppo guidato dalle specifiche, governato (SDD pack, in corso)

Branch `feat/sdd-pack`, non ancora su `main`. Linea prevista: requisiti EARS → design → task →
implementazione → check collegati ai criteri di accettazione → una matrice di tracciabilità
revisionata al gate di rilascio, con un confronto con Kiro e Spec Kit in `docs/sdd.md`. Solo
Linux o Codespace (esegue codice, come l'SDLC pack).

## Selezione del personale (HR pack, in corso)

Branch `feat/hr-pack`, non ancora su `main`. Previsto: un giro di selezione su dati sintetici,
solo proposte; gli agenti preparano il materiale, le persone decidono. **Niente classifiche e
niente scarti automatici**, per scelta. Gli usi nel lavoro sono ad alto rischio secondo l'AI Act
(Allegato III, punto 4(a)); la mappatura arriva con il pack ed è segnalata per una revisione
legale. Vedi [AI Act](ai-act.md).

**Fuori ambito.** Qualsiasi decisione automatica su una persona.

## Stato settimanale e registro RAID (PM pack, in corso)

Branch `feat/pm-pack`, non ancora su `main`. Previsto: un rapporto di stato settimanale e un
registro RAID (rischi, ipotesi, problemi, dipendenze) da un export di ticket, con un controllo
deterministico che ogni affermazione sia fondata sull'export, e una persona che approva prima
dell'invio.

## Costo per artefatto accettato (FinOps)

**Oggi.** `magister costs report|recommend` legge il registro di audit e nient'altro: spesa,
token, chiamate fallite, quota di approvazioni al primo passaggio, costo per artefatto AI
accettato, costo delle rilavorazioni (tentativi rifiutati o rifatti a un gate), per run, linea,
stazione, provider o modello. Ogni run viene verificato prima di leggerne un numero; una catena
alterata non contribuisce nulla e fa uscire il comando con 2. Le raccomandazioni sono consigli
con le loro evidenze e soglie; decide una persona, Magister non applica nulla. Vedi
[FinOps](finops.it.md).

## Commerciale (pianificato)

Richiesta → preventivo → controllo del margine → bozza di contratto; una persona approva sconti e
condizioni prima che parta qualcosa ([Packs](packs.md)). Nessun branch per ora.

## Per cosa Magister non è fatto

- Lavoro senza una persona responsabile del risultato: i gate non si approvano mai da soli.
- Decisioni in tempo reale: una linea aspetta le persone, per scelta.
- Eseguire codice non fidato in sicurezza: gli handler sono codice fidato, e il check dell'SDLC
  non è una sandbox ([Garanzie](guarantees.md#not-enforced-today)).
- Rendere un'installazione conforme alla legge da solo ([AI Act](ai-act.md)).

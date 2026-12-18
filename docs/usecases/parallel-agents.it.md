# Caso d'uso: agenti in parallelo in una sola run (due diligence con più revisori)

*English: [parallel-agents.md](parallel-agents.md)*

- Stato: **implementato** nel pacchetto DD ([packs/dd](../../packs/dd/README.md),
  `magister demo dd`), sui gruppi `parallel:` del motore dell'
  [ADR 0016](../adr/0016-parallel-stations-in-one-run.md) (Accepted il 18/12/2026).
- Scopo: mostrare più agenti che lavorano **nello stesso momento sullo stesso caso**, con gli
  stessi gate, budget e audit di ogni altra linea Magister.

## La scelta

Sono stati considerati due candidati.

| | Consolidamento multi-filiale | Due diligence con più revisori |
|---|---|---|
| Forma | un agente analista per file di filiale, poi un agente che unisce, poi un gate | revisori legale, finanziario e tecnico in parallelo, un gate umano, un ispettore, un secondo gate umano |
| Numero di agenti | noto solo durante la run (uno per file) | fissato dalla linea (tre) |
| Funzione del motore richiesta | **fan-out dinamico**, progettato nell'ADR 0025 (linee orchestrate), sopra l'ADR 0016 | **gruppi statici**, la prima versione dell'ADR 0016 |
| Budget del caso peggiore prima della run (ADR 0024) | dipende dai dati; servono limiti dichiarati (ADR 0025: `max_workers`, `max_tasks`) | calcolato dalla linea, come oggi |
| Cosa vede il pubblico | lo stesso agente più volte | tre ruoli, prompt e modelli diversi affiancati |
| Sovrapposizione con i pack esistenti | vicino al consolidamento vendite retail del pack data | nuovo (il pack commerciale previsto) |

**Scelta: la due diligence con più revisori.** Richiede solo i gruppi statici che l'ADR 0016
propone per primi, il suo caso peggiore è noto prima che la run parta, e mostra quello che ha
chiesto l'Architetto: agenti distinti, ognuno con il suo ruolo e il suo livello di modello, che
lavorano visibilmente insieme, poi un validatore umano, un controllo in codice e un ispettore. Il
consolidamento si adatta all'ADR 0025 (un master che assegna un analista per file); la demo di
punta di quell'ADR è [la fabbrica che ha costruito Magister](factory-that-built-magister.it.md).

## Lo scenario

Un'azienda sta per firmare un contratto pluriennale con un nuovo fornitore (un'azienda di
software). L'ufficio acquisti invia un **dossier**: la bozza di contratto, gli ultimi due
bilanci, il questionario di sicurezza del fornitore e le sue certificazioni. Tre revisioni sono
indipendenti fra loro:

- **legale**: limiti di responsabilità, recesso, clausole sul trattamento dei dati, legge
  applicabile, contenziosi in corso citati nei bilanci;
- **finanziaria**: andamento dei ricavi, margini, liquidità, note sulla continuità aziendale,
  dai bilanci e dagli indici calcolati in codice;
- **tecnica**: certificazioni e loro date, risposte al questionario di sicurezza,
  sub-responsabili, storico degli incidenti.

Oggi un revisore le farebbe una dopo l'altra. Con il gruppo parallelo i tre agenti leggono lo
stesso intake nello stesso momento. Un **validatore** umano poi approva, modifica o rimanda
indietro le tre revisioni. Sulle revisioni approvate, un controllo in codice verifica che ogni
rilievo citi una pagina reale del dossier, e un ispettore cerca contraddizioni fra le revisioni
(per esempio: il legale trova un contenzioso in corso, il finanziario non trova alcun
accantonamento); il validatore decide su queste a un secondo gate. Solo i rilievi approvati
arrivano al rapporto archiviato.

Il soggetto è un'azienda, non una persona: la linea non valuta né classifica persone fisiche. I
documenti possono contenere dati personali (nomi di amministratori e firmatari), che chi installa
la linea deve trattare secondo le proprie regole di protezione dei dati. Se e quali obblighi
dell'AI Act si applichino è **da sottoporre a revisione legale**; questo documento non afferma
alcuna classe di rischio.

## La linea (bozza YAML)

Collocazione proposta: il pack commerciale previsto, come `vendor_due_diligence`. Il core resta
agnostico rispetto al dominio: parole come "legale" o "fornitore" compaiono solo nel pack.

La linea YAML è identica alla [versione inglese](parallel-agents.md#the-line-yaml-sketch) (gli
identificativi e i commenti restano in inglese, come in ogni linea del repository). In sintesi:

| # | Stazione | Tipo | Legge | Note |
|---|---|---|---|---|
| 1 | `intake` | tool (`read`) | — | divide il dossier in sezioni, calcola l'hash di ogni pagina |
| 2 | `ratios` | tool (`read`) | `intake` | indici di liquidità, margini, leva, calcolati in codice |
| 3 | `legal_review` | agent, `parallel: reviews`, `large` | `intake` | revisore legale |
| 4 | `financial_review` | agent, `parallel: reviews`, `large` | `intake`, `ratios` | revisore finanziario |
| 5 | `technical_review` | agent, `parallel: reviews`, `small` | `intake` | revisore tecnico |
| 6 | `gate_reviews` | gate | rivede 3, 4, 5 | `on_reject: legal_review` (il primo membro: tutto il gruppo riparte), `max_retries: 1` |
| 7 | `check_citations` | tool (`read`) | `intake`, 3, 4, 5 | ogni rilievo deve citare una pagina esistente |
| 8 | `cross_check` | inspector, `small` | 3, 4, 5, 7 | contraddizioni e lacune fra le revisioni |
| 9 | `gate_findings` | gate | rivede 8 | `on_reject: cross_check`, `max_retries: 1` |
| 10 | `compile_report` | tool (`write`) | `intake`, 3, 4, 5, 8 | archivia i rilievi approvati |

Perché è valida:

- **Verificato oggi:** la stessa linea senza i campi `parallel:` si carica con il validatore
  attuale (`LineDef`), e `magister.budget.runs_per_station` dà 2 esecuzioni per ogni stazione AI,
  16 chiamate al modello in tutto (2026-12-18).
- **Regole dell'ADR 0016:** i tre membri sono contigui, nessuno legge un altro, sono tutti
  `read`, non c'è alcun gate fra loro, e `gate_reviews` rimanda i rifiuti al primo membro.
- **Perché un gate subito dopo il join.** Una stazione non può leggere una stazione rivista da un
  gate successivo (i suoi artefatti restano `proposed`). `check_citations` e `cross_check` devono
  leggere le revisioni, quindi le revisioni vengono approvate prima, a `gate_reviews`.
  L'alternativa (un solo gate finale che garantisce le revisioni tramite l'ispettore)
  richiederebbe l'ADR 0005, che è rinviato.
- **Effetti collaterali:** `compile_report` (`write`) ha quattro antenati AI (i tre revisori e
  `cross_check`). Ognuno è rivisto da un gate che lo precede, quindi il controllo rigoroso per
  ogni antenato regge qualunque sia il fan-out (ADR 0016, sezione 6).

## Agenti, ruoli e modelli

| Stazione | Tipo | Ruolo | Livello (ADR 0023) | Perché |
|---|---|---|---|---|
| `legal_review` | agent | legge il contratto e le note sui contenziosi; elenca i rischi delle clausole con citazione della pagina | `large` | testo legale lungo, giudizio |
| `financial_review` | agent | legge i bilanci e gli indici calcolati; elenca i rischi finanziari con citazioni | `large` | le note di bilancio vanno lette, non solo i numeri |
| `technical_review` | agent | controlla certificazioni, risposte al questionario, sub-responsabili | `small` | lavoro a checklist |
| `cross_check` | inspector | trova contraddizioni e lacune fra le revisioni approvate; rivisto a `gate_findings` | `small` | confronta rilievi brevi e strutturati |
| `intake`, `ratios`, `check_citations` | tool | preparazione e controlli deterministici | nessuno | codice |
| `compile_report` | tool (`write`) | archivia i rilievi approvati | nessuno | codice, dopo un gate umano |

Ogni revisore risponde nella stessa forma strutturata (`findings: [{id, area, severity, claim,
citations: [{document, page}]}]`), controllata dallo schema del pack, così l'ispettore e il
controllo delle citazioni confrontano cose omogenee.

## Gate e persone

- **`gate_reviews`** (validatore): le tre revisioni affiancate, ognuna con modello e costo.
  Approva, modifica un rilievo (la modifica deve essere approvata da una seconda persona, come
  oggi), oppure rifiuta con una nota: tutto il gruppo riparte e ogni membro riceve la nota
  (ADR 0016, regola 5).
- **`gate_findings`** (validatore): le contraddizioni trovate dall'ispettore e l'esito del
  controllo delle citazioni. Approva, oppure rimanda indietro `cross_check`.
- Separazione dei compiti: la persona degli acquisti che avvia la run non può approvarla.
- Il Manager può tirare l'Andon in qualsiasi momento: tutti e tre i revisori si fermano al loro
  prossimo controllo.

## Budget del caso peggiore

Limiti per chiamata a titolo d'esempio (quelli veri vengono dalla configurazione dei modelli e
da `estimate_max_cost_usd` di ogni adattatore all'avvio): **large $0,10**, **small $0,005** per
chiamata. Ogni stazione AI può girare due volte (una, più un nuovo tentativo dal suo gate) e ogni
esecuzione può fare due chiamate (una richiesta, una riparazione del JSON): la formula
dell'ADR 0024.

| Stazione | Esecuzioni | Chiamate per esecuzione | Per chiamata | Caso peggiore |
|---|---|---|---|---|
| `legal_review` | 2 | 2 | $0,10 | $0,40 |
| `financial_review` | 2 | 2 | $0,10 | $0,40 |
| `technical_review` | 2 | 2 | $0,005 | $0,02 |
| `cross_check` | 2 | 2 | $0,005 | $0,02 |
| **Linea** | | 16 chiamate | | **$0,84** |

Cosa aggiunge l'ADR 0016:

- **Ammissione del passo:** prima che partano i tre revisori, il motore prenota sul budget della
  run un'esecuzione del gruppo: 2 x $0,10 + 2 x $0,10 + 2 x $0,005 = **$0,41**. Se non ci sta,
  nessuno dei tre parte (Andon `budget_exceeded`).
- **Prima ondata in volo:** al massimo $0,10 + $0,10 + $0,005 = **$0,205** insieme, ogni
  chiamata prenotata in modo atomico nel registro di spesa del provider.
- Il totale della linea ($0,84) è lo stesso che se i revisori girassero uno dopo l'altro: il
  parallelismo cambia quanto è in volo, non quanto si può spendere.

## Cosa mostra la Control Room

La vista "reparto" (in costruzione in un'altra sessione a partire dai dati esistenti) riceve
delle corsie per un passo parallelo. Durante il passo:

```
 run dd-7f3a  vendor_due_diligence                      speso $0.031 / $0.84
 ─────────────────────────────────────────────────────────────────────────────
 [intake ✓] [ratios ✓]
            ┌──────────────────────────────┐
            │ legal_review      ● al lavoro│  large · 1 chiamata · $0.012
 reviews ═══│ financial_review  ● al lavoro│  large · 1 chiamata · $0.015  ← tre schede
            │ technical_review  ✓ finito   │  small · 1 chiamata · $0.004     accese insieme
            └──────────────────────────────┘
 [gate_reviews ⏸] [check_citations …] [cross_check …] [gate_findings ⏸] [compile_report …]
```

- tre schede accese nello stesso momento, ognuna con livello di modello, chiamate e costo fin
  lì;
- sotto, una linea del tempo con tre barre sovrapposte (da `station.started` a
  `station.finished`) e un segno per ogni `llm.call`, ricostruita dalla catena;
- il join: le schede successive restano grigie finché tutte e tre non hanno finito;
- un Andon tirato durante il passo fa diventare rosse tutte e tre le schede al loro prossimo
  controllo;
- il visualizzatore dell'audit mostra i record intercalati, ogni `llm.call` con la sua stazione.

## Storie per la demo (prova generale, modello e persone simulati)

1. **Run pulita:** tre revisioni in parallelo, nessuna contraddizione, entrambi i gate approvati
   dal validatore simulato, rapporto archiviato. La testa della catena della prova è
   riproducibile (lo scheduler deterministico dell'ADR 0016, sezione 5).
2. **Revisioni rimandate:** a `gate_reviews` il validatore vede che il legale cita un contenzioso
   in corso e il finanziario non dice nulla di un accantonamento; rifiuta con una nota; il gruppo
   riparte (tre schede di nuovo accese, tentativo 2) e ora la revisione finanziaria ne tiene
   conto. A `gate_findings`, `cross_check` non trova più contraddizioni.
3. **Caos:** un picco di costo su `financial_review` fa superare il budget della run alla
   chiamata successiva: l'Andon automatico ferma tutti e tre i rami al loro prossimo controllo; il
   Manager lo rilascia con budget aggiuntivo, e ripartono solo i rami che non avevano finito.

## Cosa non si decide qui

La semantica del motore (gruppi, prenotazione del budget, record di audit, guasti, ripristino) è
nell'ADR 0016 e nelle sue domande all'Architetto. Il pack (prompt, schemi, script, corsie della
Control Room) si costruisce solo dopo che l'ADR è accettato.

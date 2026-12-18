# Caso d'uso: agenti in parallelo in una sola run (due diligence con più revisori)

*English: [parallel-agents.md](parallel-agents.md)*

- Stato: **implementato** nel pacchetto DD ([packs/dd](../../packs/dd/README.md),
  `magister demo dd`), sui gruppi `parallel:` del motore dell'
  [ADR 0016](../adr/0016-parallel-stations-in-one-run.md) (Accepted il 2026-12-18; in revisione
  in [#60](https://github.com/ViciusLio/Magister/pull/60)).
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
| 7 | `check_citations` | tool (`read`) | `intake`, 3, 4, 5 | le pagine citate esistono e i passi citati vi compaiono (non: che i rilievi siano giusti) |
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
- **Il controllo delle citazioni, prima e dopo quel gate.** Nessuna stazione può controllare le
  revisioni prima di `gate_reviews`, perché niente legge un artefatto `proposed`. Così l'handler
  di ogni revisore deposita anche il proprio controllo delle citazioni accanto alla revisione
  (un artefatto `report` calcolato dal codice sulla risposta già validata, non dal modello): chi
  decide al gate vede una pagina che non esiste prima di decidere, e la persona prudente
  simulata del Control Room rimanda indietro le revisioni per questo. `check_citations` ripete
  il controllo dopo il gate e ferma la linea se una persona ha approvato comunque.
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
citations: [{document, page, quote}]}]`), controllata dallo schema del pack, così l'ispettore e il
controllo delle citazioni confrontano cose omogenee. I tre handler dei revisori sono registrati
`parallel_safe=True` (ADR 0016, regola 6).

**Limiti dell'intake.** `intake` rifiuta un dossier oltre 300 pagine o 3 MB di testo estratto, e
costruisce la richiesta di ogni revisore dalle sue sezioni con un limite fisso in byte: legale
150 KB (il contratto e le note sui contenziosi, circa un contratto di 75 pagine), finanziario 150 KB
(prospetti e note di due bilanci), tecnico 60 KB (questionario e certificati), e `cross_check`
legge al massimo 40 KB di rilievi strutturati. Una sezione oltre il suo limite ferma la run a
`intake` con un messaggio che la nomina; niente viene tagliato in silenzio, perché un revisore che
non ha visto una clausola non lo direbbe. Il caso peggiore qui sotto è calcolato da questi limiti.

**Cosa dimostra `check_citations`, e cosa no.** Dimostra che ogni documento e pagina citati
esistono nell'intake e che ogni passo citato compare alla lettera in quella pagina. **Non**
dimostra che il passo sostenga il rilievo, che il rilievo sia giusto, né che la revisione abbia
trovato tutto ciò che conta: per questo c'è il validatore ai gate, e la pagina del gate lo dice
accanto all'esito del controllo.

## Gate e persone

- **`gate_reviews`** (validatore): le tre revisioni affiancate, ognuna con modello e costo.
  Approva, modifica un rilievo (la modifica deve essere approvata da una seconda persona, come
  oggi), oppure rifiuta con una nota: tutto il gruppo riparte, la nota va al primo membro
  (ADR 0016, regola 5).
- **`gate_findings`** (validatore): le contraddizioni trovate dall'ispettore e l'esito del
  controllo delle citazioni. Approva, oppure rimanda indietro `cross_check`.
- Separazione dei compiti: la persona degli acquisti che avvia la run non può approvarla.
- Il Manager può tirare l'Andon in qualsiasi momento: tutti e tre i revisori si fermano al loro
  prossimo controllo.

## Budget del caso peggiore

Il proprietario ammette una demo live fino a $3 per run (e fino a $7 se serve a farla funzionare
bene). Il margine si usa per ciò che rende la demo significativa: i revisori legale e finanziario
sul livello `large`, e un dossier ricco e realistico entro i limiti dell'intake qui sopra. Su
Anthropic il caso peggiore è $5,33 (tabella sotto), quindi lì una run live usa il margine fino a
$7: `--budget-usd 5.34` per `magister demo dd`, oppure nessun `budget_usd` nei `live_lines` della
Control Room (il budget è allora il caso peggiore). Una run vera costa centesimi
([primo test con un provider reale](../real-provider-test.md), in inglese).

Prezzi come registrati in [Modelli](../models.it.md) (USD per 1M di token, livello standard, letti
il 2026-12-17; cambiano): `large` = `claude-sonnet-5-5` **2 in ingresso / 10 in uscita**, `small` =
`claude-haiku-5-5` **0,10 / 0,50**. Come conta l'ADR 0024: un token
per byte della richiesta più grande, ingresso contato due volte su Anthropic (una scrittura in
cache costa fino al doppio del prezzo d'ingresso, `AnthropicAdapter.input_multiplier`), ogni
risposta lunga quanto `max_tokens`, ogni stazione AI
eseguita due volte (una, più un nuovo tentativo dal suo gate), ogni esecuzione con due chiamate
(una richiesta, una riparazione del JSON). La richiesta più grande è il limite dell'intake più il
messaggio di sistema (istruzioni e JSON Schema della risposta) e 4 KB per le note dei revisori
(`magister_dd.budget.station_prompt_bytes`, verificato da `packs/dd/tests/test_dd_line.py`).

| Stazione | Richiesta più grande | `max_tokens` | Per chiamata | Chiamate | Caso peggiore |
|---|---|---|---|---|---|
| `legal_review` (`large`) | 156 KB | 3000 | $0,6538 | 4 | $2,6153 |
| `financial_review` (`large`) | 156 KB | 3000 | $0,6541 | 4 | $2,6164 |
| `technical_review` (`small`) | 66 KB | 4096 | $0,0152 | 4 | $0,0609 |
| `cross_check` (`small`) | 46 KB | 2048 | $0,0102 | 4 | $0,0409 |
| **Linea** | | | | 16 | **$5,33** |

- **Budget della run live: il caso peggiore, $5,33 su Anthropic.** Il valore predefinito della
  demo resta i $3 del proprietario (`magister_dd.budget.LIVE_BUDGET_USD`), che è più basso: la
  demo non parte finché non passi `--budget-usd` (al massimo $7). Con il budget al caso peggiore
  non serve `allow_low_budget` e la run non può fermarsi all'Andon per budget, salvo un provider
  che addebiti più della propria stima.
- **Limiti di uscita.** `technical_review` aveva 1500 token e `cross_check` 800, finché una run
  vera su claude-haiku-5-5 ha usato tutti i 1500 due volte ed è fallita su un JSON tagliato (primo
  test con un provider reale, run 6); ora sono 4096 e 2048.
- **Ammissione del passo** (ADR 0016, sezione 3): prima che partano i tre revisori si prenota una
  quota per membro: $1,31 + $1,31 + $0,03 = **$2,65**. Se non ci sta, nessuno dei tre parte
  (Andon `budget_exceeded`).
- **Ogni chiamata** è controllata contro la quota residua del proprio membro; in volo ci sono al
  massimo $0,65 + $0,65 + $0,02 = **$1,32**, e ogni chiamata è prenotata anche in modo atomico nel
  registro di spesa del provider.
- Il totale della linea ($5,33) è lo stesso che se i revisori girassero uno dopo l'altro: il
  parallelismo cambia quanto si prenota insieme, non quanto si può spendere. Una run normale costa
  molto meno (le richieste reali sono una frazione di token per byte, le risposte più corte di
  `max_tokens`).
- Il budget del simulatore nella YAML ($0,05) resta per le prove generali (ADR 0024, punto 4).

## Cosa mostra la Control Room

La vista "reparto" (in costruzione in un'altra sessione a partire dai dati esistenti) riceve
delle corsie per un passo parallelo. Durante il passo:

```
 run dd-7f3a  vendor_due_diligence                      speso $0.031 / $3.00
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

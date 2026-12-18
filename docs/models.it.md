# Modelli per stazione e budget delle linee

*[English](models.md#a-model-per-station)*

Questa pagina copre solo la scelta del modello per stazione e i budget delle linee. Provider, chiavi, prezzi e budget
sono descritti in [Real models](models.md) (in inglese). Decisione e compromessi:
[ADR 0023](adr/0023-per-station-model-selection.md), **Accepted**.

Una linea può chiedere un modello diverso, e un limite di output diverso, per ogni stazione AI.
Entrambi i campi sono facoltativi: una linea che non li usa funziona esattamente come prima.

```yaml
# nel file della linea
model: small              # facoltativo: default per tutte le stazioni AI della linea
stations:
  - id: generate_tests
    kind: agent
    handler: data.generate_tests
    model: small          # un livello (tier) del file dei modelli ...
    max_tokens: 512       # ... e al massimo questi token di output
  - id: profile
    kind: agent
    handler: data.profile
    model: anthropic/claude-sonnet-5-5   # ... oppure provider/modello
```

```yaml
# in magister.models.yaml: che cosa vuol dire ogni tier sul proprio account
tiers:
  small: groq/openai/gpt-oss-20b     # provider/modello
  large: anthropic                   # solo il provider: il suo modello configurato
```

- **Chi decide.** Per ogni agent o inspector: il `model` della stazione, altrimenti quello della
  linea, altrimenti quello dell'host (`--provider`/`--model` di una demo, la voce `live_lines`
  della Control Room). `max_tokens` segue lo stesso ordine, poi il `max_tokens` del provider.
  Una stazione che indica solo `max_tokens` tiene il modello dell'host. Tool e gate non possono
  indicare né l'uno né l'altro.
- **I budget usano il modello della stazione.** Il caso peggiore controllato prima di ogni
  chiamata è il prezzo del modello di quella stazione (o il suo `assume_price`, o il tetto per
  chiamata) per il suo `max_tokens`. Il tetto `budget_usd` di ogni provider conta tutte le
  stazioni che vanno su quel provider. Una linea senza `budget_usd` proprio ha bisogno di un
  tetto su ogni provider usato dalle sue stazioni, altrimenti la run è rifiutata prima di
  partire.
- **I nomi sconosciuti sono rifiutati prima di ogni run.** I tier si controllano quando si
  carica il file dei modelli (il provider di destinazione deve esserci). La Control Room non
  parte se una linea live indica un tier o un provider che il file non ha; una demo e
  `Engine.start` rifiutano prima del primo record. Un `model` che non è né un nome di tier né
  `provider/modello` è rifiutato quando si carica la linea.
- **Un file dei modelli senza sezione `tiers:`** è precedente a questa funzione: i tier di costo
  `small`, `large` e `default` girano allora sul modello dell'host (un avviso per tier nel log),
  con il `max_tokens` della stazione; ogni altro tier (`local`, `eu`, ...) è rifiutato, perché
  può dire dove un modello deve girare. Aggiungendo `tiers:` si sceglie; da quel momento ogni
  tier indicato da una linea deve esserci.
- **Limiti di output per modello.** Un provider può indicare `max_output_tokens: {modello: N}`;
  un `max_tokens` superiore per quel modello è rifiutato prima che la run parta.
- **Riavvii.** Una run ripristinata i cui tier ora portano ad altri modelli viene chiusa, con il
  motivo nella sua catena.
- **Che cosa si registra.** Ogni `llm.call` indica il provider e il modello che la stazione ha
  davvero chiamato, e `run.started` registra la tabella di instradamento risolta alla partenza
  (`model_routing`: stazione → tier, max_tokens, provider, modello). L'impronta della linea
  (`line_sha256` in `run.started`) comprende i campi: scegliere un altro tier fa un'altra linea. Che cosa vuol dire un tier sta nel proprio file
  dei modelli.
- **In simulazione** il simulatore registra una stazione che indica `small` come `sim-1:small`
  al solito prezzo, e fa fallire una risposta scriptata più lunga del `max_tokens` della
  stazione (in parole).
- La linea del pack data chiede `small` su `generate_tests` e `inspect`, e fissa il `max_tokens`
  di ogni stazione AI: `profile` 2048, `propose_rules` 4096, `generate_tests` 2048, `inspect` 1024
  (dimensionati dopo il primo test con un provider reale,
  [real-provider-test.md](real-provider-test.md)). Prevalgono sul `max_tokens` del provider, quindi
  la riga data della tabella non usa i 2048 o 1024 delle configurazioni di riferimento.
  `magister costs recommend` propone una modifica di questo tipo come ipotesi
  ([FinOps](finops.it.md)); non la applica mai.

## Budget delle linee

Decisione: [ADR 0024](adr/0024-live-run-budget-from-the-lines-worst-case.md) (Accepted).

**Da verificare (non verificato sull'endpoint):** dal 2026-12-17 il modello di default del
preset `groq` è `openai/gpt-oss-120b`, che Groq elencava il 2026-12-17 come modello di
produzione a 0,33 / 0,71 USD per 1M di token (input / output). Groq ha spento
`llama-3.3-70b-versatile` (e `llama-3.1-8b-instant`) il 2026-08-16 per i livelli free e
developer ([deprecations](https://console.groq.com/docs/deprecations)): un file dei modelli che
imposta ancora il vecchio `model` riceve un errore da Groq.

Il `budget_usd` di una linea (nel suo file YAML) è il **budget delle demo simulate**: pochi
centesimi, tarati perché le storie simulate (per esempio il picco di costo di `--chaos`) si
fermino dove devono. Fa parte dell'impronta della linea e di ogni testa di catena registrata,
quindi resta com'è.

Un run con un **modello reale** ha bisogno di un budget che copra quanto la linea può spendere,
altrimenti il motore ferma un run normale prima della fine (si ferma prima di ogni chiamata il
cui caso peggiore non sta in quanto resta). Per questo ogni punto di ingresso dal vivo calcola
il **caso peggiore** della linea e lo usa come budget di default: `magister demo
data|pm|spec|sdlc --live`, le `live_lines` della Control Room senza `budget_usd`, e `deploy/`
(lascia vuoto `MAGISTER_DEMO_LIVE_BUDGET_USD`). Viene stampato all'avvio (`worst case for this
line: $X`; la Control Room lo scrive nel log). Un budget esplicito più basso viene **rifiutato**
a meno di `--allow-low-budget` (Control Room: `allow_low_budget: true` su quella linea): il run
può allora fermarsi all'Andon (uscita 3).

caso peggiore = somma sulle stazioni AI di run x richieste per run x (1 + riparazioni JSON) x
limite per chiamata

- **Run**: una volta, più `max_retries` per ogni gate successivo che rimanda un rifiuto alla
  stazione o a una precedente. Ogni run chiede una volta (pm: due, la seconda richiesta sul
  grounding) e ogni richiesta può avere una riparazione del JSON. Una nuova esecuzione dopo il
  rilascio dell'Andon non viene contata: in un run dal vivo solo un manager reale rilascia
  l'Andon, e il rilascio concede il budget in più che serve.
- **Limite per chiamata**: il limite dell'adattatore (vedi *Cost and budgets* in models.md) per
  la richiesta più grande che il pack può inviare, con il modello **a cui è instradata ogni
  stazione** (ADR 0023: il suo modello e il suo `max_tokens`). Una sezione `tiers:` che manda
  una stazione su un modello più caro alza il caso peggiore. Codice: `magister.budget` (core) e
  il `budget.py` di ogni pack.
- **Richiesta più grande**: pm e spec prendono il tuo input, quindi usano i limiti dei loro
  schemi (200.000 e 100.000 caratteri più il messaggio di sistema); data lavora sempre sugli
  export generati e sdlc sul suo repository di esempio, quindi usano il doppio della richiesta
  più grande della demo.

Default dal vivo per run, con il modello di default di tre preset al prezzo pubblicato
(`max_tokens: 2048`) e con un provider senza prezzi (`max_tokens: 1024`, 0,05 USD a chiamata).
Prezzi, USD per 1M di token input / output, fascia standard, letti il 2026-12-17 (cambiano:
verificali prima di contarci): `claude-haiku-5-5` 0,10 / 0,50
([Anthropic](https://platform.claude.com/docs/en/about-claude/pricing)), `gpt-6-luna`
0,10 / 0,50 ([OpenAI](https://developers.openai.com/api/docs/pricing)), `gemini-3.8-flash`
1,50 / 7,50 dal 2027-01-01, 0,75 / 3,75 fino al 2026-12-31
([Google](https://aistudio.google.com/docs/pricing)). Per confronto, un modello più grande come
modello dell'host: `claude-sonnet-5-5` 2 / 10.

| Linea | Chiamate | Richiesta più grande (byte) | Haiku 5.5 | GPT-6 Luna | Gemini 3.8 Flash | Senza prezzi | Sonnet 5.5 | YAML (simulatore) |
|---|---|---|---|---|---|---|---|---|
| data `retail_sales_consolidation` | 12 | 17.943 | 0,06 | 0,04 | 0,59 | 1,70 | 1,21 | 0,03 |
| spec `change_request_to_spec` | 18 | 101.236 | 0,38 | 0,20 | 3,01 | 0,90 | 7,66 | 0,05 |
| pm `weekly_project_status` | 36 | 202.455 | 1,50 | 0,77 | 11,49 | 1,80 | 29,90 | 0,25 |
| sdlc `change_request_to_pr` | 14 | 12.000 | 0,05 | 0,03 | 0,47 | 0,70 | 0,96 | 0,05 |

Importi in USD. Cosa significa:

- **Un file con prezzi a zero** (`{input: 0, output: 0}`, un livello gratuito) dà un caso
  peggiore di 0 USD e un budget di default di 0,0001 USD. È previsto: ogni chiamata costa zero,
  quindi ci sta sempre. Il tetto del provider e il controllo prima di ogni chiamata restano.
- Sono **limiti, non bollette attese**: ogni ritentativo e riparazione usati, un token per byte
  della richiesta più grande possibile, ogni risposta lunga quanto `max_tokens`. Un run normale
  costa molto meno. Con i prezzi, i limiti di pm e spec sono alti perché gli input sono tuoi;
  passa un `--budget-usd` più basso con `--allow-low-budget` se accetti che un run lungo si fermi.
- Vale anche il tetto del provider (`budget_usd` nel file dei modelli), condiviso da tutti i run:
  con il tetto di 1,00 USD del runbook, il default di 1,80 USD di pm viene fermato dal tetto
  (uscita 3).
- `magister demo sdlc --live` mantiene il proprio limite di 1 USD per run (esegue codice scritto
  dal modello); un caso peggiore più alto viene rifiutato a meno di `--allow-low-budget`.
- Il `tests/test_<pack>_line_budget.py` di ogni pack verifica il default dal vivo contro un conteggio
  indipendente con queste configurazioni di riferimento, e che instradare una stazione su un
  modello più caro lo alzi.

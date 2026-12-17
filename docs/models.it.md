# Modelli per stazione

*[English](models.md#a-model-per-station)*

Questa pagina copre solo la scelta del modello per stazione. Provider, chiavi, prezzi e budget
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
  small: groq/llama-3.1-8b-instant   # provider/modello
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
- La linea del pack data chiede `small` e 512 token su `generate_tests` e `inspect`.
  `magister costs recommend` propone una modifica di questo tipo come ipotesi
  ([FinOps](finops.it.md)); non la applica mai.

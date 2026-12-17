# Modelli reali: budget delle linee

Questa pagina riporta in italiano solo la sezione sui budget delle linee. Il resto (provider,
file di configurazione, costi, cosa registra un run) è in [models.md](models.md).

## Budget delle linee

Ogni linea dei pack fissa `budget_usd`, il massimo che un run può spendere. Deve coprire il
**caso peggiore di un run reale**, altrimenti il motore ferma un run normale prima della fine
(si ferma prima di ogni chiamata se quanto speso più il caso peggiore di quella chiamata supera
il budget). I budget erano tarati sul simulatore (da 0,03 a 0,25 USD); ora sono calcolati
dalla linea:

caso peggiore = chiamate al modello x il massimo addebitabile per una chiamata

- **Chiamate**: ogni agente gira una volta, più `max_retries` per ogni gate successivo che
  rimanda un rifiuto a lui o a una stazione precedente; ogni run chiede una volta (pm: due, la
  seconda richiesta sul grounding) e ogni richiesta può avere una riparazione del JSON.
- **Per chiamata**: il limite dell'adattatore stesso (vedi *Cost and budgets* in models.md) per
  le configurazioni di riferimento: il modello di default di tre preset al prezzo pubblicato,
  `max_tokens: 2048`, e un provider senza prezzi (`max_tokens: 1024`, quindi 0,05 USD a
  chiamata). Il prompt di riferimento è il doppio della richiesta più grande della demo del
  pack, arrotondato (sdlc: 24.000 byte, perché il suo repository di esempio è minuscolo). Un byte
  conta come un token, un limite superiore.

Prezzi, USD per 1M di token input / output, fascia standard, letti il 2026-12-17 (cambiano:
verificali prima di contarci): `claude-haiku-5-5` 0,10 / 0,50
([Anthropic](https://platform.claude.com/docs/en/about-claude/pricing)), `gpt-6-luna`
0,10 / 0,50 ([OpenAI](https://developers.openai.com/api/docs/pricing)), `gemini-3.8-flash`
1,50 / 7,50 dal 2027-01-01, 0,75 / 3,75 fino al 2026-12-31
([Google](https://aistudio.google.com/docs/pricing)). Per confronto, modelli più grandi:
`claude-sonnet-5-5` 2 / 10, `gpt-6-sol` 2 / 10.

| Linea | Chiamate | Prompt (byte) | Haiku 5.5 | GPT-6 Luna | Gemini 3.8 Flash | Senza prezzi | Sonnet 5.5 | Budget |
|---|---|---|---|---|---|---|---|---|
| data `retail_sales_consolidation` | 12 | 14.000 | 0,05 | 0,03 | 0,44 | 0,60 | 0,92 | **0,65** (era 0,03) |
| spec `change_request_to_spec` | 18 | 12.000 | 0,06 | 0,04 | 0,60 | 0,90 | 1,24 | **0,95** (era 0,05) |
| pm `weekly_project_status` | 36 | 24.000 | 0,21 | 0,12 | 1,85 | 1,80 | 4,20 | **1,90** (era 0,25) |
| sdlc `change_request_to_pr` | 14 | 24.000 | 0,08 | 0,05 | 0,72 | 0,70 | 1,63 | **0,75** (era 0,05) |

Importi in USD. Ogni pack ha `tests/test_line_budget.py`, che ricalcola il caso peggiore con
gli adattatori veri e fallisce se il budget non lo copre più (data, spec e pm verificano anche
che il prompt di riferimento sia ancora il doppio della richiesta più grande della demo): i due
non possono più divergere.

Cosa significa:

- Sono **limiti, non bollette attese**: un run che usa ogni ritentativo dei gate e ogni
  riparazione, con ogni risposta lunga quanto `max_tokens`. Un run normale costa molto meno.
- Un modello più grande, un `max_tokens` più alto o input più grandi richiedono un budget più
  alto: nella Control Room imposta `budget_usd` per quella linea in `live_lines`;
  `magister demo data|pm|spec --live` lo calcolano all'avvio per il tuo modello (con i limiti
  degli schemi come dimensione del prompt, quindi più alto). Con Sonnet 5.5 la linea pm
  richiede circa 4,20 USD.
- Vale anche il tetto del provider (`budget_usd` nel file dei modelli), condiviso da tutti i run.
- sdlc: `magister demo sdlc --live` passa ancora il proprio `--budget-usd` (default 0,05, al
  massimo 1), che prevale sul budget della linea.

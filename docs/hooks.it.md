# Notifiche: hook osservatori

[English](hooks.md)

Magister può avvisare le persone che un gate le sta aspettando, nello strumento che già
guardano (un canale di chat, un sistema di ticket, un relay che manda email). Quando un evento
viene registrato, invia un webhook firmato. Progetto e decisioni:
[ADR 0029](adr/0029-observer-hooks.md).

Un hook **osserva soltanto**. Non può approvare, respingere, bloccare, ritardare o cambiare
un'esecuzione, e non chiama mai un modello. Un'esecuzione non aspetta mai un hook, e una
consegna fallita non fa mai fallire un'esecuzione.

## Che cosa porta una notifica, e che cosa non porta mai

Una notifica porta solo identificativi e un link: tipo di evento, id dell'esecuzione, chiave e
titolo della linea, id del gate e della richiesta, numero e hash del record di audit, orario, e
un link alla pagina della Control Room. Lo schema completo è in [hooks.md](hooks.md).

**Non porta mai** il contenuto degli artefatti, l'output dei modelli, i prompt, i dati
iniziali, le note di gate o di modifica, il motivo di un Andon, il motivo di fine di
un'esecuzione, i costi o i nomi delle persone. Il testo di un'esecuzione può contenere
istruzioni iniettate nei prompt: una notifica non deve portarle in una chat. Lo schema è fisso
nel codice: chi ospita il server sceglie il formato, mai i campi.

Il link apre la Control Room, che chiede l'accesso. Nelle notifiche non c'è un pulsante
"approva", per scelta: una decisione ha bisogno dell'identità verificata e della prova di ciò
che la persona ha visto, che solo la pagina del gate ha.

Che cosa esce comunque: che un'esecuzione esiste, la sua linea, i suoi gate e quando. Chi
configura un hook lo accetta.

## Eventi

| Evento | Quando |
|---|---|
| `gate.requested` | un gate aspetta una decisione |
| `andon.pulled` | è stato tirato l'Andon su un'esecuzione, o su tutte (una sola notifica per l'arresto globale) |
| `run.halted` | un'esecuzione si è fermata per il proprio Andon |
| `run.failed` | un'esecuzione è finita senza completarsi (`status`: `failed` o `rejected`) |
| `run.completed` | un'esecuzione è stata completata |

## Configurazione (config del server)

Solo chi ospita il server configura gli hook. Un file di linea non può: una linea con una chiave
`hooks:` viene rifiutata. Lo schema della configurazione, con tutti i campi, è in
[hooks.md](hooks.md#configuration-server-config). In breve: `allowed_hosts` (nomi esatti, per la porta 443; `host:porta` per le altre),
`secret` e `url_secret` sono **nomi** di segreti letti dal provider dell'ADR 0021, mai valori;
con `format: slack` anche l'URL è un segreto. Il server non parte se un segreto manca o non è
valido, se un evento è sconosciuto, o se un URL non rispetta le regole.

## Verificare una notifica (chi riceve deve farlo)

Ogni richiesta è firmata con lo schema [Standard Webhooks](https://www.standardwebhooks.com/):
`webhook-id` (uguale a ogni nuovo tentativo: si usa per scartare i duplicati),
`webhook-timestamp` (rifiutare se sbaglia di oltre cinque minuti), `webhook-signature`
(`v1,` + base64 dell'HMAC-SHA256 di `<id>.<timestamp>.<corpo>`). Il segreto ha la forma
`whsec_<base64>`.

## Consegna, errori e registro di audit

- La consegna è asincrona, dopo che il record dell'evento è stato salvato, con una coda limitata
  e un worker per hook.
- Timeout, connessione fallita, `429` e `5xx` vengono ritentati (1 s, 4 s, 16 s). Le altre
  risposte sono definitive. I redirect non vengono seguiti.
- **La consegna è "almeno una volta"**: scartare i duplicati con `webhook-id`.
- Ogni consegna è registrata nella **catena di controllo** del motore: `hook.delivered`,
  `hook.failed` o `hook.dropped`. Nessun URL viene mai registrato. Le catene delle esecuzioni
  non cambiano.
- Se una notifica fallisce, la Control Room mostra **notifica non consegnata** sull'esecuzione e
  sulla scheda del gate.
- Dopo un riavvio (con `persist_runs`), ogni gate ancora in attesa viene notificato di nuovo una
  volta, con `renotify: true` e un nuovo `webhook-id`.

## Destinazioni e controllo degli indirizzi

Solo HTTPS. A ogni tentativo il nome viene risolto, ogni indirizzo controllato, e la connessione
va a un indirizzo controllato. Un indirizzo deve essere pubblico, e le forme IPv6 che contengono
un IPv4 (mapped, compatible, 6to4, NAT64, Teredo) vengono aperte e controllate. Così un hook non
può essere puntato su `169.254.169.254`, su un servizio di loopback o sulla rete interna, neanche
passando dal DNS.

## Prova in locale: "approvazione richiesta"

1. Crea un segreto e avvia il ricevitore di prova, che stampa ogni notifica:

   ```bash
   export MAGISTER_HOOK_SECRET=$(python -c "import base64, secrets; print('whsec_' + base64.b64encode(secrets.token_bytes(32)).decode())")
   python deploy/hooks/receiver.py --port 8787
   ```

2. In un altro terminale, con lo stesso `MAGISTER_HOOK_SECRET`, aggiungi alla config del server
   il blocco `hooks` dell'esempio locale in [hooks.md](hooks.md#try-it-locally-approval-requested)
   (`allow_private_addresses: true` solo per la prova; `in_demo: true` solo se usi `--demo`).

3. Avvia `magister serve --config <file>`, avvia un'esecuzione nella Control Room e guarda il
   ricevitore stampare `gate.requested … open http://127.0.0.1:8000/#/runs/…` quando
   l'esecuzione arriva al suo gate. Ferma il ricevitore e avvia un'altra esecuzione: la pagina
   mostra **notifica non consegnata**, e la catena di controllo registra `hook.failed`.

## Non ancora coperto

Le notifiche in coda sono in memoria (manca una coda persistente: è il divario verso la
produzione); non c'è instradamento per persona, né formato email o Teams dedicato, né proxy, né
host con caratteri jolly.

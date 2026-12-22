# Checkpoint firmati e ancore esterne

[English](audit-anchoring.md) · Decisione: [ADR 0022](adr/0022-signed-checkpoints-and-external-anchors.md) (Accepted)

La [traccia di audit](audit.md) è una catena di hash: se si cambia un record, la catena si
rompe. Da sola però non può mostrare che qualcuno che può scrivere il database **e** ha la
chiave HMAC ha ricostruito un'intera catena, o ne ha tagliato la fine. I checkpoint chiudono
questa falla, fino all'ultimo checkpoint:

- un **checkpoint** dice "la run R aveva la testa H al record N", ed è firmabile con **Ed25519**;
- viene pubblicato su un'**ancora**: uno spazio in cui chi scrive l'audit può aggiungere ma non
  riscrivere;
- `magister audit verify --anchors` fallisce quando catena e checkpoint non concordano, e
  `--public-key` permette a chiunque di controllare le firme **senza un segreto**.

Il formato dei record non cambia. Le catene scritte prima di questa funzione si verificano come
prima, e una versione precedente di Magister legge i database scritti con essa.

## Installazione

```bash
pip install -e ".[signing]"   # dalla radice del repository; Ed25519 tramite il pacchetto cryptography
```

Senza l'extra tutto funziona come prima, e si possono comunque ancorare checkpoint non firmati;
la firma, `--public-key` e `audit keygen` si fermano con un messaggio che nomina l'extra.

> **Beta: per impostazione predefinita non si ancora nulla.** In questa beta nessun host
> costruisce uno store ancorato: la Control Room (`magister serve`) e le demo non ancorano
> (collegarle è un lavoro successivo). Lo si attiva da sé, come qui sotto.

## Partenza rapida

```bash
mkdir -p secrets && chmod 700 secrets
magister audit keygen --secrets-dir secrets --public audit-signing.pub
# la chiave privata è secrets/AUDIT_SIGNING_KEY (modo 600 su POSIX; su Windows restringetene l'ACL);
# audit-signing.pub va a chi verifica, per un canale che il server non controlla

mkdir anchors
magister audit anchor --db audit.db --anchors anchors --secrets-dir secrets --first-anchor
# su Windows, dove i permessi dei file non si possono controllare, aggiungete --allow-unchecked-permissions
# dopo aver protetto la cartella con le ACL (ADR 0021)
magister audit verify --db audit.db --anchors anchors --public-key audit-signing.pub --require-sealed
```

`audit anchor` pubblica la testa attuale di ogni run (o di `--run <id>`). Rifiuta una catena
che non si verifica (con `--key-file`, anche il suo HMAC) o che non concorda con i checkpoint
precedenti della run, e salta una run la cui testa è già ancorata. Una run **senza alcun
checkpoint precedente** viene ancorata solo con `--first-anchor`, e l'output lo dice: un primo
ancoraggio garantisce la catena **così com'è adesso**, qualunque cosa le sia successa prima,
compresa una riscrittura da parte di chi ha la chiave HMAC. Una cartella esistente è un'ancora a
cartella; qualunque altro percorso è un file JSON Lines.

La chiave privata viene letta come segreto `AUDIT_SIGNING_KEY` da `--secrets-dir` (il contratto
del provider di segreti su file dell'ADR 0021): su POSIX si rifiuta un file accessibile ad altri,
scrivibile dal suo gruppo o di proprietà di un altro utente.

## Ancorare ogni run in automatico

Si avvolge lo store dell'audit; il motore non cambia:

```python
from magister import Engine, SqliteAuditStore
from magister.anchoring import AnchoredAuditStore, DirectoryAnchorSink, Ed25519Signer

signer = Ed25519Signer.from_secrets_provider(provider)  # legge il segreto AUDIT_SIGNING_KEY
store = AnchoredAuditStore(
    SqliteAuditStore("audit.db"),
    DirectoryAnchorSink("/mnt/worm/anchors"),
    signer=signer,
    every=50,
    audit_key=audit_key,  # la chiave HMAC del motore, per le catene di allarme qui sotto
)
engine = Engine(handlers, llm=llm, audit_store=store, audit_key=audit_key)
```

Un checkpoint viene pubblicato quando una run finisce e ogni `every` record. **I record dopo
l'ultimo checkpoint non sono protetti**: tagliarli non viene rilevato. Con il valore predefinito
`every=0` quella finestra è **l'intera run in corso**, fino alla sua chiusura; impostate `every`
per ridurla. Una run in corso senza ancora alcun checkpoint, e una catena di controllo del motore
(mai chiusa), falliscono `verify --anchors` con "no anchored checkpoint": verificate un database
vivo contro le ancore solo con `every` impostato.

Se l'ancora non è raggiungibile la run prosegue, e l'Andon non scatta: l'errore va nei log, viene
contato nella metrica `magister.audit.checkpoints` (`outcome=failed`) e si riprova (al record
successivo della run, e una run in sospeso per ogni scrittura successiva nello store). La
chiusura viene tentata tre volte (`seal_attempts`). Se il suo checkpoint non si riesce comunque a
pubblicare:

- la run compare in `store.unanchored_seals` finché un nuovo tentativo non riesce;
- nello store dell'audit viene scritta una **catena di allarme** `anchoring-alert-<run>-<seq>`
  (`run.started` con run, seq e testa; `audit.anchor_failed`; `run.ended` con stato
  `anchor_failed`), firmata HMAC con `audit_key` e chiusa, quindi visibile ovunque si elenchino
  le run;
- la metrica conta `outcome=seal_unanchored`.

Lo stato dei tentativi è in memoria: dopo un riavvio una chiusura fallita non viene ritentata da
sola. La sua catena di allarme la indica; eseguite `magister audit anchor --run <id>` (con
`--first-anchor` se la run non aveva checkpoint prima della chiusura). Fino ad allora
`verify --anchors` fallisce su quella run.

## Cosa controlla `verify --anchors`

Oltre ai controlli consueti (catena, `--key-file`, `--expect-head`, `--require-sealed`), per
ogni run fallisce quando:

| Messaggio | Significato |
|---|---|
| `the records stored as run X belong to another run` | le righe di un'altra run sono state copiate sotto questo id |
| `no anchored checkpoint for this run` | per quella run non è stato ancorato nulla |
| `record N differs from its anchored head (chain rewritten)` | la catena è stata ricostruita |
| `seq N was anchored but the chain ends at seq M (truncated)` | dei record sono stati tagliati |
| `anchored but missing from the database` | un'intera run è stata cancellata (solo senza `--run`) |
| `checkpoint at seq N is not signed` / `... signed by key K, not a given key` / `... has no valid signature` | con `--public-key`: non firmato, chiave sconosciuta o firma falsa |
| `the run is sealed but its end is not anchored` | la chiusura non è mai stata ancorata: eseguite `audit anchor` |
| `checkpoints are signed but no public key was given` | codice di uscita **3**: passate `--public-key`, oppure `--no-signature-check` |
| `FAIL  anchors  ...` | l'ancora contiene qualcosa che non è un checkpoint: non ci si fida di nulla |

Codici di uscita: 0 tutto verificato, 2 qualcosa è fallito (la manomissione prevale su tutto),
3 l'unico problema sono checkpoint firmati controllati senza chiave, 1 un errore d'uso o un file che
non si può leggere come database di audit ([cosa fare](audit.md#a-database-that-cannot-be-read), in inglese).
`verify` e `anchor` aprono il database in sola lettura: i checkpoint vanno solo nelle ancore.

Una riga `OK` termina per esempio con `anchored to seq 41 (3 checkpoints, signed by 1f2e...)`
e, se ci sono record dopo l'ultimo checkpoint, quanti sono: tagliarli non verrebbe rilevato.
`--anchors` e `--public-key` si possono ripetere (più ancore, chiavi ruotate).

> **`--no-signature-check` non controlla alcuna firma.** Il risultato si regge allora solo
> sull'archivio delle ancore: vale quanto la garanzia che nessuno che possa riscrivere la catena
> possa anche scrivere in quell'archivio. Chi può aggiungere all'ancora (anche a un file in sola
> aggiunta) può aggiungere checkpoint per una catena falsa, pur senza poter togliere quelli
> autentici. Per avere una prova, passate sempre `--public-key` con una chiave ottenuta per un
> canale che il server non controlla.

## Chiavi

- Chiave privata: PEM PKCS#8, oppure il seme di 32 byte come 64 caratteri esadecimali. Va in un
  gestore di segreti; il firmatario non la stampa e non la serializza mai. `keygen` la scrive come
  `AUDIT_SIGNING_KEY` in `--secrets-dir`, modo 600 su POSIX; su Windows restringete voi l'ACL
  del file.
- Chiave pubblica: PEM, oppure 64 caratteri esadecimali. Il suo **key id** sono i primi 16
  caratteri esadecimali dello SHA-256 della chiave grezza: lo stampa `keygen` ed è scritto in
  ogni checkpoint.
- **Rotazione**: si crea una nuova coppia, si cambia il firmatario, si tiene la vecchia chiave
  pubblica per la verifica (`--public-key old.pub --public-key new.pub`), si distrugge la
  vecchia chiave privata.
- **Compromissione**: chi ruba la chiave può aggiungere checkpoint, non togliere quelli già
  ancorati, quindi una catena riscritta fallisce comunque. La revoca di una chiave da un certo
  istante non è ancora implementata.

## Ancore

| Ancora | Uso | Cosa la rende immutabile |
|---|---|---|
| `FileAnchorSink` (un file `.jsonl`) | **solo beta, non è una prova** | solo il posto in cui sta: un altro host o utente, `chattr +a`, un volume write-once. Sullo stesso disco del database, con gli stessi permessi, non aggiunge nulla contro chi scrive. Un'ultima riga troncata (un crash durante la scrittura) fa fallire la lettura: spostate il file da parte, tenetelo come prova, iniziatene uno nuovo e passateli entrambi a `--anchors` dopo aver esaminato la riga troncata |
| `DirectoryAnchorSink` (una cartella) | conformità, test, un mount WORM | ogni checkpoint è un nuovo file in sola lettura, scritto con un nome temporaneo e collegato al nome finale, mai sovrascritto: `run-<id>/<seq>-<head>-<hash del contenuto>.json`. Create prima la cartella: un percorso che non è una cartella esistente viene preso come ancora a file |
| S3 Object Lock / Azure immutable blob | produzione | la policy di conservazione dello storage (adattatore non ancora incluso) |

### Collegare un object storage

Un adattatore implementa `publish` e `checkpoints` e deve passare i test di contratto in
`tests/test_anchoring.py` (aggiungendolo a `SINKS`). Mantiene lo schema dei nomi dell'ancora a
cartella.

- **S3 Object Lock**: un bucket creato con Object Lock, una retention predefinita in modalità
  **compliance** (la modalità governance può essere tolta da utenti privilegiati) più lunga del
  periodo per cui va conservato l'audit. `publish` è un `PutObject` con `If-None-Match: *`, così
  una chiave esistente non viene mai sostituita, più un checksum del contenuto; `checkpoints`
  elenca il prefisso `run-<id>/` e legge ogni oggetto. Le credenziali di chi scrive permettono
  solo `PutObject` e `GetObject`, mai `PutObjectRetention`, `PutBucketObjectLockConfiguration`
  o la cancellazione.
- **Azure immutable blob storage**: un container con una policy di retention temporale
  **bloccata** (una policy non bloccata si può rimuovere), oppure l'immutabilità a livello di
  versione. `publish` è un Put Blob con `If-None-Match: *`; `checkpoints` elenca per prefisso.
  L'identità di chi scrive non ha il diritto di cambiare o cancellare la policy.

In entrambi i casi fanno fede i timestamp dello storage, non il campo `ts` del checkpoint
(l'orologio di chi scrive).

## Cosa non prova

- I record dopo l'ultimo checkpoint: tagliarli non viene rilevato. Con il valore predefinito
  `every=0` è l'intera run in corso. Usate `every`.
- Che un record sia vero: solo che non è cambiato dopo il suo checkpoint.
- Nulla, se l'ancora è scrivibile dalla stessa persona che scrive il database.
- Niente qui è un'affermazione legale; usarlo per gli obblighi di registrazione dell'AI Act
  richiede una revisione legale.

Avanti: [Traccia di audit](audit.md) · [Modello delle minacce](security/threat-model.md)

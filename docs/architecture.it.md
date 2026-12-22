# Architettura

*English: [architecture.md](architecture.md)*

Come è fatto Magister oggi, come si muove un'esecuzione al suo interno e dove stanno i confini di
fiducia. Verificato sul codice il 22/12/2026. Per i termini parti dal [glossario](glossary.it.md).
Le decisioni e i loro motivi sono negli [ADR](adr/), i limiti nel
[modello delle minacce](security/threat-model.md) (in inglese). Che cosa aggiungerà la produzione,
e che cosa manca per arrivarci, è in
[Architettura di produzione](architecture-production.it.md).

I disegni grandi di questa pagina si modificano aprendo
[magister-architettura.drawio](images/architecture/magister-architettura.drawio) in
[draw.io](https://app.diagrams.net); dopo una modifica le immagini vanno esportate di nuovo.

![Infrastruttura di oggi: persone, accesso, motore, sistemi esterni e database SQLite](images/architecture/1-infrastruttura-oggi.png)

## 1. Il quadro generale

Un processo, un file di database. Il motore è l'unica strada verso un modello, una decisione a un
gate o un risultato salvato. Gli strati sopra sono suoi clienti: il motore non si affida a loro per
nessuna regola.

```mermaid
flowchart TB
  subgraph H["Persone"]
    ST["Chi avvia"] ~~~ V[Validator] ~~~ M[Manager] ~~~ A[Architect]
  end
  subgraph S["Accesso"]
    CR["Control Room<br/>pagina web e API REST"]
    CLI["Riga di comando<br/>check · run · demo · audit · costs"]
    PY["API Python"]
  end
  subgraph W["Il lavoro: che cosa porta una linea"]
    YL["Linea YAML<br/>handler già pronti"]
    PK["Pacchetti<br/>linea + handler Python"]
  end
  subgraph E["Motore: il nucleo fidato"]
    EN["Esecuzioni<br/>in fila, in parallelo, master e operai"]
    G["Gate<br/>ruoli, separazione dei compiti, valutatore"]
    B["Budget e Andon<br/>caso peggiore prima di ogni chiamata"]
    AU["Registro<br/>una catena di impronte per esecuzione"]
  end
  subgraph O["Fuori"]
    LLM["Fornitori di modelli"]
    CN["Cartella<br/>connettore"]
    HK["Webhook<br/>notifiche"]
    OT["OpenTelemetry"]
  end
  DB[("File SQLite<br/>registro, stato, spesa")]
  H --> S --> E
  W --> E
  E -->|"adattatori"| LLM
  E -->|"solo byte approvati"| CN
  E -.->|"solo id e un link"| HK
  E -.-> OT
  E --> DB
```

| Parte | Dove | Che cosa sapere |
|---|---|---|
| Motore | `engine.py`, `line.py`, `artifacts.py`, `audit.py`, `principals.py` | Non conosce nessun settore. Tutti i controlli sui permessi sono qui, non nella pagina né nella riga di comando |
| Modi di eseguire | `parallel.py`, `orchestrator.py`, `orchestration.py`, `evaluation.py` | Stazioni in parallelo (ADR 0016), un master con i suoi operai (ADR 0025), un controllo automatico prima di un gate (ADR 0027) |
| Linee | `yamlline.py`, `builtins.py`, `packs/` | A una linea basta lo YAML (ADR 0028); un pacchetto aggiunge handler Python, trovati tramite entry point |
| Documenti in ingresso | `documents/` | File caricati in un'esecuzione: testo, Markdown e CSV letti direttamente; xlsx, docx e pdf in un processo separato con limiti (ADR 0026) |
| Risultati in uscita | `saving.py`, `connectors/` | Un risultato approvato si salva in una cartella locale (ADR 0031, prima fetta). Altre destinazioni non esistono ancora |
| Modelli | `live/`, `simulation.py` | Simulati di base; fornitori veri con la tua chiave API, scelti da chi ospita Magister |
| Accesso | `server/`, `cli.py` | La Control Room riconosce le persone con un token. La riga di comando accetta i nomi che le dai: serve a provare una linea |

## 2. Una linea è un dato

Una linea è un file YAML, caricato in un `LineDef` che non si può modificare. Questa,
[document-brief](../examples/document-brief/document-brief.line.yaml), non contiene Python:

```mermaid
flowchart LR
  U[/"documento caricato"/] --> I["intake<br/>tool, read"]
  I --> B["brief<br/>agent"]
  B --> G{{"brief_review<br/>gate: una persona"}}
  G -->|approva| S["save<br/>tool, external"]
  G -->|"respinge con una nota"| B
  S --> F[/"file Markdown"/]
```

Viene rifiutata al caricamento se, tra le altre regole:

- una stazione che scrive o esce all'esterno dipende, anche indirettamente, da un risultato
  dell'AI che nessun gate precedente ha esaminato;
- una stazione legge un risultato prima del gate che lo esamina;
- un tool non dichiara il suo effetto, o un agent o inspector ne dichiara uno diverso da `read`;
- una stazione valutata non ha un gate dopo di sé, o un master non ha il gate finale;
- una stazione salva con un connettore e nessun gate esamina ciò che salva.

All'avvio l'impronta della linea entra nella catena del registro. Il motore la ricontrolla durante
l'esecuzione, quindi niente può cambiare la linea mentre lavora.

## 3. Vita di un'esecuzione

![Flusso di un'esecuzione a corsie: chi avvia, motore, modello, revisore, registro](images/architecture/2-flusso-esecuzione.png)

Lo stesso percorso, con i record che finiscono nella catena:

```mermaid
sequenceDiagram
  participant P as Chi avvia
  participant E as Motore
  participant S as Stazione
  participant L as Modello
  participant V as Validator
  participant A as Registro
  P->>E: avvia, con i documenti
  E->>A: run.started (impronta della linea)
  loop ogni stazione
    E->>A: station.started
    E->>S: solo ingressi approvati
    S->>E: chiede una chiamata al modello
    E->>E: il caso peggiore sta nel budget?
    E->>L: richiesta
    L-->>E: risposta, token
    E->>A: llm.call (costo, impronte)
    S-->>E: artefatto
    E->>A: artifact.proposed
  end
  E->>A: gate.requested
  V->>E: approva, modifica o respinge, con l'impronta vista
  E->>E: ruolo, separazione dei compiti, impronta
  E->>A: gate.decided
  Note over E,A: se c'è una stazione di salvataggio
  E->>A: connector.intent
  E->>E: scrive i byte approvati, mai sopra un file
  E->>A: connector.called (esito)
  E->>A: run.completed (sigillata)
```

Un'esecuzione è `running`, `awaiting_gate` o `stopped` (Andon) e finisce `completed`, `rejected` o
`failed`. Un rifiuto rimanda il lavoro alla stazione indicata da `on_reject`; se manca, chiude
l'esecuzione.

**Riavvii.** Di base lo stato delle esecuzioni in corso è solo in memoria e un riavvio le perde;
restano le loro catene. Con `persist_runs: true` la Control Room salva lo stato accanto al registro
e le riprende, dopo averlo confrontato con la catena (ADR 0013).

## 4. Che cosa impone il motore, e quando

```mermaid
flowchart LR
  subgraph W["Prima di una stazione"]
    W1["ingressi approvati o rilasciati"]
    W2["nessun Andon tirato"]
    W3["linea invariata"]
  end
  subgraph M["A ogni chiamata al modello"]
    M1["il caso peggiore sta nel budget"]
    M2["e nel tetto del fornitore, se reale"]
    M3["chiamata e costo registrati"]
  end
  subgraph D["A ogni decisione"]
    D1["una persona con il ruolo giusto"]
    D2["non chi ha avviato o modificato"]
    D3["legata all'impronta che ha visto"]
  end
  subgraph C["A ogni salvataggio"]
    C1["quell'approvazione è nella catena"]
    C2["stessi byte mostrati al gate"]
    C3["esito incerto: Andon"]
  end
  W --> M --> D --> C
```

L'elenco completo, con il test dietro ogni regola, è in [Guarantees](guarantees.md) (in inglese).

## 5. La catena del registro

Ogni esecuzione ha la sua catena: il record *n* contiene lo SHA-256 del record *n−1* e un record di
chiusura la sigilla. I trigger di SQLite rifiutano modifiche, cancellazioni e inserimenti fuori
sequenza; con una chiave HMAC ogni record è anche firmato. Gli Andon globali e le consegne dei
webhook vanno nella catena di controllo del motore. Le catene contengono impronte e id: un record
prova su quale contenuto esatto si è deciso. Vedi [Audit trail](audit.md) (in inglese).

Chi può riscrivere l'intero database, e ha la chiave, può comunque costruire una catena falsa ma
coerente. La scoprono i checkpoint firmati e conservati altrove (ADR 0022,
[ancoraggio](audit-anchoring.it.md)); di base non se ne pubblica nessuno.

## 6. Dove si aggancia qualcosa

| Punto | Meccanismo | Oggi |
|---|---|---|
| Una linea senza codice | YAML, `line_files` nella configurazione del server | Handler pronti: agente con prompt, lettore di documenti, salvataggio |
| Una linea con codice | entry point `magister.lines`, `magister.demos` | Sette pacchetti in questo repository |
| Modelli | `LLMAdapter`, `BudgetAware` | Simulato, Anthropic, qualunque servizio compatibile con OpenAI: [Modelli](models.it.md) |
| Salvare risultati | `Connector` | Solo cartella locale: [Salvare i risultati approvati](save-results.it.md) |
| Notifiche | hook osservatori, webhook firmati | Osservano soltanto: [Notifiche](hooks.it.md) |
| Archivio del registro | `AuditStore` | SQLite; Postgres è sperimentale e non si può ancora scegliere dalla configurazione |
| Stato delle esecuzioni | `RunStateStore` | Memoria, SQLite |
| Accesso delle persone | `IdentityProvider` | Token; l'accesso unico aziendale non c'è ancora |
| Segreti | `SecretsProvider` | Variabili d'ambiente, file montati (ADR 0021) |
| Telemetria | API OpenTelemetry | Qualunque backend: [Observability](observability.md) (in inglese) |

Non ci sono un client o un server MCP, né connettori per SharePoint, OneDrive o archivi cloud.

## 7. Confini di fiducia

```mermaid
flowchart TB
  subgraph UN["Non fidato"]
    MO["Risposte del modello"]
    DOC["Documenti caricati"]
    NET["Risposte dei fornitori"]
  end
  subgraph PA["Autenticato"]
    HU["Persone nella Control Room"]
  end
  subgraph TR["Fidato: lo stesso processo"]
    EN["Motore"] --- HD["Handler dei pacchetti"]
  end
  subgraph BE["Si scopre, non si impedisce"]
    DBW["Chi può scrivere nel database"]
    FW["Chi può scrivere nella cartella"]
  end
  MO -->|"validate, poi un gate"| EN
  DOC -->|"limiti, lettura separata"| EN
  NET -->|"limiti, lettura rigorosa"| EN
  HU -->|"controllo dei permessi"| EN
  DBW -.->|"una catena alterata non si verifica"| EN
  FW -.->|"l'impronta nella catena è diversa"| EN
```

- **La risposta del modello è un dato.** Un agente non agisce sul mondo: lo fanno solo i tool, dopo
  un gate.
- **Gli handler sono codice fidato**, nel processo del motore. Non installare un pacchetto che non
  eseguiresti.
- **L'effetto di un tool è quello che dichiara l'autore della linea.** Il motore non scopre un tool
  che scrive mentre dice `read`.
- **I controlli dei pacchetti SDLC e SDD eseguono codice scritto dal modello**, dopo un gate e con
  dei limiti, solo su Linux. Prima di usarli leggi il
  [modello delle minacce](security/threat-model.md).

La mappa dei file è nella [versione inglese](architecture.md#8-repository-map).

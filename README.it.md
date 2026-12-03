# Magister

> **Gli agenti fanno girare la linea. Gli umani tengono la corda.**

Magister è un framework open source per gestire **fabbriche di agenti AI sotto controllo umano**.
Gli agenti producono; le persone restano al comando come **Architetto** (disegna la linea e le regole),
**Validatore** (approva ai gate) e **Gestore** (monitora, ferma e riavvia).

🇬🇧 [Read in English](README.md)

> **Stato: pre-alpha (0.0.x).** Le fondamenta ci sono; il motore è in sviluppo attivo.
> Vedi la [roadmap](docs/ROADMAP.md).

## Perché Magister

- **I gate umani sono strutturali.** Un agente non può saltare un'approvazione.
- **Motore indipendente dal dominio.** I domini (dati, commerciale, HR) sono *pack* installabili.
- **Verificabile.** Ogni artefatto registra chi o cosa l'ha prodotto, con quali input e modello, e chi l'ha approvato.
- **Osservabile.** Tracce, metriche e log OpenTelemetry di default.
- **AI Act by design.** Supervisione umana, tracciabilità e trasparenza sono parte del motore.
- **Standard aperti.** MCP per gli strumenti, OpenTelemetry per la telemetria, OpenAPI per l'API, adattatori LLM indipendenti dal modello.

## Installazione

```bash
pip install magister
```

## Demo

Guarda una fabbrica al lavoro in un minuto, offline e senza chiavi API: un modello simulato,
validatori simulati e dati di vendita sintetici con un errore piazzato apposta.

```bash
pip install -e . -e packs/data
magister demo data                       # validatore attento: il gate delle regole ferma l'errore
magister demo data --persona hasty       # l'ispettore lo segnala, la pubblicazione è bloccata
magister demo data --persona absent      # nessuno decide: la run resta in attesa al gate
magister demo data --persona rubberstamp # approva tutto: un controllo deterministico la blocca comunque
magister demo data --chaos               # picco di costo: Andon automatico, il gestore lo rilascia
```

Ogni run stampa una timeline in diretta, scrive un report HTML autonomo e un database di audit
verificabile con `magister audit verify --db <cartella>/audit.db`. La storia è raccontata in
[packs/data/README.md](packs/data/README.md) (in inglese).

## Sviluppo

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python -m venv .venv && source .venv/bin/activate
pip install -e . pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML
ruff check . && mypy && pytest
```

## Licenza

Apache-2.0. Vedi [LICENSE](LICENSE). Core e pack di riferimento sono open source; i moduli enterprise sono distribuiti a parte.

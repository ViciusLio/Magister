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

## Sviluppo

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
python -m venv .venv && source .venv/bin/activate
pip install -e . pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML
ruff check . && mypy && pytest
```

## Licenza

Apache-2.0. Vedi [LICENSE](LICENSE). Core e pack di riferimento sono open source; i moduli enterprise sono distribuiti a parte.

# Magister

> **Gli agenti fanno girare la linea. Gli umani tengono la corda.**

Magister è un framework Python open source per gestire **fabbriche di agenti AI sotto controllo umano**.
Gli agenti producono; le persone restano al comando come **Architetto** (disegna la linea), **Validatore**
(approva ai gate) e **Gestore** (controlla i costi, ferma la linea).

🇬🇧 [Read in English](README.md)

> **Stato: pre-alpha (0.0.x).** Non ancora su PyPI; la [pagina delle garanzie](docs/guarantees.md) (in inglese)
> elenca cosa è imposto oggi e cosa no.

## Che cos'è, in 30 secondi

Descrivi una linea di produzione come dati: stazioni svolte da agenti AI o da strumenti deterministici, e **gate**
dove decide una persona. Le regole le fa rispettare il motore; non sono prompt che il modello può ignorare.

```
ingest ─ profile ─ [ GATE ] ─ regole ─ [ GATE ] ─ transform ─ reconcile ─ … ─ [ GATE ] ─ pubblica
 tool     agente    umano     agente    umano      tool        tool                umano    tool
```

- **I gate sono strutturali.** L'output di una stazione rivista da un gate non è leggibile a valle finché una persona non lo approva, e nessun output AI non rivisto può raggiungere una stazione che scrive o invia.
- **Separazione dei compiti.** Chi avvia non approva; chi modifica non approva la propria modifica.
- **Andon.** Ferma una run o tutte, a mano o in automatico quando il budget verrebbe superato.
- **Registro a prova di manomissione.** Catena di hash di ogni passaggio, chiamata al modello e decisione, verificabile con un comando.
- **Osservabile.** Span e metriche OpenTelemetry.
- **Orientato all'AI Act.** Le funzioni corrispondono a obblighi di supervisione, registrazione e trasparenza (una mappatura, non una certificazione).
- **Modulare.** Un motore indipendente dal dominio più pack installabili (dati oggi; commerciale e HR in programma).

## Provalo

```bash
git clone https://github.com/ViciusLio/Magister && cd Magister
pip install -e . -e packs/data
magister demo data --persona rubberstamp   # un validatore distratto approva tutto; i dati sbagliati vengono comunque bloccati
```

Nessuna chiave API, nessun costo: modello simulato e dati di vendita sintetici. Altro in [Getting started](docs/getting-started.md).
Per usare un modello reale con la tua chiave API (OpenAI, Anthropic, Gemini, Groq, OpenRouter, Ollama locale e altri) vedi [Real models](docs/models.md) (in inglese).

## Mappa della documentazione

La documentazione è in inglese.

| | |
|---|---|
| [Concepts](docs/concepts.md) | linea, stazione, gate, artefatto, Andon, ruoli, pack |
| [Architecture](docs/architecture.md) | livelli, una run passo per passo, confini di fiducia (diagrammi) |
| [Getting started](docs/getting-started.md) | installazione, demo, verifica del registro, comandi |
| [Guarantees](docs/guarantees.md) | cosa impone il motore e cosa no |
| [Audit trail](docs/audit.md) | catena di hash, come verificarla, limiti |
| [Observability](docs/observability.md) | span, metriche, configurazione OpenTelemetry |
| [AI Act](docs/ai-act.md) | mappatura agli articoli, date, GDPR art. 22 |
| [Packs](docs/packs.md) | il pack dati e come scriverne uno |
| [Control Room](docs/control-room.md) | pagina web per validatori e gestori |
| [Real models](docs/models.md) | provider, chiavi API, prezzi, budget, `magister models check` |
| [FAQ](docs/faq.md) | domande difficili, risposte oneste |
| [Roadmap](docs/ROADMAP.md) · [ADR](docs/adr/) · [Modello di minaccia](docs/security/threat-model.md) | dove va e perché |

Indice completo: [docs/README.md](docs/README.md).

## Sviluppo

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[server]" -e packs/data pytest pytest-cov ruff mypy opentelemetry-sdk types-PyYAML
ruff check . && mypy && pytest
```

Regole per chi contribuisce: [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md).

## Licenza

Apache-2.0. Vedi [LICENSE](LICENSE). Il core e i pack di riferimento sono open source; gli eventuali moduli enterprise sono distribuiti a parte.

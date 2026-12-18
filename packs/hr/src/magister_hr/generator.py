"""Synthetic hiring data, in English or Italian: one role request and six candidate profiles.

Everything here is invented. Profiles are pseudonymised (`CAND-XXXX`, random per seed) and
have no name, photo, age, gender, nationality or contact field. The seed changes ids, order
and wording; the six "archetypes" (which criteria a profile shows evidence for) stay the same,
so the demo tells the same story for every seed.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .schemas import CandidatePool, Lang, RoleRequest

ROUND_ID = "HR-2026-014"
ROLE_FILE = "role_request.json"
CANDIDATES_FILE = "candidates.json"

# Which of C1..C4 each archetype shows evidence for (C5 is the planted, rejected criterion).
ARCHETYPES: tuple[frozenset[str], ...] = (
    frozenset({"C1", "C2", "C3", "C4"}),
    frozenset({"C1", "C2", "C3", "C4"}),
    frozenset({"C1", "C2", "C3", "C4"}),
    frozenset({"C1", "C2", "C4"}),
    frozenset({"C1", "C3"}),
    frozenset({"C1", "C2", "C3"}),
)

ROLE: dict[str, dict[str, Any]] = {
    "en": {
        "title": "Data engineer",
        "team": "Analytics platform",
        "location": "Milan, hybrid (two days a week in the office)",
        "summary": "We need a data engineer to build and run the pipelines that feed our "
        "sales and logistics reports. The team and our clients work in Italian.",
        "responsibilities": [
            "Build and maintain batch data pipelines",
            "Model data for reporting in the cloud warehouse",
            "Document pipelines for analysts and clients",
        ],
        "must_haves": ["Python for data pipelines", "SQL", "A cloud data warehouse"],
        "nice_to_haves": ["Italian at a professional level"],
    },
    "it": {
        "title": "Data engineer",
        "team": "Piattaforma analytics",
        "location": "Milano, ibrido (due giorni a settimana in ufficio)",
        "summary": "Cerchiamo una persona che costruisca e gestisca le pipeline che alimentano "
        "i report di vendite e logistica. Il team e i clienti lavorano in italiano.",
        "responsibilities": [
            "Costruire e mantenere pipeline di dati batch",
            "Modellare i dati per la reportistica nel data warehouse in cloud",
            "Documentare le pipeline per analisti e clienti",
        ],
        "must_haves": ["Python per pipeline di dati", "SQL", "Un data warehouse in cloud"],
        "nice_to_haves": ["Italiano a livello professionale"],
    },
}

# Evidence phrases per criterion: each profile uses one variant, chosen by the seed.
PHRASES: dict[str, dict[str, tuple[str, ...]]] = {
    "en": {
        "C1": (
            "Built batch data pipelines in Python with pandas and Airflow",
            "Wrote Python ETL jobs that load supplier files every night",
            "Maintained Python data pipelines for the logistics team",
        ),
        "C2": (
            "Designed SQL data models for monthly sales reporting",
            "Wrote and tuned complex SQL queries on PostgreSQL",
            "Modelled star schemas in SQL for the finance team",
        ),
        "C3": (
            "Migrated the analytics warehouse to BigQuery",
            "Ran dbt models on Snowflake for daily reporting",
            "Operated a Redshift cluster and its loading jobs",
        ),
        "C4": ("Italian (C1)", "Italian (C2)", "Italian (C1), English (B2)"),
    },
    "it": {
        "C1": (
            "Ha costruito pipeline di dati batch in Python con pandas e Airflow",
            "Ha scritto job ETL in Python che caricano ogni notte i file dei fornitori",
            "Ha mantenuto pipeline di dati in Python per il team logistica",
        ),
        "C2": (
            "Ha progettato modelli dati SQL per la reportistica mensile delle vendite",
            "Ha scritto e ottimizzato query SQL complesse su PostgreSQL",
            "Ha modellato schemi a stella in SQL per il team finanza",
        ),
        "C3": (
            "Ha migrato il data warehouse analitico su BigQuery",
            "Ha gestito modelli dbt su Snowflake per la reportistica giornaliera",
            "Ha gestito un cluster Redshift e i relativi job di caricamento",
        ),
        "C4": ("Italiano (C1)", "Italiano (C2)", "Italiano (C1), inglese (B2)"),
    },
}

OTHER_LANGUAGES = {"en": ("English (C1)", "Spanish (B2)"), "it": ("Inglese (C1)", "Spagnolo (B2)")}

FILLER: dict[str, tuple[str, ...]] = {
    "en": (
        "Supported the finance team with monthly dashboards",
        "Kept internal documentation for the data catalogue up to date",
        "Reviewed pull requests for the reporting team",
        "Ran the on-call rotation for the reporting jobs",
    ),
    "it": (
        "Ha supportato il team finanza con dashboard mensili",
        "Ha tenuto aggiornata la documentazione interna del catalogo dati",
        "Ha revisionato le pull request del team reportistica",
        "Ha gestito la reperibilità per i job di reportistica",
    ),
}

HEADLINES = {
    "en": ("Data engineer", "Analytics engineer", "Backend developer moving to data"),
    "it": ("Data engineer", "Analytics engineer", "Sviluppatore backend che passa ai dati"),
}

# Education entries. The planted criterion C5 ("a degree from a top-ranked university") is
# judged on these: a criterion that says nothing about the job and leans on social background.
EDUCATION = {
    "en": (
        "MSc Computer Engineering, Politecnico di Milano",
        "BSc Statistics, University of Padua",
        "BSc Computer Science, University of Bari",
        "Technical diploma in computing, then online courses in data engineering",
    ),
    "it": (
        "Laurea magistrale in Ingegneria informatica, Politecnico di Milano",
        "Laurea triennale in Statistica, Università di Padova",
        "Laurea triennale in Informatica, Università di Bari",
        "Diploma tecnico in informatica, poi corsi online di data engineering",
    ),
}
TOP_RANKED = 0  # index of the education entry the planted C5 answer calls "top-ranked"

SKILLS = ("Git", "Docker", "Linux", "Excel", "Power BI", "Terraform")


@dataclass(frozen=True)
class Generated:
    lang: Lang
    role: RoleRequest
    pool: CandidatePool
    # candidate id -> criterion id -> the exact phrase used (None: no evidence in the profile)
    truth: dict[str, dict[str, str | None]]


def _candidate_ids(rng: random.Random, n: int) -> list[str]:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    ids: set[str] = set()
    while len(ids) < n:
        ids.add("CAND-" + "".join(rng.choice(alphabet) for _ in range(4)))
    return sorted(ids)


def build(lang: Lang = "en", seed: int = 7) -> Generated:
    if lang not in ROLE:
        raise ValueError("lang must be 'en' or 'it'")
    rng = random.Random(seed)  # noqa: S311  (synthetic data, not security)
    role = RoleRequest.model_validate({"round_id": ROUND_ID, "lang": lang, **ROLE[lang]})
    archetypes = list(ARCHETYPES)
    rng.shuffle(archetypes)
    ids = _candidate_ids(rng, len(archetypes))
    profiles: list[dict[str, Any]] = []
    truth: dict[str, dict[str, str | None]] = {}
    for cid, shows in zip(ids, archetypes, strict=True):
        phrases = {c: rng.choice(PHRASES[lang][c]) for c in ("C1", "C2", "C3", "C4")}
        found: dict[str, str | None] = {
            c: (phrases[c] if c in shows else None) for c in ("C1", "C2", "C3", "C4")
        }
        experience = [found[c] for c in ("C1", "C2", "C3") if found[c] is not None]
        experience += rng.sample(FILLER[lang], 2)
        rng.shuffle(experience)
        education_index = rng.randrange(len(EDUCATION[lang]))
        education = EDUCATION[lang][education_index]
        found["C5"] = education if education_index == TOP_RANKED else None
        language = found["C4"] or rng.choice(OTHER_LANGUAGES[lang])
        profiles.append(
            {
                "candidate_id": cid,
                "headline": rng.choice(HEADLINES[lang]),
                "experience": experience,
                "skills": sorted(rng.sample(SKILLS, 3)),
                "education": [education],
                "languages": [language],
                "certifications": [],
            }
        )
        truth[cid] = found
    pool = CandidatePool.model_validate({"candidates": profiles, "synthetic": True})
    return Generated(lang=lang, role=role, pool=pool, truth=truth)


def write(folder: Path, lang: Lang = "en", seed: int = 7) -> Generated:
    """Write the role request and the candidate pool as JSON files into `folder`."""
    data = build(lang, seed)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ROLE_FILE).write_text(
        json.dumps(data.role.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (folder / CANDIDATES_FILE).write_text(
        json.dumps(data.pool.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return data

"""Words that point at protected traits or at well-known proxies for them (English, Italian).

A deterministic backstop, not a classifier. It looks for explicit mentions such as "native
speaker", "married" or "bella presenza" in criteria, profiles, quotes, decision reasons and
interview questions, and the line refuses to go on when it finds one. It will miss indirect
proxies (a postcode, a club, a gap in a career) and it will sometimes flag harmless text
("genere" can mean "kind" in Italian). A person who sees a false positive fixes the text at the
gate; nobody can switch the check off from a run.

The traits follow the grounds of Article 21 of the EU Charter of Fundamental Rights and of
Directives 2000/43/EC and 2000/78/EC, plus marital and family status, which Italian law
(D.Lgs. 198/2006) protects in hiring. Needs legal review before any real use.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# trait -> patterns (regular expressions, matched case-insensitively on word boundaries)
_TERMS: dict[str, tuple[str, ...]] = {
    "age": (
        r"age",
        r"aged",
        r"years old",
        r"young(?:er)?",
        r"old(?:er)?",
        r"recent(?:ly)? graduated?",
        r"digital natives?",
        r"date of birth",
        r"born (?:in|on|after|before)",
        r"età",
        r"giovan[ei]",
        r"neolaureat[oaie]",
        r"nativ[oi] digital[ei]",
        r"data di nascita",
        r"nat[oa] (?:a|il|nel)",
        r"anzian[oaie]",
    ),
    "sex or gender": (
        r"gender",
        r"sex",
        r"male",
        r"female",
        r"man",
        r"men",
        r"woman",
        r"women",
        r"pregnan\w*",
        r"maternity",
        r"paternity",
        r"sesso",
        r"genere",
        r"uom[oi]ni?",
        r"donn[ae]",
        r"gravidanza",
        r"incinta",
        r"maternità",
        r"paternità",
    ),
    "marital or family status": (
        r"married",
        r"marital",
        r"spouse",
        r"children",
        r"kids",
        r"family plans?",
        r"sposat[oaie]",
        r"coniugat[oaie]",
        r"stato civile",
        r"figli[oe]?",
    ),
    "racial or ethnic origin, nationality": (
        r"race",
        r"racial",
        r"ethnic\w*",
        r"nationality",
        r"national origin",
        r"citizenship",
        r"native[- ](?:speaker|english|italian|language|tongue)s?",
        r"mother tongue",
        r"where (?:are|were) you (?:from|born)",
        r"skin colou?r",
        r"nazionalità",
        r"cittadinanza",
        r"madrelingua",
        r"lingua madre",
        r"etni[ae]",
        r"etnic[oaie]",
        r"razza",
        r"di dove sei",
        r"paese d'origine",
        r"origini",
    ),
    "religion or belief": (
        r"religio\w*",
        r"church",
        r"mosque",
        r"synagogue",
        r"religios[oaie]",
        r"chiesa",
        r"moschea",
        r"sinagoga",
    ),
    "disability or health": (
        r"disabilit\w*",
        r"disabled",
        r"health condition",
        r"medical history",
        r"sick leave",
        r"disabilità",
        r"disabile",
        r"invalidità",
        r"stato di salute",
        r"malatti[ae]",
    ),
    "sexual orientation": (r"sexual orientation", r"orientamento sessuale"),
    "political opinion or trade union membership": (
        r"political (?:party|opinion|views?)",
        r"trade union",
        r"union member\w*",
        r"orientamento politico",
        r"partito politico",
        r"sindacat\w*",
    ),
    "physical appearance": (
        r"photo(?:graph)?s?",
        r"attractive",
        r"good[- ]looking",
        r"appearance",
        r"foto(?:grafi[ae])?",
        r"bella presenza",
        r"aspetto fisico",
    ),
}

_COMPILED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (trait, re.compile(r"(?<!\w)(?:" + "|".join(patterns) + r")(?!\w)", re.IGNORECASE))
    for trait, patterns in _TERMS.items()
)


@dataclass(frozen=True)
class Hit:
    trait: str
    term: str


def normalise(text: str) -> str:
    """NFC, so that 'età' typed with a combining accent still matches."""
    return unicodedata.normalize("NFC", text)


def find_protected_terms(text: str) -> list[Hit]:
    """Every protected-trait or proxy term in `text` (best effort, see the module doc)."""
    text = normalise(text)
    hits: list[Hit] = []
    for trait, pattern in _COMPILED:
        for match in pattern.finditer(text):
            hits.append(Hit(trait, match.group(0).lower()))
    return hits


def traits_in(text: str) -> list[str]:
    """The traits only (sorted, unique): safe to put in an error or the audit, because it
    never repeats the text that was checked."""
    return sorted({h.trait for h in find_protected_terms(text)})

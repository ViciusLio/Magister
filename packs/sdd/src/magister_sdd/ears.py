"""EARS (Easy Approach to Requirements Syntax) check for acceptance criteria.

EARS (Mavin et al., RE 2009) writes a requirement as an optional precondition, a system name
and `shall` plus a response. The patterns accepted here:

- ubiquitous:   `THE <system> SHALL <response>`
- event-driven: `WHEN <trigger>, THE <system> SHALL <response>`
- state-driven: `WHILE <state>, THE <system> SHALL <response>`
- optional:     `WHERE <feature>, THE <system> SHALL <response>`
- unwanted:     `IF <condition>, THEN THE <system> SHALL <response>`
- complex:      `WHILE` / `WHERE` clauses before a `WHEN` or `IF ... THEN` clause.

Keywords are matched without regard to case; commas are optional. The check is structural (it
cannot tell whether a criterion is testable or true) and linear in the length of the text: no
backtracking regular expression is run on model output.
"""

from __future__ import annotations

import re
from typing import Literal

Pattern = Literal["ubiquitous", "event", "state", "optional", "unwanted", "complex"]

_WORD = re.compile(r"[A-Za-z]+")
_PRECONDITIONS = ("when", "while", "where", "if")
_SINGLE: dict[str, Pattern] = {
    "when": "event",
    "while": "state",
    "where": "optional",
    "if": "unwanted",
}


class EarsError(ValueError):
    """A criterion that does not follow one of the EARS patterns."""


def classify(text: str) -> Pattern:
    """The EARS pattern of `text`, or EarsError explaining what is missing."""
    words = [(m.group(0).lower(), m.start()) for m in _WORD.finditer(text)]
    lowered = [w for w, _ in words]
    if "shall" not in lowered:
        raise EarsError("an EARS criterion needs 'shall' followed by the response")
    at = lowered.index("shall")
    if at == len(lowered) - 1:
        raise EarsError("nothing follows 'shall': the response is missing")
    # The system name: the words between the last 'the' before 'shall' and 'shall'.
    try:
        the = max(i for i in range(at) if lowered[i] == "the")
    except ValueError:
        raise EarsError("an EARS criterion names the system as 'THE <system> SHALL'") from None
    if the == at - 1:
        raise EarsError("the system name is missing between 'THE' and 'SHALL'")
    keywords = [w for w in lowered[:the] if w in _PRECONDITIONS or w == "then"]
    if the == 0:
        return "ubiquitous"
    if lowered[0] not in _PRECONDITIONS:
        raise EarsError("a precondition starts with WHEN, WHILE, WHERE or IF")
    last = max(i for i in range(the) if lowered[i] in _PRECONDITIONS)
    if the - last < 2 or (lowered[the - 1] == "then" and the - last < 3):
        raise EarsError("the precondition is empty, or the system name is missing before SHALL")
    if "if" in keywords:
        if lowered[the - 1] != "then":
            raise EarsError("an IF clause ends with THEN before 'THE <system> SHALL'")
        if keywords.index("if") != len([k for k in keywords if k in ("while", "where")]):
            raise EarsError("only WHILE or WHERE clauses may come before IF ... THEN")
    elif "then" in keywords:
        raise EarsError("THEN is used only after an IF clause")
    kinds = [k for k in keywords if k in _PRECONDITIONS]
    if len(kinds) == 1:
        return _SINGLE[kinds[0]]
    if kinds.count("when") + kinds.count("if") > 1:
        raise EarsError("at most one WHEN or IF clause per criterion")
    return "complex"

"""Registry-prefix canonicalisation — ONE entity, ONE id, at every layer that reads a CURIE.

Why this module exists
The rename table lived in `scripts/neo4j_load_spine.py`, i.e. in a SCRIPT reachable only at LOAD
time. Every other layer that read a CURIE inherited the un-canonicalised form, and the mirror
itself stores both spellings because two builders wrote it:

    scripts/ingest_gtopdb.py                -> Receptor    as `UniProtKB:{acc}`
    scripts/archive/build_protein_role_lexicons.py -> Transporter, TranscriptionFactor as `UniProt:{acc}`

One registry, two prefixes. The measured cost of leaving the fix at one layer:

  * Intersecting the mirror's `Receptor` and `TranscriptionFactor` CURIE sets returned **0 by
    construction**. That zero was reported as biology — "all four TranscriptionFactor lanes have
    table. Canonicalised, the intersection is **62 accessions** (PPARgamma p37231, ar p10275,
    RXRalpha P19793, AhR P35869).
  * `astar_probe._fam_ok` rejects a receptor whose pool grounding is spelled `UniProt:`. Measured
    on the v27 pool: **565 rows across 41 accessions, 100% of them in `Metabolite->Transporter`** —
    the one lane still unpaid at the time this was found.

**A fix at one layer that every other layer must remember is not a fix.** Hence: one function,
in `src/`, applied at the mirror read path and at family load, so no caller can inherit the split
by forgetting to canonicalise.

Not the same thing as the conjugate fold
`grounding_mirror` has a `canonical` TABLE whose column is also called `canonical_curie`. That is a
DIFFERENT operation: a data-driven ChEBI conjugate acid/base fold (butyrate <-> butyric acid),
which is a claim about chemistry and can be wrong. This module is a pure **registry rename** — a
lookup table of prefix aliases for the same registry. It never guesses, never folds two distinct
entities, and is idempotent. Keep them separate: one is spelling, the other is chemistry.
"""
from __future__ import annotations

# Alias -> canonical. `UniProtKB:` is canonical because it is what the served graph already carries.
REGISTRY_ALIASES: dict[str, str] = {"UniProt:": "UniProtKB:"}


def canonical_curie(curie: str | None) -> str | None:
    """Collapse registry-prefix aliases so one entity is one id.

    Returns the input unchanged for every other prefix — this is a rename table, never a guess.
    Idempotent, so applying it twice is free and a caller that is unsure may always re-apply.
"""
    if not curie:
        return curie
    for alias, canon in REGISTRY_ALIASES.items():
        if curie.startswith(alias):
            return canon + curie[len(alias):]
    return curie


def canonical_curies(curies) -> set:
    """Canonicalise an iterable of CURIEs into a set.

    The set form is the one that matters for the defect this module exists to stop: the TF zero
    came from intersecting two class sets that had been built WITHOUT canonicalisation, so a
    set-returning helper is provided to make the correct thing the easy thing.
"""
    return {canonical_curie(c) for c in curies if c}

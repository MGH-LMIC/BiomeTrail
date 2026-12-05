"""Frozen registry and surface normalization primitives."""
import re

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


_WS = re.compile(r"\s+")


def collapse_ws(text) -> str:
    """Collapse whitespace runs to single spaces and strip ends. Case-preserving; ``None`` -> ""."""
    return _WS.sub(" ", str(text or "").strip())


def normalize_key(text) -> str:
    """Case-insensitive surface key: ``collapse_ws`` then ``.lower()``."""
    return collapse_ws(text).lower()

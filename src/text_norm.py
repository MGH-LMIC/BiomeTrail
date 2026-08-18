"""Single source for surface-text whitespace normalization.

Two contracts, one primitive:

  ``collapse_ws``  — collapse internal whitespace runs to single spaces + strip ends.
                     CASE-PRESERVING (verbatim entity spans + matchable surfaces depend on the
                     original case). None-safe (``None`` -> "").
  ``normalize_key`` — ``collapse_ws`` then lowercase. The case-INSENSITIVE key for grounding
                      lookup and dictionary matching. Ingest and lookup MUST normalize
                      identically or the offline mirror silently misses — building both on this
                      one function guarantees that invariant by construction.

Before this module the collapse-WS regex was copy-pasted across spine_ner / span_cleanup /
text_ner_minerva (case-preserving) and grounding_mirror / grounding_adapters (lowercasing),
risking silent drift between sites.
"""
from __future__ import annotations

import re

_WS = re.compile(r"\s+")

# empty / punctuation-only citation residue left by JATS <xref> removal: '()', '[ ]', '[,]', '[,,]',
# '(,)'. Requires the inter-bracket run to be ONLY whitespace/commas/semicolons, so bracketed CONTENT
# ('(GABA)', '[30]', '(Stoll and Goebel, )') never matches -> recall-safe (never removes real text).
_CIT_RESIDUE = re.compile(r"\s*[\(\[][\s,;]*[\)\]]")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([.,;:])")


def strip_citation_residue(text) -> str:
    """Remove empty/punctuation-only citation brackets baked into persisted full-text by xref removal,
    then repair the whitespace they leave. Recall-safe: bracketed content is untouched. ``None`` -> ""."""
    t = _CIT_RESIDUE.sub("", str(text or ""))
    t = _SPACE_BEFORE_PUNCT.sub(r"\1", t)
    return _WS.sub(" ", t).strip()


def collapse_ws(text) -> str:
    """Collapse whitespace runs to single spaces and strip ends. Case-preserving; ``None`` -> ""."""
    return _WS.sub(" ", str(text or "").strip())


def normalize_key(text) -> str:
    """Case-insensitive surface key: ``collapse_ws`` then ``.lower()``."""
    return collapse_ws(text).lower()

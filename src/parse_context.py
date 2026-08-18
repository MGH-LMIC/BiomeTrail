"""Dependency-parse CONTEXT for the grounding validator — a FEATURE, never a gate.

Read this before reusing it as a rule. A dependency-parse GATE was measured on the external
expert's 182 endpoints on 2026-08-06 and REFUTED: the predicate "the span's syntactic head is a
NOUN outside the span, via compound|amod|conj|appos|nmod" fires on **28 of 42 endpoints she marked
CORRECT**. Every dependency type is individually vetoed
(an internal audit artifact).

The mechanism of that failure is the reason this module exists in its present form:

    TLR2 in "TLR2 signaling"          -> compound -> signaling   and is CORRECT
    PD-1 in "the PD-1/PD-L1 pathway"  -> amod     -> pathway      and is WRONG

Identical syntax, opposite verdicts. "The span is a modifier inside a larger noun phrase" is the
NORMAL shape of a correct biomedical mention, so syntax alone cannot separate them — the
discriminator is whether the enclosing phrase names a DIFFERENT entity or merely qualifies the same
one, which is semantic.

So the parse is handed to the contextual model as a neutral observation and the MODEL decides. The
rendered string deliberately contains no verdict language: a "so this is probably wrong" hint would
re-encode the refuted gate through the prompt and would be caught by the same recall veto.

Model: scispaCy `en_core_sci_lg` (already installed). Loaded lazily and cached; the parser is the
only pipe needed, so NER is disabled.
"""
from __future__ import annotations

import functools
from typing import Optional

_DEPS_OF_INTEREST = {"compound", "amod", "conj", "appos", "nmod", "nsubj", "dobj", "pobj"}


@functools.lru_cache(maxsize=1)
def _nlp():
    import spacy
    return spacy.load("en_core_sci_lg", disable=["ner", "lemmatizer"])


@functools.lru_cache(maxsize=20000)
def _doc(sentence: str):
    return _nlp()(sentence)


def parse_context(sentence: str, start: int, end: int) -> str:
    """A one-line, verdict-free description of how the span attaches to its sentence.

    Returns "" when the parse yields nothing informative — an empty string leaves the validator
    prompt byte-identical to the pre-2026-08-06 form, so a parser failure degrades to the old
    behaviour rather than to a wrong hint.
"""
    try:
        doc = _doc(sentence)
        span = doc.char_span(start, end, alignment_mode="expand")
        if span is None:
            return ""
        root = span.root
        head = root.head
        inside = span.start <= head.i < span.end
        bits = []
        if not inside and root.dep_ in _DEPS_OF_INTEREST:
            rel = {"compound": "a compound modifier of",
                   "amod": "an adjectival modifier of",
                   "conj": "coordinated with",
                   "appos": "in apposition to (a gloss of)",
                   "nmod": "a nominal modifier of",
                   "nsubj": "the subject of",
                   "dobj": "the direct object of",
                   "pobj": "the object of the preposition"}.get(root.dep_, f"{root.dep_} of")
            bits.append(f'the span is {rel} "{head.text}" ({head.pos_.lower()})')
        np = next((c for c in doc.noun_chunks if c.start <= root.i < c.end), None)
        if np is not None and np.text.strip().lower() != span.text.strip().lower():
            bits.append(f'the full noun phrase in the sentence is "{np.text.strip()}"')
        return "; ".join(bits)
    except Exception:      # a parser failure must never fabricate context
        return ""


def parse_context_for(sentence: str, surface: str) -> str:
    """Convenience: locate ``surface`` in ``sentence`` (first whole-word match) and describe it.

    Returns "" when the surface occurs more than once — the same ambiguous-location fence the
    Phase-0 census uses, because the first-match fallback was measured 9.3%/6.5% wrong on two
    shipped kits and a wrong parse context is worse than none.
"""
    import re
    low, s = sentence.lower(), (surface or "").strip().lower()
    if not s:
        return ""
    hits = [m for m in re.finditer(r"(?<![a-z0-9])" + re.escape(s) + r"(?![a-z0-9])", low)]
    if len(hits) != 1:
        return ""
    return parse_context(sentence, hits[0].start(), hits[0].end())

"""Provenance-atom integrity: content hash + JATS re-validation anchors (Phase 1.2, 2026-06-29).

Why this exists
The faithfulness gate protects sentence->relation faithfulness (does the sentence state the
relation?). It does NOT protect sentence->paper faithfulness: nothing re-checks that a cited
sentence actually occurs in the real PMID's published text. "Source sentence" today means
"whatever ``paper_text()`` returned", whose fidelity to the published paper is assumed at the
corpus boundary and never re-checked. A clean synthesized sentence injected upstream would pass
every gate and be stamped with a real PMID.

THE ANCHOR
This module adds the per-atom verification anchor:
  * ``sentence_sha1`` — a content hash of the EXACT verbatim sentence bytes. Computable now from
    any stored sentence (no re-fetch). A single changed character changes the hash, so silent drift
    of a cited span becomes a detectable mismatch rather than an invisible slip.
  * ``doc_version`` — which JATS document version the span was split from, when known. Optional
    locator (``None`` until the fetch records it), used together with ``sentence_sha1`` so a future
    construction-time gate can re-fetch the named JATS version and assert the span is present and
    hashes equal — turning ASSUMED provenance into VERIFIED provenance.

This is the SAME provenance triple the 2026-06-24 "construction-time faithfulness gate" headline
wants; building it into the atom serves both the citation primary/secondary work and the fidelity
gate. This module is hashing + verification only — it performs NO network fetch; the JATS re-fetch
gate consumes these anchors and is a separate, future step.
"""
from __future__ import annotations

import hashlib
import re


def compute_sentence_sha1(sentence: str | None) -> str:
    """SHA-1 hex digest over the UTF-8 bytes of the EXACT verbatim sentence.

    Deterministic content anchor: a single changed character changes the digest, so it detects
    silent drift of the cited span. ``None`` is treated as the empty string so the function never
    raises on a missing sentence (a missing/empty sentence is independently rejected by
    ``validate_edge``)."""
    return hashlib.sha1((sentence or "").encode("utf-8")).hexdigest()


def sentence_matches_sha1(sentence: str | None, sha1: str | None) -> bool:
    """True iff ``sentence`` hashes to ``sha1``. An empty/None ``sha1`` never matches (there is no
    anchor to verify against)."""
    if not sha1:
        return False
    return compute_sentence_sha1(sentence) == sha1


def attach_sentence_sha1s(sentences) -> list[str]:
    """Index-aligned content hashes for a list of verbatim sentences (e.g. the ``ev_sentences``
    array), so ``ev_sentence_sha1s[i]`` anchors ``ev_sentences[i]``."""
    return [compute_sentence_sha1(s) for s in sentences]


def atom_provenance(*, pmid: str, sentence: str, doc_version: str | None = None) -> dict:
    """One provenance atom as a dict carrying its verification anchors: the citing PMID, the verbatim
    sentence, its content hash, and the optional JATS document version it was split from."""
    return {
        "pmid": pmid,
        "sentence": sentence,
        "sentence_sha1": compute_sentence_sha1(sentence),
        "doc_version": doc_version,
    }


# Sentence->paper fidelity guard (Task 2, 2026-07-02).
# The sha1 anchor above catches INTRA-pipeline drift (a stored sentence changing after its hash was
# taken). It does NOT verify sentence->paper faithfulness: that the verbatim sentence actually OCCURS
# in the real PMID's local full text. A clean SYNTHESIZED sentence stamped with a real PMID self-hashes
# trivially and passes every gate (the forgery-suspect exposure, STRATEGIC_ALIGNMENT_REVIEW 3.2).
#
# This guard closes that hole with a strict verbatim substring cross-check against the paper's LOCAL
# full text, and a fail-closed / relaxed-fallback contract:
#   * full text for the PMID is cached  -> the sentence MUST be a verbatim substring, else FORGERY_SUSPECT
#     (fail-closed: the edge is NOT admitted).
#   * no full text cached (abstract-only / uncached) -> fall back to the relaxed sha1 integrity check.
# It performs NO network fetch (consistent with this module's contract): the caller supplies the local
# full text (or a pmid->text lookup over the collected corpus, e.g. artifacts/full_text/text_tablefree/).
PROV_VERIFIED = "VERIFIED"                              # sentence found verbatim in the paper's full text
PROV_FORGERY_SUSPECT = "FORGERY_SUSPECT"                # full text present but sentence absent -> fail-closed
PROV_HASH_FALLBACK_OK = "HASH_FALLBACK_OK"             # no full text; sha1 integrity holds -> admit (relaxed)
PROV_HASH_FALLBACK_MISMATCH = "HASH_FALLBACK_MISMATCH"  # no full text; sha1 drift -> reject

# Verdicts under which an edge is admitted. FORGERY_SUSPECT and HASH_FALLBACK_MISMATCH are filtered.
_ADMITTED_VERDICTS: frozenset[str] = frozenset({PROV_VERIFIED, PROV_HASH_FALLBACK_OK})

_WS_RE = re.compile(r"\s+")


def _collapse_ws(text: str) -> str:
    """Collapse runs of whitespace to a single space and strip ends (content-preserving)."""
    return _WS_RE.sub(" ", text).strip()


def sentence_in_fulltext(fulltext: str | None, sentence: str | None, *, normalize_ws: bool = True) -> bool:
    """True iff ``sentence`` occurs as a verbatim substring of ``fulltext``.

    ``normalize_ws=True`` (default) tolerates whitespace-serialization drift (the real corpus splits
    e.g. ``CO2`` into ``"CO 2"`` and collapses runs) by comparing whitespace-normalized forms — no
    character content is altered, so a synthesized sentence still fails to match. ``normalize_ws=False``
    is exact-substring (strict). Empty/None ``sentence`` or ``fulltext`` never matches."""
    if not sentence or fulltext is None:
        return False
    if sentence in fulltext:
        return True
    if normalize_ws:
        return _collapse_ws(sentence) in _collapse_ws(fulltext)
    return False


def verify_sentence_provenance(
    *,
    sentence: str,
    sentence_sha1: str | None = None,
    fulltext: str | None = None,
    normalize_ws: bool = True,
) -> str:
    """Classify one edge's sentence->paper fidelity into a verdict (see ``PROV_*`` constants).

    Strong path — a local ``fulltext`` for the paper is supplied: the sentence MUST be a verbatim
    substring (``PROV_VERIFIED``), otherwise ``PROV_FORGERY_SUSPECT`` (fail-closed). Fallback path — no
    ``fulltext`` (abstract-only / uncached): the relaxed sha1 integrity check governs, returning
    ``PROV_HASH_FALLBACK_OK`` when the sentence still hashes to ``sentence_sha1`` (or no anchor was
    supplied) and ``PROV_HASH_FALLBACK_MISMATCH`` on drift. Use ``provenance_admitted`` to gate."""
    if fulltext is not None:
        if sentence_in_fulltext(fulltext, sentence, normalize_ws=normalize_ws):
            return PROV_VERIFIED
        return PROV_FORGERY_SUSPECT
    # No local full text to cross-check -> relaxed hash-integrity fallback (abstract-only papers).
    if sentence_sha1 is None:
        return PROV_HASH_FALLBACK_OK  # no anchor to verify; cannot fail-close without dropping real edges
    return PROV_HASH_FALLBACK_OK if sentence_matches_sha1(sentence, sentence_sha1) else PROV_HASH_FALLBACK_MISMATCH


def verify_provenance_via_corpus(
    *,
    pmid: str,
    sentence: str,
    sentence_sha1: str | None = None,
    corpus_lookup,
    normalize_ws: bool = True,
) -> str:
    """PMID-keyed wrapper over ``verify_sentence_provenance``. ``corpus_lookup(pmid)`` returns the
    paper's local full text (str) or ``None`` when the paper is not cached (abstract-only). No network
    fetch happens here — the lookup reads whatever local corpus the caller wired (e.g. a dict, or a
    reader over ``artifacts/full_text/text_tablefree/``)."""
    fulltext = corpus_lookup(pmid) if corpus_lookup is not None else None
    return verify_sentence_provenance(
        sentence=sentence, sentence_sha1=sentence_sha1, fulltext=fulltext, normalize_ws=normalize_ws)


def provenance_admitted(verdict: str) -> bool:
    """True iff a fidelity verdict admits the edge (``PROV_VERIFIED`` or ``PROV_HASH_FALLBACK_OK``).
    ``PROV_FORGERY_SUSPECT`` and ``PROV_HASH_FALLBACK_MISMATCH`` are filtered (fail-closed)."""
    return verdict in _ADMITTED_VERDICTS

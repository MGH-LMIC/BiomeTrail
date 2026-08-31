"""Citation-attribution gate (Stage 1, deterministic) — text-traceability vs evidence-traceability.

RE-STATES another paper's finding, so stamping an extracted relation with the CITING paper's PMID
mis-credits provenance — the citing PMID is then provenance for "paper P asserts R", NOT for the
primary finding. A cited sentence is TEXT-traceable (PMID + verbatim span) but not necessarily
EVIDENCE-traceable (the PMID may not be the evidence origin). The Spine's guardrail must separate
these two guarantees.

Adversarial-verified refinement (the load-bearing correction): the trigger is NOT "the sentence has
an inline [citation]" — citations attach just as often to a paper's OWN results (background-anchoring,
method cites), so using the bracket as the detector would silently down-weight legitimate primary
results. The unreliable class is ATTRIBUTIVE / REPORTING structure (reporting verbs, named-author
attribution, "previous studies showed ..."). We classify PRIMARY vs SECONDARY by that structure and
use detected reference markers only as a corroborating audit signal — never as the sole trigger.

Stage 1 is deterministic + cheap. Downstream POLICY (not in this module): tag edges PRIMARY vs
SECONDARY, keep SECONDARY out of the primary-evidence graph (the bridge-hypothesis audit-only
posture), cap (never raise) Evidence Strength for attributed claims, and route to the cited PMID when
resolvable. Behavior-neutral until wired into the candidate-sentence prefilter; ships with tests so
its precision can be measured against a labelled reference-bearing gold subclass.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.hyperparams_config import FLAG_DEFAULTS, RETIRED_FLAGS, resolve_flag

# --- inline reference markers (a corroborating signal, NOT the sole trigger) ----------------------
# bracketed-numeric: [12], [3,4], [5-8]
_BRACKET_NUM = re.compile(r"\[\s*\d+(\s*[-,–]\s*\d+)*\s*\]")
# parenthetical author-year: (Smith et al., 2019), (Smith and Lee, 2020), (Smith, 2018)
_PAREN_AUTHOR_YEAR = re.compile(
    r"\(\s*[A-Z][A-Za-z'`\-]+(\s+(et al\.?|and\s+[A-Z][A-Za-z'`\-]+))?\s*,?\s*(19|20)\d{2}[a-z]?\s*\)")
# JATS xref bibr marker, if body extraction retained it
_JATS_XREF = re.compile(r"<xref[^>]*ref-type=[\"']bibr[\"'][^>]*>.*?</xref>", re.IGNORECASE | re.DOTALL)

# --- attributive structure (the real trigger) ----------------------------------------------------
# reporting / attribution verbs
_REPORTING_VERBS = (
    "reported", "report", "reports", "showed", "shown", "demonstrated", "demonstrate", "found",
    "observed", "described", "suggested", "proposed", "noted", "concluded", "revealed",
    "documented", "established", "confirmed",
)
# phrases that attribute a claim to PRIOR work (other papers), not the present study
_ATTRIBUTION_CUES = (
    "previous studies", "previous study", "prior studies", "prior work", "earlier studies",
    "earlier work", "it has been shown", "it has been reported", "it was shown", "it was reported",
    "has been demonstrated", "have shown", "have reported", "have demonstrated", "studies have",
    "according to", "as reported", "as shown previously", "as described previously",
)
# named-author attribution: "Smith et al." / "Smith and Lee"
_NAMED_AUTHOR = re.compile(r"\b[A-Z][A-Za-z'`\-]+\s+(et al\.?|and\s+[A-Z][A-Za-z'`\-]+)")
# first-person / present-study cues that mark the citing paper's OWN finding (keep PRIMARY even with
# an inline citation present)
_OWN_FINDING_CUES = (
    "we found", "we show", "we observed", "we report", "we demonstrate", "we identified",
    "here we", "in this study", "in the present study", "our results", "our data", "our findings",
    "the present study",
)

# --- prior-work TEMPORAL attribution (extended detector, flag-gated) ------------------------------
# A reporting/finding verb governed by a prior-work adverb ("previously found", "originally
# isolated", "described earlier") attributes the claim to EARLIER work even without a named author
# or one of the fixed _ATTRIBUTION_CUES phrases. This GENERALISES the cue list (adverb x verb grid)
# rather than enumerating each bigram — the C-2a "previously found only in ... [31]" restatement is
# the driving case. Ships behind ``extended=`` so the default (load-time) classification is legacy.
_PRIOR_WORK_ADVERBS = ("previously", "earlier", "originally", "initially", "formerly")
# reporting verbs (superset of _REPORTING_VERBS) that carry a finding when paired with a prior-work
# adverb; the extra participles (isolated/identified/detected/characteri[sz]ed/purified) are common
# in "originally isolated from ..." attributive restatements.
_PRIOR_WORK_VERBS = _REPORTING_VERBS + (
    "isolated", "identified", "detected", "characterized", "characterised", "purified",
)
_ADV_ALT = "|".join(_PRIOR_WORK_ADVERBS)
# longest-first so "reported" is tried before "report" (both are \b-anchored so either is correct).
_VERB_ALT = "|".join(sorted(set(_PRIOR_WORK_VERBS), key=len, reverse=True))
# adverb within a small window of the verb, in EITHER order (<=3 intervening words):
#   "previously found", "originally well isolated", "found ... previously"
_PRIOR_WORK_ATTRIB = re.compile(
    rf"\b(?:{_ADV_ALT})\b(?:\s+\w+){{0,3}}?\s+(?:{_VERB_ALT})\b"
    rf"|\b(?:{_VERB_ALT})\b(?:\s+\w+){{0,3}}?\s+(?:{_ADV_ALT})\b",
    re.IGNORECASE,
)

# env flag controlling the EXTRACTION-time prefilter (default OFF -> legacy, no diversion)
_PREFILTER_ENV = "EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER"
_TRUEISH = frozenset({"1", "true", "on", "yes"})


def attribution_prefilter_enabled(flag: "bool | None" = None) -> bool:
    """THE production authority for whether the attribution prefilter may zero a sentence's spans.

    Routes through ``hyperparams_config.resolve_flag``, so the 2026-07-26 RETIRED_FLAGS pin is
    ACTUALLY ENFORCED. It previously read ``os.environ`` directly, which would have left the pin
    inert — the recurring failure in this codebase is not bad logic, it is a guardrail wired to
    nothing (the project documentation, `--attribution-prefilter` is itself one of the two named prior incidents).

    The pin outranks an explicit argument, and that is deliberate. A retired gate whose caller can
    re-enable it by passing ``flag=True`` is not retired; it has merely moved the override from the
    shell into Python, which is harder to grep. A caller that wants the PREDICATE (an audit harness
    measuring the gate) calls ``classify_attribution`` directly — measuring the gate and gating the
    pipeline are different acts, and only the second is pinned.
"""
    if _PREFILTER_ENV in RETIRED_FLAGS:
        return resolve_flag(_PREFILTER_ENV, bool(FLAG_DEFAULTS[_PREFILTER_ENV]))
    if flag is not None:
        return bool(flag)
    return resolve_flag(_PREFILTER_ENV, bool(FLAG_DEFAULTS[_PREFILTER_ENV]))


@dataclass(frozen=True)
class AttributionVerdict:
    provenance: str           # "primary" | "cited_proxy" | "secondary"
    has_reference_marker: bool
    is_attributive: bool
    cues: tuple               # signals that fired, for audit / gold measurement


def detect_reference_markers(sentence: str) -> list[str]:
    """Inline reference markers found (JATS xref, bracketed-numeric, parenthetical author-year).
    A corroborating signal only — NOT sufficient on its own to call a sentence secondary."""
    out: list[str] = []
    for rx in (_JATS_XREF, _BRACKET_NUM, _PAREN_AUTHOR_YEAR):
        out.extend(m.group(0) for m in rx.finditer(sentence or ""))
    return out


def citation_markers_for_sentences(sentences: "list[str]") -> list[str]:
    """De-duplicated, first-seen-ordered citation markers across an edge's evidence sentences.

    Additive/pure — wraps ``detect_reference_markers`` so the loader can stamp an edge's
    ``citation_context`` property (the list of ``[30]`` / ``(Smith et al., 2019)`` markers detected in
    its evidence). Dedup collapses internal whitespace so ``[3, 4]`` and ``[3,4]`` count once while the
    original surface form is preserved. Empty list when no evidence sentence carries a marker.

    NOTE: a bare marker like ``[30]`` is only a within-document label — meaningful as human-auditable
    context, NOT a resolved identifier. Resolving ``[30]`` -> the cited paper's PMID requires the
    ref-map seam (``parse_jats_references`` + ``--refmap-cache``); this helper returns the raw markers.
"""
    seen: set = set()
    out: list[str] = []
    for sent in sentences or []:
        for marker in detect_reference_markers(sent):
            key = " ".join(marker.split())
            if key not in seen:
                seen.add(key)
                out.append(marker)
    return out


def is_attributive(sentence: str, *, extended: bool = False) -> bool:
    """True iff the sentence STRUCTURE attributes the claim to other work (prior-work phrases, or a
    named author + a reporting verb) AND does not assert it as the present study's own finding. This
    is the load-bearing trigger — NOT the presence of a citation bracket.

    ``extended`` (default OFF) additionally fires on the prior-work TEMPORAL form (a prior-work
    adverb governing a reporting/finding verb: "previously found", "originally isolated"). It is
    flag-gated so the default classification — the one wired at LOAD — stays byte-for-byte legacy;
    only the EXTRACTION-time prefilter opts in."""
    raw = sentence or ""
    s = raw.lower()
    if any(cue in s for cue in _OWN_FINDING_CUES):
        return False  # the paper's own finding, even if it cites background
    if any(cue in s for cue in _ATTRIBUTION_CUES):
        return True
    # named-author + a reporting verb in the same sentence => "Smith et al. showed ..."
    if _NAMED_AUTHOR.search(raw):
        padded = f" {s} "
        if any(f" {v} " in padded for v in _REPORTING_VERBS):
            return True
    if extended and _PRIOR_WORK_ATTRIB.search(raw):
        return True
    return False


def classify_sentence_provenance(sentence: str, *, extended: bool = False) -> AttributionVerdict:
    """Classify a candidate source sentence on the 3-tier citation axis (P1.4):

      * PRIMARY      — the citing paper's OWN finding (own-finding cue present, or a plain assertion
                       with NO reference marker). Counts as independent corroboration.
      * SECONDARY    — an ATTRIBUTED restatement of another paper (reporting verb + named author, or a
                       prior-work phrase). Diverted from the primary-evidence graph (audit-only).
      * CITED_PROXY  — a reference marker is present but the sentence is NEITHER attributive NOR an
                       own-finding: its primary-ness is UNVERIFIED. Held OUT of ``primary_support``
                       corroboration (so a bare "A inhibits B [12]" restatement no longer inflates the
                       strength score) but KEPT in the graph (recall-safe — only SECONDARY is diverted).

    Deterministic + cheap. The bracket alone cannot prove a restatement, so CITED_PROXY is a CONSERVATIVE
    middle tier (held-out-of-corroboration, not dropped), distinct from the strong SECONDARY signal of
    explicit attributive structure."""
    markers = detect_reference_markers(sentence)
    attributive = is_attributive(sentence, extended=extended)
    s = (sentence or "").lower()
    own_finding = any(cue in s for cue in _OWN_FINDING_CUES)
    if attributive:
        provenance = "secondary"
    elif markers and not own_finding:
        provenance = "cited_proxy"
    else:
        provenance = "primary"
    cues: list[str] = []
    if markers:
        cues.append("reference_marker")
    if attributive:
        cues.append("attributive_structure")
    if own_finding:
        cues.append("own_finding")
    return AttributionVerdict(
        provenance=provenance,
        has_reference_marker=bool(markers),
        is_attributive=attributive,
        cues=tuple(cues),
    )


def divert_attributed_spans(
    sentences: list, per_sentence_spans: list, *, enabled: "bool | None" = None,
) -> tuple:
    """Extraction-time prefilter: zero the candidate spans of any SECONDARY sentence so its pairs
    never reach the paid RE/RAG stage (audit-only), returning ``(filtered_spans, diverted)``.

    ``per_sentence_spans[i]`` is the span list for ``sentences[i]`` (the shape both extraction
    builders pass to ``group_pairs_by_distinct``). A sentence classified ``secondary`` (attributed
    restatement) has its span list replaced with ``[]`` — recall-safe: only SECONDARY is diverted;
    PRIMARY and CITED_PROXY pass through untouched. Uses the EXTENDED prior-work detector so a
    "previously found only in ... [31]" restatement is caught here, not just by the fixed cue list.

    ``diverted`` is a list of ``{"index", "sentence", "cues"}`` audit records. Default-OFF: with
    ``enabled`` unset/False the spans pass through byte-for-byte (env ``EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER``
    overrides when ``enabled`` is ``None``)."""
    if not attribution_prefilter_enabled(enabled):
        return list(per_sentence_spans), []
    filtered: list = []
    diverted: list = []
    for i, spans in enumerate(per_sentence_spans):
        sent = sentences[i] if i < len(sentences) else ""
        verdict = classify_sentence_provenance(sent or "", extended=True)
        if verdict.provenance == "secondary":
            filtered.append([])                    # audit-only: no pairs reach extraction
            diverted.append({"index": i, "sentence": sent, "cues": list(verdict.cues)})
        else:
            filtered.append(spans)
    return filtered, diverted

"""Descriptive, auditable STUDY-QUALITY metadata for spine graph edges.

Why this exists
This module answers the MINERVA "source credibility" critique: a reviewer asks
"how strong is the evidence behind this edge?" and the graph must carry a
transparent, auditable answer. The answer is built from three signals that are
methodological, not prestige-based:

  1. multi-PMID corroboration  (how many DISTINCT studies assert the edge),
  2. the mechanistic assay tier of the source paper (T1..T5 — see below),
  3. the paper's reported sample size (``true_N``).

It is EXPLICITLY NOT impact factor, journal prestige, or citation count.

CRITICAL CONTRACT — DESCRIPTIVE ONLY
Nothing in this module filters, drops, gates, or rejects an edge. The
sentence-bound provenance gate (PMID + verbatim source sentence) remains the
ONLY acceptance gate for the graph. ``score_edge`` returns metadata that is
SET onto an edge that has already been accepted; it never decides admission.
A ``corroboration_tier`` of ``"none"`` is a descriptive label, not a drop.

THE 2026-07-13 REPLACEMENT — what the design term is, and what it is NOT
The design term used to be a rank read off PubMed MeSH descriptors
(``study_type_rank_from_mesh``). It was **dropped entirely**, not demoted to a
fallback, because it is **degenerate BY DATA, not by wiring**: across all 312
served PMIDs it resolves to ``design = 0.2`` for **297/312 = 95.2%** of papers.
NLM never assigned design tags to primary mechanistic literature, so no amount of
corpus scale or re-wiring can populate it. A term that is 95.2% one value adds
**noise, not signal**, and a "fallback" would only re-import that noise.

Its replacement is the **mechanistic assay tier (T1..T5)** — one LLM label per
PMID, carried on the ``(:Paper)`` node (``src.paper_node``), read here via the
``assay_tier`` argument. The tier asks the one question MeSH and impact factor
structurally cannot see: *was there a control that EXCLUDES the alternative
explanation?* (T5 knockout/rescue/purified-protein ... T1 review/in-silico;
the full rubric is pre-registered in `the project documentation` §4.)

Measured on the same 312 PMIDs (``artifacts/canary_loop/sq312_verdict.json``,
provenance ``sonnet-5-weak-label``): the tier's max single-tier share is **40.4%**
(vs the pre-registered >80% collapse bar — NOT refuted), its variance is **1.865**
vs the design axis's **0.290** (**6.4x more discriminating**), and inter-rater
linear-weighted kappa is **0.894** (n=17). Weights are UNCHANGED
(0.50 / 0.30 / 0.20): the 312-PMID tier variance moved only 2.4% from the
100-PMID canary (1.910 -> 1.865), which is inside the pre-registered 20%
reweight trigger.

Variance is not prediction. The canary proved the tier VARIES and is RELIABLE.
It did NOT prove it PREDICTS edge validity. See ``scripts/score_strength_poc.py``
for the head-to-head against journal impact factor, and read its result before
claiming the tier is a quality signal.

Sample size is likewise read from ``(:Paper)`` (``true_N``, an LLM label) rather
than regex-parsed from the evidence sentence. The regex (``extract_sample_size``)
is **measured broken** for this purpose: 0/369 hits on evidence sentences, 1/40 on
abstracts, and that single hit was WRONG (it read 74 from a study whose true N is
501 — it grabs the first subgroup).

Retained as audit instruments, not scoring inputs
``extract_sample_size`` / ``study_type_rank`` / ``study_type_rank_from_mesh`` /
``STUDY_TYPE_RANK`` / ``MESH_DESIGN_RANK`` are **no longer called by any scoring
function**. They are kept ONLY because they are the instruments the canary
(``scripts/build_sq312_canary.py``) uses to MEASURE the degeneracy that justified
dropping them — under the Negative-Space Audit Protocol a drop's evidence is
experimental data and may not be discarded. **Do not re-wire them into the score.**

PLUGGABLE METADATA
``assay_tier`` and ``true_n`` are OPTIONAL. An unlabeled paper degrades
gracefully: a mechanistic edge falls back to corroboration + the bounded
verb-directness discriminator, and an association edge's design term floors at
the same 0.2 the old term produced — so an un-enriched corpus scores exactly as
it did before, and nothing is fabricated from a missing label.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter

from src.hyperparams_config import HP, FLAG_DEFAULTS, RETIRED_FLAGS, resolve_flag

# env flag governing the mechanistic assay-tier term — PINNED OFF (RETIRED_FLAGS, 2026-07-26)
_MECH_ASSAY_FLAG = "EVIDENCE_GRAPH_MECH_ASSAY_DISCRIMINATOR"

# AUDIT INSTRUMENT — sample-size regex. Not a scoring input (dropped 2026-07-13).
# Measured BROKEN as a sample-size source: 0/369 hits on evidence sentences, 1/40 on abstracts, and
# that ONE hit was WRONG (74 from a study whose true N is 501 — it grabs the first subgroup). The
# score now reads ``true_n`` from the (:Paper) node instead. This regex survives ONLY as the canary's
# measuring instrument (``scripts/build_sq312_canary.py`` records what it would have produced, which
# is how its brokenness was established). Do NOT re-wire it into ``evidence_strength_score``.
#
# Design: match ONLY in unambiguous sample-size contexts so that years
# ("2019"), p-values ("p<0.05"), and concentrations/doses ("100 mM",
# "50 mg/kg") are never mistaken for a cohort size. We never read a bare number.

# Nouns that unambiguously denote COHORT units (study participants or animal subjects).
# Deliberately excludes: samples, blots, repetitions, replicates, wells, lanes — those are
# lab-unit counts (e.g. "n=3 blots", "n=500 samples") that must not match as sample sizes.
_UNIT_NOUNS = (
    r"patients?|subjects?|participants?|individuals?|adults?|children|"
    r"women|men|cases?|controls?|donors?|volunteers?|mice|rats?|animals?"
)

# An integer with optional thousands separators, e.g. "1,024" or "340".
_INT = r"\d{1,3}(?:,\d{3})+|\d+"

_SAMPLE_PATTERNS = [
    # n = 120 patients / n=340 subjects — requires a cohort unit-noun immediately after
    # so "n=150 uM", "n=3 blots", "n=500 samples" are rejected (no cohort noun).
    re.compile(r"\bn\s*=\s*(" + _INT + r")\s+(?:" + _UNIT_NOUNS + r")\b", re.IGNORECASE),
    # cohort of 1,024 / a cohort of 512 — "cohort" is itself the context; no extra noun needed.
    re.compile(r"\bcohort of\s+(" + _INT + r")\b", re.IGNORECASE),
    # in 250 patients / studied in 88 subjects / in 30 mice
    # Guard: reject exactly-4-digit integers (years 1000–9999 masquerade as cohort sizes,
    # e.g. "in 2019 patients" → 2019). A real cohort of exactly 1000–9999 is an acceptable
    # miss; the n= and cohort-of patterns are unaffected.
    re.compile(r"\bin\s+(?!\d{4}\b)(" + _INT + r")\s+(?:" + _UNIT_NOUNS + r")\b", re.IGNORECASE),
    # recruited/enrolled/included/studied 73 individuals
    re.compile(
        r"\b(?:recruited|enrolled|included|studied|analy[sz]ed|examined)\s+(" + _INT
        + r")\s+(?:" + _UNIT_NOUNS + r")\b",
        re.IGNORECASE,
    ),
]


def extract_sample_size(sentence: str) -> int | None:
    """Best-effort largest plausible sample size from a verbatim sentence.

    Matches only in unambiguous contexts ("n = X", "cohort of X",
    "in X patients/subjects/.../mice/rats", "recruited X subjects"). Returns the
    LARGEST integer found across all matches (commas stripped), or ``None`` when
    no sample-size context is present.

    Deliberately conservative: bare years, p-values, and concentrations/doses
    are NOT in any matched context and therefore return ``None``.
"""
    if not sentence:
        return None
    best: int | None = None
    for pat in _SAMPLE_PATTERNS:
        for m in pat.finditer(sentence):
            val = int(m.group(1).replace(",", ""))
            if best is None or val > best:
                best = val
    return best


# AUDIT INSTRUMENT — MeSH/PublicationType design rank.
# Not a scoring input (DROPPED ENTIRELY 2026-07-13 — not even as a fallback).
# Degenerate by data: resolves to design=0.2 for 297/312 = 95.2% of served PMIDs, because NLM does not
# assign design descriptors to primary mechanistic literature (the ladder's rungs 3 and 5 are EMPTY).
# Corpus scale cannot fix this — scale adds PMIDs, not MeSH tags NLM never wrote. It was replaced by
# the LLM-labeled assay tier (T1..T5) carried on (:Paper). These functions are retained ONLY as the
# canary's measuring instruments (they are what PROVED the degeneracy — Negative-Space Audit Protocol:
# a drop's evidence is experimental data, never discarded). No scoring function calls them.
#
# Ordinal evidence rank for study methodology. Higher == stronger design.
# Keys are lowercase keywords matched against PubMed publication types (preferred)
# or, as a fallback, scanned for in the verbatim sentence.
STUDY_TYPE_RANK: dict[str, int] = HP.StudyQuality.STUDY_TYPE_RANK

# Match longest keys first so "systematic review" beats "review" and
# "randomized controlled trial" beats "clinical trial" on substring scans.
_RANK_KEYS_BY_LEN = sorted(STUDY_TYPE_RANK, key=len, reverse=True)


def study_type_rank(
    pub_types: list[str] | None, sentence: str | None = None
) -> int | None:
    """Ordinal methodology rank for an edge's evidence.

    Prefers ``pub_types`` (PubMed MeSH publication types, e.g.
    ``["Meta-Analysis"]``). Falls back to scanning ``sentence`` for study-type
    keywords when no pub types are supplied or none match. Returns the MAX rank
    found, or ``None`` when nothing matches.
"""
    best: int | None = None
    if pub_types:
        for pt in pub_types:
            low = pt.lower()
            for kw in _RANK_KEYS_BY_LEN:
                if kw in low:
                    rank = STUDY_TYPE_RANK[kw]
                    if best is None or rank > best:
                        best = rank
                    break  # longest matching key wins for this pub type
    if best is not None:
        return best
    if sentence:
        low = sentence.lower()
        for kw in _RANK_KEYS_BY_LEN:
            if kw in low:
                rank = STUDY_TYPE_RANK[kw]
                if best is None or rank > best:
                    best = rank
    return best


# MeSH study-DESIGN -> methodology rank (P4, audit 2026-06-23).
# PublicationType is SPARSE for this corpus (~9/413 edges ranked), so the Evidence-Strength DESIGN
# term (weight 0.30) collapsed to the default rank=1 for almost every edge. MeSH check-tags / design
# descriptors (Humans / Animals / In Vitro Techniques / Cohort Studies / ...) are far less sparse and
# ARE fetched (src/evidence_level.py) — but evidence_level deliberately carries NO ranking (ordering
# implies a credibility hierarchy that belongs to the Strength score, not to descriptive tags). So the
# rank semantics live HERE; this maps the design descriptors to the same STUDY_TYPE_RANK ladder.
# Matched as exact OR "Descriptor, Qualifier" (MeSH hierarchy), lowercased.
MESH_DESIGN_RANK: dict[str, int] = HP.StudyQuality.MESH_DESIGN_RANK


def study_type_rank_from_mesh(
    mesh_terms: list[str] | None, pub_types: list[str] | None = None
) -> int | None:
    """Methodology rank from MeSH design descriptors (+ PublicationType fallback) — the signal that
    actually lights up the Evidence-Strength DESIGN term (P4). Returns the MAX rank found, or None.
    Unioned with ``study_type_rank(pub_types)`` so a meta-analysis/RCT PublicationType still wins."""
    best: int | None = None
    mesh = {str(m).strip().lower() for m in (mesh_terms or []) if m and str(m).strip()}
    for m in mesh:
        for desc, rank in MESH_DESIGN_RANK.items():
            if (m == desc or m.startswith(desc + ",")) and (best is None or rank > best):
                best = rank
    pt = study_type_rank(pub_types)
    if pt is not None and (best is None or pt > best):
        best = pt
    return best


# Corroboration tiers + composite scoring.
# Named thresholds for multi-PMID corroboration (distinct supporting studies).
CORROBORATION_A_MIN = HP.StudyQuality.CORROBORATION_A_MIN  # >= 3 distinct PMIDs (was 3)
CORROBORATION_B_MIN = HP.StudyQuality.CORROBORATION_B_MIN  # == 2 distinct PMIDs (was 2)
CORROBORATION_C_MIN = HP.StudyQuality.CORROBORATION_C_MIN  # == 1 distinct PMID (was 1)
# Tie-breaker thresholds for the composite one-level bump.
STRONG_ASSAY_TIER_MIN = HP.StudyQuality.STRONG_ASSAY_TIER_MIN  # T5 — an alternative-excluding control ran
LARGE_SAMPLE_MIN = HP.StudyQuality.LARGE_SAMPLE_MIN      # n >= 500 (now true_N from (:Paper), not regex)
# AUDIT-ONLY (see the MeSH-rank note above): no scoring function reads this. Retained for the canary.
STRONG_STUDY_TYPE_MIN = HP.StudyQuality.STRONG_STUDY_TYPE_MIN   # RCT or stronger (was 4)

# Ordered tier ladder (excluding "none") for the single-level bump.
_TIER_LADDER = ["C", "B", "A"]

# Edge-class for reliability scoring (Phase 1.1, 2026-06-29).
# ASSOCIATION (epidemiological) edges are what the EBM design/sample axes were built for: a
# microbe/metabolite ASSOCIATED_WITH an outcome is judged by study design + cohort size. MECHANISTIC
# (molecular-interaction) edges are NOT — for "does metabolite X bind receptor Y", in-vitro molecular
# pharmacology IS the gold standard, so the EBM design ladder (which floors in-vitro at rank 1) and the
# sample-size term do not apply. Applying them froze 0.30+0.20 = 50% of the weight budget to a constant,
# collapsing 91.2% of the (100%-mechanistic) served graph to the single value ~0.238. Positive-system
# enumeration: list the ASSOCIATION set; everything else is mechanistic.
ASSOCIATION_EDGE_TYPES: frozenset[str] = frozenset({
    "ASSOCIATED_WITH",
    "POSITIVELY_ASSOCIATED_WITH",
    "NEGATIVELY_ASSOCIATED_WITH",
    "CORRELATES_WITH",
})


def is_mechanistic_edge(edge_type: str) -> bool:
    """True for molecular-mechanism edges (PRODUCES / ACTIVATES / MODULATES / CONVERTS / ...), False
    for the epidemiological-association edges the EBM design/sample axes are built for. Mechanistic
    edges score on corroboration alone (see ``evidence_strength_score(mechanistic=True)``)."""
    return edge_type not in ASSOCIATION_EDGE_TYPES


# The mechanistic assay tier (T1..T5) — the design term's replacement.
# ONE LLM label per PMID, carried on the ``(:Paper)`` node and passed here as ``assay_tier``. It answers
# the question MeSH, PublicationType and journal impact factor are ALL structurally blind to:
#
#     Was there a control that EXCLUDES the alternative explanation?
#
# That single question is the T5/T4 boundary — it separates a DEMONSTRATED mechanism from an INFERRED
# one. Full pre-registered rubric: `the project documentation` §4. Abbreviated:
#   T5 direct + specific  — the molecular entity was perturbed AND an alternative-excluding control was
#                           run (KO/CRISPR + rescue, purified protein + defined ligand, gnotobiotic
#                           mono-colonization, pharmacological epistasis)
#   T4 causal, indirect   — something was manipulated, effect read out on downstream markers, NO
#                           alternative-excluding control (metabolite supplementation, FMT, ABX depletion)
#   T3 controlled exposure— in-vitro/ex-vivo dose-response, nothing isolates the entity
#   T2 descriptive        — no perturbation; correlation in a model system
#   T1 associative/in-silico/review — no primary mechanistic data at all
#
# Why this axis and not the ebm ladder. The EBM design ladder is measured at rho = -0.498 against
# mechanistic evidence quality — it is ANTI-correlated, not merely sparse. For "metabolite M binds
# receptor R", an RCT is nearly worthless and a binding assay is definitive; the EBM ladder INVERTS the
# ordering we need. That is why ``is_mechanistic_edge`` routes mechanistic edges around it (kept), and
# why the replacement term is an assay axis rather than a design axis.
#
# REPLACES the retired model-system tier (In vitro/Animal/Human -> 1/2/3), which was 0%-POPULATED in
# production: it was derived from MeSH, so it died with the MeSH drop. Deleted rather than left in place
# — two differently-normalised ladders (max 3 vs max 5) sharing one ``assay_tier`` parameter is a silent
# mis-normalisation waiting to happen.
_ASSAY_TIER_MIN = 1   # T1 — the floor; an unlabeled association edge scores here (== the old 0.2 design)
_ASSAY_TIER_MAX = 5   # T5 — normaliser; the tier ladder is T1..T5


def assay_tier_fraction(assay_tier: int | None) -> float:
    """The T1..T5 tier as a [0,1] design-axis fraction. ``None`` (unlabeled paper) floors at T1 — the
    SAME 0.2 the retired MeSH term produced for an unranked paper, so an un-enriched corpus scores
    byte-for-byte as it did before and a missing label never fabricates a difference."""
    t = assay_tier if assay_tier is not None else _ASSAY_TIER_MIN
    t = max(_ASSAY_TIER_MIN, min(_ASSAY_TIER_MAX, int(t)))
    return t / _ASSAY_TIER_MAX


def _env_flag(name: str) -> bool:
    """Default-OFF env flag resolver: true only for an explicit truthy token."""
    return os.getenv(name, "").strip().lower() in {"1", "true", "on", "yes"}


def _mech_assay_discriminator_enabled(flag: bool | None) -> bool:
    """THE production authority for the mechanistic assay-tier term. **PINNED OFF** by operator
    ruling 2026-07-26; routes through ``resolve_flag`` so ``RETIRED_FLAGS`` actually enforces.

    WHY OFF — the evidence is not merely absent, it is REFUTED, and it was already on the books.
    A ``has_tier`` CONTROL — a bare 0/1 "is this paper labelled?" flag carrying **zero** quality
    information — scored **0.656 / 0.744** and BEAT the score itself
. The apparent Gold-A win of 0.641 was a COVERAGE
    CONFOUND, not skill: with coverage forced to 100% the same measurement fell to **0.463, below
    chance**, and the pre-registered bar failed on BOTH criteria — *"Both criteria fail. The claim
    is REFUTED"* (`:322-327`), *"The 0.641 was never skill"* (`:331-333`). The later finding that
    Gold A holds **n=1** study-quality-relevant negative makes the experiment structurally
    incapable, so the honest status is *never validly shown to help* — not *shown to help*.
    function returning True was **drift against a ruling already made**, and it was live:
    `build_served_graph.py` and `neo4j_load_spine.py` both pass ``assay_tier`` non-None.

    This is not a downgrade to nothing. Control falls through to the elif below —
    ``_verb_discriminator_enabled``, the bounded verb-directness term that IS measured, whose EPS
    is asserted at import to sit below the smallest corroboration step. Reversible either way:
    strength is recomputed at serve time, never baked into an edge.

    The pin outranks an explicit argument, deliberately — a retired term whose caller can pass
    ``flag=True`` has not been retired, the override has just moved from the shell into Python.
    Audit harnesses that want the PREDICATE call ``assay_tier_fraction`` directly."""
    if _MECH_ASSAY_FLAG in RETIRED_FLAGS:
        return resolve_flag(_MECH_ASSAY_FLAG, bool(FLAG_DEFAULTS[_MECH_ASSAY_FLAG]))
    if flag is not None:
        return flag
    return resolve_flag(_MECH_ASSAY_FLAG, bool(FLAG_DEFAULTS[_MECH_ASSAY_FLAG]))


def _corroboration_tier(pmid_support: int) -> str:
    if pmid_support >= CORROBORATION_A_MIN:
        return "A"
    if pmid_support == CORROBORATION_B_MIN:
        return "B"
    if pmid_support == CORROBORATION_C_MIN:
        return "C"
    return "none"


def score_edge(
    *,
    pmids: list[str],
    sentences: list[str],
    assay_tier: int | None = None,
    true_n: int | None = None,
) -> dict:
    """Score an ALREADY-ACCEPTED edge into transparent study-quality components.

    This function NEVER drops an edge — it returns descriptive metadata only.

    ``assay_tier`` (T1..T5) and ``true_n`` are the per-PMID facts carried on the ``(:Paper)`` node
    (``src.paper_node``); a caller passes the MAX over the edge's ``ev_pmids[]``. Both are OPTIONAL —
    an unlabeled edge degrades to a corroboration-only description, exactly as before.

    The MeSH design rank and the regex-parsed sample size that used to feed this function were DROPPED
    on 2026-07-13 (see the module docstring): the first is 95.2%-degenerate by data, the second is
    measured broken (0/369 evidence-sentence hits). Neither is a fallback.

    Returns a dict with all audit components:
      - ``pmid_support``      : count of DISTINCT pmids,
      - ``sentence_support``  : count of DISTINCT sentences,
      - ``corroboration_tier``: A (>=3 pmids) / B (==2) / C (==1) / "none" (0),
      - ``assay_tier``        : the paper's T1..T5 mechanistic assay tier, else None,
      - ``true_n``            : the paper's reported sample size, else None,
      - ``composite_tier``    : the documented composite (see rule below).

    Composite tier rule (exact, documented):
      1. Start from ``corroboration_tier`` (the PRIMARY signal).
      2. If ``corroboration_tier`` is "none" (0 PMIDs), the composite stays
         "none" — metadata cannot manufacture corroboration from zero studies.
      3. Otherwise, bump UP exactly ONE ladder level (C->B->A) when EITHER
         ``assay_tier >= STRONG_ASSAY_TIER_MIN`` (T5 — an alternative-excluding control was run) OR
         ``true_n >= LARGE_SAMPLE_MIN``. The bump is at most one level and never
         exceeds A. Absent or weaker metadata leaves the tier at corroboration.
"""
    pmid_support = len(set(pmids))
    sentence_support = len(set(sentences))
    corroboration_tier = _corroboration_tier(pmid_support)

    composite_tier = corroboration_tier
    if corroboration_tier in _TIER_LADDER:
        strong_assay = assay_tier is not None and assay_tier >= STRONG_ASSAY_TIER_MIN
        large_sample = true_n is not None and true_n >= LARGE_SAMPLE_MIN
        if strong_assay or large_sample:
            idx = _TIER_LADDER.index(corroboration_tier)
            composite_tier = _TIER_LADDER[min(idx + 1, len(_TIER_LADDER) - 1)]

    return {
        "pmid_support": pmid_support,
        "sentence_support": sentence_support,
        "corroboration_tier": corroboration_tier,
        "assay_tier": assay_tier,
        "true_n": true_n,
        "composite_tier": composite_tier,
    }


# Evidence Strength Score (numeric) — the evidence graph's answer to Chirumbolo critique #3
# A per-edge methodological reliability score in [0,1], from three prestige-FREE signals
# (corroboration, mechanistic assay tier, sample size) plus a hedge discount (relation uncertainty,
# critique #2). EXPLICITLY NOT journal impact factor. CORROBORATION LEADS because it is the
# edge-level REPLICATION signal a journal-level IF cannot capture: 88% of our edges are single-PMID,
# and IF would assign all of them the same one-number-per-journal value, blind to replication. The
# numeric form is for ranking / AUC (the head-to-head vs IF: scripts/score_strength_poc.py);
# strength_tier() bins it.
#
# Sample term dropped + WEIGHTS RENORMALISED, 2026-07-14 (0.50/0.30/0.20 -> 0.625/0.375).
# The sample axis was not merely unpopulated — it was misspecified for this corpus, and the two facts
# have different remedies, so name the right one:
#   (1) DEAD. true_N is null on 457/557 = 82.0% of labeled papers (Wilson 95% [78.6%, 85.0%]) and on
#       52/52 = 100% of served association edges. Its 0.20 weight contributed exactly 0 there, so the
#       live weights summed to 0.80, not 1 — the same failure class as the MeSH design term dropped on
#       2026-07-13. Measured from artifacts/paper_nodes.jsonl.
#   (2) INCOMMENSURABLE where it DID fire. Nullity is CAUSAL, not incidental: 87.3% of the labeled
#       corpus is non-human (animal 210 / in-vitro 125 / mixed 116 / unclear 21 / computational 14), and
#       an in-vitro experiment HAS no EBM sample size (present on 3.2% of in-vitro vs 76.1% of human).
#       Of the 100 papers that DO carry one, 46 are non-human and 12 report n<=10 — replicate counts
#       sharing a log10 axis with an n=347,633 biobank cohort. Imputing the missing 82% would therefore
#       not rescue the term; it would industrialise the category error.
# The renorm is order-preserving. 0.625/0.375 == 0.50/0.30 == 5/3, so the survivors are uniformly
# rescaled by 1.25 and the RANKING is provably unchanged on every edge whose true_N was null (i.e. all
# of them, in the served graph). Only the 18% that carried a sample value can re-rank — which is the
# intended correction, not a side effect. (0.60/0.40 was rejected: ratio 3/2 would shift importance.)
_W_CORROBORATION = HP.EvidenceStrength.W_CORROBORATION   # independent replication — IF is blind to it (0.625)
_W_DESIGN = HP.EvidenceStrength.W_DESIGN          # design/quality axis — the T1..T5 assay tier (0.375)
# LEGACY-ONLY (retired from the live formula 2026-07-14): imported by scripts/score_strength_poc.py's
# ``old_evidence_strength_score`` so the historical head-to-head AUC stays reproducible. No src/ reader.
_W_SAMPLE = HP.EvidenceStrength.W_SAMPLE          # RETIRED from the live score (see above)
_CORR_CAP = HP.EvidenceStrength.CORR_CAP             # log saturation for #distinct supporting PMIDs (6)
_SAMPLE_CAP = HP.EvidenceStrength.SAMPLE_CAP        # RETIRED from the live score (legacy PoC scorer only)

# The live association weights MUST sum to 1.0 — a term that silently contributes 0 while holding a
# weight is exactly the bug this drop fixes, and the next dead term must fail the build, not the graph.
_ASSOC_WEIGHT_SUM = _W_CORROBORATION + _W_DESIGN
assert abs(_ASSOC_WEIGHT_SUM - 1.0) < 1e-9, (
    f"association strength weights must sum to 1.0, got {_ASSOC_WEIGHT_SUM} "
    f"(corroboration={_W_CORROBORATION} + design={_W_DESIGN}). A weight on a term that contributes "
    f"nothing is a weight masquerading as a signal.")
_HEDGE_DISCOUNT = HP.EvidenceStrength.HEDGE_DISCOUNT    # hedged-only -> downgrades, never zeroes (0.55)
# Mechanistic-regime weights (active when an assay_tier is supplied and the term is not env-disabled).
# Corroboration still leads; the assay tier is what discriminates the ~88% of edges that are single-PMID
# and would otherwise all collapse onto corr(1)=0.3562. A missing tier -> the verb-directness fallback.
_W_MECH_CORR = HP.EvidenceStrength.W_MECH_CORR       # independent replication still leads (0.70)
_W_MECH_ASSAY = HP.EvidenceStrength.W_MECH_ASSAY      # mechanistic assay tier T1..T5 (0.30; see _ASSAY_TIER_MAX)

# --- Mechanistic-verb directness discriminator -------------------------------------
# The default mechanistic branch scored on corroboration ALONE, so a ~88%-single-PMID corpus collapsed
# every mechanistic edge to corr(1)=0.3562 (57%+ of the served slice on one value). The T7 assay tier
# was the intended discriminator but is 0% populated (needs a paid MeSH efetch). The one $0 signal that
# genuinely VARIES across single-PMID mechanistic edges is the RELATION VERB: a direct physical
# interaction (BINDS/ACTIVATES/CATALYZES) is a stronger mechanistic assertion than a diffuse regulatory
# one (MODULATES/TRIGGERS). This ordinal DISCRIMINATOR is added as a BOUNDED term (score = corr + EPS*D)
# whose weight EPS stays below the SMALLEST corroboration step, so corroboration still strictly orders
# the bands — a single-PMID edge can NEVER outrank a multi-PMID one (the loss-averse honesty invariant).
#   3 = direct physical interaction (BINDS/ACTIVATES/INHIBITS/CATALYZES/INACTIVATES); 2 = enzymatic
#   conversion/production (CONVERTS/CONVERTED_TO/METABOLIZES/PRODUCES/ENCODES/SUPPRESSES); 1 = diffuse
#   regulatory/ecological (MODULATES/TRIGGERS/ANTAGONIZES/CROSS_FEEDS/CONSUMES).
MECH_VERB_DIRECTNESS: dict[str, int] = HP.Relation.MECH_VERB_DIRECTNESS
_MECH_VERB_DIRECTNESS_MAX = 3
_SENT_SUPPORT_CAP = HP.EvidenceStrength.SENT_SUPPORT_CAP     # log saturation for within-paper sentence support (3)
_W_VERB = HP.Relation.W_VERB           # verb directness dominates D (0.70; the high-signal $0 discriminator)
_W_SENT = HP.Relation.W_SENT           # within-paper sentence support (0.30; minor, intra-study, NOT replication)
_STRENGTH_OFF = {"off", "0", "false", "no", "disable", "disabled"}

# EPS: the bounded discriminator weight. MUST be < the SMALLEST positive corroboration step so
# corroboration strictly band-orders strength. corr is CONCAVE, so the min step is at the cap
# (corr(6)-corr(5) = 0.0792 for _CORR_CAP=6); EPS=0.05 also keeps corr(1)+EPS = 0.4062 < 0.45 so a
# single-PMID edge stays inside the strength_tier 'single' band (no threshold recalibration).
_MECH_DISCRIMINATOR_EPS = HP.EvidenceStrength.MECH_DISCRIMINATOR_EPS  # 0.05 (bound: EPS < _MIN_CORR_STEP)


def _corr_at(m: int) -> float:
    return math.log(m + 1) / math.log(_CORR_CAP + 1)


_MIN_CORR_STEP = min(_corr_at(m + 1) - _corr_at(m) for m in range(1, _CORR_CAP))
assert _MECH_DISCRIMINATOR_EPS < _MIN_CORR_STEP, (
    f"discriminator EPS {_MECH_DISCRIMINATOR_EPS} must be < min corroboration step {_MIN_CORR_STEP:.4f} "
    f"so a single-PMID edge never outranks a multi-PMID one (honesty invariant)")


def _mech_discriminator(edge_type: str | None, sentence_support: int) -> float:
    """D in [0,1]: bounded intra-edge mechanistic discriminator = verb-directness (primary) + log-damped
    within-paper sentence support (minor). $0 — both signals are already on the edge."""
    directness = MECH_VERB_DIRECTNESS.get((edge_type or "").upper(), 1) / _MECH_VERB_DIRECTNESS_MAX
    sent = min(1.0, math.log((sentence_support or 1) + 1) / math.log(_SENT_SUPPORT_CAP + 1))
    return _W_VERB * directness + _W_SENT * sent


def _verb_discriminator_enabled(flag: bool | None) -> bool:
    """Mechanistic verb-directness discriminator. Explicit ``flag`` wins; else env
    ``EVIDENCE_GRAPH_STRENGTH_VERB_DISCRIMINATOR`` (DEFAULT ON). Off -> legacy corroboration-only score."""
    if flag is not None:
        return flag
    return os.environ.get("EVIDENCE_GRAPH_STRENGTH_VERB_DISCRIMINATOR", "on").strip().lower() not in _STRENGTH_OFF


def evidence_strength_score(
    *,
    pmid_support: int,
    assay_tier: int | None = None,
    hedged: bool = False,
    mechanistic: bool = False,
    assay_discriminator: bool | None = None,
    edge_type: str | None = None,
    sentence_support: int = 1,
    verb_discriminator: bool | None = None,
) -> float:
    """Numeric Evidence Strength in [0,1], hedge-discounted, prestige-free (no journal impact factor).

    ``pmid_support`` is the corroboration count — callers should pass the citation-DEFLATED
    ``primary_support`` (distinct PMIDs whose sentence is the paper's own finding), NOT the raw
    ``pmid_support`` that counts attributed restatements, so citation echoes do not inflate the score.

    ``assay_tier`` (T1..T5) is a per-PMID fact read off the ``(:Paper)`` node — the MAX over the edge's
    ``ev_pmids[]``. It replaced the MeSH design rank (dropped 2026-07-13, 95.2%-degenerate).

    ``true_n`` is gone from the signature — it cannot be passed, not even to be ignored,
    exactly as ``study_type_rank``/``max_sample_size`` were removed before it. A parameter that is
    silently ignored is how a dead term survives. It was null on 82.0% of labeled papers (Wilson 95%
    [78.6%, 85.0%]) and on 100% of served association edges, and on the 18% where it DID fire it mixed
    n<=10 in-vitro replicate counts with an n=347,633 cohort on one log10 axis. ``true_n`` remains a
    recorded FACT on ``(:Paper)`` and in ``score_edge``'s composite tier — it is dropped from THIS
    numeric score only, because a sample axis is not a property this corpus's evidence actually has.

    TWO REGIMES — the routing is KEPT (it is why the drops were survivable):
      * ``mechanistic=True`` (molecular-interaction edges; 236/288 = 81.9% of the served graph) ->
        ``_W_MECH_CORR*corr + _W_MECH_ASSAY*(tier/5)``. Mechanistic edges are routed AROUND the EBM
        design/sample axes because the EBM ladder is measured at rho = -0.498 against mechanistic
        evidence quality — it is ANTI-correlated, so applying it actively mis-ranks these edges. The
        assay tier is the RIGHT axis for them.
      * ``mechanistic=False`` (association edges) -> a 2-signal model, RENORMALISED to sum to 1.0
        (corroboration 0.625 + design 0.375). The ratio is unchanged (5:3), so this is an
        order-preserving 1.25x rescale of the previous score on every edge whose ``true_n`` was null.

     Consequence of the tier — READ THIS. With the tier active, corroboration NO LONGER strictly
    band-orders the mechanistic score: a T5 single-PMID edge (0.70*0.356 + 0.30*1.0 = 0.549) outranks a
    T1 two-PMID edge (0.70*0.565 + 0.30*0.2 = 0.455). That is INTENTIONAL and is the whole point of the
    term — on an 88%-single-PMID corpus corroboration is near-constant, and a knockout-with-rescue IS
    stronger evidence than two papers that each merely correlated. The narrower "single-PMID can never
    outrank multi-PMID" honesty invariant still holds EXACTLY on the fallback path below, where it is
    load-bearing because that path has no independent quality signal to justify crossing a band.

    GRACEFUL DEGRADATION (no fabrication from a missing label):
      * mechanistic + NO tier -> the bounded verb-directness discriminator (``corr + EPS*D``, EPS <
        the smallest corroboration step, asserted at import) — i.e. the pre-2026-07-13 default, so an
        unlabeled corpus scores byte-for-byte as it did before.
      * association + NO tier -> the design term floors at T1/5 = 0.2, the SAME value the retired MeSH
        term produced for an unranked paper.
      * ``EVIDENCE_GRAPH_MECH_ASSAY_DISCRIMINATOR=0`` -> the tier is ignored entirely (env-reversible).
"""
    corr = min(1.0, math.log(pmid_support + 1) / math.log(_CORR_CAP + 1)) if pmid_support > 0 else 0.0
    if mechanistic:
        if assay_tier is not None and _mech_assay_discriminator_enabled(assay_discriminator):
            score = _W_MECH_CORR * corr + _W_MECH_ASSAY * assay_tier_fraction(assay_tier)
        elif _verb_discriminator_enabled(verb_discriminator):
            # de-degenerate single-PMID mechanistic edges with a BOUNDED verb-directness term that
            # can never cross the next corroboration band (EPS < min corr step, asserted at import).
            score = corr + _MECH_DISCRIMINATOR_EPS * _mech_discriminator(edge_type, sentence_support)
        else:
            score = corr
    else:
        design = assay_tier_fraction(assay_tier)
        score = _W_CORROBORATION * corr + _W_DESIGN * design
    if hedged:
        score *= _HEDGE_DISCOUNT
    return round(min(1.0, score), 4)


# Degeneracy tripwire (Phase 1.1) — fail loud if the score stops responding to its input.
class StrengthDegeneracyError(ValueError):
    """Raised when the strength score is a frozen constant ignoring its dominant input
    (corroboration). Identical scores are LEGITIMATE only when the corroboration inputs are
    themselves identical (honest thin-data clustering); a constant score across VARYING inputs is
    the silent failure this guards against — a weight masquerading as a signal."""


def audit_strength_distribution(scores) -> dict:
    """Descriptive distribution of a set of strength scores: count, distinct count, modal value and
    its fraction. Pure metadata — never raises."""
    scores = list(scores)
    n = len(scores)
    if n == 0:
        return {"n": 0, "n_distinct": 0, "modal": None, "modal_fraction": 0.0}
    counts = Counter(scores)
    modal, modal_n = counts.most_common(1)[0]
    return {"n": n, "n_distinct": len(counts), "modal": modal, "modal_fraction": modal_n / n}


def assert_strength_responsive(*, corr_counts, scores) -> dict:
    """Build-time tripwire. Raise ``StrengthDegeneracyError`` when corroboration inputs VARY across a
    graph but every strength score is identical (the score ignores its dominant input). Returns the
    audit dict otherwise. Identical scores under identical corroboration counts are allowed (honest
    thin data, e.g. an all-single-PMID graph)."""
    audit = audit_strength_distribution(scores)
    if len(set(corr_counts)) > 1 and audit["n_distinct"] == 1:
        raise StrengthDegeneracyError(
            f"strength score is a frozen constant {audit['modal']!r} across {audit['n']} edges with "
            f"{len(set(corr_counts))} distinct corroboration counts — the score ignores its input")
    return audit


# Modal-fraction degeneracy tripwire (T7, domino C-6) — the STRONGER, wired guard.
# ``assert_strength_responsive`` only fires at the EXACT degenerate point (n_distinct==1). A NEAR-
# degenerate distribution (e.g. 91.2% of edges on one value — the actual pre-Phase-1.1 served-graph
# pathology) slips past it. This tripwire generalises to a MODAL FRACTION: fire when one value covers
# more than ``max_modal_fraction`` of a corpus of >= ``min_n`` edges. It is wired into BOTH build paths
# (build_served_graph + neo4j_load_spine) but DEFAULT-OFF (env EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE), so a
# RECALIBRATED (Task 4, 2026-07-02): the retired 0.90 ceiling sat ABOVE the observed default-path
# modal fraction (0.585 — single-PMID mechanistic edges collapsing to one value), so the guard never
# fired at its real operating point. 0.70 would ALSO miss 0.585; 0.50 sits between the healthy realized
# distribution (modal 0.201) and the degenerate default (0.585), so it catches the real pathology while
# the honest-thin-data guard (input_signals variance) still prevents false fires on uniform-input data.
# Explicit-parameter control (max_modal_fraction=) is preserved for callers that want a different bound.
_MODAL_FRACTION_MAX = HP.EvidenceStrength.MODAL_FRACTION_MAX   # 0.50: >50% of edges on one modal value (varying inputs) is degenerate ...
_MODAL_TRIPWIRE_MIN_N = HP.EvidenceStrength.MODAL_TRIPWIRE_MIN_N    # 8: ... but only once the corpus is large enough for the fraction to mean something


def _modal_tripwire_enabled(flag: bool | None) -> bool:
    if flag is not None:
        return flag
    return _env_flag("EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE")


def modal_tripwire_enabled_by_default() -> bool:
    """    degeneracy tripwire is ON unless ``EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE`` is EXPLICITLY falsey
    (0/false/off/no). A strength score frozen onto one modal value while its corroboration inputs
    vary must FAIL the build loud, not pass silently. Still env-reversible for a legitimately thin
    single-value load. (The function-level ``enabled`` default stays OFF so unit tests and audit-only
    callers are unaffected; only the served-graph build + Neo4j load opt into this default-ON.)"""
    v = os.getenv("EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE", "1").strip().lower()
    return v not in {"0", "false", "off", "no", ""}


def assert_strength_not_degenerate(
    *,
    scores,
    input_signals=None,
    max_modal_fraction: float | None = None,
    min_n: int | None = None,
    enabled: bool | None = None,
) -> dict:
    """Modal-fraction degeneracy tripwire. Raise ``StrengthDegeneracyError`` when the strength scores
    collapse onto ONE modal value covering more than ``max_modal_fraction`` of a corpus of >= ``min_n``
    edges. Returns the audit dict otherwise. Generalises ``assert_strength_responsive`` (n_distinct==1)
    to a near-degenerate fraction — the 91.2%-on-one-value pathology it could not catch.

    HONEST-THIN-DATA GUARD: pass ``input_signals`` (the discriminating inputs that SHOULD move the
    score — corroboration counts, assay tiers). When those inputs do NOT vary, a uniform score is
    honest thin data, not degeneracy, and the tripwire never fires. When ``input_signals`` is ``None``
    the modal fraction alone governs (a pure uniform-value detector).

    DEFAULT-OFF: with ``enabled`` None it reads env ``EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE``, so wiring it"""
    audit = audit_strength_distribution(scores)
    if not _modal_tripwire_enabled(enabled):
        return audit
    thresh = _MODAL_FRACTION_MAX if max_modal_fraction is None else max_modal_fraction
    floor = _MODAL_TRIPWIRE_MIN_N if min_n is None else min_n
    inputs_vary = input_signals is None or len(set(input_signals)) > 1
    if audit["n"] >= floor and inputs_vary and audit["modal_fraction"] > thresh:
        detail = ("" if input_signals is None
                  else f" while {len(set(input_signals))} distinct input signals vary")
        raise StrengthDegeneracyError(
            f"strength score collapsed onto {audit['modal']!r} for "
            f"{audit['modal_fraction']:.1%} of {audit['n']} edges{detail} "
            f"(> {thresh:.0%} modal-fraction ceiling) — a weight masquerading as a signal")
    return audit


# Ordered credibility ladder from weakest to strongest (matches strength_tier() output).
# Import this constant wherever the ordered vocab is needed (e.g. API /api/evidence-levels).
# The order matters: hypothesis < single < low < moderate < high.
STRENGTH_TIERS: list[str] = ["hypothesis", "single", "low", "moderate", "high"]


def strength_tier(score: float, *, pmid_support: int = 1, hedged: bool = False) -> str:
    """Bin a strength score for display: hypothesis (hedged) / single / low / moderate / high."""
    if hedged:
        return "hypothesis"
    if pmid_support <= 1 and score < HP.EvidenceStrength.TIER_BAND_SINGLE_MAX:  # 0.45
        return "single"
    if score >= HP.EvidenceStrength.TIER_BAND_MODERATE_MAX:  # 0.66
        return "high"
    if score >= HP.EvidenceStrength.TIER_BAND_SINGLE_MAX:  # 0.45
        return "moderate"
    return "low"

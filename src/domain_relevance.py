"""Domain-relevance gate (pipeline precision pass, Step 3/B).

Deterministic, pre-LLM flagging of candidate evidence whose CONTEXT is off-domain for a
microbiome->host evidence graph: engineered/recombinant bioproduction, environmental
microbiology (sediment, wastewater, anaerobic digestion, biodegradation), plant/soil
(biofertiliser, rhizosphere), and food-tech (starter culture). These contexts produce
relations that are FAITHFUL to the sentence yet not microbiome->host biology — the
operator's one-by-one audit found ~25% of the 189-edge demo set were such off-domain edges.

Design choices (validated by the precision design panel, 2026-06-18):
  * The deliberately recall-first, identity-protected PubMed query is NEVER mutated — this gate
    operates on candidate evidence (sentence + optional paper title), leaving the corpus contract
    intact. It is additive and reversible.
  * Deterministic lexicon only (no LLM tier in committed scope): the cues catch the obvious
    bioproduction/environmental/plant/food cases at $0; an LLM relevance tier is deferred unless
    the residual off-domain rate is measured to be material.
  * Every cue was PILOT-COUNTED on the 189-edge demo set: each flags off-domain edges with ZERO
    true-gut-biology collateral. Bias is toward KEEP (a false drop is a lost true edge).
  * 'fermentation' alone is NOT a cue (it hits true gut edges: Eubacterium intestinal fermentation,
    SCFA->FFAR2). It is admitted only beside a bioproduction co-cue (reactor/broth/titer/yield/flask).

The caller LOGS the returned reason (never silently drops) under a distinct ``off_domain`` bucket.
"""
from __future__ import annotations

import re
from typing import Optional

# Whole-phrase cues (leading + trailing word boundary). Pilot-counted: zero true-gut collateral.
OFF_DOMAIN_CUES: tuple[str, ...] = (
    "engineered",            # 'metabolically/genetically engineered', 'engineered E. coli'
    # 'recombinant' + 'biotransformation' MOVED to _AMBIGUOUS_METHOD_CUES (Lane 2 gate-fix 2026-07-11):
    # bare, both fire on CORE gut biology ('gut microbial biotransformation of bile acids' = the spine;
    # 'recombinant Lactobacillus for gut colonization' = in-domain), so the negative-space drop-audit
    # proved them recall-UNSAFE. They now drop ONLY beside a bioproduction co-cue.
    "metabolic flux",
    "metabolic engineering",
    "biocatalyst",
    "whole-cell",
    "bioconversion",
    "codon optimization",
    "codon-optimized",
    "codon optimized",
    "expression vector",
    "expression plasmid",
    "fusion protein",          # : recombinant protein production (His-tag/protein-A fusions)
    "transformed with",        # 'transformed with this vector' — bacterial cloning chassis
    "biodegradation",
    "sediment",
    "wastewater",
    "anaerobic digestion",
    "plant isolate",
    "plant growth",
    "rhizosphere",
    "fermentation reactor",
    "fermentation broth",
    "acid reactor",
    "bioreactor",
    "fed-batch",
    "shake flask",
    "industrial production",
    "winemaking",            # gate-hardening 2026-06-29: beverage fermentation (production context;
                             # '-making' suffix keeps it off the dietary-wine gut studies)
    # self-evolve domain lane 2026-07-09: terrestrial livestock husbandry + ruminant nutrition +
    # poultry/swine production — a class that leaked because it lived only in the paper-level MeSH gate
    # (the pool has no MeSH). COMPOUND terms-of-art only; single-word probes ('rumen'/'poultry'/'growth
    # performance') were verified recall-UNSAFE (human-occupational / reagent / microbial-growth-in-culture
    # homographs). Each cue = 0 in-domain FP on the anchor set + a 4000-record pool sample.
    "rumen fermentation",
    "ruminal fermentation",
    "carcass characteristics",
    "carcass trait",
    "carcass yield",
    "feed conversion ratio",
    "feed conversion",
    "feed efficiency",
    "average daily gain",
    "dry matter intake",
    "broiler chicken",
    "weaned piglet",
    "laying hen",
    # self-evolve loop round 2 2026-07-09: AQUATIC non-mammalian host class (fish). MeSH-gated at
    # paper level but leaks at sentence level (pool has no MeSH). COMPOUND cues only — bare 'tilapia'/
    # 'fish gut'/'aquaculture'/'grass carp'/'fish meal' were verified recall-UNSAFE (leak into
    # mammalian-subject records). Measured +224 net-new pool drops @ 11/11 mammalian-anchor retention.
    "nile tilapia",
    "fish intestine",
    "intestine of fish",
    "gut of fish",
    "aquafeed",
    # self-evolve loop round 3 2026-07-09: silage-feed (round-1 livestock gap-fill) + plant/phytobiome
    # clean tail. 0-FP compound cues only. 'corn silage' EXCLUDED (1 in-domain isolation-source FP:
    # PMID 35737711). Recall-unsafe rejected: 'hydrocarbon'(→aryl hydrocarbon receptor, CORE receptor),
    # 'antimicrobial activity', 'horse', 'canine', 'essential oil', 'plant pathogen'. Loop approaching
    # convergence — remaining residual is recall-unsafe homographs -> deferred LLM tier (gate 14).
    "grass silage",
    "silage inoculant",
    "silage fermentation",
    "root nodule",
    "phyllosphere",
)

# Prefix cues (leading boundary only) so morphological variants are caught:
# biofertili -> biofertiliser/biofertilizer; heterolog -> heterologous/heterologously.
PREFIX_CUES: tuple[str, ...] = (
    "biofertili", "heterolog", "starter cultur", "enrichment cultur",
    "overexpress",  # : overexpress/overexpressed/overexpression — expression-system signal
    "brew",  # gate-hardening 2026-06-29: brewing/brewery/brewer('s) — beverage-fermentation off-domain
    # multi-canary audit 2026-07-04h: off-domain classes the gate MISSED (my 정독 of 50 gate-kept
    # papers). Prefix form catches morphological variants (endophyte/-s/-ic, biosensor/-s, hot
    # spring/-s, mineral water/-s). Each verified 0-false-positive against the in-domain anchor set
    # BEFORE adding. Bare "sp. nov." was DELIBERATELY NOT added (gut new-species papers use it) — the
    # environmental isolation-source cues catch those cases recall-safely instead.
    "trypanosom",       # trypanosome/trypanosomiasis — parasitology, off the gut axis
    "endophyte",        # plant endophyte studies (wheat/root)
    "crop production",  # agriculture
    "ecotoxicity",      # environmental toxicity assays
    "biosensor",        # analytical/environmental biosensors
    "hot spring",       # environmental isolation source
    "mineral water",    # environmental isolation source
    "activated sludge", # environmental (same class as wastewater/sediment)
    "compost",          # environmental
)

# Ambiguous METHOD cues (gut vs bioproduction): each names a technique that is off-domain in an
# industrial bioproduction context but CORE gut biology in vivo — 'fermentation' (Eubacterium
# intestinal fermentation, SCFA->FFAR2), 'biotransformation' (gut microbial bile-acid conversion =
# Metabolite CONVERTED_TO Metabolite), 'recombinant' (recombinant probiotic / expression host in a gut
# study). They are flagged ONLY when a bioproduction co-cue is also present; bare, they are KEPT.
# (Lane 2 gate-fix 2026-07-11: 'recombinant'/'biotransformation' moved here from OFF_DOMAIN_CUES after
# the negative-space drop-audit proved the bare words recall-unsafe.)
_AMBIGUOUS_METHOD_CUES: tuple[str, ...] = ("fermentation", "biotransformation", "recombinant")
_AMBIGUOUS_CO_CUES: tuple[str, ...] = (
    "reactor", "broth", "flask", "fed-batch", "bioreactor", "fermenter", "fermentor",
    "titer", "titre", "yield",
)

_CUE_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(c) for c in OFF_DOMAIN_CUES) + r")(?!\w)",
    re.IGNORECASE,
)
_PREFIX_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(c) for c in PREFIX_CUES) + r")",
    re.IGNORECASE,
)
_AMBIGUOUS_METHOD_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(c) for c in _AMBIGUOUS_METHOD_CUES) + r")(?!\w)",
    re.IGNORECASE,
)
_CO_CUE_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(c) for c in _AMBIGUOUS_CO_CUES) + r")(?!\w)",
    re.IGNORECASE,
)


def _scan(text: str) -> Optional[str]:
    if not text:
        return None
    m = _CUE_RE.search(text)
    if m:
        return m.group(0).lower()
    m = _PREFIX_RE.search(text)
    if m:
        return m.group(0).lower()
    # ambiguous method cue (fermentation / biotransformation / recombinant) fires ONLY beside a
    # bioproduction co-cue; bare, it is CORE gut biology and is kept (Lane 2 gate-fix, recall-safe).
    m = _AMBIGUOUS_METHOD_RE.search(text)
    if m and _CO_CUE_RE.search(text):
        return m.group(0).lower()
    return None


# SUPERSEDED-BY-THE-OFF-RULING — 2026-07-26, later the same session that built it.
#
# The veto below is dead code on the production path. It repairs the DROP arm of the paper-level
# ``src/domain_context_gate.py::domain_gate_enabled`` (pinned via
# ``src.hyperparams_config.RETIRED_FLAGS["EVIDENCE_GRAPH_DOMAIN_GATE"]``) and data/gate_registry.json order 2.
# With the gate off, nothing in production reaches a drop verdict, so nothing is ever vetoed.
#
# Why it is annotated and not deleted. The veto is a HALF-REPAIR of a gate that was measured broken on
# BOTH arms. It moved the false-DROP arm to 11.7-12.5% (still over the <=10% bar) and did nothing at all
# for the false-KEEP arm, measured 38.3% [30.1%, 47.3%] — which is the arm that actually decides the
# economics. If a future contributor re-enables the gate and finds this code in place, the danger is
# concluding the gate is REPAIRED because a repair mechanism exists. It is not. The ruling that turned
# the gate off post-dates this veto and was made WITH it already in force; the 12.5%/11.7% numbers
# above ARE the post-veto numbers.
#
# DO NOT restore the gate on the strength of this block. The re-enable condition is recorded once,
# in data/gate_registry.json order 2 `do_not_re_enable_without`, and nowhere else.
#
# It stays in the file because it is still the correct semantics for anyone MEASURING the predicate
# (scripts/score_domain_gold.py, capture_stagea_drops.py, corpus_eda.py, the drop-audit harnesses):
# they must see the gate as it last stood, not a pre-veto version. Its tests stay green.
# PRODUCTION-METRIC VETO — the re-scope that closed the measured 18.3-22.5% false-drop.
#
# The measured fault. A blind audit of 120 gate drops (two rubrics, Cohen's kappa 0.770) found 18-23%
# were REAL in-scope papers, and both an independent judge and the reasoning traces named one cause:
# livestock/aquaculture PRODUCTION-METRIC cues firing on animal gut-microbiome papers that ALSO report
# microbiota composition, SCFA/VFA output and host outcomes. Those are microbe->metabolite->outcome
# papers with a production metric as a CO-endpoint, not agronomy.
#
# microbiome signal in the SAME abstract.
#
# THE SHAPE. This is deliberately a VETO, not a deletion. The cues stay — on a pure animal-production
# paper with no microbiome content they still drop correctly, which is what protects the false-KEEP
# arm. They are merely made CONDITIONAL, exactly like _AMBIGUOUS_METHOD_CUES above (a cue that fires
# only beside a co-cue). Positive-system: the veto lists what RESCUES, and rescues nothing else.
_PRODUCTION_METRIC_CUES: frozenset = frozenset({
    "rumen fermentation", "ruminal fermentation", "carcass characteristics", "carcass trait",
    "carcass yield", "feed conversion ratio", "feed conversion", "feed efficiency",
    "average daily gain", "dry matter intake", "broiler chicken", "weaned piglet", "laying hen",
    "grass silage", "silage inoculant", "silage fermentation",
    # The aquatic cues are deliberately excluded from the veto ("nile tilapia", "fish intestine",
    # "intestine of fish", "gut of fish", "aquafeed"). They are not a production-metric artefact —
    # they encode a SCOPE decision (non-mammalian host class, added 2026-07-09 with a measured +224
    # net-new drops at 11/11 mammalian-anchor retention). A fish-gut microbiota paper is off-scope by
    # ruling, not by accident, so rescuing it would silently reverse that decision.
    # Caught by tests/test_domain_livestock_cues_20260709.py on the first implementation.
})

# An IN-SCOPE microbiome signal: the spine's own vocabulary. Compound/specific terms only — the same
# recall-safety bar the cue list itself was held to. A bare "bacteria" or "gut" would veto everything.
_IN_SCOPE_SIGNAL_RE = re.compile(
    r"(?<!\w)(?:"
    r"microbiota|microbiome|gut microb\w+|intestinal microb\w+|caecal microb\w+|cecal microb\w+|"
    r"16s\s*rrna|metagenom\w+|shotgun sequencing|"
    r"short[- ]chain fatty acid|scfas?|volatile fatty acid|vfas?|"
    r"butyrate|butyric acid|propionate|propionic acid|acetate|acetic acid|"
    r"bile acid|secondary bile acid|deoxycholic|lithocholic|taurocholic|"
    r"tryptophan metabolit\w+|indole[- ]3|lipopolysaccharide|"
    r"lactobacill\w+|bifidobacter\w+|akkermansia|faecalibacter\w+|roseburia|prevotella|"
    r"bacteroides|clostridi\w+|ruminococc\w+|firmicutes|bacteroidetes|"
    r"tight junction|intestinal barrier|gut barrier|mucosal immun\w+|"
    r"ffar2|ffar3|gpr41|gpr43|tlr4|ahr|pparg|fxr|tgr5"
    r")(?!\w)", re.IGNORECASE)


def production_metric_veto(text: str, reason: Optional[str]) -> bool:
    """True when `reason` is a PRODUCTION-METRIC cue AND the text carries an in-scope microbiome
    signal — i.e. the drop should be VETOED and the paper kept.

    Narrow by construction: it rescues ONLY when the sole firing cue is a production metric. If any
    other off-domain cue also fired (wastewater, bioreactor, rhizosphere...), `_scan` returns that
    one and the veto does not apply — a genuinely environmental paper is still dropped.
"""
    if not reason:
        return False
    base = reason[:-8] if reason.endswith(" (title)") else reason
    if base.lower() not in _PRODUCTION_METRIC_CUES:
        return False
    # NARROWNESS CHECK. `_scan` returns only the FIRST matching cue, so "the sole firing cue is a
    # production metric" cannot be inferred from `reason` alone — it must be verified against the
    # whole text. Without this, a paper carrying BOTH "rumen fermentation" and "wastewater" is
    # rescued whenever the production cue happens to match first. Caught by the veto's own
    # narrowness test on the first implementation.
    for m in _CUE_RE.finditer(text or ""):
        if m.group(0).lower() not in _PRODUCTION_METRIC_CUES:
            return False        # a non-production off-domain cue is present -> no rescue
    if _PREFIX_RE.search(text or ""):
        return False            # a prefix cue (wastewater/compost/rhizosphere family) -> no rescue
    return bool(_IN_SCOPE_SIGNAL_RE.search(text or ""))

def off_domain_reason(sentence: str, *, title: Optional[str] = None) -> Optional[str]:
    """Return a matched off-domain cue (str) if the sentence — or the paper title, when given —
    sits in an engineered/environmental/plant/food-tech context; else ``None`` (in-domain / keep).

    Deterministic and conservative: only the curated, pilot-counted cues fire, so true
    microbiome->host evidence (F. prausnitzii->butyrate, SCFA->FFAR2, Clostridium->bile-acid,
    Eubacterium intestinal fermentation) is preserved. The caller logs the reason; it never
    mutates the query or silently discards without a recorded ``off_domain`` reason."""
    full = " ".join(x for x in (sentence, title) if x)
    reason = _scan(sentence or "")
    if reason is not None:
        # PRODUCTION-METRIC VETO: a production metric beside a real microbiome signal is
        # a CO-ENDPOINT, not an off-domain paper. Measured cause of 18-23% of this gate's false drops.
        if production_metric_veto(full, reason):
            return None
        return reason
    if title:
        reason = _scan(title)
        if reason is not None:
            if production_metric_veto(full, reason):
                return None
            return f"{reason} (title)"
    return None

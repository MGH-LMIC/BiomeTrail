"""Targeted faithfulness-cue gate (V1 precision lever) — deterministic, recall-safe.

The pre-scale Tier-3 measurement showed broad LLM entailment is too blunt: it lifted precision
0.80->0.90 on the 120-gold but crashed recall 0.92->0.71 (it over-rejects true passive /
X-dependent phrasings). This gate takes the opposite, surgical approach: reject ONLY the specific
true / canonical-good edges:

  * SUBSTRATE-as-product  — the microbe is grown/cultured ON the molecule (a substrate), so a
    PRODUCES/CONVERTS edge to it is wrong ("grown on arabinose", "as the sole carbon source").
  * HEDGE / hypothesis    — the relation is hedged, not asserted ("perhaps", "we hypothesize",
    "speculate", "putative", "presumably").
  * ASSOCIATION (mechanistic lanes ONLY) — the sentence states a bare correlation/association,
    not the directed mechanism the edge claims ("correlated with", "linked with/to").

Design choices (mirror src/domain_relevance.py — the SHIPPED, accepted cue-gate pattern):
  * Deterministic regex word-boundary cues; NOT brute-force if/else string matching.
  * Every cue PILOT-COUNTED on the 120-gold + the entailment fixtures: 0 fires on the 46
    true/canonical-good edges, so recall is preserved BY CONSTRUCTION measurement).
  * Conservative — the UNSAFE-but-tempting cues are deliberately EXCLUDED: bare "may" and bare
    "associated/association" both fire on true edges (pilot-count) and would cost recall.
  * Association cues are scoped OUT of the Outcome lanes, where "associated/correlated with" is
    the LEGITIMATE predicate (ASSOCIATED_WITH / CORRELATES_WITH).
  * The caller LOGS the returned reason (never silently drops) — same contract as off_domain.
"""
from __future__ import annotations

import re
from typing import Optional

from src.spine_ontology import EdgeType, NodeClass

# Growth-substrate constructions: the molecule is what the microbe is grown/cultured/fed ON
# (a substrate), so it cannot be the PRODUCT of a PRODUCES/CONVERTS edge. Pilot-count: 0 true.
SUBSTRATE_CUES: tuple[str, ...] = (
    r"grown\s+(?:on|in)",
    r"cultured\s+on",
    r"cultivated\s+on",
    r"as\s+(?:a\s+|the\s+|its\s+)?(?:sole\s+)?(?:carbon|nitrogen|energy|carbon\s+and\s+energy)\s+source",
    r"as\s+(?:the\s+)?(?:sole\s+)?(?:growth\s+)?substrate",
)

# Epistemic hedges — the relation is hypothesized/uncertain, not asserted. STRONG markers only;
# bare "may"/"might"/"could" are EXCLUDED (pilot-count: they fire on confident true findings).
HEDGE_CUES: tuple[str, ...] = (
    r"perhaps",
    r"hypothesi[sz]e[ds]?",
    r"speculat(?:e|es|ed|ion|ive)",
    r"putative(?:ly)?",
    r"presumably",
)

# Bare association/correlation — for a MECHANISTIC edge this is co-occurrence, not the directed
# mechanism. Scoped OUT of the Outcome lanes (see _OUTCOME_EDGE_TYPES). Bare "associated" is
# EXCLUDED (pilot-count: fires on true edges); "linked" requires "with/to" (avoids "X-linked").
ASSOCIATION_CUES: tuple[str, ...] = (
    r"correlat(?:e|es|ed|ion|ions)",
    r"linked\s+(?:with|to)",
    r"co-?occur(?:s|red|rence|ring)?",
    r"merely\s+associated",
)

# Outcome / association edge types: "associated/correlated with" is their LEGITIMATE predicate,
# so association cues must NOT gate them. Derived from the signed+unsigned outcome edge set.
_OUTCOME_EDGE_TYPES: frozenset = frozenset({
    EdgeType.ASSOCIATED_WITH,
    EdgeType.POSITIVELY_ASSOCIATED_WITH,
    EdgeType.NEGATIVELY_ASSOCIATED_WITH,
    EdgeType.CORRELATES_WITH,
})


# SCFA -> HDAC-target receptor misclassification discriminator (P1.3, 2026-06-29).
# Short-chain fatty acids influence AhR / PPAR via HDAC INHIBITION (enzyme-mediated, epigenetic), NOT
# direct receptor-ligand binding -- FFAR2/3 agonists do not reproduce the epigenetic effects
# (pmc9336500; febs j 2024 PMID 38317339). So an ACTIVATES/BINDS edge (which asserts DIRECT ligand
# activation) from an SCFA into AhR or a PPAR is type-valid but mechanism-WRONG; it should be
# ASSOCIATED_WITH. This narrow discriminator flags exactly that class. Recall-safe by scope: it does
# NOT touch indole->AhR (indole IS a direct AhR ligand, not an SCFA) or SCFA->FFAR2/3 (direct GPCR
# agonism, not HDAC-mediated). NOTE (capability != trust, the project documentation): shipped tested +
# available; PILOT-COUNT on a gold (0 fires on true edges) before flipping to a DEFAULT hard-reject.
_SCFA_SOURCE_RE = re.compile(
    r"(?<!\w)(?:acetate|propionate|butyrate|short[-\s]?chain\s+fatty\s+acids?|scfas?)(?!\w)",
    re.IGNORECASE)
_HDAC_TARGET_RE = re.compile(
    r"(?<!\w)(?:ahr|aryl\s+hydrocarbon\s+receptor|dioxin\s+receptor|"
    # PPAR family: bare "ppar" OR an explicit subtype (g/gamma, a/alpha, d/delta). The whole
    # family is HDAC-mediated for SCFA sources, so bare "ppar" must flag too (the verified slice
    # carries an ungrounded "ppar" surface).
    r"ppar(?:[-\s]?(?:g(?:amma)?|a(?:lpha)?|d(?:elta)?|γ|α|δ))?|"
    r"peroxisome\s+proliferator[-\s]?activated\s+receptor)(?!\w)",
    re.IGNORECASE)
_DIRECT_LIGAND_EDGE_VALUES = frozenset({"ACTIVATES", "BINDS"})


def scfa_hdac_misclass_reason(src_name, edge_type, dst_name) -> Optional[str]:
    """Flag an SCFA -> {AhR / PPAR} ACTIVATES/BINDS edge as an HDAC-mechanism misclassification (it
    should be ASSOCIATED_WITH). Returns a reason string or ``None``. ``edge_type`` may be an
    ``EdgeType`` enum or its string value. Narrow + recall-safe: indole->AhR and SCFA->FFAR pass."""
    et = edge_type.value if hasattr(edge_type, "value") else str(edge_type or "")
    if et not in _DIRECT_LIGAND_EDGE_VALUES:
        return None
    if _SCFA_SOURCE_RE.search(src_name or "") and _HDAC_TARGET_RE.search(dst_name or ""):
        return f"scfa_hdac_misclass:{(src_name or '').strip().lower()}->{(dst_name or '').strip().lower()}"
    return None


def _compile(cues: tuple[str, ...]) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + "|".join(cues) + r")(?!\w)", re.IGNORECASE)


_SUBSTRATE_RE = _compile(SUBSTRATE_CUES)
_HEDGE_RE = _compile(HEDGE_CUES)
_ASSOC_RE = _compile(ASSOCIATION_CUES)


def faithfulness_cue_reason(
    sentence: Optional[str], edge_type: Optional[EdgeType] = None
) -> Optional[str]:
    """Return a matched FP-signature cue (``"<class>:<match>"``) if the sentence carries a
    growth-substrate construction, an epistemic hedge, or (for a mechanistic edge) a bare
    association — else ``None`` (the relation is faithfully stated; keep the edge).

    Deterministic + conservative: every cue is pilot-counted to fire on zero true/canonical-good
    edges, so a KEEP is never wrongly converted to a DROP. The caller logs the reason under a
    distinct bucket; it never silently discards without a recorded reason."""
    if not sentence:
        return None
    m = _SUBSTRATE_RE.search(sentence)
    if m:
        return f"substrate:{m.group(0).strip().lower()}"
    m = _HEDGE_RE.search(sentence)
    if m:
        return f"hedge:{m.group(0).strip().lower()}"
    if edge_type not in _OUTCOME_EDGE_TYPES:
        m = _ASSOC_RE.search(sentence)
        if m:
            return f"assoc:{m.group(0).strip().lower()}"
    return None


# Antibiotic-RESISTANCE / susceptibility constructions. In a Drug<->Microbe sentence these describe the
# taxon's resistance/susceptibility TO the drug (an MIC assay / phenotype), NOT the drug acting on the
# taxon — frequently the OPPOSITE of inhibition (the taxon survives). The probe measured this
# confound at 32% of the Drug->Microbe lane and the dominant FP class. Pilot-counted: 0 fires on the 11
# true drug->microbe gold edges (their sentences use reduced/depleted/enriched/bactericidal, not these).
# MUST be applied ONLY to the drug<->microbe lanes by the caller — a blanket gate would wrongly kill
# legitimate "insulin resistance" Outcome edges.
RESISTANCE_CUES: tuple[str, ...] = (
    r"resistan(?:t|ce)",            # resistant / resistance / multidrug-resistant
    r"susceptib(?:le|ility)",       # susceptible / susceptibility (+ non-susceptible)
    r"minimum\s+inhibitory\s+concentration",
    r"MIC",                         # IGNORECASE + word-boundary -> whole-word MIC, not 'microbe'
    r"MDR",
)
_RESISTANCE_RE = _compile(RESISTANCE_CUES)


def resistance_cue_reason(sentence: Optional[str]) -> Optional[str]:
    """Return a matched antibiotic-resistance/susceptibility cue (``"resistance:<match>"``) if present,
    else ``None``. The CALLER MUST scope this to the Drug<->Microbe lanes only — a blanket application
    would gate legitimate 'insulin resistance' Outcome edges. See the module note + the probe."""
    if not sentence:
        return None
    m = _RESISTANCE_RE.search(sentence)
    return f"resistance:{m.group(0).strip().lower()}" if m else None


# Metabolite->Receptor REQUIRE-an-interaction gate (the inverse of a reject-cue: an edge is kept only if
# the cited sentence STATES an interaction). The lane's FP class is the receptor NAME-DROP — the sentence
# only reports the receptor's expression/abundance, not an interaction ("the mRNA expression of a SCFA
# receptor (GPR43) was weaker..."). Require >=1 explicit interaction predicate; reject if none. Biased
# toward KEEP (any cue keeps the edge) = recall-safe. Pilot-counted on the 13 validation Met->Receptor
# edges: KEEPS all 10 true interactions (bind / activate / agonist / ligand / signaling / "receptor of"),
# REJECTS the 2 expression-only name-drops + 1 mistyped transcriptional ("TLR2 down regulation").
RECEPTOR_INTERACTION_CUES: tuple[str, ...] = (
    r"bind(?:s|ing)?",
    r"activat(?:e|es|ed|ing|ion|ory)",
    r"agoni(?:st|sts|ze|zes|zed|sm)",
    r"antagoni(?:st|sts|ze|zes|zed|sm)",
    r"ligand(?:s)?",
    r"signal(?:s|ing|ling)",
    r"stimulat(?:e|es|ed|ing|ion)",
    r"inhibit(?:s|ed|ing|ion)",
    r"block(?:s|ed|ing|ade)",
    r"receptor\s+(?:for|of)",
    r"acts?\s+(?:as|on|at|via|through)",
    r"couple[sd]?\s+to",
    r"mediat(?:e|es|ed)",
)
_RECEPTOR_INTERACTION_RE = _compile(RECEPTOR_INTERACTION_CUES)


def receptor_namedrop_reason(sentence: Optional[str]) -> Optional[str]:
    """For a Metabolite->Receptor edge: return a reject reason if the cited sentence states NO explicit
    interaction (it only name-drops the receptor / reports its expression), else ``None`` (keep). The
    CALLER MUST scope this to the Metabolite->Receptor lane. Pilot-counted recall-safe on the 13
    validation Met->Receptor edges (keeps all 10 true interactions)."""
    if not sentence:
        return "namedrop:empty"
    return None if _RECEPTOR_INTERACTION_RE.search(sentence) else "namedrop:no-interaction-verb"


# Microbe->Drug REQUIRE-a-metabolic-transformation gate (mirror of receptor_namedrop_reason). The lane's
# FP class (gold-measured 53% precision, is co-occurrence emitted as METABOLIZES: an abundance
# shift ("increased genus Roseburia"), the microbe grown-on / producing the compound, buffer/context noise,
# or the drug acting on the microbe (wrong direction). Require >=1 explicit drug-transformation predicate;
# reject if none. Biased toward KEEP (any cue keeps) = recall-safe. Pilot-counted on the 30 labeled
# Microbe->Drug gold rows: KEEPS 14/16 true (drops 2 weak-provenance — cpt-11 "toxicity/
# proportion", l-dopa "melanization"), REJECTS 12/14 false; 53% -> 88% lane precision. "ferment" is
# DELIBERATELY EXCLUDED — it fired on "fermentations ... presented increase of Parabacteroides" (abundance,
# not the taxon fermenting the compound). Word-boundary \w* stems so e.g. metabol\w* spans metabolize/ism/ic.
DRUG_METABOLISM_CUES: tuple[str, ...] = (
    r"metabol\w*",          # metabolize / metabolism / metabolic / metabolised
    r"biotransform\w*",
    r"transform\w*",
    r"degrad\w*",           # degrade / degradation / degrading
    r"convert\w*",          # convert / converts / conversion
    r"hydroly\w*",          # hydrolyze / hydrolysis / hydrolytic
    r"deconjugat\w*",
    r"inactivat\w*",
    r"deactivat\w*",
    r"decarboxyl\w*",       # decarboxylate / decarboxylase / decarboxylation
    r"deamin\w*",           # deaminate / deaminase / deamination
    r"dehydroxylat\w*", r"demethylat\w*", r"deacetylat\w*", r"dealkylat\w*",
    r"dehalogenat\w*", r"deglycosylat\w*",
    r"cleav\w*",            # cleave / cleaved / cleavage
    r"catabol\w*",          # catabolize / catabolism / catabolic
    r"glucuronid\w*",       # glucuronidase / glucuronidation (beta-glucuronidase reactivation)
    r"reductase", r"dioxygenase", r"hydroxylase",
)
_DRUG_METABOLISM_RE = _compile(DRUG_METABOLISM_CUES)


def drug_metabolism_namedrop_reason(sentence: Optional[str]) -> Optional[str]:
    """For a Microbe->Drug edge: return a reject reason if the cited sentence states NO explicit
    drug-transformation predicate (metabolize/biotransform/degrade/convert/hydrolyze/inactivate/...),
    i.e. it only reports co-occurrence, an abundance shift, the microbe being grown-on / producing the
    compound, or the drug acting on the microbe -- else ``None`` (keep). The CALLER MUST scope this to
    the Microbe->Drug lane (METABOLIZES / INACTIVATES). Pilot-counted recall-safe on the 30 labeled
    Microbe->Drug gold rows (keeps 14/16 true; lifts lane precision 53% -> 88%)."""
    if not sentence:
        return "drug_namedrop:empty"
    return None if _DRUG_METABOLISM_RE.search(sentence) else "drug_namedrop:no-metabolism-verb"


# === NEGATION & HEDGING DEFENSE (Chirumbolo critique #2) =========================================
# The critique's core statistical objection: sentence-level extraction treats each prediction as an
# independent Bernoulli trial f(s) ~= True Relation, but a sentence that DENIES ("does not activate")
# or merely HYPOTHESIZES ("may activate", "possibly mediates") a relation is NOT evidence for a
# directed edge — accepting it inflates Type-I error (false positives) in the graph. This gate is the
# deterministic answer. It is STRICTER than the conservative HEDGE_CUES above (which excluded bare
# "may"/"might" because they fire SENTENCE-WIDE on confident true findings, e.g. "...which may explain
# the observed effect") by scoping the marker to the RELATION: a negation/hedge fires ONLY when it
# directly qualifies a relation verb within a small window. So "X activates Y, which may explain Z"
# is KEPT (may modifies 'explain'), while "X may activate Y" and "X does not activate Y" are REJECTED.
#
# Relation-verb stems span the Spine predicates (produce/convert/activate/bind/inhibit/associate/...).
_RELATION_VERB = (
    r"activat\w*|bind\w*|produc\w*|secret\w*|synthesi[sz]\w*|generat\w*|convert\w*|"
    r"metaboli[sz]\w*|transform\w*|catalyz\w*|encod\w*|inhibit\w*|suppress\w*|block\w*|"
    r"stimulat\w*|induc\w*|agoni[sz]\w*|antagoni[sz]\w*|mediat\w*|trigger\w*|modulat\w*|"
    r"signal\w*|regulat\w*|upregulat\w*|downregulat\w*|associat\w*|correlat\w*|"
    r"promot\w*|enhanc\w*|attenuat\w*|amelior\w*|increas\w*|decreas\w*|reduc\w*|elevat\w*|"
    r"degrad\w*|deconjugat\w*|hydroly\w*|transport\w*"
)
# Negation markers that DENY a relation. "not" excludes the assertive idioms "not only"/"not just".
# The aux branch uses \s* so it catches both "does not" and the contraction "doesn't".
_NOT_IDIOM = r"(?!\s+(?:only|just|merely))"  # exclude the ASSERTIVE "not only / not just" idioms
_NEGATION = (
    r"\b(?:do(?:es)?|did|was|were|is|are|has|have|had|could|would|will|can|should)\s*n[o'’]?t\b" + _NOT_IDIOM + r"|"
    r"\bnot\b" + _NOT_IDIOM + r"|\bno\b(?=\s)|\bneither\b|\bnor\b|\bnone\b|\bnever\b|"
    r"\bwithout\b|\bfail(?:s|ed|ure)?\s+to\b|\bunable\s+to\b|\babsence\s+of\b|"
    r"\black(?:s|ed|ing)?\s+of\b|\bcannot\b"
)
# Epistemic hedge modals — the relation is HYPOTHESIZED, not asserted.
_HEDGE_MODAL = (
    r"\bmay\b|\bmight\b|\bcould\b|\bpossibl[ey]\b|\bpotential(?:ly)?\b|\bperhaps\b|"
    r"\bappears?\s+to\b|\bseem(?:s|ed)?\s+to\b|\bsuggest(?:s|ed|ing|ive)?\b|\bputative(?:ly)?\b|"
    r"\bspeculat\w*|\bhypothesi[sz]e[ds]?\b|\bpresumably\b|\bprobabl[ey]\b|\blikely\b|"
    r"\bmaybe\b|\bconceivabl[ey]\b"
)
# Marker within a small window (<=3 intervening words) before a relation verb -> it qualifies it.
# The gap is WHITESPACE-only (\s+), so the window cannot jump across a clause boundary (; : . ,):
# "There were no adverse events; butyrate activates FFAR2" keeps the edge ('no' modifies a different
# clause), while "does not activate" / "may activate" are rejected.
_NEG_PROX_RE = re.compile(
    r"(?:" + _NEGATION + r")(?:\s+\w+){0,3}?\s+(?:" + _RELATION_VERB + r")", re.IGNORECASE)
_HEDGE_PROX_RE = re.compile(
    r"(?:" + _HEDGE_MODAL + r")(?:\s+\w+){0,3}?\s+(?:" + _RELATION_VERB + r")", re.IGNORECASE)


def negation_reason(sentence: Optional[str]) -> Optional[str]:
    """HARD-REJECT signal: return ``"negation:<match>"`` if the cited sentence DENIES the relation
    (scoped to a relation verb), else ``None``. A denied relation ("does not activate") is a false
    positive — accepting it inflates Type-I error (Chirumbolo critique #2). Pilot-counted on the
    120-gold: fires on 0/92 TRUE edges (recall-safe BY CONSTRUCTION) -> the caller drops on this."""
    if not sentence:
        return None
    m = _NEG_PROX_RE.search(sentence)
    return f"negation:{m.group(0).strip().lower()[:48]}" if m else None


def hedge_reason(sentence: Optional[str]) -> Optional[str]:
    """UNCERTAINTY signal (NOT a hard drop): return ``"hedge:<match>"`` if the relation is merely
    HYPOTHESIZED ("may activate", "could mediate"), else ``None``. The gold shows ~6.5% of TRUE
    edges are hedged-but-real ("tyramine could effectively activate PPAR-γ"), so dropping on a hedge
    would cost real recall. Instead the caller DOWNGRADES the edge's Evidence Strength to a
    'hypothesis' tier — which is exactly the critique's recommended 'probabilistic modeling of
    relation uncertainty', and the MINERVA stance that such predictions are hypothesis-generating."""
    if not sentence:
        return None
    m = _HEDGE_PROX_RE.search(sentence)
    return f"hedge:{m.group(0).strip().lower()[:48]}" if m else None


def negation_hedge_reason(sentence: Optional[str]) -> Optional[str]:
    """Combined audit helper: negation (hard) takes precedence over hedge (soft). For logging /
    analysis; the pipeline calls negation_reason (drop) and hedge_reason (tier) separately."""
    return negation_reason(sentence) or hedge_reason(sentence)


# === METABOLITE -> outcome sentence-context gate ====================================
# The served Metabolite->Outcome lane audit (108/296 distinct edges hand-read) measured ~15% reject
# with grounding error ~0 (100% CHEBI/MONDO), concentrated in THREE deterministically-detectable
# sentence-context classes. This gate rejects exactly those, SCOPED to the Metabolite->Outcome lane,
# each cue RECALL-FENCED to fire on zero true edges (same contract as every cue above):
#
#   * INDUCTION-MODEL context-source — the metabolite surface is the EXOGENOUS disease-induction
#     irritant, not a gut-microbial product ("acetic acid-induced colitis", "acetic acid enema").
#     This is why 'acetic acid' (= microbial acetate, ONE shared CHEBI node) carries both protective
#     and irritant edges: the fix is a SENTENCE gate, never node denial (denying the node kills legit
#     acetate). RECALL FENCE: the metabolite must be the token IMMEDIATELY before "-induced" AND the
#     induced object a DISEASE/INJURY term -> a different-inducer model where the metabolite is the
#     protective actor ("high-sugar-induced colitis ... acetate attenuated") KEEPS, and a metabolite-
#     induced MOLECULAR MECHANISM ("acetate-induced hyperO-GlcNAcylation") KEEPS.
#   * KEGG-PATHWAY-NAME surface — "butanoate/propanoate metabolism" is the KEGG PATHWAY name matched
#     as the metabolite. Fires only on the "<surface> metabolism" phrase; the free metabolite
#     ("butanoate activates FFAR2") KEEPS, and the real metabolite name ("butyrate metabolism") is
#     deliberately NOT gated (under-drop over recall loss).
#   * EXCLUDED-ACTOR — "... but NOT <metabolite> ..." explicitly excludes the edge's metabolite as the
#     actor. Verb-negation ("X did not reduce Y") is covered by negation_reason, which this gate also
#     runs (reused, not duplicated).

# Classic chemical-irritant disease/injury model objects (the object of "<met>-induced ..."). Kept
# tight to what the audit + standard chemical-colitis/writhing models use; broader phenotypes
# (arthritis/asthma/sepsis) are EXCLUDED to avoid firing on genuine metabolite->outcome findings.
_DISEASE_MODEL_TOKEN = (
    r"colitis|ulcerative\s+colitis|ileitis|enteritis|inflammation|injury|damage|"
    r"lesions?|edema|oedema|ulcers?|nociception|hyperalgesia"
)
# Acid<->salt conjugate: an edge surfaced as the salt still matches the acid-form irritant phrase.
_ACID_SALT: dict = {
    "acetate": "acetic acid", "acetic acid": "acetate",
    "butyrate": "butyric acid", "butyric acid": "butyrate", "butanoate": "butanoic acid",
    "propionate": "propionic acid", "propionic acid": "propionate", "propanoate": "propanoic acid",
}
# KEGG uses these anion names for the SCFA metabolic-PATHWAY maps ("Butanoate metabolism"). The free
# metabolite is normally called butyrate/propionate, so the pathway-name confusion is bounded to these.
_KEGG_PATHWAY_METABOLITE_SURFACES: frozenset = frozenset({"butanoate", "propanoate"})
# The induction-model gate is POSITIVE-SYSTEM scoped to the SCFAs — the ONLY metabolites in this graph
# used as an exogenous chemical-colitis reagent (acetic acid is the classic acetic-acid enema model).
# This scope is LOAD-BEARING for recall: a non-SCFA metabolite delivered by enema is legitimate (gold
# row `hydrocortisone enema -> CMV colitis` is TRUE — a steroid-enema clinical association, NOT an
# induction model), so a blanket "<any metabolite> enema/-induced" gate would drop it. A new
# chemical-irritant metabolite is a CONSCIOUS addition here, never a default-allow.
_INDUCTION_CAPABLE_METABOLITES: frozenset = frozenset({
    "acetic acid", "acetate", "acetic", "propionic acid", "propionate", "propionic",
    "butyric acid", "butyrate", "butyric", "butanoate", "propanoate",
})


def _metabolite_variants(src_name: str) -> str:
    """Regex alternation of the metabolite surface + its acid/salt conjugate (both escaped)."""
    surf = src_name.strip().lower()
    variants = {re.escape(surf)}
    if surf in _ACID_SALT:
        variants.add(re.escape(_ACID_SALT[surf]))
    return r"(?:" + "|".join(sorted(variants)) + r")"


def induction_model_reason(src_name, sentence) -> Optional[str]:
    """Metabolite->Outcome only (caller-scoped): return ``"induction_model:<...>"`` if the cited
    sentence uses the metabolite as the EXOGENOUS disease-induction irritant ("<met>-induced
    <disease>", "<met> enema", "<met>-induced writhing"), else ``None``. Scoped to the SCFA irritant
    set (``_INDUCTION_CAPABLE_METABOLITES``) so a non-SCFA metabolite delivered by enema is never
    dropped (the TRUE `hydrocortisone enema -> CMV colitis` clinical association). RECALL FENCE (see
    the module note): the metabolite must be immediately before "-induced" AND the induced object a
    disease/injury term, so a DIFFERENT-inducer model where the metabolite is the protective actor
    ("acetate attenuated high-sugar-induced colitis") and a metabolite-induced MOLECULAR MECHANISM
    ("acetate-induced hyperO-GlcNAcylation") both return ``None`` (keep)."""
    if not sentence or not src_name:
        return None
    if src_name.strip().lower() not in _INDUCTION_CAPABLE_METABOLITES:
        return None
    met = _metabolite_variants(src_name)
    # <met>[-\s]induced  <=2 filler words  <disease/injury token>
    if re.search(met + r"[\s\-]+induced\s+(?:\w+\s+){0,2}?(?:" + _DISEASE_MODEL_TOKEN + r")",
                 sentence, re.IGNORECASE):
        return f"induction_model:{src_name.strip().lower()}-induced"
    if re.search(met + r"\s+(?:enema|instillation)", sentence, re.IGNORECASE):
        return f"induction_model:{src_name.strip().lower()}-enema"
    if re.search(met + r"[\s\-]+induced\s+writhing", sentence, re.IGNORECASE):
        return f"induction_model:{src_name.strip().lower()}-writhing"
    return None


def pathway_name_metabolite_reason(src_name, sentence) -> Optional[str]:
    """Metabolite->Outcome only: return ``"pathway_name:<...>"`` if the metabolite surface is a KEGG
    PATHWAY name ("butanoate/propanoate metabolism"), not the free metabolite -- else ``None``. Fires
    ONLY on the "<surface> metabolism" phrase; "butanoate activates FFAR2" (free metabolite) keeps."""
    if not sentence or not src_name:
        return None
    s = src_name.strip().lower()
    if s in _KEGG_PATHWAY_METABOLITE_SURFACES and re.search(re.escape(s) + r"\s+metabolism",
                                                            sentence, re.IGNORECASE):
        return f"pathway_name:{s} metabolism"
    return None


def excluded_actor_reason(src_name, sentence) -> Optional[str]:
    """Metabolite->Outcome only: return ``"excluded_actor:<...>"`` if the cited sentence EXPLICITLY
    EXCLUDES the edge's metabolite as the actor ("... but not <met> ..."), else ``None``. Narrow
    subject-exclusion negation; verb-negation ("did not reduce") is handled by negation_reason."""
    if not sentence or not src_name:
        return None
    met = _metabolite_variants(src_name)
    if re.search(r"\bbut\s+not\b(?:\s+\w+){0,3}?\s+" + met + r"\b", sentence, re.IGNORECASE):
        return f"excluded_actor:but-not-{src_name.strip().lower()}"
    return None


def metabolite_outcome_context_reason(src_name, src_class, dst_name, dst_class,
                                      sentence) -> Optional[str]:
    """Stage-A sentence-context gate for the Metabolite->Outcome lane: return a DROP reason if the
    cited sentence shows the metabolite is NOT a gut-microbial actor for the outcome -- an exogenous
    disease-induction irritant, a KEGG pathway-name surface, an explicitly-excluded actor, or a
    negated relation -- else ``None`` (keep). Returns ``None`` for EVERY other lane (scoped). The
    metabolite NODE is never denied (acetate/acetic acid share one CHEBI id and carry legitimate
    edges); only the SENTENCE context that mis-attributes THIS edge is rejected. Recall-fenced: on the
    530-row RE gold it fires on 0 of the 305 TRUE edges (measured)."""
    sc = src_class.value if hasattr(src_class, "value") else str(src_class or "")
    dc = dst_class.value if hasattr(dst_class, "value") else str(dst_class or "")
    if sc != NodeClass.METABOLITE.value or dc != NodeClass.OUTCOME.value:
        return None
    return (induction_model_reason(src_name, sentence)
            or pathway_name_metabolite_reason(src_name, sentence)
            or excluded_actor_reason(src_name, sentence)
            or negation_reason(sentence))

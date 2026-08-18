from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from src.text_norm import collapse_ws

SURROUNDING_STRIP_CHARS = "\"'`[]{}()"

GENERIC_MICROBE_TERMS = {
    "bacteria",
    "bacterias",
    "bacterial",
    "bacterial abundance",
    "bacterial communities",
    "bacterial community",
    "bacterial density",
    "bacterial load",
    "bacterial presence",
    "bacterial species",
    "microbe",
    "microbes",
    "microbial",
    "microbial abundance",
    "microbial communities",
    "microbial community",
    "microbial density",
    "microbial load",
    "microbial presence",
    "microbiome",
    "microbiota",
    "organism",
    "organisms",
    "probiotic",
    "probiotics",
}

GENERIC_DISEASE_TERMS = {
    "disease",
    "diseases",
}

# Bare generic metabolite terms the open-vocab proposer can emit and the grounding gate
# admits (ChEBI grounds "metabolite" -> CHEBI:25212). Audit FPs: #80 "E.coli PRODUCES
# Metabolites", #121 "Lactobacillus PRODUCES Polyol". Exact-match on the WHOLE normalized
# span only, so qualified forms ("secondary bile acid", "short-chain fatty acids") are kept.
GENERIC_METABOLITE_TERMS = {
    "metabolite", "metabolites",
    "metabolic product", "metabolic products",
    "metabolite product", "metabolite products",
    "compound", "compounds",
    "molecule", "molecules",
    "small molecule", "small molecules",
    "polyol", "polyols",
    "lipid", "lipids",
    "acid", "acids",
    "substrate", "substrates",
    "product", "products",
    "byproduct", "byproducts",
    "by-product", "by-products",
}

# Bare ambiguous abbreviations that, standing alone, are far more often a substrate/assay
# label than a specific named metabolite. Audit FP #64: "B. longum PRODUCES LAC" (LAC was
# the substrate). Conservative explicit list — NOT a length rule (that would drop ATP/etc.).
AMBIGUOUS_METABOLITE_ABBREVS = {"lac"}

# Bare generic receptor terms carrying no specific identity. Real receptor names (FFAR2,
# TLR4, AhR, "free fatty acid receptor 2") are not in this set and pass.
GENERIC_RECEPTOR_TERMS = {
    "receptor", "receptors",
    "the receptor", "the receptors",
    "host receptor", "host receptors",
    "cell receptor", "cell receptors",
    "cell surface receptor", "cell surface receptors",
    "surface receptor", "surface receptors",
    "membrane receptor", "membrane receptors",
    "nuclear receptor", "nuclear receptors",
    "receptor protein", "receptor proteins",
}

# (EDA-driven, 2026-06-21): common-English / short tokens that COLLIDE with a real receptor
# gene symbol but are overwhelmingly the ordinary word in text — the pipeline EDA found these
# dominating the Met->Receptor lane (kit 245 = "ELISA kit" vs KIT/CD117; sex 89; minor 42; bar 36;
# rank 35 = statistical-rank vs RANK/TNFRSF11A). Dropping the BARE token trades a little recall on the
# true receptor (still caught via "c-kit", "KIT receptor", "RANKL", "RANK receptor") for a large
# precision gain. EXACT whole-span — only the bare ambiguous token is rejected.
RECEPTOR_COLLISION_TERMS = {
    "kit", "rank", "sex", "bar", "minor",
}

# (gold-driven): cross-class GENERIC / garbage surfaces — a token that is not a spine entity in
# ANY class, or a generic mis-typed into the wrong class that the per-class lists miss. object_hygiene_ok
# checks this for EVERY node class (including Microbe + Drug, which had NO object-side gate on the Stage-A
# path), so a generic mis-typed into the wrong class is still rejected. Whole-span exact match only
# (normalized, lowercased), so qualified forms ("membrane protein X", "16S rRNA gene of …") are unaffected
# — only the bare token is dropped. Sources (120-gold): 'protein'/'pathway'/'rrna' typed as Metabolite,
# 'nuclear receptors' typed as Pathway, 'dik' (Dik et al. citation), 'sin' (Sin A fragment), 'luminal'
# (bound adjective "luminal antigens"), bare 'strain'/'bacterium'.
UNIVERSAL_GENERIC_SURFACES = {
    "protein", "proteins", "peptide", "peptides", "polypeptide", "polypeptides",
    "pathway", "pathways", "gene", "genes", "receptor", "receptors",
    "nuclear receptor", "nuclear receptors", "enzyme", "enzymes",
    "rna", "dna", "rrna", "mrna", "trna", "ncrna", "mirna", "sirna", "rdna",
    "cell", "cells", "antigen", "antigens",
    "strain", "strains", "strain by", "bacterium",
    "dik", "sin", "luminal",
}

# Bare generic Pathway / GO action-process words with NO standalone biological identity — a
# "Receptor -> signaling" edge is meaningless. G4 (operator-curated, positive-system
# enumeration): DROP only these exact bare words; a compound carrying a specific modifier
# ("JAK-STAT signaling pathway", "GLP-1 secretion", "gene expression", "immune response")
# exact-mismatches this set and is KEPT (recall safeguard — only the standalone token is rejected).
# Deliberately EXCLUDED (kept as nodes — they are specific physiological endpoints, not empty
# action words): inflammation, oxidative stress, apoptosis, autophagy, differentiation,
# proliferation, metabolism, homeostasis.
GENERIC_PATHWAY_TERMS = {
    "signaling", "signalling", "binding", "secretion", "transport", "localization", "activation",
    "expression", "interaction", "pathway", "process", "response",
    # (EDA-driven, 2026-06-21): additional bare generics that dominated the Rec->Path lane
    # in the pipeline EDA (synthesis 78 / growth 56 / membrane 41 / "signalling" British spelling).
    # Still EXACT whole-span, so compounds ("protein synthesis", "growth factor signaling",
    # "membrane transport") are KEPT. Operator keep-list UNCHANGED: metabolism / homeostasis /
    # apoptosis / inflammation / "gene expression" remain valid endpoint/compound nodes.
    "synthesis", "growth", "membrane", "production", "release", "regulation", "formation",
    "function", "functions", "uptake",
}

# Units / mass-spec noise the proposer sometimes tags as a metabolite. Restricted to
# UNAMBIGUOUS compound units (slash/percent/m-z/pH/molar) — bare single-letter units are
# excluded because they collide with metabolite abbreviations (e.g. "DA" = dopamine).
_METABOLITE_UNIT_RE = re.compile(
    r"^\s*\d*\.?\d*\s*(?:%|m/z|ph|mg/ml|mg/dl|mg/l|g/l|ug/ml|"
    r"mmol/l|mol/l|nmol/l|umol/l|mmol|umol|nmol|pmol)\s*$",
    re.IGNORECASE,
)

MICROBE_TRAILING_CONTEXT_TOKENS = {
    "abundance",
    "abundances",
    "bearing",
    "class",
    "classes",
    "count",
    "counts",
    "density",
    "families",
    "family",
    "genus",
    "genera",
    "level",
    "levels",
    "load",
    "loads",
    "phylum",
    "phyla",
    "presence",
    "taxa",
    "taxon",
}

DISEASE_TRAILING_CONTEXT_TOKENS = {
    "analysis",
    "case",
    "cases",
    "cohort",
    "cohorts",
    "control",
    "controls",
    "group",
    "groups",
    "marker",
    "markers",
    "model",
    "models",
    "patient",
    "patients",
    "risk",
    "risks",
    "score",
    "scores",
    "study",
    "studies",
    "subject",
    "subjects",
}

TRAILING_STOP_TOKENS = {
    "a",
    "an",
    "the",
    "this",
    "these",
    "those",
    "in",
    "of",
    "among",
    "within",
    "during",
    "across",
}

SUBJECT_TRAILING_FRAGMENT_TOKENS = {
    "and",
    "or",
    "but",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "with",
    "as",
}

DISEASE_RELATION_LANGUAGE_TOKENS = {
    "associated",
    "association",
    "abundant",
    "ameliorate",
    "ameliorates",
    "anti-inflammatory",
    "appears",
    "cause",
    "causes",
    "contribute",
    "contributes",
    "correlated",
    "correlation",
    "decrease",
    "decreased",
    "elevated",
    "enhance",
    "enhanced",
    "enhances",
    "higher",
    "improved",
    "improvement",
    "increase",
    "increased",
    "increases",
    "induce",
    "induces",
    "link",
    "linked",
    "lower",
    "predictive",
    "prevent",
    "prevents",
    "prognostic",
    "promote",
    "promotes",
    "pro-inflammatory",
    "reduce",
    "reduced",
    "reduction",
    "reduces",
    "related",
    "relationship",
    "relationships",
    "worsened",
    "worsening",
}

DISEASE_CONTEXT_TOKENS = DISEASE_TRAILING_CONTEXT_TOKENS | {
    "abundance",
    "density",
    "feature",
    "features",
    "indicator",
    "indicators",
    "level",
    "levels",
    "manifestation",
    "manifestations",
    "presence",
    "signature",
    "signatures",
}

CLAUSE_PRONOUN_TOKENS = {
    "current",
    "our",
    "their",
    "this",
    "these",
    "those",
}

CLAUSE_VERB_TOKENS = SUBJECT_TRAILING_FRAGMENT_TOKENS | {
    "has",
    "have",
    "had",
    "more",
    "less",
}

LEADING_DISEASE_CONTEXT_TOKENS = {
    "and",
    "among",
    "during",
    "for",
    "in",
    "of",
    "or",
    "within",
    "with",
}

LEADING_DISEASE_PREFIX_PATTERNS = (
    re.compile(
        r"^(?:in|among|within)\s+"
        r"(?:adult|adults|child|children|individual|individuals|patient|patients|people|"
        r"participant|participants|subject|subjects|women|men)\s+with\s+"
    ),
    re.compile(r"^one of the (?:main )?manifestations of\s+"),
    re.compile(r"^(?:main )?manifestations of\s+"),
    re.compile(
        r"^of\s+.+?\b(?:in|among|within)\s+"
        r"(?:adult|adults|child|children|individual|individuals|patient|patients|people|"
        r"participant|participants|subject|subjects|women|men)\s+with\s+"
    ),
)

SUBJECT_PRODUCT_SUFFIXES = {
    "probiotic",
    "probiotics",
    "supplement",
    "supplements",
    "preparation",
    "preparations",
    "capsule",
    "capsules",
    "formulation",
    "formulations",
}

_FINDING_IN_DISEASE_RE = re.compile(
    r"^(.+?)\s+in\s+((?:cirrhosis|obesity|diabetes|cancer|fibrosis|hepatitis|"
    r"colitis|crohn|asthma|copd|nafld|mafld|nash|ckd|hiv infection|"
    r"chronic kidney disease|inflammatory bowel disease|colorectal cancer|"
    r"liver disease|heart failure|cardiovascular disease|metabolic syndrome|"
    r"rheumatoid arthritis|celiac disease|type 2 diabetes|"
    r"chronic liver disease|nonalcoholic fatty liver disease).*)$"
)


@dataclass(frozen=True)
class CleanedSpan:
    text: str
    canonical: str


# Enzyme-name word stems. A metabolite/drug span is an ENZYME mention (not a standalone entity)
# when it (a) IS itself such a word ('esterase') or (b) is the substrate-name PREFIX immediately
# followed by one ('salicylate' in 'salicylate hydroxylase', 'ginsenoside rb1' in 'ginsenoside
# rb1 beta-glucosidase', 'nitrate' in 'nitrate reductase').
_ENZYME_WORDS = (
    r"glucosidase|glucuronidase|galactosidase|glucosaminidase|hydrolase|hydroxylase|"
    r"reductase|dehydrogenase|dehydroxylase|dehydratase|hydratase|transferase|sulfotransferase|"
    r"methyltransferase|acetyltransferase|decarboxylase|carboxylase|oxidase|oxygenase|"
    r"monooxygenase|dioxygenase|synthase|synthetase|lyase|sulfatase|esterase|deaminase|"
    r"aminotransferase|isomerase|epimerase|racemase|kinase|phosphatase|phosphorylase|"
    r"peptidase|protease|deacetylase|demethylase|reductoisomerase|"
    # 2026-07-19: nine heads the 8.63% fragment screen found missing, plus two the gold set named
    # (acylase <- 'benzylpenicillin acylase' SBRE0043; lactamase <- 'AmpC beta-lactamases'
    # SBRE0256). Each is a standard substrate-prefixed enzyme name ('glutathione peroxidase',
    # 'superoxide dismutase'), so form (b) must fire on them exactly as it does on 'nitrate
    # reductase'. Form (a) already caught them as COMPOUND spans (the END regex has no leading
    # \b), which is why the gap showed up only on the substrate-prefix side.
    r"peroxidase|dismutase|catalase|amylase|lipase|permease|nuclease|polymerase|arylamidase|"
    r"acylase|lactamase|ligase"
)
# An enzyme name routinely inserts material between the substrate name and the head: a chemical
# LOCANT ('glucose-6-phosphatase', 'glyceraldehyde-3-phosphate dehydrogenase'), a qualifier noun
# ('...-8-phosphate synthase'), or one generic noun ('mitogen-activated protein kinase'). Strict
# adjacency missed all of these — gold rows sbre0138, sbre0308, sbre0457, sbre0306.
#
# RECALL FENCE (why this cannot run away): the infix NEVER fires on its own — an enzyme head must
# still terminate the phrase. So 'glucose-6-phosphate was elevated' keeps `glucose` as a standalone
# metabolite, because 'was elevated' is not a head. The qualifier vocabulary is deliberately a
# closed list rather than 'any hyphenated token', which would have swallowed real metabolite names.
_ENZYME_INFIX = (
    r"(?:[-\s]\d+)?"                                                    # locant: -3-, -6-, -8-
    r"(?:[-\s](?:phosphate|bisphosphate|diphosphate|sulfate|coa|protein))*"
)
# (b) the FOLLOWING text starts with an enzyme word (span is the substrate-name prefix).
# The trailing ``s?`` mirrors _ENZYME_WORD_END_RE: without it a PLURAL enzyme head ('NADPH
# oxidases') defeated the gate while its singular ('NADPH oxidase') fired — the \b landed
# between 'oxidase' and the 's' and failed. A following comma still protects a list mention
# ('butyrate, lipase, and amylase' does not fire), so the gate stays position-specific.
_ENZYME_SUFFIX_RE = re.compile(
    _ENZYME_INFIX +
    r"[\s-]*(?:beta[\s-]?|alpha[\s-]?)?(?:" + _ENZYME_WORDS + r")s?\b", re.IGNORECASE)
# (a) the span ITSELF ends with an enzyme word -> mis-typed enzyme. No leading \b: the stem must
# match at the END of the surface ($), but may be preceded by other letters so COMPOUND enzyme
# names are caught too ('carboxylesterase', 'acetylcholinesterase', 'beta-glucosidase'). Safe —
# no metabolite/drug surface ends in one of these enzyme stems.
_ENZYME_WORD_END_RE = re.compile(r"(?:" + _ENZYME_WORDS + r")s?$", re.IGNORECASE)


def is_enzyme_name_substring(sentence: str, start: int, end: int) -> bool:
    """True when the span at ``sentence[start:end]`` is an ENZYME mention, not a standalone
    metabolite/drug — so extracting it produces a false ``(Microbe)-[CONVERTS|METABOLIZES|
    INACTIVATES]->(X)`` edge. Two forms:
      (a) the span IS itself an enzyme name (ends in an enzyme word): 'esterase',
          'ginsenoside rb1 beta-glucosidase'; or
      (b) the span is the substrate-name PREFIX immediately followed by an enzyme word:
          'salicylate' in 'salicylate hydroxylase', 'nitrate' in 'nitrate reductase'.

    Root cause of the bifidobacterium->ginsenoside rb1 / bradyrhizobium->salicylate /
    epsilon-proteobacteria->nitrate leaks. Position-specific for case (b): only the instance fused
    to the enzyme suffix is flagged; a standalone mention elsewhere in the sentence is unaffected
    (the caller passes each span's own offset). Returns False on out-of-range offsets (no-op)."""
    if not sentence or start < 0 or end > len(sentence) or start >= end:
        return False
    if _ENZYME_WORD_END_RE.search(sentence[start:end]):       # (a) the span is itself an enzyme
        return True
    return bool(_ENZYME_SUFFIX_RE.match(sentence[end:]))       # (b) substrate-name prefix


# --- non-prose identifier containment ----------------------------------------------
# A grounded span inside a URL or an accession/catalog code is never a real entity mention
# (`sph`/`edu` carved out of 'http://huttenhower.sph.harvard.edu/galaxy'; `gca` out of the assembly
# accession 'GCA-900066575').
#
# Scope is deliberately narrow. The general form of this rule — "reject a span that is a strict
# substring of a longer phrase in the same sentence" — was REFUTED by measurement on 2026-07-20:
# 188 of the 305 gold TRUE endpoints ALSO sit inside a larger compound token, spanning the SAME
# coverage ratios as the true fragments (`lps` in 'LPS-CD14-TLR4-MD2' covers 0.18, LOWER than `pro`
# in 'pro-inflammatory' at 0.19). No geometric threshold separates 'TLR4-mediated' (a real mention
# plus a participial modifier) from 'pro-inflammatory' (a morpheme in an English compound). That
# discrimination is semantic and belongs to the LLM tier, per the project's filtering posture.
# What IS context-free certain is the non-prose case, and only that is encoded here.
_URL_CONTEXT_RE = re.compile(
    r"https?://|ftp://|www\.|\S+@\S+\.\w|doi\.org|\.(?:com|org|edu|gov|net|io)\b", re.IGNORECASE)
# Accession/catalog shape: >=2 letters then >=4 consecutive digits. The 4-digit floor is the recall
# fence — it clears every gene/receptor code in the gold set (il-6, cd14, gpr41, stat3, tlr4) while
# still catching GCA-900066575. Short codes like 'E101-102' are MISSED by design; a looser pattern
# would start deleting receptors.
_ACCESSION_RE = re.compile(r"^[A-Za-z]{2,6}[-_]?\d{4,}$")


def _enclosing_token(sentence: str, start: int, end: int) -> str:
    """The maximal run of non-whitespace characters containing ``sentence[start:end]``."""
    a = start
    while a > 0 and not sentence[a - 1].isspace():
        a -= 1
    b = end
    while b < len(sentence) and not sentence[b].isspace():
        b += 1
    return sentence[a:b]


def is_nonprose_identifier_substring(sentence: str, start: int, end: int) -> bool:
    """True when the span at ``sentence[start:end]`` sits INSIDE a URL or an accession/catalog code,
    so it is a character coincidence rather than an entity mention. Position-specific: a standalone
    mention of the same surface elsewhere in the sentence is unaffected. Returns False on
    out-of-range offsets (no-op), matching ``is_enzyme_name_substring``."""
    if not sentence or start < 0 or end > len(sentence) or start >= end:
        return False
    token = _enclosing_token(sentence, start, end)
    if len(token) <= (end - start):
        return False                      # the span IS the whole token — nothing encloses it
    if _URL_CONTEXT_RE.search(token):
        return True
    return bool(_ACCESSION_RE.match(token.strip("()[]{}.,;:")))


def normalize_span_text(text: Any) -> str:
    cleaned = collapse_ws(text)
    cleaned = cleaned.strip(SURROUNDING_STRIP_CHARS)
    cleaned = cleaned.strip(" ,;:.")
    return collapse_ws(cleaned)


def _strip_trailing_tokens(tokens: list[str], removable: set[str]) -> list[str]:
    trimmed = list(tokens)
    while trimmed and trimmed[-1] in removable:
        trimmed.pop()
    return trimmed


def _strip_leading_tokens(tokens: list[str], removable: set[str]) -> list[str]:
    trimmed = list(tokens)
    while len(trimmed) > 1 and trimmed[0] in removable:
        trimmed.pop(0)
    return trimmed


def _trim_disease_prefixes(text: str) -> str:
    trimmed = text
    for pattern in LEADING_DISEASE_PREFIX_PATTERNS:
        trimmed = pattern.sub("", trimmed)
    return trimmed.strip()


def _is_generic_microbe_term(text: str) -> bool:
    if text in GENERIC_MICROBE_TERMS:
        return True

    tokens = text.split()
    if not tokens:
        return True
    if tokens[0] in {"bacterial", "microbial"}:
        return True
    # Extend length guard from 3 to 5 to catch e.g. "certain gram-negative bacteria"
    if len(tokens) <= 5 and tokens[-1] in {"bacteria", "bacterial", "microbes", "microbiome", "microbiota"}:
        return True
    # Catch hyphenated compounds like "bacteria-derived"
    hyphen_tokens = re.split(r"[-\s]", text)
    if hyphen_tokens[0] in {"bacteria", "bacterial", "microbial"}:
        return True
    return False


def clean_subject_span(text: Any, *, subject_node_type: str = "Microbe") -> tuple[CleanedSpan | None, str | None]:
    normalized = normalize_span_text(text)
    if not normalized:
        return None, "missing_subject_node"

    canonical = normalized.lower()
    if subject_node_type == "Microbe":
        tokens = canonical.split()
        tokens = _strip_trailing_tokens(
            tokens,
            MICROBE_TRAILING_CONTEXT_TOKENS | TRAILING_STOP_TOKENS | SUBJECT_TRAILING_FRAGMENT_TOKENS,
        )
        # Strip trailing pure-digit tokens e.g. "ruminococcus 2" -> "ruminococcus"
        while tokens and re.fullmatch(r"\d+", tokens[-1]):
            tokens.pop()
        canonical = " ".join(tokens).strip()

    if not canonical:
        return None, "missing_subject_node"
    if "##" in canonical:
        return None, "subject_wordpiece_fragment"

    if subject_node_type == "Microbe":
        # Normalize "<genus>-containing <product>" -> "<genus>"
        m = re.match(r"^(\w+)-containing\s+(.+)$", canonical)
        if m and m.group(2).strip() in SUBJECT_PRODUCT_SUFFIXES:
            canonical = m.group(1)

    if subject_node_type == "Microbe" and _is_generic_microbe_term(canonical):
        return None, "generic_microbe_term"

    return CleanedSpan(text=canonical, canonical=canonical), None


def clean_metabolite_span(text: Any) -> tuple[CleanedSpan | None, str | None]:
    """Object-side hygiene for Metabolite spans. Drops bare generic terms ("Metabolites",
    "compound", "Polyol"), units/MS-noise ("mg/ml", "pH", "m/z"), and bare ambiguous
    abbreviations ("LAC"). Conservative — rejects ONLY the bare generic; qualified forms
    ("secondary bile acid", "short-chain fatty acids") are kept (recall safeguard). Mirrors
    clean_subject_span; used to gate open-vocab proposals the grounding gate would admit."""
    normalized = normalize_span_text(text)
    if not normalized:
        return None, "missing_metabolite"
    if "##" in normalized:
        return None, "metabolite_wordpiece_fragment"
    canonical = normalized.lower()
    if _METABOLITE_UNIT_RE.match(canonical):
        return None, "metabolite_unit_noise"
    if canonical in GENERIC_METABOLITE_TERMS:
        return None, "generic_metabolite_term"
    if canonical in AMBIGUOUS_METABOLITE_ABBREVS:
        return None, "ambiguous_metabolite_abbrev"
    return CleanedSpan(text=canonical, canonical=canonical), None


def clean_receptor_span(text: Any) -> tuple[CleanedSpan | None, str | None]:
    """Object-side hygiene for Receptor spans. Drops bare generic terms ("receptor",
    "host receptor", "nuclear receptor") that carry no specific identity. Conservative:
    real receptor names (ffar2, tlr4, ahR, "free fatty acid receptor 2") are not in the
    generic set and pass. Mirrors clean_subject_span; gates open-vocab proposals."""
    normalized = normalize_span_text(text)
    if not normalized:
        return None, "missing_receptor"
    if "##" in normalized:
        return None, "receptor_wordpiece_fragment"
    canonical = normalized.lower()
    if canonical in GENERIC_RECEPTOR_TERMS:
        return None, "generic_receptor_term"
    if canonical in RECEPTOR_COLLISION_TERMS:
        return None, "receptor_word_collision"
    return CleanedSpan(text=canonical, canonical=canonical), None


def clean_pathway_span(text: Any) -> tuple[CleanedSpan | None, str | None]:
    """Object-side hygiene for Pathway spans G4). Drops a bare generic GO action/process
    word ("signaling", "binding", "secretion", "activation", "expression", ...) that carries no
    standalone identity. Exact whole-span match, so a compound bearing a specific modifier
    ("JAK-STAT signaling pathway", "GLP-1 secretion", "gene expression") MISmatches the generic set
    and is kept. Endpoint phenotypes (inflammation/oxidative stress/apoptosis/autophagy/...) are
    deliberately NOT in GENERIC_PATHWAY_TERMS (operator curation), so they pass."""
    normalized = normalize_span_text(text)
    if not normalized:
        return None, "missing_pathway"
    if "##" in normalized:
        return None, "pathway_wordpiece_fragment"
    canonical = normalized.lower()
    if canonical in GENERIC_PATHWAY_TERMS:
        return None, "generic_pathway_term"
    return CleanedSpan(text=canonical, canonical=canonical), None


# Lane 3 NER type-map (2026-07-11 negative-space drop-audit): surfaces the dict-NER mis-TYPES as a
# Metabolite via a dirty ontology synonym — a host ANATOMICAL SITE ('oral cavity' -> CHEBI:16236
# ethanol) or a generic ORGANISM word ('fungus' -> CHEBI:17497 glycolic acid). Neither is ever a
# small-molecule metabolite; the real entity (the anatomical site is host anatomy, out of the metabolite
# lane; the organism's named binomial is matched separately as a Microbe) is preserved. Rejected ONLY
# for the METABOLITE class, so a Microbe/Host typing of the same surface is untouched. Bounded positive
# enumeration (operator rule shape). Recall-safe: no real metabolite surface is an anatomical site /
# bare organism word (tested vs butyrate + the Candida binomial in tests/test_ner_type_map_lane3.py).
_HOST_ANATOMICAL_SITE_SURFACES = frozenset({
    "oral cavity", "buccal cavity", "nasal cavity", "abdominal cavity", "peritoneal cavity",
    "gut lumen", "intestinal lumen", "colonic lumen", "luminal", "mucosa", "mucosal surface",
    "epithelium", "gut epithelium", "intestinal epithelium", "lamina propria", "brush border",
})
_GENERIC_ORGANISM_SURFACES = frozenset({
    "fungus", "fungi", "mould", "moulds", "mold", "molds", "protozoa", "protozoan", "helminth",
    "helminths", "archaeon", "microbe", "microbes", "microorganism", "microorganisms",
})
_NER_TYPE_MAP_NONMETABOLITE = _HOST_ANATOMICAL_SITE_SURFACES | _GENERIC_ORGANISM_SURFACES


def object_hygiene_ok(surface: Any, node_class) -> bool:
    """SINGLE SOURCE object-side span hygiene, shared by EVERY NER emit path: the open-vocab
    proposals in ``hybrid_ner`` AND the production dict-automaton path in
    ``run_stage_a_pairs._to_spine_spans``. A Metabolite/Receptor/Pathway span that is a bare generic
    ("metabolites", "molecules", "lipids", "receptor", "signaling", "binding", "secretion"), a
    unit/MS-noise token, a wordpiece fragment, or a bare ambiguous abbreviation ("LAC") is rejected
    even when it GROUNDS — ChEBI/UniProt/GO carry those generic ontology terms, so the grounding gate
    alone admits them (audit FPs #80 'PRODUCES Metabolites', #64 'PRODUCES LAC'). Other classes pass.

 G3: the dict path previously skipped this gate, so mirror generics (CHEBI:25212
    "metabolite", CHEBI:25367 "molecule", CHEBI:18059 "lipid") that survive ``is_usable_surface``
    reached the production graph as nodes. G4 added the Pathway branch (bare GO action words
    like "signaling"/"binding"/"secretion" were 37.6% of the Receptor->Pathway lane). Routing the dict
    path through this function closes both gaps. Returns True to KEEP, False to DROP.

    Lane 3: a host ANATOMICAL-SITE or generic ORGANISM surface mis-typed as a Metabolite
    (via a dirty ChEBI synonym: 'oral cavity'->ethanol, 'fungus'->glycolic acid) is dropped here."""
    from src.spine_ontology import NodeClass  # local import: avoid import-order coupling
    # cross-class guard: a generic/garbage surface mis-typed into the wrong class (or a
    # Microbe/Drug span, which have no per-class branch below) is rejected here for EVERY class.
    if normalize_span_text(surface).lower() in UNIVERSAL_GENERIC_SURFACES:
        return False
    if node_class is NodeClass.METABOLITE:
        if normalize_span_text(surface).lower() in _NER_TYPE_MAP_NONMETABOLITE:
            return False                            # Lane 3 NER type-map: anatomical-site/organism, never a metabolite
        return clean_metabolite_span(surface)[1] is None
    if node_class is NodeClass.RECEPTOR:
        return clean_receptor_span(surface)[1] is None
    if node_class is NodeClass.PATHWAY:
        return clean_pathway_span(surface)[1] is None
    return True


def clean_disease_span(text: Any) -> tuple[CleanedSpan | None, str | None]:
    normalized = normalize_span_text(text)
    if not normalized:
        return None, "missing_disease"

    canonical = _trim_disease_prefixes(normalized.lower())
    tokens = canonical.split()
    tokens = _strip_leading_tokens(tokens, LEADING_DISEASE_CONTEXT_TOKENS)
    tokens = _strip_trailing_tokens(tokens, DISEASE_TRAILING_CONTEXT_TOKENS)
    tokens = _strip_trailing_tokens(tokens, TRAILING_STOP_TOKENS)
    canonical = " ".join(tokens).strip()

    # Normalize "<measurement_finding> in <known_disease>" -> "<known_disease>"
    finding_match = _FINDING_IN_DISEASE_RE.match(canonical)
    if finding_match:
        canonical = finding_match.group(2).strip()
        tokens = canonical.split()

    if not canonical:
        return None, "missing_disease"
    if "##" in canonical:
        return None, "disease_wordpiece_fragment"
    if canonical in GENERIC_DISEASE_TERMS:
        return None, "generic_disease_term"

    tokens = canonical.split()
    token_set = set(tokens)
    if tokens and tokens[0] in LEADING_DISEASE_CONTEXT_TOKENS and len(tokens) > 2:
        return None, "disease_clause_like"
    if token_set & DISEASE_RELATION_LANGUAGE_TOKENS:
        return None, "disease_relation_language"
    if len(token_set) > 4 and token_set & CLAUSE_PRONOUN_TOKENS:
        return None, "disease_clause_like"
    if len(tokens) > 4 and token_set & CLAUSE_VERB_TOKENS:
        return None, "disease_clause_like"
    if len(tokens) > 5 and token_set & DISEASE_CONTEXT_TOKENS:
        return None, "disease_clause_like"
    if len(tokens) >= 8:
        return None, "disease_clause_like"

    return CleanedSpan(text=canonical, canonical=canonical), None


def clean_relation_pair(
    *,
    sentence: Any,
    subject_node_type: str,
    subject_node: Any,
    disease: Any,
    max_evidence_words: int | None = None,
    max_evidence_chars: int | None = None,
) -> tuple[CleanedSpan | None, CleanedSpan | None, str | None]:
    sentence_text = collapse_ws(sentence)
    if not sentence_text:
        return None, None, "missing_sentence"
    if max_evidence_words is not None and len(sentence_text.split()) >= max_evidence_words:
        return None, None, "evidence_too_long_words"
    if max_evidence_chars is not None and len(sentence_text) >= max_evidence_chars:
        return None, None, "evidence_too_long_chars"

    subject_span, subject_reason = clean_subject_span(subject_node, subject_node_type=subject_node_type)
    if subject_reason is not None:
        return None, None, subject_reason

    disease_span, disease_reason = clean_disease_span(disease)
    if disease_reason is not None:
        return None, None, disease_reason

    return subject_span, disease_span, None


__all__ = [
    "CleanedSpan",
    "GENERIC_DISEASE_TERMS",
    "GENERIC_METABOLITE_TERMS",
    "GENERIC_MICROBE_TERMS",
    "GENERIC_RECEPTOR_TERMS",
    "clean_disease_span",
    "clean_metabolite_span",
    "clean_receptor_span",
    "clean_relation_pair",
    "clean_subject_span",
    "normalize_span_text",
]

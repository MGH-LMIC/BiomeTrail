"""Dictionary-first NER over the grounding mirror.

The grounding mirror (`src.config.CANONICAL_MIRROR`, ~2.8M surfaces from ChEBI/HMDB/NCBITaxon/UniProt/GO/…)
is the authoritative vocabulary — far larger than the 270-word hand lexicon. This module compiles
those surfaces into an Aho-Corasick trie so Stage-A NER can do **instant exact match + grounding**
(a dict hit already carries its CURIE), and reserves the slow GLiNER model for the **gaps** (entities
the mirror doesn't know — "new concepts").

Two precision guards:
  1. BUILD-TIME screen (`is_usable_surface`): drop sub-3-char tokens, pure-number/punctuation,
     SMILES fragments, and common English words / ChEBI-noun collisions ("water", "acid", "gas").
  2. MATCH-TIME word boundaries: a surface only fires as a whole token ('iron' never inside
     'environment').

Span resolution (`resolve_spans`): longest-match FIRST (primary), dict-priority on ties.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from src.hyperparams_config import HP

# SMILES / formula operator chars that almost never appear in a prose entity mention — their
# presence marks a structure string, not a name.
_SMILES_CHARS = frozenset("=#[]<>")

# Common English function words + frequent common-noun collisions that ALSO exist as ChEBI/HMDB
# names (water, acid, gas, oil, salt, …). Matching these in prose is almost always a false positive.
STOPWORDS = frozenset({
    # function words
    "the", "and", "for", "are", "was", "were", "but", "not", "with", "this", "that", "these",
    "those", "from", "has", "had", "have", "its", "it's", "all", "any", "each", "per", "via",
    "due", "non", "pre", "post", "such", "than", "then", "they", "them", "their", "our", "out",
    "use", "used", "may", "can", "will", "one", "two", "three", "both", "more", "most", "less",
    "into", "onto", "over", "under", "between", "within", "without", "after", "before", "during",
    "also", "only", "very", "much", "many", "some", "few", "new", "old", "high", "low", "top",
    "end", "off", "yes", "no",
    # common-noun ChEBI/HMDB collisions
    "water", "acid", "acids", "base", "bases", "gas", "gases", "oil", "oils", "salt", "salts",
    "ice", "air", "ash", "tea", "red", "light", "heavy", "lead", "gold", "tin", "fat", "fats",
    "sugar", "wax", "dye", "soil", "rock", "stone", "wood", "drug", "drugs", "food", "diet",
    "gene", "genes", "cell", "cells", "host", "site", "rate", "dose", "data", "case", "cases",
    "type", "group", "level", "study", "model", "test", "time", "year", "day", "days",
    # short non-entity surfaces observed as NER noise in the later-44i table-free validation
    # (English words / reagents / buffers / units / DB names). DELIBERATELY EXCLUDED — real short
    # entities kept: atp, adp, nad, nadh, nadp, gtp, amp, camp, coa, fad, gsh, pi, heme, iron,
    # zinc, lps, egf, adh, hsl, pgc, same(=SAMe), pro(=proline), apc.
    "did", "male", "koh", "tris", "dntp", "ltd", "psi", "pdb", "bam", "edta", "sds",
    "rpm", "kda", "mrna", "cdna", "utr", "elisa", "pcr",
})

# Track-2 upstream NER reform: short, ambiguous CLINICAL/LAB abbreviations and isolated
# grammatical fragments that mis-ground at the candidate stage (the served-gold/candidate-gold
# diagnosis: rbc->esr, hcs, rrs, siv, bas). This is a NEGATIVE-system extension of the deny-list —
# conscious rule-shape choice: the set of valid short entities (atp/adp/nad/coa/lps/gtp/fad/...) is
# large and the noise set is small + enumerable, so a deny-list is correct here (a positive allow-list
# would be brittle). EVERY entry is recall-validated absent from the truly-specific gold endpoints
# (tests/test_dict_ner.py::test_ambiguous_abbrev_set_is_recall_safe_vs_real_short_entities), so the
# filter is provably zero-recall-cost. Applied ONLY when ``reject_ambiguous=True`` (DEFAULT-OFF: the
# automaton build opts in via ``--reject-ambiguous-abbrev``; default builds are byte-for-byte
# unchanged so the existing suite + served graph see no behavior change).
AMBIGUOUS_ABBREV = frozenset({
    # operator-named ambiguous abbreviations (clinical measures / non-spine-entity collisions):
    "rbc",   # red blood cell — not a spine entity
    "esr",   # erythrocyte sedimentation rate — a clinical measure
    "hcs",   # ambiguous (human chorionic somatomammotropin / hepatocytes / health-care system)
    "rrs",   # 16S rRNA gene symbol / ambiguous — not a usable standalone mention
    "siv",   # simian immunodeficiency virus — off the mammalian-host spine
    "bas",   # bile acids abbreviation — collides with the BAS gene symbol; mis-grounds (CHEBI:32590)
})

_WORD_BOUNDARY = re.compile(r"[a-z0-9]")  # a "word" char for boundary checks (lowercased text)


def is_usable_surface(surface: str, min_len: int = HP.NER.MIN_SURFACE_LEN, *,
                      reject_ambiguous: bool = HP.NER.REJECT_AMBIGUOUS,
                      grounding: str | None = None,
                      node_class: str | None = None) -> bool:
    """Build-time screen: keep a mirror surface only if it is a plausible standalone entity mention.

    Drops: < ``min_len`` chars; no alphabetic char (pure number/punctuation); any SMILES operator
    char; exact stopword / common-noun collision. When ``reject_ambiguous=True`` (Track-2 upstream
    reform — now DEFAULT-ON, 2026-06-29, after the +9.5pt held-out precision gain at zero recall cost)
    it ALSO drops the curated ``AMBIGUOUS_ABBREV`` set (short clinical abbreviations / fragments that
    mis-ground) — recall-safe by construction (the set never intersects a real short spine entity).
    Pass ``reject_ambiguous=False`` to opt out (the pre-2026-06-29 parity behavior; reversibility).

    Surface-hygiene deny-sets (2026-06-30 — propagated from the LOAD gate to the NER SOURCE): also
    drops generic text noise / lab vocab (``is_text_noise_surface``) and dirty / cross-class synonyms
    (``is_dirty_synonym_surface``). Imported from ``grounding_specificity`` so there is ONE source of
    truth (no divergent lists). The build passes ``grounding=curie`` so the CONDITIONAL rules apply
    recall-safely: a metabolite-grounded ``collagen``/``osteoprotegerin``/``tgf-β``/``hai`` is dropped,
    but a protein/Outcome grounding of the same surface survives. With ``grounding=None`` only the
    UNCONDITIONAL surface noise fires (the conditional rules need the grounding)."""
    s = (surface or "").strip()
    if len(s) < min_len:
        return False
    if not any(c.isalpha() for c in s):
        return False
    if any(c in _SMILES_CHARS for c in s):
        return False
    if s.lower() in STOPWORDS:
        return False
    if reject_ambiguous and s.lower() in AMBIGUOUS_ABBREV:
        return False
    # Local import (avoids a module-load cycle at import time; cached in sys.modules after first call).
    from src.grounding_specificity import is_dirty_synonym_surface, is_text_noise_surface
    if is_text_noise_surface(s, grounding) or is_dirty_synonym_surface(s, grounding):
        return False
    # Build-time mirror hygiene: block the DIRTY VOCABULARY at the source — an adjective
    # ('oral'->ethanol), an HP frequency modifier typed Outcome ('frequent'), a microbe-head noun typed
    # Metabolite ('gut bacteria'), an enzyme typed Metabolite ('lysozyme'). Measured: 1,007 rows blocked
    # at ZERO gold-recall cost (an internal label set). Needs ``node_class`` — legacy
    # callers that omit it still get the class-agnostic adjective rule. EVIDENCE_GRAPH_MIRROR_HYGIENE=0 disables.
    from src.mirror_hygiene import is_hygiene_blocked
    if is_hygiene_blocked(s, node_class, grounding):
        return False
    return True


@dataclass
class NerSpan:
    """A candidate entity span. ``candidates`` is a list of ``(node_class_value, curie)`` — a dict
    surface can map to several classes (e.g. simvastatin = Drug + Metabolite). ``source`` is
    ``"dict"`` (exact mirror match, pre-grounded) or ``"model"`` (GLiNER proposal)."""
    start: int
    end: int
    surface: str
    candidates: list
    source: str


def _overlaps(a: NerSpan, b: NerSpan) -> bool:
    return a.start < b.end and b.start < a.end


def resolve_spans(spans: list) -> list:
    """Resolve overlapping spans: LONGEST-first (primary rule), DICT-priority on equal length
    (tiebreak). Greedy — a span is kept unless it overlaps an already-kept (longer/dict) span."""
    order = sorted(spans, key=lambda s: (-(s.end - s.start), 0 if s.source == "dict" else 1, s.start))
    kept: list = []
    for s in order:
        if not any(_overlaps(s, k) for k in kept):
            kept.append(s)
    return sorted(kept, key=lambda s: (s.start, s.end))


def build_automaton(entries):
    """Build an Aho-Corasick automaton from ``(surface, node_class_value, curie)`` triples.
    Duplicate surfaces accumulate their ``(class, curie)`` candidates onto one node.

    Candidate de-dup (so a surface present in BOTH the mirror and the hand lexicon — e.g.
    ``butyrate`` — does not emit duplicate spans/pairs): drop exact ``(class, curie)`` repeats,
    and drop a NULL-curie candidate for a class that ALSO has a grounded curie (prefer the
    grounded identity). A class with only a null curie keeps ONE null entry — this is what lets
    an ungrounded-but-typed lexicon surface (e.g. the Pathway ``GLP-1 secretion``, grounding=None)
    still produce a typed span. Distinct classes are always kept (``simvastatin`` = Drug+Metabolite).
    Caller screens surfaces with ``is_usable_surface`` first (the build script does)."""
    import ahocorasick  # local import: optional heavy dep, only needed to build/load

    acc: dict = {}
    for surface, cls, curie in entries:
        acc.setdefault(surface, []).append((cls, curie))
    automaton = ahocorasick.Automaton()
    for surface, cands in acc.items():
        # Exactly ONE candidate per node_class: the FIRST grounded CURIE seen wins (callers yield the
        # authoritative mirror BEFORE the hand lexicon, so the mirror's CURIE wins a conflict — the
        # lexicon only fills classes the mirror is silent on, never re-grounds or duplicates). A class
        # with no grounded CURIE keeps a single null (a typed-but-ungrounded span, e.g. a Pathway).
        # Distinct node_classes are always preserved (e.g. simvastatin = Drug + Metabolite).
        grounded: dict = {}   # class -> first non-None curie
        null_classes: list = []
        for c, cu in cands:
            if cu is not None:
                grounded.setdefault(c, cu)
            elif c not in null_classes:
                null_classes.append(c)
        deduped: list = [(c, cu) for c, cu in grounded.items()]
        deduped += [(c, None) for c in null_classes if c not in grounded]
        automaton.add_word(surface, (surface, deduped))
    automaton.make_automaton()
    return automaton


def _is_boundary(text: str, idx: int) -> bool:
    """True if position ``idx`` is a token boundary (off the ends, or a non-word char)."""
    if idx < 0 or idx >= len(text):
        return True
    return _WORD_BOUNDARY.match(text[idx]) is None


def load_automaton(path):
    """Unpickle a compiled automaton produced by ``scripts/build_ner_dictionary.py``."""
    import pickle

    with open(path, "rb") as fh:
        return pickle.load(fh)


# T5 (domino C-5) — match-time hardening, all behind ONE default-OFF flag (reversibility).
#
# Three MECHANISM-level fixes to DictionaryMatcher.match, none of which fire unless ``hardened`` is
# on (explicit arg, else env ``EVIDENCE_GRAPH_NER_HARDENED``; default legacy = byte-for-byte prior behavior):
#   (a) homograph context gate  — a short common-English-word surface is suppressed unless a
#       class-consistent domain trigger co-occurs (generalizes; never a per-entity deny-list).
#   (b) OFFSET-SAFE FOLD        — length-preserving lowercasing so text[start:end] is always the true
#       source slice (``text.lower()`` expands 'İ' U+0130 -> 'i̇' and corrupts every later offset).
#   (c) unicode word boundary   — unify with spine_ner's ``\w`` (str.isalnum()/underscore).

_HARDENED_ENV = "EVIDENCE_GRAPH_NER_HARDENED"
_HARDENED_ON = frozenset({"1", "on", "true", "yes", "hardened", "hard"})


def ner_hardened_enabled(explicit: bool | None = None) -> bool:
    """Resolve the T5 hardening flag: an explicit bool wins; otherwise the env ``EVIDENCE_GRAPH_NER_HARDENED``
    governs (default OFF = legacy). Re-read each call so a rollback takes effect without a restart —
    mirrors ``grounding_specificity.production_semantic_config`` / T3's ``attribution_prefilter_enabled``."""
    if explicit is not None:
        return bool(explicit)
    return os.environ.get(_HARDENED_ENV, "").strip().lower() in _HARDENED_ON


def _fold_case(text: str) -> str:
    """Length-PRESERVING lowercasing: same length + 1:1 char positions as ``text``, so a match's
    ``[start:end]`` always slices the true source. A char whose ``.lower()`` is not exactly one
    character ('İ' U+0130 -> 'i̇', ẞ, some ligatures) is left VERBATIM rather than expanded —
    offset fidelity beats matching that rare char lowercased (these ~never occur inside an entity
    surface, and the automaton is keyed on lowercase so they simply do not match, safely)."""
    out: list = []
    for ch in text:
        lo = ch.lower()
        out.append(lo if len(lo) == 1 else ch)
    return "".join(out)


def _is_word_char(ch: str) -> bool:
    """Unicode word char, matching spine_ner's ``\\w``: alphanumeric in ANY script, or underscore."""
    return ch.isalnum() or ch == "_"


def _is_boundary_unicode(text: str, idx: int) -> bool:
    """True if position ``idx`` is a token boundary under the UNIFIED Unicode rule (off the ends, or a
    non-word char). Replaces the ASCII ``_WORD_BOUNDARY`` so a hit adjacent to 'é'/'İ' is treated the
    same way ``spine_ner``'s ``(?<!\\w)…(?!\\w)`` treats it (a non-ASCII letter IS a word char)."""
    if idx < 0 or idx >= len(text):
        return True
    return not _is_word_char(text[idx])


# --- (a) homograph context gate ----------------------------------------------------------------- #
# The gate targets HIGH-DF short homographs: a match is subject to it only when the surface is a
# SHORT (<= _HOMOGRAPH_MAX_LEN) single alpha token whose lowercase form is a common english word.
# That membership test is a GENERAL linguistic resource (high-frequency English), applied uniformly
# to every match — categorically different from the rejected {same,nor,dcs} per-spine-entity
# deny-list: it makes a hit CONDITIONAL (kept when class-consistent context co-occurs), never an
# unconditional drop. The lexicon deliberately EXCLUDES the real short entities (atp/adp/nad/lps/...
# are not English words, so they are never gated); iron/camp/pro/nor ARE genuine English homographs
# and are handled conditionally.
_HOMOGRAPH_MAX_LEN = HP.NER.HOMOGRAPH_MAX_LEN

_COMMON_ENGLISH_WORDS = frozenset({
    # determiners / quantifiers
    "the", "a", "an", "this", "that", "these", "those", "some", "any", "all", "both", "each",
    "every", "few", "many", "more", "most", "much", "no", "nor", "other", "such", "same", "own",
    # pronouns
    "i", "you", "he", "she", "it", "we", "they", "me", "him", "her", "us", "them", "my", "your",
    "his", "its", "our", "who", "whom", "whose", "what", "which",
    # prepositions / particles
    "in", "on", "at", "by", "for", "with", "from", "to", "of", "off", "out", "up", "down", "over",
    "into", "onto", "near", "upon", "per", "via",
    # conjunctions
    "and", "but", "or", "yet", "so", "if", "as", "than", "then", "when", "while", "where", "why",
    # common auxiliary / high-frequency verbs
    "is", "are", "was", "were", "be", "been", "being", "am", "have", "has", "had", "do", "does",
    "did", "done", "will", "would", "can", "could", "may", "might", "must", "shall", "should",
    "get", "got", "make", "made", "take", "took", "come", "came", "go", "went", "gone", "see",
    "saw", "know", "find", "give", "gave", "use", "used", "work", "call", "try", "ask", "need",
    "feel", "seem", "show", "hear", "let", "put", "mean", "keep", "kept", "run", "ran", "move",
    "live", "hold", "held", "turn", "tell", "told", "want", "look", "said", "says", "say", "set",
    # common adjectives
    "good", "new", "old", "high", "low", "big", "small", "long", "short", "great", "little",
    "next", "last", "early", "late", "right", "left", "hard", "easy", "real", "best", "sure",
    "free", "full", "main", "poor", "rich", "warm", "cold", "hot", "cool", "dark", "deep", "fine",
    "flat", "thin", "wide", "true", "able", "bad", "half", "only", "very", "well", "back", "far",
    "near", "like", "same",
    # common short nouns (that can collide with an entity surface)
    "time", "year", "day", "days", "way", "man", "men", "thing", "life", "hand", "part", "eye",
    "case", "point", "fact", "kind", "side", "head", "home", "room", "week", "word", "book",
    "name", "line", "mind", "camp", "iron", "gas", "oil", "fire", "air", "sun", "bar", "mine",
    "site", "team", "form", "rate", "role", "step", "goal", "rule", "list", "item", "unit",
    # informal / prefix-like homographs
    "pro", "con", "sub", "non",
})

# Per-class domain trigger lexicons (the context a class-consistent mention co-occurs with). GENERAL
# domain vocabulary keyed by NodeClass VALUE string (dict_ner candidates carry the value string).
# A gated homograph survives iff a trigger for ANY of its candidate classes is present in the
# sentence. Recall-safe by construction: a class not listed here -> keep (no silent drop).
_METABOLITE_TRIGGERS = frozenset({
    "serum", "plasma", "blood", "urine", "urinary", "fecal", "faecal", "faeces", "feces", "stool",
    "tissue", "cellular", "intracellular", "concentration", "concentrations", "level", "levels",
    "µm", "um", "mm", "nm", "pm", "µmol", "umol", "mmol", "nmol", "pmol", "mol", "mg", "µg", "ug",
    "ng", "kg", "molar", "dietary", "diet", "intake", "supplement", "supplements", "supplemented",
    "supplementation", "administration", "administered", "administer", "dose", "dosage", "oral",
    "synthesis", "synthesized", "synthesised", "biosynthesis", "metabolite", "metabolites",
    "metabolism", "metabolic", "deficiency", "deficient", "depletion", "depleted", "elevated",
    "elevation", "reduced", "increased", "decreased", "accumulation", "accumulated", "excretion",
    "excreted", "secreted", "secretion", "production", "produced", "oxidation", "oxidized",
    "oxidised", "uptake", "absorption", "acid", "compound", "molecule", "ligand", "agonist",
    "receptor", "circulating", "measured", "quantified", "detected", "content", "pool", "flux",
})
_MICROBE_TRIGGERS = frozenset({
    "strain", "strains", "species", "sp", "spp", "bacteria", "bacterium", "bacterial", "microbe",
    "microbes", "microbial", "isolate", "isolates", "isolated", "genus", "genera", "phylum",
    "phyla", "family", "culture", "cultured", "colonization", "colonisation", "colonized",
    "colonised", "colony", "colonies", "gut", "intestinal", "microbiota", "microbiome", "flora",
    "abundance", "abundant", "gram-positive", "gram-negative", "anaerobe", "anaerobic", "aerobic",
    "fermentation", "ferments", "fermenting", "commensal", "probiotic", "probiotics", "pathogen",
    "pathogens", "pathogenic", "growth", "grown", "inoculated", "populations",
})
_RECEPTOR_TRIGGERS = frozenset({
    "receptor", "receptors", "expression", "expressed", "signaling", "signalling", "signal",
    "activation", "activated", "activate", "activates", "agonist", "antagonist", "binding", "binds",
    "bind", "bound", "ligand", "ligands", "phosphorylation", "phosphorylated", "mediated",
    "mediates", "coupled", "transduction", "downstream", "upstream", "upregulated", "downregulated",
    "knockout", "knockdown", "membrane", "surface", "kinase",
})
_ENZYME_TRIGGERS = frozenset({
    "enzyme", "enzymes", "enzymatic", "activity", "catalyzes", "catalyze", "catalytic",
    "catalyzed", "catalyse", "catalysed", "substrate", "substrates", "cofactor", "kinetics",
    "reaction", "hydrolysis", "hydrolase", "oxidase", "reductase", "transferase", "synthase",
    "dehydrogenase", "isoform", "assay", "expression",
})
_PATHWAY_TRIGGERS = frozenset({
    "pathway", "pathways", "signaling", "signalling", "cascade", "cycle", "biosynthesis",
    "metabolism", "process", "regulation", "activation", "flux", "axis", "signal", "response",
    "transduction",
})
_OUTCOME_TRIGGERS = frozenset({
    "patients", "patient", "disease", "diseases", "risk", "incidence", "prevalence", "associated",
    "association", "diagnosis", "diagnosed", "severity", "mortality", "morbidity", "symptoms",
    "clinical", "cohort", "subjects", "outcome", "outcomes", "onset", "progression", "syndrome",
})
_CLASS_TRIGGERS: dict = {
    "Metabolite": _METABOLITE_TRIGGERS,
    "Drug": _METABOLITE_TRIGGERS | frozenset({"drug", "drugs", "treatment", "treated", "therapy",
                                              "therapeutic", "pharmacological", "inhibitor"}),
    "Microbe": _MICROBE_TRIGGERS,
    "Receptor": _RECEPTOR_TRIGGERS,
    "Enzyme": _ENZYME_TRIGGERS,
    "Pathway": _PATHWAY_TRIGGERS,
    "Outcome": _OUTCOME_TRIGGERS,
}

# Word tokens for the co-occurrence check: ASCII word chars + 'µ' (units like µm/µmol). Runs on the
# folded (length-preserving) text, so a non-ASCII letter simply splits tokens — triggers are ASCII.
_TOKEN_RE = re.compile(r"[a-z0-9µ]+")


def _homograph_gate_keep(surface_lower: str, candidates: list, ctx_tokens: frozenset) -> bool:
    """RETIRED 2026-07-26 — NOT CALLED. Kept only so the measurement that killed it has a home and
    so a future contributor does not re-invent it.

    It suppressed a short (<= _HOMOGRAPH_MAX_LEN) single-token common-English homograph unless a
    class-consistent trigger co-occurred. RETIRED on two independent measurements, not on taste:

      * STRUCTURALLY NEAR-INERT — its eligibility predicate (<=4 chars AND single token AND member of
        a 248-word common-English frozenset) reaches **4 of the 1,051** surfaces later confirmed dirty
        in ``data/mirror_dirty_triples.json`` (0.38%), and **1 of 33** dirty surfaces named across
        STATUS/NEXT_STEPS. It fires on **434 of 800,002** pool endpoints (0.79% even eligible).
      * Wrong when it fires — **98/120 = 81.7%** [73.8%, 87.6%] of its fires are FALSE DROPS, agreed by
        two independent blind raters at **Cohen's kappa = 1.000** (100% agreement, all 120 items).
        It was suppressing ``iron`` the metal ("nonheme iron reduction", "iron chelator"), ``his``
        histidine residues ("His-365 was mutated to alanine", "His(211)Tyr"), ``pro`` proline
        ("Met Pro Thr Leu") and ``camp`` cyclic AMP. Its only correct drops were ``pro-inflammatory``,
        ``de Man Rogosa Sharpe`` and ``men``/``women``.
      * Agreed absolute damage: ~354 suppressed mentions = **0.044%** of endpoints.

    A gate that is BOTH inert AND inaccurate has no repair path worth funding: widening its reach
    would multiply an 81.7% error rate.

    REPLACEMENT (anti-accretion rule — a retired mechanism must name what bounds its failure mode):
    **TIER-0 mirror hygiene**, ``src/mirror_hygiene.py`` + ``data/mirror_dirty_triples.json``, keyed on
    ``(surface, CURIE)`` and applied at BUILD time. That is strictly better on this class: it is
    collision-safe (denies ``ens``->rhinitis while the disease's full-name surface still grounds), it
    is evidence-backed per binding, and it does not need a sentence-level trigger lexicon to work.
    Context-only ambiguity that neither can resolve is TIER-2, the LLM judge — see the 3-Tier
    Grounding-Error Architecture in the project documentation."""
    if len(surface_lower) > _HOMOGRAPH_MAX_LEN or " " in surface_lower or "-" in surface_lower:
        return True
    if surface_lower not in _COMMON_ENGLISH_WORDS:
        return True
    if not candidates:
        return True
    for cls, _curie in candidates:
        triggers = _CLASS_TRIGGERS.get(cls)
        if not triggers:                       # unknown/untriggered class -> conservative keep
            return True
        if ctx_tokens & triggers:              # class-consistent context present -> keep
            return True
    return False


class DictionaryMatcher:
    """Exact-match the compiled mirror vocabulary over text, with word-boundary validation and
    longest-first/dict-priority span resolution. Every returned span is already grounded."""

    def __init__(self, automaton):
        self._automaton = automaton

    @classmethod
    def from_cache(cls, path) -> "DictionaryMatcher":
        return cls(load_automaton(path))

    def match(self, text: str, *, hardened: bool | None = None) -> list:
        """Exact-match the compiled vocabulary over ``text``.

        ``hardened`` (T5, default None -> env ``EVIDENCE_GRAPH_NER_HARDENED``, default OFF) enables TWO
        mechanism-level fixes together: an offset-safe length-preserving fold and a Unicode word
        boundary unified with ``spine_ner``. Default-off reproduces the legacy ``text.lower()`` +
        ASCII-boundary behavior byte-for-byte.

         The homograph context gate was the third fix and is **RETIRED**. It is NOT
        called here any more. See ``_homograph_gate_keep``'s docstring for the measurement. The flag
        still gates the fold + boundary, which are unaffected and stay ON in production — do not
        turn ``EVIDENCE_GRAPH_NER_HARDENED`` off to disable the homograph gate, that would silently revert
        two unrelated and still-wanted fixes."""
        hard = ner_hardened_enabled(hardened)
        low = _fold_case(text) if hard else text.lower()
        boundary = _is_boundary_unicode if hard else _is_boundary
        raw: list = []
        for end_idx, (surface, candidates) in self._automaton.iter(low):
            start = end_idx - len(surface) + 1
            end = end_idx + 1
            if not boundary(low, start - 1) or not boundary(low, end):
                continue  # substring inside a larger token — reject
            raw.append(NerSpan(start, end, text[start:end], candidates, "dict"))
        return resolve_spans(raw)


def dual_filter(text: str, matcher: DictionaryMatcher, model_spans: list,
                *, hardened: bool | None = None) -> list:
    """Stage-A dual filter: dict exact-match (pre-grounded) UNION GLiNER ``model_spans``, then
    resolve overlaps longest-first + dict-priority. A model span overlapping a dict span is dropped
    (the dict already grounded that region); model spans only survive in the gaps ("new concepts").

    ``hardened`` (T5, default None -> env ``EVIDENCE_GRAPH_NER_HARDENED``, default OFF) is threaded to the
    dict matcher so the offset-safe fold / Unicode boundary / homograph gate apply consistently."""
    dict_spans = matcher.match(text, hardened=hardened)
    return resolve_spans(list(dict_spans) + list(model_spans))

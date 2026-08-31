"""Build-time mirror hygiene — block dirty vocabulary at the SOURCE.

WHY (measured, not assumed). The Stage-A `ner-miss` span/type errors were never an NER-algorithm failure.
The dict-NER faithfully matched what the grounding mirror told it, and the mirror was DIRTY:

    oral         -> Metabolite CHEBI:16236  (ethanol!)          fecal    -> Metabolite CHEBI:50599 (feces)
    frequent     -> Outcome    HP:0040282   (a FREQUENCY modifier, not a disease)
    recurrent / intermittent -> Outcome HP  (clinical modifiers)
    gut bacteria -> Metabolite CHEBI:27823  (a MICROBE typed as a metabolite)
    lysozyme     -> Metabolite CHEBI:83094  (an ENZYME typed as a metabolite)

So the structural fix is to stop these rows from ever entering the NER vocabulary — the project's own
recorded conclusion ("the fix is build-time dictionary hygiene, not a deny-list"). It is $0, needs no
model, and CONVERGES (a runtime deny-list provably does not; and a runtime model filter is worse — the
GLiNER span-anchor cost -14.9 recall points, an internal label set).

Measured (`scripts/mirror_hygiene_gate.py` -> an internal label set):
**1,007 of 2,817,458 mirror rows blocked (0.036%) at ZERO gold-recall cost** — strict recall on the human
NER gold 0.7411 -> 0.7411 (delta +0.0000), no gold entity lost => `RECALL_SAFE__SHIP_IT`.

RULE SHAPE (positive-system reuse): every rule REUSES an existing curated + gold-validated set, so this
introduces almost no new curation surface and no divergent list:
  H1 hp_modifier  — an Outcome-class surface that is an HP CLINICAL-MODIFIER / FREQUENCY term
                    (`artifacts/grounding/hp_modifier_terms.json`, the SAME set classgate Rule M uses,
                    whose builder already SUBTRACTS real disease names -> recall-guarded by construction).
  H2 adjective    — a surface in `data/semantic_gate_config.json::adjective_surfaces` (116, gold-validated
                    as never a specific entity in ANY class). Blocked for every class.
  H3 generic_head — a NON-Microbe surface whose HEAD token is a generic microbial-community noun
                    (`generic_head_nouns`). 'gut bacteria' as a Metabolite is a class error; as a MICROBE
                    it is legitimate vocabulary (the specificity gate judges its genericness), so the rule
                    is deliberately class-conditional.
  H6 cross_class_head — a METABOLITE surface whose HEAD noun is owned by a DIFFERENT node class
                    (`cross_class_head_nouns`: pathway / cellular component / cell type). Same
                    class-conditional shape as H3+H4. Measured on mirror_v19: removes exactly 9 of
                    2.8M rows ('pathway'->picloram, 'leukocyte'->taurine, 'inner membrane'->choline
                    alfoscerate, ...). 'receptor' is DELIBERATELY NOT in the set — the measurement
                    found 5 real glycolipid metabolites named '<X> receptor' (shiga toxin receptor =
                    Gb3, parvovirus b19 receptor = globoside), so that noun is recall-UNSAFE here.
  H4 enzyme_morph — a Metabolite surface with ENZYME morphology. NARROWED after the first measurement
                    caught the naive `endswith('ase')` FALSE-BLOCKING real metabolites: '-ase' also matches
                    sphingoid BASE / purine nucleoBASE / free BASE, and COENZYME (A/Q) is a real metabolite.
                    The rule therefore requires the LAST TOKEN to end in 'ase' but NOT 'base', or in 'zyme'
                    but NOT 'coenzyme'.

A rule REMOVED by measurement (recorded so it is not re-attempted): a "truncated-outcome" rule was
hypothesised for `injury -> MONDO:0021178`, on the belief that MONDO:0021178 was "acute liver injury" and
the mirror had stored a truncated surface. `build_curie_labeler` resolves MONDO:0021178 -> **'injury'** —
that IS the concept's own label. The mirror row is CORRECT; 'injury' is simply a BROAD surface, already
handled by `grounding_specificity.GENERIC_SURFACES`. No rule needed.

Reversible: ``EVIDENCE_GRAPH_MIRROR_HYGIENE=0`` disables (default ON).
"""
from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Optional

from src.hyperparams_config import resolve_flag

_ROOT = Path(__file__).resolve().parents[1]
_HP_MODIFIERS = _ROOT / "artifacts" / "grounding" / "hp_modifier_terms.json"
_SEMANTIC_CFG = _ROOT / "data" / "semantic_gate_config.json"
_DIRTY_TRIPLES = _ROOT / "data" / "mirror_dirty_triples.json"


# RECALL FENCE — real short entities that COLLIDE with an adjective/stopword surface form. The project
# already maintains this fence (see dict_ner.STOPWORDS: "DELIBERATELY EXCLUDED — real short entities kept:
# atp, adp, nad, ... same(=SAMe), pro(=proline), apc"). `same` is in adjective_surfaces yet IS
# S-adenosylmethionine, a real metabolite — H2 must never remove it from the vocabulary (a build-time
# removal is irrecoverable, unlike a runtime endpoint drop). Caught by
# tests/test_dict_ner_noise_propagation.py::test_kept_ambiguous_and_review_fences_survive, which the
# 309-entity gold gate did NOT cover — a build-time deny needs BOTH checks.
_REAL_SHORT_ENTITY_FENCE = frozenset({
    "same",   # SAMe — S-adenosylmethionine
    "pro",    # proline
    "apc",    # activated protein C
    "nor",    # noradrenaline
    "dcs",    # D-cycloserine
})


def _norm(s: Optional[str]) -> str:
    return " ".join((s or "").strip().lower().split())


@functools.lru_cache(maxsize=1)
def _hp_modifier_terms() -> frozenset:
    """HP Clinical-modifier (HP:0012823) ∪ Frequency (HP:0040279) surfaces — the SAME curated set the
    classgate Rule M uses. Absent file => empty (the rule degrades to a no-op; never a crash)."""
    try:
        return frozenset(_norm(x) for x in json.loads(_HP_MODIFIERS.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return frozenset()


@functools.lru_cache(maxsize=1)
def _dirty_triples() -> frozenset:
    """H5 — the CONFIRMED-A_GARBAGE dirty (node_class, surface_lower, curie) triples denied in
    mirror_v13. Unlike H1-H4 (pattern rules over curated sets), these are SPECIFIC
    junk mappings a pattern cannot catch: 'cohort'->propyzamide (a herbicide), 'age'->AGE, 'now'
    (adverb)->a protein. Each was confirmed UNANIMOUS by 3 blind judges + Opus reconciliation, and
    is keyed on the full TRIPLE precisely because a surface-only deny would delete real bindings
    (the Metabolite 'lca'->lithocholic-acid sense must survive while the Receptor 'lca'->CD45 sense
    is denied). B_WRONG_SENSE / C_CONTEXT are NOT here. Absent file => empty (rule is a no-op)."""
    try:
        data = json.loads(_DIRTY_TRIPLES.read_text(encoding="utf-8"))
        return frozenset(
            (t["node_class"], _norm(t["surface"]), t["curie"]) for t in data.get("triples", [])
        )
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()


@functools.lru_cache(maxsize=1)
def _semantic_sets() -> tuple:
    """(adjective_surfaces, generic_head_nouns, cross_class_head_nouns) from the frozen production
    semantic config."""
    try:
        cfg = json.loads(_SEMANTIC_CFG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset(), frozenset(), frozenset()
    return (frozenset(_norm(x) for x in cfg.get("adjective_surfaces", [])),
            frozenset(_norm(x) for x in cfg.get("generic_head_nouns", [])),
            frozenset(_norm(x) for x in cfg.get("cross_class_head_nouns", [])))


def is_cross_class_head(surface_norm: str, cross_heads: frozenset) -> bool:
    """True iff the surface's HEAD token names a concept owned by a DIFFERENT node class than
    Metabolite — a pathway, a cellular component, or a cell type. Caller enforces the Metabolite
    class; the rule is meaningless (and recall-fatal) for the class that OWNS the noun, because
    'bile acid pathway' is a real Pathway and 'inner membrane' is a real GO cellular component.

    Head = LAST token, matching H3's convention. The mirror stores some protein names inverted
    ('elastase inhibitor, neutrophil'), which this catches for free — those are proteins, not
    metabolites, so the block is correct."""
    toks = surface_norm.split()
    return bool(toks) and toks[-1] in cross_heads


def is_enzyme_morphology(surface_norm: str) -> bool:
    """True iff the surface's LAST TOKEN looks like an enzyme name. '-ase' but NOT '-base' (sphingoid
    base / purine nucleobase / free base are real METABOLITES), '-zyme' but NOT '-coenzyme' (coenzyme A/Q
    are real metabolites). This narrowing was forced by the measurement — the naive rule false-blocked
    141 real metabolites."""
    toks = surface_norm.split()
    if not toks:
        return False
    last = toks[-1]
    if len(last) < 5:
        return False
    if last.endswith("ase") and not last.endswith("base"):
        return True
    if last.endswith("zyme") and not last.endswith("coenzyme"):
        return True
    return False


def hygiene_block(surface: str, node_class: Optional[str] = None,
                  curie: Optional[str] = None) -> Optional[str]:
    """The build-time hygiene verdict for ONE mirror row. Returns the blocking rule name
    ('H1_hp_modifier' | 'H2_adjective' | 'H3_generic_head' | 'H4_enzyme_morph') or None to KEEP.

    ``node_class=None`` (legacy callers) => the class-conditional rules cannot fire; only the
    class-agnostic H2 applies. No-op entirely when EVIDENCE_GRAPH_MIRROR_HYGIENE is off (default ON)."""
    if not resolve_flag("EVIDENCE_GRAPH_MIRROR_HYGIENE", default=True):
        return None
    s = _norm(surface)
    if not s:
        return None
    if s in _REAL_SHORT_ENTITY_FENCE:
        return None                       # recall fence: a real entity that merely LOOKS like an adjective
    # H5 — a specifically-confirmed dirty (class, surface, curie) triple. Checked AFTER the fence
    # (a fenced real entity is never denied even if a triple names it) and requires the FULL triple,
    # so it can only fire on the exact wrong binding, never on a different (class,surface)->curie.
    if node_class and curie and (node_class, s, curie) in _dirty_triples():
        return "H5_dirty_triple"
    adjectives, heads, cross_heads = _semantic_sets()
    # H2 — a bare adjective is never a specific entity in ANY class (gold-validated set).
    if s in adjectives:
        return "H2_adjective"
    if not node_class:
        return None
    # H1 — an HP clinical-modifier / frequency term registered as an Outcome.
    if node_class == "Outcome" and s in _hp_modifier_terms():
        return "H1_hp_modifier"
    # H3 — a generic microbial-community head noun typed as anything but a Microbe (a class error).
    if node_class != "Microbe" and heads:
        toks = s.split()
        if toks and toks[-1] in heads:
            return "H3_generic_head"
    # H4 — enzyme morphology typed as a Metabolite.
    if node_class == "Metabolite" and is_enzyme_morphology(s):
        return "H4_enzyme_morph"
    # H6 — a Metabolite surface whose HEAD noun belongs to ANOTHER node class (pathway / cellular
    # component / cell type). Class-conditional for the same reason H3 is: the owning class must
    # keep the vocabulary ('bile acid pathway' is a real Pathway).
    if node_class == "Metabolite" and is_cross_class_head(s, cross_heads):
        return "H6_cross_class_head"
    return None


def is_hygiene_blocked(surface: str, node_class: Optional[str] = None,
                       curie: Optional[str] = None) -> bool:
    return hygiene_block(surface, node_class, curie) is not None


# ── homograph grounding correction (2026-07-21, A* supervisor-gate finding) ─────────────────────
# The independent read of the A* probe's ACCEPTED set found the dss->NR0B1 (chemical->gene) class
# GONE but a residual short-acronym-vs-fullname homograph class surviving into the served output
# (2.7%): the MIRROR maps the acronym to a NON-GUT default sense AND the validator (triaged=True)
# fails to catch it (measured: ipa->isopropanol survived even where the sentence spelled out
# "indole-3-propionic acid"). Diagnosis: the mirror is the root; the validator is unreliable on this
# class -> the reliable fix is deterministic, at grounding time. B_WRONG_SENSE metabolite acronyms
# are REMAPPED to the gut-domain CURIE (the full-name form already grounds there, so no recall loss);
# wrong-sense disease/receptor acronyms are DENIED. Recall-safe: 0 of 305 gold-TRUE rows use any of
# these surfaces (measured). Adding a new pair is a CONSCIOUS positive-system edit here.
_HOMOGRAPH_REMAP: dict = {
    ("ipa", "CHEBI:17824"): "CHEBI:43580",    # isopropanol -> indole-3-propionic acid (gut Trp metabolite)
    ("imp", "CHEBI:17202"): "CHEBI:72991",    # inosine monophosphate -> imidazole propionate (His metabolite)
}
_HOMOGRAPH_DENY: frozenset = frozenset({
    ("gps", "MONDO:0007686"),      # Goodpasture <- "GPS" treatment formula
    ("eec", "MONDO:0017919"),      # EEC syndrome <- "EEC" enteroendocrine cells
    ("ssns", "HP:0025647"),        # steroid-sensitive nephrotic syndrome <- "SSNs" silica nanoparticles
    ("pin", "MONDO:0005193"),      # prostatic intraepithelial neoplasia <- "pin" gestation weeks
    ("mrs", "MONDO:0100623"),      # <- "MRS" performance score
    ("rls", "MONDO:0017413"),      # restless legs <- poultry "LPS-RLS" group
    ("toll", "UniProtKB:O00206"),  # TLR4 <- "Toll-like receptor (TLR) 5"
})


def homograph_correction(surface, curie=None, node_class=None):
    """Return the corrected CURIE for a known short-acronym homograph whose mirror default sense is
    out-of-domain: the gut-domain CURIE for a metabolite remap (ipa/imp), ``None`` to DENY a
    wrong-sense disease/receptor acronym, else the ORIGINAL ``curie`` unchanged. Deterministic +
    recall-fenced — only the named ``(surface, wrong-curie)`` pairs are touched; the full-name forms
    and every other grounding pass through. Applied at GROUNDING time because the contextual validator
    is unreliable on acronym-vs-fullname homographs (measured on the A* accepted set)."""
    if not surface or not curie:
        return curie
    k = (surface.strip().lower(), curie)
    if k in _HOMOGRAPH_REMAP:
        return _HOMOGRAPH_REMAP[k]
    if k in _HOMOGRAPH_DENY:
        return None
    return curie


# ── CLASS-LEVEL abbrev-contradiction homograph gate (2026-07-21, supervisor-gate round 2) ───────
# The enumeration fix (homograph_correction) can't close the UNBOUNDED short-acronym homograph class.
# Measured: the "require the CURIE full-name in the sentence" gate is recall-CATASTROPHIC (denies
# crc/ibd/tlr4 — 87% false-deny). The ONLY recall-safe deterministic signal is a Schwartz-Hearst
# abbreviation-definition CONTRADICTION: DENY a <=4-char acronym->disease/receptor CURIE only when the
# sentence EXPLICITLY DEFINES the acronym as a different entity than its CURIE ("bone mineral density
# (BMD)" != macular dystrophy). Recall-safe (0 false-deny measured) but PARTIAL — it catches the
# DEFINING homographs (bmd/fmd), NOT the context-only ones (asd/cfs/bpd/nec/ars/lap). Those are a
# symptom of the UNCURATED outcome lane (out-of-domain diseases leak in) and need outcome-family
# curation, not a sentence gate. This function is the recall-safe partial; it is NOT a full close.
_ACRONYM_DIS_REC_NS = ("MONDO", "HP", "DOID", "UniProtKB")
_ABBR_STOP = frozenset({"the", "of", "a", "and", "in", "to", "for", "with", "syndrome", "disease",
                        "disorder", "cell", "cells", "acid", "type"})


def _abbr_tokens(s):
    import re as _re
    return {w for w in _re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2 and w not in _ABBR_STOP}


def abbrev_contradiction_deny(surface, curie, sentence, curie_surface_lookup=None):
    """Return a DENY reason if ``surface`` is a <=4-char acronym grounding to a disease/receptor CURIE
    AND the sentence's Schwartz-Hearst definition of that acronym CONTRADICTS the CURIE (defines it as
    a different entity), else None (KEEP). Recall-safe: denies ONLY on an explicit in-sentence
    definition that shares no content token with any of the CURIE's registered names. ``curie_surface_
    lookup(curie)->list[str]`` supplies the CURIE's names (inject the mirror lookup; None => no-op)."""
    if not surface or not curie or not sentence or curie_surface_lookup is None:
        return None
    if len(surface.replace(" ", "")) > 4 or curie.split(":")[0] not in _ACRONYM_DIS_REC_NS:
        return None
    from src.abbrev_resolver import _definition_for
    defn = _definition_for(surface, sentence)
    if not defn:
        return None                                  # not defined in-sentence -> no evidence -> KEEP
    dt = _abbr_tokens(defn)
    if not dt:
        return None
    for nm in (curie_surface_lookup(curie) or []):
        if dt & _abbr_tokens(nm):
            return None                              # definition matches a CURIE name -> KEEP
    return f"abbrev_contradiction:{surface.strip().lower()}='{defn[:30]}'"


# ── two-tier outcome curation — the structural fix the outcome lane lacked ─────────
# Metabolites (126) / receptors (66) are family-curated; the outcome lane never was (4,451 disease
# CURIEs, 25% HP-fragments, veterinary/out-of-domain leaks). Diseases are UNBOUNDED, so a positive
# allowlist over-prunes -> a NEGATIVE system (Tier-1) + an LLM judge (Tier-2) for the context-only
# residual, the same division of labor as the abbreviation cascade.
#  TIER-1 (deterministic, recall-safe, $0): deny clearly-non-gut disease CATEGORIES, matched on the
#    CURIE's REAL name (data/outcome_ood_denylist.json). Kills the out-of-domain homographs
#    (asd->atrial-septal-defect, bpd, ars, bmd, lap, ccm) structurally; 0 false-exclude on the probe.
#  TIER-2 (LLM judge): the context-only residual (cfs->chronic-fatigue-vs-supernatant, nec, fmd) where
#    the wrong sense is ITSELF a plausible gut disease -> no deterministic text signal; the LLM reads
#    the sentence and judges the grounding. outcome_grounding_judge_user builds that call.
import functools as _functools


@_functools.lru_cache(maxsize=1)
def _outcome_ood_set() -> frozenset:
    p = _ROOT / "data" / "outcome_ood_denylist.json"
    if not p.exists():
        return frozenset()
    return frozenset(json.loads(p.read_text()).get("curies", []))


def outcome_out_of_domain(curie: Optional[str]) -> bool:
    """TIER-1: True if the outcome disease CURIE is in a clearly-non-gut category (veterinary,
    cardiac-structural, eye, ENT, psych-non-gut, vascular-dysplasia).

    Applied at gate time, not build time (docstring corrected 2026-07-27). The previous wording said
    "matched at build time on the CURIE's REAL name", which was wrong in a way that mattered: it read
    as though a curation verdict could only land via a mirror + automaton rebuild and a full
    re-extraction. It cannot, and it does not need to. The CURATION of the denylist is done offline
    against CURIE names; the PREDICATE is bare-CURIE, so it runs as a set-membership test over
    ``src_grounding``/``dst_grounding`` on finished pool rows.

    Live call site: ``scripts/run_stage_a_pairs.finalize_spec_only`` (the $0 gate stack), which also
    persists its drops to ``<filtered_out>.ood_drops.jsonl``. Before 2026-07-27 this function had NO
    production caller at all — defined, exported, unit-tested and applied by nothing, the sixth
    inert-wiring instance in this project. Contrast TIER-0
    (``data/mirror_dirty_triples.json``): ``(surface, CURIE)``-keyed, and therefore genuinely
    build-time, because the surface->CURIE binding it denies no longer exists once a row is written.

    It denies the out-of-domain disease homographs (asd, bpd, ars, bmd, lap, ccm) regardless of the
    surface acronym. Recall-safe: HP-phenotype-fragment patterns are deliberately EXCLUDED (they hit
    legit cognitive-impairment / mitochondrial-dysfunction). Context-only homographs (cfs/nec/fmd)
    survive Tier-1 for the Tier-2 LLM judge."""
    return bool(curie) and curie in _outcome_ood_set()


def outcome_grounding_judge_user(surface: str, curie_name: str, sentence: str) -> str:
    """    The caller runs the LLM and parses YES (grounding correct -> keep) / NO (different sense -> deny).
    Runs ONLY on the short-acronym->disease bindings that SURVIVE Tier-1 (a bounded residual)."""
    return (f'Short acronym in a gut-microbiome paper: "{surface}"\n'
            f'It was auto-linked to the disease: "{curie_name}"\n'
            f'Sentence: "{sentence}"\n\n'
            f'In THIS sentence, does "{surface}" denote the disease "{curie_name}", or a DIFFERENT sense '
            f'(another disease; a lab term such as cell-free supernatant; a measurement; a gene/protein)? '
            f'Answer exactly one word: YES if it denotes "{curie_name}" here, NO if a different sense.')


__all__ = ["hygiene_block", "is_hygiene_blocked", "is_enzyme_morphology", "is_cross_class_head",
           "homograph_correction", "abbrev_contradiction_deny", "outcome_out_of_domain",
           "outcome_grounding_judge_user"]

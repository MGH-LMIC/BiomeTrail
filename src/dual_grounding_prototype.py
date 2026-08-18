"""Context-aware dual-grounding / class-overlap resolver — the generic ACTION ROUTER (design ref for
`the project documentation`).

The ROUTER (``resolve_class_overlap``) is now wired into production via ``src/dual_grounding.py``, which
injects the real machinery through the ``removes_list=`` / ``class_gate=`` seams (Lane 3, 2026-07-11) and
is called from ``scripts/run_stage_a_pairs._to_spine_spans``. This module still imports NOTHING from
``src/`` so the router stays a self-contained, side-effect-free specification of the rule shape; only the
embedded DEFAULTS below (``_KNOWN_SPURIOUS_CLASSES``, ``_ILLUSTRATIVE_*`` sets, the trigger-lexicon
subset) remain ILLUSTRATIVE stand-ins — production sources them from the real machinery named in the
design note (``data/spine_lexicon/recall_fix_*.json`` removes, ``src.grounding_validator.build_class_gate``
Rule C, ``src.dict_ner._CLASS_TRIGGERS``, the NER span's ``hinted_class``). Do NOT call the illustrative
``default_removes_list`` / ``default_class_gate`` in production — use ``src.dual_grounding`` instead.

THE PROBLEM (verified against production, 2026-07-10)
There is NO invariant forbidding one surface from grounding to multiple NodeClasses, and that is
PARTLY INTENTIONAL: the mirror PK is ``(node_class, surface_lower)`` so a surface under two classes
is two rows, and ``run_stage_a_pairs._to_spine_spans`` emits ONE span per ``(class, curie)`` candidate
(``NerSpan.candidates``). So ``simvastatin = Drug + Metabolite`` is legitimate polysemy the pipeline
relies on (``CrossClassFallbackAdapter`` even grounds the Drug lane through ChEBI on purpose). But the
SAME structural freedom let disease homographs (``depression``, ``dyslipidemia``, ``diarrhoea``) ground
to accidental ChEBI metabolites — fixed only by a one-off enumerated DELETE of 48 mirror rows
(``recall_fix_20260710.json`` removes). A blanket global dedup would "fix" the homographs by breaking
the legitimate ``Drug+Metabolite`` case. The resolver below distinguishes the two WITHOUT a blanket
rule.

The rule shape (named): a positive-system action router with an explicitly-declared, recall-safe
DEFAULT-KEEP. It positively enumerates the triggers for each of three actions and, when none match,
falls to the CONSCIOUSLY-NAMED default action KEEP_ALL (precision is the downstream LLM validator's +
Stage-B's job — "a wrongly-dropped real entity is lost forever"). The default is NOT an unconscious
default-allow hiding a skip-list; it is a named recall-safe fallback. See the design note §"Rule shape".

    role polysemy      (same entity, different roles) -> KEEP_ALL
    known-spurious     (adjudicated / recall-safe gate) -> DROP_SPURIOUS (global, permanent)
    sense polysemy     (different entities, one meant here) -> SELECT_ONE by context
    nothing matched                                        -> KEEP_ALL (recall-safe default)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


# Node-class + namespace vocabulary (positive enumeration).
# The spine NodeClass value strings (mirror of src.spine_ontology.NodeClass.value).
DRUG = "Drug"
METABOLITE = "Metabolite"
MICROBE = "Microbe"
RECEPTOR = "Receptor"
ENZYME = "Enzyme"
PATHWAY = "Pathway"
OUTCOME = "Outcome"

# Namespace FAMILIES — the discriminator between role-polysemy (same entity) and sense-polysemy
# (different entities that share a surface string). Two groundings in the SAME family denote the
# same KIND of thing; groundings in DIFFERENT families denote genuinely different entities.
_CHEMICAL_NS = frozenset({"CHEBI", "HMDB", "LIPIDMAPS"})   # Metabolite / Drug lane
_DISEASE_NS = frozenset({"MONDO", "DOID", "HP"})            # Outcome lane
_ORGANISM_NS = frozenset({"NCBITaxon", "UMLS"})            # Microbe lane
_PROTEIN_NS = frozenset({"UniProtKB", "IUPHAR"})           # Receptor lane
_PROCESS_NS = frozenset({"GO", "Reactome", "EC", "WikiPathways"})  # Pathway / Enzyme lane


def _namespace(curie: Optional[str]) -> str:
    """CURIE prefix (the namespace), e.g. 'CHEBI:545959' -> 'CHEBI'. '' for a null/blank grounding."""
    if not curie or ":" not in curie:
        return ""
    return curie.split(":", 1)[0].strip()


def _family(curie: Optional[str]) -> str:
    """Coarse namespace FAMILY of a CURIE ('chemical' | 'disease' | 'organism' | 'protein' |
    'process' | ''). Groundings in the same family are the same KIND of entity (role polysemy);
    across families they are different entities (sense polysemy)."""
    ns = _namespace(curie)
    if ns in _CHEMICAL_NS:
        return "chemical"
    if ns in _DISEASE_NS:
        return "disease"
    if ns in _ORGANISM_NS:
        return "organism"
    if ns in _PROTEIN_NS:
        return "protein"
    if ns in _PROCESS_NS:
        return "process"
    return ""


# (1) POSITIVE KEEP-LIST — legitimate multi-class ROLE polysemy.
# Each frozenset is a set of NodeClasses whose co-grounding to the SAME namespace family is a real
# entity wearing two roles, NOT two different entities. Bounded, case-by-case-judged, so a POSITIVE
# ENUMERATION is the correct rule shape (operator doctrine: case-by-case + bounded scope -> allow-list).
# The canonical member is {Drug, Metabolite}: a small-molecule drug IS a ChEBI chemical (simvastatin,
# levodopa, metformin); the production CrossClassFallbackAdapter grounds the Drug lane through ChEBI on
# purpose. Adding a member here is a conscious biological decision recorded in the design note.
_LEGIT_MULTICLASS_KEEP: tuple[frozenset, ...] = (
    frozenset({DRUG, METABOLITE}),
)


def is_legit_role_polysemy(classes: frozenset, cands: list) -> bool:
    """True iff the candidate class-set is a KEEP-listed role-polysemy pair AND all its groundings
    live in ONE namespace family (same entity, different roles) — e.g. simvastatin {Drug, Metabolite}
    both in ChEBI. A namespace-divergent overlap (CHEBI vs MONDO) is NEVER role polysemy: it is two
    different entities sharing a surface (sense polysemy) and is routed to SELECT/DROP instead."""
    if not any(classes <= keep for keep in _LEGIT_MULTICLASS_KEEP):
        return False
    fams = {_family(c) for _cls, c in cands if _family(c)}
    return len(fams) == 1  # all groundings in one family => same KIND of entity


# (2) DROP MECHANISM — known-spurious groundings (global, permanent).
# 2a. ADJUDICATED REMOVES-LIST. Production source: the ``removes`` arrays in
#     data/spine_lexicon/recall_fix_*.json (Opus-adjudicated disease->Metabolite homographs; the
#     Outcome grounding is retained). A positive enumeration of drops, each with recorded provenance.
#     Below is a SMALL illustrative subset keyed surface_lower -> {spurious NodeClass}.
_KNOWN_SPURIOUS_CLASSES: dict[str, frozenset] = {
    "depression": frozenset({METABOLITE}),      # CHEBI:545959 accident; Outcome=MONDO is the truth
    "dyslipidemia": frozenset({METABOLITE}),    # CHEBI:16113 accident
    "diarrhoea": frozenset({METABOLITE}),       # CHEBI:18012 accident
    "anaemia": frozenset({METABOLITE}),
    "leukaemia": frozenset({METABOLITE}),
    "nephropathy": frozenset({METABOLITE}),
    "gallstones": frozenset({METABOLITE}),
}


def default_removes_list(surface_lower: str, node_class: str, curie: Optional[str]) -> bool:
    """Adjudicated-drop predicate (recall_fix removes-list stand-in). True => this exact
    (surface, class) grounding was adjudicated spurious and must be dropped globally."""
    return node_class in _KNOWN_SPURIOUS_CLASSES.get(surface_lower, frozenset())


# 2b. RECALL-SAFE CLASS-GATE (Rule C stand-in). Production source:
#     src.grounding_validator.build_class_gate -> class_inconsistent(surface, curie, node_class).
#     Rule C fires when a DISEASE-word surface grounds to a ChEBI metabolite that is NOT a legitimate
#     ChEBI synonym of that CURIE. It is recall-safe by the synonym exception: a real chemical whose
#     name looks disease-ish ('alcohol' is a ChEBI synonym of ethanol) is KEPT. The illustrative
#     version below embeds a tiny disease-surface set + a tiny legit-synonym allow-list to show the
#     shape; production loads disease_surface_terms.json + chebi_legit_synonyms.tsv.
_ILLUSTRATIVE_DISEASE_SURFACES = frozenset({
    "depression", "dyslipidemia", "diarrhoea", "anaemia", "leukaemia", "nephropathy",
    "gallstones", "cirrhosis", "sepsis",
})
# (surface_lower) that is a disease-ish word BUT is a genuine ChEBI chemical synonym -> NEVER drop.
_ILLUSTRATIVE_LEGIT_CHEMICAL = frozenset({"alcohol", "acetate", "glucose", "lactate", "fad"})


def default_class_gate(surface: str, curie: Optional[str], node_class: str) -> bool:
    """Recall-safe class-gate stand-in (Rule C). True => class-inconsistent grounding to DROP.
    Fires ONLY on a disease-word surface grounded to a chemical namespace that is not a known legit
    chemical synonym. Recall-safe: a real chemical (alcohol/acetate/glucose/lactate) is protected."""
    s = surface.strip().lower()
    if node_class == METABOLITE and _family(curie) == "chemical":
        if s in _ILLUSTRATIVE_DISEASE_SURFACES and s not in _ILLUSTRATIVE_LEGIT_CHEMICAL:
            return True
    return False


# (3) SENSE-POLYSEMY SELECTION — per-class domain-trigger lexicons (context signal).
# Production source: src.dict_ner._CLASS_TRIGGERS (the homograph-context-gate vocabularies). Small
# illustrative subset here — the words a class-consistent mention co-occurs with. A namespace-divergent
# overlap is resolved to the class whose triggers uniquely match the sentence.
_CLASS_TRIGGERS: dict[str, frozenset] = {
    METABOLITE: frozenset({
        "serum", "plasma", "blood", "urine", "fecal", "stool", "concentration", "concentrations",
        "level", "levels", "µm", "mmol", "nmol", "metabolite", "metabolites", "metabolism",
        "dietary", "diet", "synthesis", "produced", "production", "measured", "circulating",
    }),
    DRUG: frozenset({"drug", "treatment", "therapy", "dose", "administered", "inhibitor", "statin"}),
    MICROBE: frozenset({
        "strain", "strains", "species", "bacteria", "bacterial", "microbe", "gut", "microbiota",
        "microbiome", "abundance", "colonization", "commensal", "anaerobe", "fermentation",
    }),
    RECEPTOR: frozenset({
        "receptor", "expression", "signaling", "activation", "agonist", "antagonist", "binding",
        "ligand", "phosphorylation", "membrane", "kinase",
    }),
    ENZYME: frozenset({"enzyme", "enzymatic", "catalyzes", "substrate", "cofactor", "hydrolase"}),
    PATHWAY: frozenset({"pathway", "cascade", "cycle", "biosynthesis", "axis", "transduction"}),
    OUTCOME: frozenset({
        "patients", "patient", "disease", "diseases", "risk", "incidence", "prevalence",
        "diagnosis", "severity", "mortality", "symptoms", "clinical", "cohort", "syndrome",
    }),
}

_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789µ")


def _tokens(sentence: str) -> frozenset:
    """Lowercased word tokens of the sentence for the trigger co-occurrence check."""
    out, cur = set(), []
    for ch in (sentence or "").lower():
        if ch in _TOKEN_CHARS:
            cur.append(ch)
        elif cur:
            out.add("".join(cur)); cur = []
    if cur:
        out.add("".join(cur))
    return frozenset(out)


def _context_scores(classes: frozenset, ctx: frozenset) -> dict[str, int]:
    """Per-class count of domain triggers present in the sentence. A class with no trigger lexicon
    scores 0 (never invents a signal)."""
    return {cls: len(ctx & _CLASS_TRIGGERS.get(cls, frozenset())) for cls in classes}


# Result type + the resolver.
# Drop-reason codes (negative-space audit: a drop is EXPERIMENTAL DATA, recorded with gate+reason).
R_REMOVES = "spurious:removes_list"
R_CLASS_GATE = "spurious:class_gate"
R_NER_CLASS = "sense_select:ner_class"
R_CONTEXT = "sense_select:context_trigger"

# Actions.
A_SINGLE = "SINGLE"            # <=1 candidate: nothing to resolve (passthrough)
A_KEEP_ALL = "KEEP_ALL"        # legitimate role polysemy, or recall-safe default when context is silent
A_SELECT_ONE = "SELECT_ONE"    # sense polysemy resolved by context (ner class or triggers)
A_DROP_SPURIOUS = "DROP_SPURIOUS"  # a known-spurious class removed globally; survivors kept


@dataclass(frozen=True)
class ResolvedGrounding:
    """Outcome of resolving a surface's class overlap.

    ``kept``    — surviving ``(node_class, curie)`` groundings (>=1 unless the input was empty).
    ``dropped`` — removed ``(node_class, curie, reason)`` triples (negative-space audit record).
    ``action``  — one of A_SINGLE / A_KEEP_ALL / A_SELECT_ONE / A_DROP_SPURIOUS.
    ``rationale`` — human-readable trace of why this action fired."""
    surface: str
    action: str
    kept: tuple
    dropped: tuple
    rationale: str

    @property
    def kept_classes(self) -> frozenset:
        return frozenset(c for c, _ in self.kept)


def resolve_class_overlap(
    surface: str,
    candidate_classes: list,
    sentence_context: str = "",
    ner_assigned_class: Optional[str] = None,
    *,
    removes_list: Callable[[str, str, Optional[str]], bool] = default_removes_list,
    class_gate: Callable[[str, Optional[str], str], bool] = default_class_gate,
) -> ResolvedGrounding:
    """Resolve a surface's multi-class groundings CONTEXT-AWARELY (never a blanket global dedup).

    ``candidate_classes`` — list of ``(node_class_value, curie)`` (the shape of ``NerSpan.candidates``).
    ``sentence_context``  — the source sentence (the context signal for sense-polysemy selection).
    ``ner_assigned_class``— the class the span was tagged as in situ (the model path's ``hinted_class``);
                            None on the dict path, where no single in-situ class exists.
    ``removes_list`` / ``class_gate`` — injectable seams onto the production drop machinery
                            (recall_fix removes-list + build_class_gate Rule C). Defaults are the
                            illustrative stand-ins above.

    Order of operations (positive-system action router; recall-safe DEFAULT-KEEP when nothing matches):
      0. <=1 candidate                              -> A_SINGLE (passthrough).
      1. DROP known-spurious groundings (global)    -> removes_list OR class_gate fires.
         Never drop the LAST survivor: if every candidate is flagged, keep them all (recall floor).
      2. Legitimate ROLE polysemy on survivors      -> A_KEEP_ALL (simvastatin = Drug+Metabolite).
      3. SENSE polysemy (namespace-divergent):
         3a. ner_assigned_class among survivors     -> A_SELECT_ONE by the in-situ tag.
         3b. unique context-trigger winner          -> A_SELECT_ONE by domain triggers.
         3c. context silent / tie                   -> A_KEEP_ALL (recall-safe default; defer downstream).
"""
    surf_l = (surface or "").strip().lower()
    cands = [(str(c), cu) for c, cu in (candidate_classes or [])]

    # 0. Nothing to resolve.
    if len(cands) <= 1:
        return ResolvedGrounding(surface, A_SINGLE, tuple(cands), (),
                                 "single candidate — nothing to resolve")

    dropped: list = []

    # 1. DROP known-spurious groundings (global, permanent). Positive/recall-safe: only the
    #    adjudicated removes-list or the recall-safe class-gate can drop; a blanket dedup cannot.
    survivors: list = []
    for cls, cu in cands:
        if removes_list(surf_l, cls, cu):
            dropped.append((cls, cu, R_REMOVES))
        elif class_gate(surface, cu, cls):
            dropped.append((cls, cu, R_CLASS_GATE))
        else:
            survivors.append((cls, cu))

    # Recall floor: NEVER drop the last survivor. If everything was flagged spurious (pathological),
    # keep the originals rather than emit a classless entity — a wrongly-dropped real entity is lost.
    if not survivors:
        return ResolvedGrounding(surface, A_KEEP_ALL, tuple(cands), (),
                                 "all candidates flagged spurious — recall floor keeps originals")

    if len(survivors) == 1:
        return ResolvedGrounding(
            surface, A_DROP_SPURIOUS, tuple(survivors), tuple(dropped),
            f"dropped {len(dropped)} known-spurious grounding(s); one class survives")

    classes = frozenset(c for c, _ in survivors)

    # 2. Legitimate ROLE polysemy -> KEEP ALL survivors (must precede any SELECT so simvastatin's
    #    {Drug, Metabolite} is never collapsed to a single class by an ner tag or a context trigger).
    if is_legit_role_polysemy(classes, survivors):
        action = A_DROP_SPURIOUS if dropped else A_KEEP_ALL
        return ResolvedGrounding(
            surface, action, tuple(survivors), tuple(dropped),
            "legitimate role polysemy (same entity, one namespace family) — keep all classes")

    # 3. SENSE polysemy (namespace-divergent survivors, or a non-keep-listed class set): SELECT ONE.
    # 3a. In-situ NER class wins when it is one of the survivors (the class the span was tagged as).
    if ner_assigned_class in classes:
        selected = [(c, cu) for c, cu in survivors if c == ner_assigned_class]
        for c, cu in survivors:
            if c != ner_assigned_class:
                dropped.append((c, cu, R_NER_CLASS))
        return ResolvedGrounding(
            surface, A_SELECT_ONE, tuple(selected), tuple(dropped),
            f"sense polysemy resolved by in-situ NER class = {ner_assigned_class!r}")

    # 3b. Otherwise score the survivor classes by domain-trigger overlap; a UNIQUE positive max wins.
    ctx = _tokens(sentence_context)
    scores = _context_scores(classes, ctx)
    best = max(scores.values())
    winners = [c for c, s in scores.items() if s == best]
    if best > 0 and len(winners) == 1:
        win = winners[0]
        selected = [(c, cu) for c, cu in survivors if c == win]
        for c, cu in survivors:
            if c != win:
                dropped.append((c, cu, R_CONTEXT))
        return ResolvedGrounding(
            surface, A_SELECT_ONE, tuple(selected), tuple(dropped),
            f"sense polysemy resolved by context triggers -> {win!r} (score {best})")

    # 3c. Context silent or tied -> recall-safe DEFAULT-KEEP. This is the CONSCIOUSLY-NAMED default:
    #     keep every survivor and let the downstream LLM validator + Stage-B RE resolve precision.
    action = A_DROP_SPURIOUS if dropped else A_KEEP_ALL
    return ResolvedGrounding(
        surface, action, tuple(survivors), tuple(dropped),
        "sense polysemy but context is silent/tied — recall-safe default keeps all survivors")


__all__ = [
    "ResolvedGrounding", "resolve_class_overlap",
    "is_legit_role_polysemy", "default_removes_list", "default_class_gate",
    "A_SINGLE", "A_KEEP_ALL", "A_SELECT_ONE", "A_DROP_SPURIOUS",
    "R_REMOVES", "R_CLASS_GATE", "R_NER_CLASS", "R_CONTEXT",
    "DRUG", "METABOLITE", "MICROBE", "RECEPTOR", "ENZYME", "PATHWAY", "OUTCOME",
]

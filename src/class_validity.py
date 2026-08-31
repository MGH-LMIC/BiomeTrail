"""CLASS-UNIT VALIDITY — 클래스 단위 타당성 검증.

What gap this closes. The pipeline validates `surface -> CURIE` ("does this span denote this
identifier in this sentence?") and never validates `surface -> CLASS` ("is this thing a
Metabolite?"). The two are independent, and the second is unguarded. Measured consequence, 2026-08-10:
the TRANCHE-1 pair census admitted `carbapenem` (an antibiotic DRUG), `azoxymethane` (a laboratory
carcinogen used to INDUCE tumours) and `integrin` (a protein family, on a LIPIDMAPS lipid id) into
`metabolites.json`. Its own note reads "every judged surface CORRECT, blind, with corpus sentences"
— and the judge was not wrong. `carbapenem -> HMDB:HMDB0249611` is a correct chemical binding.
Nobody asked whether carbapenem is a metabolite.

The first design was refuted before it was built, and that refutation is the design.
The obvious rule is distributional: read (prefix -> class) shares off the mirror and treat a tiny
minority as an error. The mirror says CHEBI is 91.4% Metabolite / 8.6% Drug, GO is 91.3% Pathway /
8.7% Complex, and UniProtKB is 90.6% Receptor / 9.2% Cytokine / **0.2% Metabolite (20 rows)**. That
0.2% looks exactly like an error class. It is not. Those 20 rows are **insulin, ghrelin, IGF-1,
GIP, gastric inhibitory polypeptide** — peptide hormones, proteins by identifier and signalling
ligands by function. A minority-share rule would have deleted insulin. This is the project documentation 2c in its
usual shape: a one-line rule fails exactly where its convention is violated, and peptide hormones
are the violation. **L1 therefore FLAGS and never drops.**

THE LAYERS, each with its own scope, cost and disposition. A finding never crosses layers.

  L0 · IDENTITY        deterministic, $0, DEFECT.  One identifier, two classes. An identifier
                       denotes one thing; two class rows for one CURIE is a data defect with no
                       judgement in it. 42.7% of observed "class collisions" are this, hiding
                       behind a prefix spelling (`UniProt:P46098` vs `UniProtKB:P46098`).
  L1 · ADMISSIBILITY   deterministic, $0, FLAG.    (prefix, class) outside the admissible set.
                       Recall-UNSAFE as a drop — see the peptide-hormone refutation above.
  L2 · semantics       LLM, flag.                  "Does this surface name a {class}?" Class
                       membership is intrinsic to the surface, so this needs NO sentence, which
                       makes it cacheable per (surface, class) rather than per occurrence. It is
                       the ONLY layer that can see `carbapenem` — the mirror asserts Metabolite
                       consistently and contradicts itself nowhere.
  L3 · ONTOLOGY ROLE   deterministic, $0, FLAG.    The identifier's own ontology asserts a role
                       incompatible with our class (ChEBI `has_role` drug/antibiotic on something
                       we call a Metabolite). Infrastructure exists: `app/backend/chebi_roles.py`.

DISPOSITION RULE, and it is the load-bearing one. Only L0 is a defect. L1/L2/L3 FLAG and route to a
judge; nothing here auto-drops. The asymmetry is measured elsewhere in this project: a false KEEP is
filtered downstream at $0.000192/pair, a false DROP is permanent and invisible. Bucket C below
(`atorvastatin` as both Drug and Metabolite) proves "anomaly" and "legitimate duality" are
indistinguishable without domain knowledge.

RULE SHAPE, named before it was chosen (both are deliberate, neither is a default):
  · L1 is a POSITIVE system — enumerate admissible (prefix, class) pairs, everything else flags.
    Chosen because the class set is bounded (12) and the prefix set is bounded (12), so the
    admissible set is enumerable in a sitting and each addition is a conscious decision.
  · L2 is unbounded by construction (any surface, any class) and therefore belongs to the LLM tier.
    Enumerating "all surfaces that are metabolites" is not a finite task.
"""
from __future__ import annotations

import collections
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Sequence

#: Prefix spellings that denote the SAME namespace. The mirror carries both `UniProt:` and
#: `UniProtKB:` for identical accessions, and they were assigned DIFFERENT node classes
#: (Receptor vs Transporter for `5-ht3a` -> P46098). Normalising first is what turns a
#: "semantic class collision" into the data defect it actually is.
PREFIX_ALIASES: dict[str, str] = {
    "UniProt": "UniProtKB",
    "uniprot": "UniProtKB",
    "UNIPROT": "UniProtKB",
}

#: POSITIVE SYSTEM (see module docstring). Every (prefix -> admissible classes) pair we accept.
#: A prefix absent here flags for every class; a class absent from a listed prefix flags.
#: Derived from the mirror's own measured distribution 2026-08-11, then pruned by hand — the
#: minorities kept are the ones with a stated reason, which is what makes this an enumeration
#: rather than a threshold.
ADMISSIBLE_PREFIX_CLASSES: dict[str, frozenset[str]] = {
    "NCBITaxon":    frozenset({"Microbe"}),
    "MONDO":        frozenset({"Outcome"}),
    "DOID":         frozenset({"Outcome"}),
    "HP":           frozenset({"Outcome"}),
    "EC":           frozenset({"Enzyme"}),
    "Reactome":     frozenset({"Pathway"}),
    "WikiPathways": frozenset({"Pathway"}),
    "LIPIDMAPS":    frozenset({"Metabolite"}),
    "HMDB":         frozenset({"Metabolite"}),
    # ChEBI legitimately covers both: 91.4% Metabolite / 8.6% Drug in the mirror. A compound is
    # a drug by ROLE, not by structure, so the same identifier can be either depending on how the
    # sentence uses it. L3 is what separates them; L1 must not.
    "CHEBI":        frozenset({"Metabolite", "Drug"}),
    # GO carries biological process (Pathway) AND cellular component (Complex): 91.3% / 8.7%.
    "GO":           frozenset({"Pathway", "Complex"}),
    # `Metabolite` is admissible here and that is not a typo. It is 0.2% of UniProtKB rows and
    # every one of them is a PEPTIDE HORMONE — insulin, ghrelin, IGF-1, GIP. They are proteins by
    # identifier and signalling ligands by function. Removing this entry deletes insulin.
    "UniProtKB":    frozenset({"Receptor", "Cytokine", "Metabolite",
                               "TranscriptionFactor", "Transporter", "Enzyme"}),
}

#: The adversarial set, pre-registered BEFORE any measurement runs (the project documentation 2c: measure the arm
#: the convention says cannot happen). If a future tightening of L1 flags any of these as an error,
#: the rule is recall-unsafe and must be re-scoped rather than shipped.
RECALL_CANARIES: tuple[str, ...] = (
    "insulin", "ghrelin", "igf-1", "gip", "gastric inhibitory polypeptide",
    "atorvastatin", "adalat",          # Drug/Metabolite duality — a decision, not an error
)


@dataclass(frozen=True)
class Finding:
    layer: str            # "L0" | "L1" | "L2" | "L3"
    disposition: str      # "DEFECT" (deterministic) | "FLAG" (routes to a judge)
    surface: str
    curie: str
    asserted_class: str
    reason: str
    detail: dict = field(default_factory=dict)


def normalize_curie(curie: str) -> str:
    """Collapse alias prefixes so identity comparisons see one namespace.

    `UniProt:P46098` and `UniProtKB:P46098` are the same protein. Comparing them raw makes a
    single mis-classified accession look like two entities that merely happen to collide.
"""
    if ":" not in curie:
        return curie
    pfx, local = curie.split(":", 1)
    return f"{PREFIX_ALIASES.get(pfx, pfx)}:{local}"


def curie_prefix(curie: str) -> str:
    pfx = curie.split(":", 1)[0] if ":" in curie else ""
    return PREFIX_ALIASES.get(pfx, pfx)


# L0 — one identifier, two classes. A DEFECT, with no judgement in it.
#: Class pairs that ONE identifier may legitimately carry. Positive enumeration; a pair absent
#: here is a defect, a pair listed here is a flag.
#: This set exists because the census refuted the first version of l0. L0 was written as
#: "one identifier, two classes, no judgement in it" and the pre-registered canary `adalat`
#: (nifedipine, CHEBI:7565, carried as BOTH Drug and Metabolite) came back a hard DEFECT. It is
#: not one: a compound is a drug by ROLE and a metabolite by STRUCTURE, and ChEBI supports both
#: senses of the same identifier. The canary fired on its author's over-claim, which is what a
#: pre-registered canary is for. The claim is now narrowed rather than the canary silenced.
LEGITIMATE_DUAL_CLASSES: frozenset[frozenset[str]] = frozenset({
    frozenset({"Drug", "Metabolite"}),
})


def find_identity_conflicts(rows: Iterable[tuple[str, str, str]]) -> list[Finding]:
    """`rows` = (node_class, surface_lower, curie). Yields one Finding per conflicting CURIE.

    An identifier denotes one entity, so it carries one class — EXCEPT where two classes are two
    ROLES of the same entity (`LEGITIMATE_DUAL_CLASSES`). Those downgrade to FLAG; everything else
    is a DEFECT with no judgement in it.
"""
    by_curie: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)
    for cls, surf, cur in rows:
        by_curie[normalize_curie(cur)].add((cls, surf))
    out: list[Finding] = []
    for cur, pairs in by_curie.items():
        classes = {c for c, _ in pairs}
        if len(classes) < 2:
            continue
        surfaces = sorted({s for _, s in pairs})
        dual = frozenset(classes) in LEGITIMATE_DUAL_CLASSES
        out.append(Finding(
            layer="L0", disposition="FLAG" if dual else "DEFECT",
            surface=surfaces[0], curie=cur,
            asserted_class="|".join(sorted(classes)),
            reason=("two ROLES of one entity (%s) — a decision, not an error"
                    % "/".join(sorted(classes))) if dual else
                   ("one identifier carries %d classes; an identifier denotes one entity"
                    % len(classes)),
            detail={"classes": sorted(classes), "surfaces": surfaces[:8],
                    "n_surfaces": len(surfaces), "legitimate_dual": dual},
        ))
    return sorted(out, key=lambda f: f.curie)


# L0b — one SURFACE, two classes, DIFFERENT identifiers. FLAGS (homonymy is real).
def find_surface_class_collisions(rows: Iterable[tuple[str, str, str]]) -> list[Finding]:
    """Same surface, ≥2 classes, and NOT the same identifier underneath.

     This is the layer that catches `integrin`, and nothing else does. It resolves to
    `LIPIDMAPS:LMPK12110897` as a Metabolite and `UniProtKB:O75578` as a Receptor — two genuinely
    different identifiers, each with an admissible prefix for its class. L0 sees no identity
    conflict (different CURIEs) and L1 sees no inadmissible pair. Only the surface tells you a
    protein family has been given a lipid identity.

    FLAG, never DEFECT: homonymy is real and common in this domain. A surface can legitimately
    name a receptor and the pathway named after it. The output is a disambiguation worklist, and
    the honest resolution for some rows is "both, context decides" — which is TIER-2 by
    construction, not an error to delete.
"""
    by_surface: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)
    for cls, surf, cur in rows:
        by_surface[surf].add((cls, normalize_curie(cur)))
    out: list[Finding] = []
    for surf, pairs in by_surface.items():
        classes = {c for c, _ in pairs}
        curies = {u for _, u in pairs}
        if len(classes) < 2 or len(curies) < 2:
            continue          # single class, or an identity conflict L0 already owns
        out.append(Finding(
            layer="L0b", disposition="FLAG", surface=surf, curie="|".join(sorted(curies)),
            asserted_class="|".join(sorted(classes)),
            reason="one surface denotes %d classes via %d distinct identifiers" % (
                len(classes), len(curies)),
            detail={"classes": sorted(classes), "curies": sorted(curies)},
        ))
    return sorted(out, key=lambda f: f.surface)


# L1 — (prefix, class) outside the enumerated admissible set. FLAGS. Never drops.
def find_prefix_class_violations(rows: Iterable[tuple[str, str, str]]) -> list[Finding]:
    out: list[Finding] = []
    for cls, surf, cur in rows:
        pfx = curie_prefix(cur)
        admissible = ADMISSIBLE_PREFIX_CLASSES.get(pfx)
        if admissible is None:
            out.append(Finding(
                layer="L1", disposition="FLAG", surface=surf, curie=cur, asserted_class=cls,
                reason=f"prefix {pfx!r} is not in the admissible enumeration",
                detail={"prefix": pfx}))
        elif cls not in admissible:
            out.append(Finding(
                layer="L1", disposition="FLAG", surface=surf, curie=cur, asserted_class=cls,
                reason=f"class {cls!r} not admissible for prefix {pfx!r}",
                detail={"prefix": pfx, "admissible": sorted(admissible)}))
    return out


# L3 — the identifier's own ontology contradicts our class. WIRED 2026-08-19.
#
# This layer was declared in the module docstring and had no implementing function. It is
# DECLARED-NOT-WIRED in the layer table of the very instrument the section exists
# to describe — the docstring named the layer, named its cost, named its disposition, and even
# named the infrastructure (`app/backend/chebi_roles.py`), and nothing called any of it. It was
# found because an operator opened the served graph and read `zinc · Metabolite · CHEBI:27363`
# off the entity card, next to the ChEBI roles that say `micronutrient / food component /
# nutrient` and say nothing about metabolism.
#
# The obvious predicate is recall-catastrophic and was measured before being rejected.
# "Flag a CHEBI Metabolite whose role closure lacks the role `metabolite`" flags **7 of 7** recall
# canaries — butyrate, acetate, propionate, lithocholic acid, indole, TMAO, p-cresyl sulfate — and
# would have deleted the short-chain fatty acid lane this project is built on. ChEBI does not use a
# bare `metabolite` role at all. It uses ORGANISM-QUALIFIED ones: `human metabolite`,
# `bacterial metabolite`, `fungal metabolite`, `Escherichia coli metabolite`, `gut flora
# metabolite`, `mouse metabolite`, `Saccharomyces cerevisiae metabolite`.
#
# The shipped predicate therefore asks whether ANY role in the closure ENDS IN "metabolite".
# Measured on the same two arms: 7/7 canaries pass, and zinc, calcium, magnesium, selenium,
# arsenic, oxygen and mercury flag.
#
# And the answer is not uniform across elements, which is why this flags rather than drops.
# ChEBI asserts `bacterial metabolite` / `Escherichia coli metabolite` on IRON, COPPER and WATER,
# and `fungal metabolite` on POTASSIUM. Those are ChEBI's considered positions, not artefacts, and
# an element-name blocklist — the rule shape this layer was nearly given — would have overridden
# them with a hand-written list. Deferring to the ontology is the whole point of an L3.
#
# THREE OUTCOMES, and the third is not a violation:
#   · closure contains a `* metabolite` role      -> consistent, no finding
#   · roles recorded, none of them a metabolite   -> FLAG
#   · NO roles recorded for the identifier at all -> UNASSESSABLE, no finding. Silence is absence
#     of evidence, not evidence of absence — the same rule the forest plot's ANTAGONIZES band
#     applies. `cadmium` and `lead` land here and are reported separately, never as violations.

#: Roles whose presence CONFIRMS metabolite membership. Suffix match on the closure, because ChEBI
#: qualifies every one of them by organism and the qualifier set is open.
_METABOLITE_ROLE_SUFFIX = "metabolite"

#: L3 is scoped to prefixes whose ontology we actually parse. ChEBI only, today.
_L3_PREFIXES = frozenset({"CHEBI"})


def _role_closure(curie: str) -> list[str] | None:
    """Every role name ChEBI asserts on `curie`, direct + inherited. None when unparseable."""
    try:
        from app.backend.chebi_roles import roles_for
    except Exception:                                     # ontology dump absent in this checkout
        return None
    rec = roles_for(curie)
    if not rec:
        return None
    return [str(r).lower() for r in (list(rec.get("direct") or []) + list(rec.get("inherited") or []))]


def find_ontology_role_violations(rows: Iterable[tuple[str, str, str]]) -> list[Finding]:
    """L3 — we call it a Metabolite and its own ontology records roles, none of them metabolic.

    FLAGS. Never drops: `oxygen` flags here and is a substrate of respiration, which is a judgement
    a role list cannot make. The finding says the ontology does not corroborate the class, which is
    a question for a judge, not a verdict.
"""
    out: list[Finding] = []
    for cls, surface, curie in rows:
        if cls != "Metabolite" or curie_prefix(curie) not in _L3_PREFIXES:
            continue
        closure = _role_closure(normalize_curie(curie))
        if not closure:                                   # unassessable, per the docstring
            continue
        if any(r.endswith(_METABOLITE_ROLE_SUFFIX) for r in closure):
            continue
        out.append(Finding(
            layer="L3", disposition="FLAG", surface=surface, curie=curie, asserted_class=cls,
            reason="ChEBI records roles for this identifier and none of them is a metabolite role",
            detail={"roles": sorted(set(closure))[:12]}))
    return out


# L2 — the semantic question, prepared for the judge. Context-FREE by construction.
#: The 12 classes a judge may choose from. Enumerated here so the judge picks a TARGET rather
#: than merely rejecting — "not a Metabolite" is not actionable; "it is a Cytokine" is.
JUDGE_CLASSES: tuple[str, ...] = (
    "Microbe", "Metabolite", "Drug", "Receptor", "Enzyme", "Transporter",
    "TranscriptionFactor", "Cytokine", "Complex", "Pathway", "Outcome", "Host",
)

#: Field conventions a generic chemist would get WRONG on this corpus. Without these the judge
#: applies textbook chemistry and mis-rejects things this schema deliberately admits.
SCHEMA_CONVENTIONS = """\
CONVENTIONS OF THIS SCHEMA (apply these, not generic textbook chemistry):

- CLASSIFY BY ORIGIN, NOT BY HOW THIS CORPUS USES IT. If ANY metabolic process produces the
  compound -- host metabolism, microbial metabolism, or xenobiotic biotransformation -- it is a
  Metabolite, even when the papers administer it as a reagent or an intervention. Record the
  corpus role in WHY; it does not change the class.

  WORKED CONTRAST, and these two differ on exactly one axis:
    azoxymethane ORIGIN: formed in vivo from 1,2-dimethylhydrazine by hepatic metabolism
                    (DMH -> azomethane -> azoxymethane -> methylazoxymethanol)
                    ROLE: administered to induce colon tumours
                    => Metabolite. The role does not demote it.
    dextran sulfate ORIGIN: industrially synthesised; no metabolism produces it
                    ROLE: administered to induce colitis
                    => NOT a Metabolite. Same role, opposite class.
  Role alone cannot separate those two. Origin can. Ask origin first.

- Peptide hormones (insulin, ghrelin, IGF-1, GIP) ARE admitted as Metabolite here: they are
  proteins by identifier and signalling ligands by function. Do not reject them.
- Lipopolysaccharide and short-chain fatty acids ARE Metabolite, though one is a macromolecule
  and the other a compound CLASS rather than a single compound.
- Drug vs Metabolite is a ROLE distinction, not a structural one. The same compound can be both
  (atorvastatin). If both apply, say so and name the discriminator. A natural-product antibiotic
  is BOTH a microbial secondary metabolite and a drug (thienamycin, the founding carbapenem, is
  made by *Streptomyces cattleya*).
- A receptor is antagonised, never "inhibited"; INHIBITS is reserved for enzymes and growth.
- Ontology nodes are often BROADER than the surface. Broader is acceptable in object position;
  it is an error only when a more specific name is present in the sentence itself.
"""

L2_QUESTION = """\
You are classifying a biomedical entity for a microbe-to-host mechanism graph.

SURFACE: {surface!r}
IDENTIFIER: {curie}
ONTOLOGY SAYS THIS IDENTIFIER IS: {label}

HOW THE CORPUS USES IT ({n_sent} sampled sentence(s)):
{sentences}

{conventions}
QUESTION. Which of these classes does the ENTITY named by the surface belong to?
{classes}

Answer about the entity's KIND, not about whether the identifier is chemically correct. An
antibiotic drug, a laboratory reagent used to INDUCE disease, and a protein are each NOT
metabolites even when their identifier is perfectly right.

Reply as: CLASS=<one class> | ALSO=<second class or NONE> | WHY=<one clause citing the ontology \
label or the corpus usage>
"""


def build_l2_prompt(surface: str, curie: str, label: str, sentences: Sequence[str]) -> str:
    """Render one expert-level, BLIND class-adjudication prompt.

     Blind by construction — the asserted class is never shown. An earlier draft asked "is this
    a {asserted_class}?", which anchors the judge on the answer under test and turns adjudication
    into confirmation. The judge names a class independently; agreement is computed afterwards.
    This is the same proposer != verifier rule the pipeline enforces on extraction, applied to
    classification.

     Corpus sentences are supplied even though class membership is context-free in principle.
    Measured in this project: judging a binding in the abstract flipped 4 of 12 verdicts. Usage
    also carries the ROLE — `azoxymethane` is a real chemical, and only the corpus shows it is
    used to INDUCE tumours rather than as a microbial product. Principle says context-free;
    measurement says show the sentences.
"""
    sent_block = "\n".join(f"  {i+1}. {s.strip()[:300]}" for i, s in enumerate(sentences[:5])) \
        or "  (no corpus sentence available — say so in WHY and lower your confidence)"
    return L2_QUESTION.format(
        surface=surface, curie=curie, label=label or "(no label available)",
        n_sent=min(len(sentences), 5), sentences=sent_block,
        conventions=SCHEMA_CONVENTIONS,
        classes="  " + " · ".join(JUDGE_CLASSES),
    )


def build_l2_units(rows: Iterable[tuple[str, str, str]],
                   label_of=lambda c: "") -> list[dict]:
    """One judgeable unit per DISTINCT (surface, class) — not per occurrence.

    Class membership is context-FREE: carbapenem is a drug in every sentence ever written. So the
    judgeable key drops the sentence that `(surface, CURIE, sentence)` grounding validation needs.

     The collapse is relative to the occurrence population, not to the mirror — and the first
    Version of this docstring got that wrong. Run over the mirror the collapse factor is exactly
    **1.00x**, because `grounding` is keyed `PRIMARY KEY (node_class, surface_lower)` and is
    therefore already one row per (surface, class). Measured 2026-08-11: 2,807,342 rows ->
    2,807,342 units. **A whole-mirror L2 census is NOT affordable and must not be proposed as
    one.**

    Where the collapse is real is against the OCCURRENCE populations — the 873,443 sentence-keyed
    validation verdicts, or the 850,252-row candidate pool, where one (surface, class) recurs
    across many sentences. Scope L2 to a targeted population: the L0/L0b worklist, a lexicon
    admission batch, or the distinct (surface, class) pairs actually present in a candidate pool.
    Passing it the mirror is a cost error, not a design.
"""
    seen: set[tuple[str, str]] = set()
    units: list[dict] = []
    for cls, surf, cur in rows:
        k = (surf, cls)
        if k in seen:
            continue
        seen.add(k)
        units.append({
            "surface": surf,
            "curie": cur,
            "asserted_class": cls,          # withheld from the prompt; used only to score
            "prompt": build_l2_prompt(surf, cur, label_of(cur), []),
        })
    return units


#: Population where cross-class mis-types concentrate, and where NO deterministic layer can see
#: them. the schema contract records the shape by name: TGF-beta grounded as
#: `Metabolite -> HMDB:HMDB0258952`, "a cross-class mis-type from the bulk HMDB dump". HMDB is
#: 717,010 surfaces = 25.5% of the mirror, EVERY ONE asserted Metabolite, all from one bulk load.
#: One identifier, one class, an admissible prefix, contradicting nothing — invisible to L0/L0b/L1
#: by construction. This is where L2 earns its cost.
L2_PRIORITY_POPULATION = "HMDB-sourced Metabolite assertions (bulk dump, 717,010 surfaces)"

#: Cheap protein/drug-shaped cues for PRIORITISING which rows to judge first.
#: Measured SENSITIVITY: ~0% on the two known cases. Do not read this as a detector.
#: The first version wrote drug suffixes as `\b(?:penem|cillin|...)\b`, and a leading `\b` cannot
#: match INSIDE a word — so `carbapenem`, the example that motivated this entire module, did not
#: match its own cue. Fixed to suffix form below. But `azoxymethane` still matches nothing and is
#: just as wrong, because no morphological cue exists for "laboratory carcinogen". Cue-screening
#: therefore CANNOT be the discovery instrument for class errors; it can only order a worklist.
#: Report the cue-screen rate and the audit rate separately, never one alone.
_PROTEINISH = re.compile(
    r"(?:\b(?:receptor|kinase|factor|interleukin|integrin|globulin|albumin|hormone|"
    r"peptide|protein|antibody|cytokine|chemokine)\b|\w+ase\b|^(?:il|tnf|tgf|ifn|cd)[-\s]?\d)",
    re.I)
_DRUGISH = re.compile(
    r"(?:cillin|mycin|cycline|penem|conazole|statin|sartan|prazole|tinib|mab)\b|"
    r"\b(?:antibiotic|vaccine|inhibitor)\b", re.I)


def rank_l2_candidates(rows: Iterable[tuple[str, str, str]]) -> list[tuple[str, str, str, str]]:
    """Order the L2 worklist so the most likely mis-types are judged first.

    Returns (priority, surface, curie, cue). Priority is a triage device for spending a finite
    judging budget, NOT a claim about correctness — `carbapenem` matches `penem` and would rank
    high, but `azoxymethane` matches nothing and would rank low while being just as wrong. Report
    both the cue-screened rate and the audit rate, never one alone.
"""
    out = []
    for cls, surf, cur in rows:
        if cls != "Metabolite":
            continue
        if _PROTEINISH.search(surf):
            out.append(("HIGH", surf, cur, "protein-shaped surface asserted as Metabolite"))
        elif _DRUGISH.search(surf):
            out.append(("HIGH", surf, cur, "drug-shaped surface asserted as Metabolite"))
    return sorted(out, key=lambda t: (t[0] != "HIGH", t[1]))


# Driver
def iter_mirror_rows(mirror_path: str, limit: int | None = None
                     ) -> Iterator[tuple[str, str, str]]:
    conn = sqlite3.connect(f"file:{mirror_path}?mode=ro", uri=True)
    q = "SELECT node_class, surface_lower, curie FROM grounding"
    if limit:
        q += f" LIMIT {int(limit)}"
    try:
        yield from conn.execute(q)
    finally:
        conn.close()


def audit(rows: Sequence[tuple[str, str, str]]) -> dict:
    """Run the deterministic layers and return a report. L2 is prepared; L3 now EXECUTES.

     L3 is called here, and that line is the whole point. The layer table above has
    described L3 since this module was written and no caller invoked it, so the instrument built to
    find class errors carried one of its own. Adding the function without adding this call would
    have reproduced the defect exactly.

    `canaries_flagged` is the recall arm and it is reported ALWAYS, including when empty — a zero
    is `0/n`, not "clean". A canary appearing as a DEFECT is a stop-ship;
    appearing as a FLAG is expected for the Drug/Metabolite pair and is not.
"""
    l0 = find_identity_conflicts(rows)
    l0b = find_surface_class_collisions(rows)
    l1 = find_prefix_class_violations(rows)
    l3 = find_ontology_role_violations(rows)

    def _hits(c: str) -> list[str]:
        out = []
        for f in (l0 + l0b + l1 + l3):
            if f.surface == c or c in f.detail.get("surfaces", []):
                out.append(f"{f.layer}:{f.disposition}")
        return out

    canaries = {c: _hits(c) for c in RECALL_CANARIES}
    hard = {c: v for c, v in canaries.items() if any(x.endswith("DEFECT") for x in v)}
    return {
        "n_rows": len(rows),
        "L0_identity_defects": l0,
        "L0b_surface_collisions": l0b,
        "L1_admissibility_flags": l1,
        "L3_ontology_role_flags": l3,
        "canaries": canaries,
        "canaries_hard_failed": hard,
        "recall_safe": not hard,
    }

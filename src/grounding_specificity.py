"""Grounding-specificity gate — the single authority on whether a grounded CURIE is
SPECIFIC enough to be a base-layer node. Rejects CURIEs that resolve to NON-SPECIFIC
ontology nodes; keeps specific leaves AND a curated allow-list of domain functional
classes.

DIKW rationale (the design principle): our edges live at the *Information* layer and
must be built on SPECIFIC grounded entities (the Data base). A chemical CLASS (SCFA, bile
acids) is a *Knowledge*-layer roll-up — gold-validated as NOT base-specific; the
base node is the named member (butyrate, LCA). Only PAMPs the field treats as single
molecular entities (LPS, lipid A) are kept via DOMAIN_KEEP_CHEBI.
But a pharmacological ROLE (agonist/ligand), a generic chemistry CLASS
(metabolite/protein/amine), or a generic biological PROCESS (metabolism/immune
response) is an accidental abstraction that fell into the base layer, carrying no
discriminating information. Reject those so any higher-layer abstraction stays
meaningful (garbage base -> garbage knowledge).

Two REASON CLASSES, exposed as an axis (this is load-bearing for the gold design):

  * TYPE_ERROR  — the CURIE is the wrong KIND of thing (a role, a cellular location, a
                  molecular activity, a taxonomic root). A category error, not a
                  granularity call. Deterministic, high-confidence, validated by
                  scripts/grounding_specificity_diagnostic.py. These never belong in
                  the graph and are pre-filtered out of the gold (no human call needed).
  * GRANULARITY — a REAL entity that is merely too generic for a precise base node (a
                  broad chemical class, a generic process). It is biologically true but
                  belongs to the Knowledge layer as a deliberate roll-up, not as an
                  accidental base edge. This boundary is a judgment the two-axis human
                  gold (`specific_enough_TF`) validates; the gold RETAINS these cases.

Rejected, by mechanism:
  * ChEBI 'role' subtree (CHEBI:50906)               -> agonist/ligand/inhibitor   [TYPE_ERROR]
  * GO cellular_component / molecular_function        -> intracellular/jnk          [TYPE_ERROR]
  * NCBITaxon high-rank root                          -> 'bacteria' = NCBITaxon:2    [TYPE_ERROR]
  * ChEBI generic structural class (>= DESC_THRESHOLD -> metabolite/protein/amine    [GRANULARITY]
        descendants) UNLESS in DOMAIN_KEEP_CHEBI
  * GO biological_process generic roll-up (>=          -> metabolism/immune response  [GRANULARITY]
        DESC_THRESHOLD_GO descendants) UNLESS in DOMAIN_KEEP_GO
and KEEPS specific ChEBI leaves, the curated domain functional-classes, specific GO
biological_process leaves (IL-10 production, bile acid synthesis), specific taxa, and
UniProtKB (specific proteins).

Tunable knobs (recorded per the project's config-as-data discipline; see RUN_CONTEXT):
  DESC_THRESHOLD     = 40         (ChEBI subtree size above which a term is 'generic')
  DESC_THRESHOLD_GO  = 50         (GO-BP subtree size above which a process is a roll-up)
  DOMAIN_KEEP_CHEBI  = {LPS, lipid A}  (PAMPs kept as molecular entities; SCFA/bile = roll-ups)
  DOMAIN_KEEP_GO     = {}         (broad-but-canonical BP endpoints kept; none yet)
All expert-curated for the metabolite-receptor spine scope; the human gold tunes the
two DESC_THRESHOLD_* values (granularity axis). Extend the DOMAIN_KEEP_* allow-lists as
new canonical functional classes / endpoints appear at full scale.

NOTE: production wiring (into the emit chokepoint — spine_ontology.validate_edge /
span_cleanup.object_hygiene_ok) is REVIEW-GATED. This module is the logic + a reusable
classifier; aspect_gate_filter and remake_gold_specific consume it so there is ONE
source of truth for "is this specific" (no divergent generic-term lists).
"""
from __future__ import annotations

import functools
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from src.config import BRANDNAME_DENY, SEMANTIC_GATE_CONFIG, TAXONOMY_DUMPS_DIR, TAXONOMY_NODES_DMP
from src.hyperparams_config import HP, resolve_flag

_ROOT = Path(__file__).resolve().parents[1]
_DUMPS = _ROOT / TAXONOMY_DUMPS_DIR

CHEBI_ROLE_ROOT = "CHEBI:50906"          # 'role'
DESC_THRESHOLD = HP.Grounding.DESC_THRESHOLD          # was 40
DESC_THRESHOLD_GO = HP.Grounding.DESC_THRESHOLD_GO    # was 50
# Curated domain functional-classes — intentional Knowledge-layer aggregations the
# microbiome literature treats as units; kept even though they are ChEBI classes.
DOMAIN_KEEP_CHEBI = {
    # GOLD-VALIDATED: the expert labeled SCFA / MCFA / bile acid
    # specific_enough=FALSE (they are chemical CLASSES — the base-specific node is the named
    # molecule butyrate / caproate / LCA; the class is a Knowledge-layer roll-up reached from
    # its members). Only PAMPs the field treats as single molecular entities stay: LPS
    # (human specific_enough=TRUE x3) + lipid A (its bioactive core). SCFA/MCFA/bile now fall
    # through to the ChEBI generic-class rule (granularity), matching the expert's threshold.
    # CONSEQUENCE: class-level edges (scfas->GPR43, bile acid->FXR) move to the roll-up tier;
    # the specific-molecule edges (butyrate->FFAR3, LCA->FXR) remain in the precise base.
    "CHEBI:16412",   # lipopolysaccharide (LPS)
    "CHEBI:25051",   # lipid A
}
# Broad-but-canonical GO biological_process endpoints to keep despite large subtrees.
# Empty by default: the slice's broad BP terms (metabolism/immune response/gene
# expression/homeostasis) are exactly the roll-ups we want to flag; specific endpoints
# (IL-10 production, bile acid synthesis) are already low-descendant and pass. Extend
# only when the human gold shows a broad term is a load-bearing endpoint.
DOMAIN_KEEP_GO: set[str] = set()
GO_REJECT_NS = {"cellular_component", "molecular_function"}
TAXON_ROOTS = {  # ranks at/above domain — too generic to be an entity
    "NCBITaxon:1", "NCBITaxon:2", "NCBITaxon:2157", "NCBITaxon:2759",
    "NCBITaxon:10239", "NCBITaxon:131567",
}

# --- Taxonomic-Rank Gate ----------------------------------------------------------
# The descendant-threshold machinery covers ChEBI/GO/MONDO but NOT NCBITaxon (no taxon hierarchy is
# loaded). The served-gold measurement showed 15 of 20 residual specificity FPs are microbes grounded
# to a rank ABOVE genus (firmicutes=kingdom, clostridia=class, lachnospiraceae=family) — a real entity
# but not a SPECIFIC one. This gate rejects them using the REAL NCBI rank from nodes.dmp. Positive
# enumeration (project rule shape): list the above-genus ranks to REJECT; everything else (genus,
# species, strain, subspecies, serogroup, no rank, clade, unknown/missing) is KEPT — recall-safe by
# construction (validated: 0 of the 48 truly-specific microbe groundings in the served gold are above
# genus). Config-gated via SemanticConfig.reject_high_rank_taxa (default off = parity).
#
# Lane 2 gate-fix (2026-07-11, negative-space drop-audit): the FAMILY group + all finer above-genus
# ranks (subtribe/tribe/subfamily/family/superfamily) are REMOVED from the reject set — the audit
# proved family-rank microbes are legitimate DIRECT producer/associator subjects (Lachnospiraceae->
# butyrate, Enterobacteriaceae->IBD) that this gate false-dropped. The boundary is now "ORDER-rank and
# ABOVE = reject" (order/class/phylum/kingdom stay dropped, still context-free over-broad); family and
# below pass through to the LLM tier, matching the project documentation's "a deterministic gate drops ONLY context-
# FREE-certain". Reversible via EVIDENCE_GRAPH_SEMANTIC_GATE=off (the whole rank gate's kill switch).
TAXON_RANKS_ABOVE_GENUS = frozenset({
    "parvorder", "infraorder", "suborder", "order", "superorder",
    "subcohort", "cohort",
    "infraclass", "subclass", "class", "superclass",
    "subphylum", "phylum", "superphylum",
    "subkingdom", "kingdom", "superkingdom",
    "domain", "realm", "acellular root", "cellular root",
})
_NODES_DMP = _ROOT / TAXONOMY_NODES_DMP


@functools.lru_cache(maxsize=1)
def _high_rank_taxids() -> frozenset:
    """The set of NCBI taxids whose rank is ABOVE genus (``TAXON_RANKS_ABOVE_GENUS``), parsed once
    from nodes.dmp (~2.84M rows -> ~23k above-genus ids, ~1MB). Absent file => empty set (the gate
    degrades to a no-op — recall-safe, never a crash)."""
    if not _NODES_DMP.exists():
        return frozenset()
    out = set()
    with _NODES_DMP.open(encoding="utf-8") as fh:
        for line in fh:
            parts = line.split("|", 3)
            if len(parts) >= 3 and parts[2].strip() in TAXON_RANKS_ABOVE_GENUS:
                out.add(parts[0].strip())
    return frozenset(out)


def taxon_rank_above_genus(curie: str | None) -> bool:
    """True iff ``curie`` is an NCBITaxon node whose real NCBI rank is broader than genus (family /
    order / class / phylum / kingdom / ...). Genus / species / strain / serogroup / no-rank / clade /
    unknown / non-NCBITaxon => False (KEEP)."""
    if not curie or not curie.startswith("NCBITaxon:"):
        return False
    return curie.split(":", 1)[1].strip() in _high_rank_taxids()


# --- Rank TAG (2026-07-12, operator-approved after the re-audit) --------------------------------------
# Measured: 70.9% of high-rank Microbe->Metabolite pairs are SOLE-carriers (the coarse taxon is the only
# microbe named), so dropping family/order/class/phylum taxa destroys real evidence. Go-forward: KEEP them
# and attach a rank TAG (the roll-up sub-layer) so the serve/Neo4j layer filters or rolls them up ('high-
# level + detailed info hand in hand'). The tag covers the FAMILY group too (permitted since Lane 2), so
# the map is a SUPERSET of the drop set _high_rank_taxids (which stays order-and-above for the legacy drop).
_FAMILY_GROUP_RANKS = frozenset({"subtribe", "tribe", "subfamily", "family", "superfamily"})
_ALL_ABOVE_GENUS_RANKS = _FAMILY_GROUP_RANKS | TAXON_RANKS_ABOVE_GENUS


@functools.lru_cache(maxsize=1)
def _above_genus_rank_map() -> dict:
    """{taxid: rank} for every NCBI taxon whose rank is ABOVE genus (family-group + order-and-above),
    parsed once from nodes.dmp (~44k ids). The rank-TAG source. Absent file => empty (tag is a no-op)."""
    if not _NODES_DMP.exists():
        return {}
    out: dict = {}
    with _NODES_DMP.open(encoding="utf-8") as fh:
        for line in fh:
            parts = line.split("|", 3)
            if len(parts) >= 3 and parts[2].strip() in _ALL_ABOVE_GENUS_RANKS:
                out[parts[0].strip()] = parts[2].strip()
    return out


def taxon_rank(curie: str | None) -> str | None:
    """The NCBI rank string ('family'/'order'/'class'/'phylum'/'kingdom'/...) for an NCBITaxon endpoint
    ABOVE genus rank — the roll-up TAG the serve layer filters/rolls-up by. None for a genus-or-finer
    taxon (the specific base tier), a non-NCBITaxon CURIE, or an unknown taxid."""
    if not curie or not curie.startswith("NCBITaxon:"):
        return None
    return _above_genus_rank_map().get(curie.split(":", 1)[1].strip())

# --- Outcome ontologies (MONDO / DOID) ---------------------------------------------------------
# : the gate previously had NO Outcome branch, so disease CURIEs fell through to
# "specific_other" and were ALWAYS kept — "disease" (MONDO:0000001) and broad roll-ups like
# "cancer" / "inflammatory disease" passed straight into the graph. Same descendant mechanism as
# the GO roll-up rule; threshold calibrated below (disease ontologies are large, ~61k/14.7k terms).
_OBO_FILES = {"MONDO": _DUMPS / "mondo.obo", "DOID": _DUMPS / "doid.obo"}
DISEASE_ROOTS = {
    "MONDO:0000001",            # 'disease or disorder' (root)
    "MONDO:0700096",            # 'human disease'
    "MONDO:0021199",            # 'disease by anatomical system'
    "DOID:4",                   # 'disease' (root)
    "DOID:7",                   # 'disease of anatomical entity'
}
DESC_THRESHOLD_DISEASE = HP.Grounding.DESC_THRESHOLD_DISEASE  # was 150; MONDO/DOID subtree size above which an outcome is a generic class
IC_GENERIC_THRESHOLD = HP.Grounding.IC_GENERIC_THRESHOLD      # was 0.40; Seco intrinsic IC below which a term is a generic roll-up (audit)

# Belt-and-suspenders surface blocklist: broad terms a curator would never accept as a precise
# Outcome/Pathway node, caught regardless of how (or whether) they grounded. Positive enumeration.
GENERIC_SURFACES = frozenset({
    "disease", "diseases", "disorder", "disorders", "syndrome", "illness", "condition",
    "inflammation", "infection", "infections", "injury", "toxicity", "pathology", "pathogenesis",
    "cancer", "cancers", "carcinoma", "tumor", "tumour", "tumors", "neoplasm", "neoplasia",
    "malignancy", "dysfunction", "dysbiosis", "abnormality", "complications", "symptoms",
    "metabolism", "homeostasis", "immunity", "immune response", "signaling", "signalling",
    "molecule", "metabolite", "metabolites", "compound", "ion", "ions", "protein", "proteins",
    "enzyme", "receptor", "pathway", "process", "function", "activity", "response",
})

# classify() reason -> axis. See module docstring for the TYPE_ERROR vs GRANULARITY
# distinction (it drives both the shipped-graph drop and the gold-sampling retain).
TYPE_ERROR_REASONS = {"chebi_role_class", "go_cellular_component",
                      "go_molecular_function", "taxon_root", "disease_root"}
GRANULARITY_REASONS = {"chebi_generic_class", "go_generic_bp", "go_generic_slim", "disease_generic_class"}


@functools.lru_cache(maxsize=1)
def _chebi():
    parents, children = {}, {}
    cur = None
    obo = _DUMPS / "chebi.obo"
    if not obo.exists():            # dump-optional: degrade to "can't tell" (keeps everything)
        return parents, children
    for line in obo.open(encoding="utf-8"):
        line = line.rstrip()
        if line == "[Term]":
            cur = None
        elif line.startswith("id: CHEBI:"):
            cur = line[4:].strip()
        elif line.startswith("is_a:") and cur:
            p = line.split()[1]
            parents.setdefault(cur, set()).add(p)
            children.setdefault(p, set()).add(cur)
    return parents, children


@functools.lru_cache(maxsize=1)
def _go_ns():
    ns, cur = {}, None
    obo = _DUMPS / "go-basic.obo"
    if not obo.exists():
        return ns
    for line in obo.open(encoding="utf-8"):
        line = line.rstrip()
        if line == "[Term]":
            cur = None
        elif line.startswith("id: GO:"):
            cur = line[4:].strip()
        elif line.startswith("namespace:") and cur:
            ns[cur] = line.split(":", 1)[1].strip()
    return ns


@functools.lru_cache(maxsize=1)
def _go_children():
    children = {}
    cur = None
    obo = _DUMPS / "go-basic.obo"
    if not obo.exists():
        return children
    for line in obo.open(encoding="utf-8"):
        line = line.rstrip()
        if line == "[Term]":
            cur = None
        elif line.startswith("id: GO:"):
            cur = line[4:].strip()
        elif line.startswith("is_a:") and cur:
            children.setdefault(line.split()[1], set()).add(cur)
    return children


@functools.lru_cache(maxsize=200_000)
def _has_role_ancestor(curie: str) -> bool:
    parents, _ = _chebi()
    seen, stack = set(), [curie]
    while stack:
        x = stack.pop()
        for p in parents.get(x, ()):
            if p == CHEBI_ROLE_ROOT:
                return True
            if p not in seen:
                seen.add(p); stack.append(p)
    return False


@functools.lru_cache(maxsize=200_000)
def _descendants(curie: str) -> int:
    _, children = _chebi()
    seen, stack = set(), [curie]
    while stack:
        x = stack.pop()
        for c in children.get(x, ()):
            if c not in seen:
                seen.add(c); stack.append(c)
    return len(seen)


@functools.lru_cache(maxsize=200_000)
def _go_descendants(curie: str) -> int:
    children = _go_children()
    seen, stack = set(), [curie]
    while stack:
        x = stack.pop()
        for c in children.get(x, ()):
            if c not in seen:
                seen.add(c); stack.append(c)
    return len(seen)


# GO-slim genericness (N4 companion, ONTOLOGY_AUDIT §4.3): descendant-count measures a branch's
# CURATION DEPTH, not specificity, so it misses generic MECHANISMS (phosphorylation / binding /
# transport / signal-transduction) that are generic by KIND, independent of subtree size. GO's own
# `subset:` tags already flag these — a term in a GENERIC slim is, by GO's curators, a high-level
# roll-up; specific endpoints (IL-10 production, bile acid synthesis) carry none. Use the GENERIC
# slims only (not organism-specific ones like goslim_drosophila), to avoid noise.
_GENERIC_GO_SLIMS = frozenset({"goslim_generic", "goslim_metagenomics", "goslim_chembl", "goslim_pir"})


def _parse_generic_slims(lines) -> frozenset:
    """Pure parser (hermetically testable): the GO ids that belong to a GENERIC GO-slim subset."""
    out: set[str] = set()
    cur = None
    for line in lines:
        line = line.rstrip()
        if line == "[Term]":
            cur = None
        elif line.startswith("id: GO:"):
            cur = line[4:].strip()
        elif line.startswith("subset:") and cur:
            if line.split(":", 1)[1].strip() in _GENERIC_GO_SLIMS:
                out.add(cur)
    return frozenset(out)


@functools.lru_cache(maxsize=1)
def _generic_slim_go() -> frozenset:
    """GO ids in a generic GO-slim, parsed from go-basic.obo. Dump-optional: empty set if absent
    (degrades to the descendant-count rule alone — no crash, no new rejects)."""
    obo = _DUMPS / "go-basic.obo"
    if not obo.exists():
        return frozenset()
    with obo.open(encoding="utf-8") as fh:
        return _parse_generic_slims(fh)


@functools.lru_cache(maxsize=4)
def _obo_children(prefix: str):
    """is_a children map for an Outcome OBO (MONDO/DOID), keyed by parent CURIE."""
    children: dict = {}
    cur = None
    if not _OBO_FILES[prefix].exists():
        return children
    for line in _OBO_FILES[prefix].open(encoding="utf-8"):
        line = line.rstrip()
        if line == "[Term]":
            cur = None
        elif line.startswith("id: " + prefix + ":"):
            cur = line[4:].strip()
        elif line.startswith("is_a:") and cur:
            children.setdefault(line.split()[1], set()).add(cur)
    return children


@functools.lru_cache(maxsize=200_000)
def _disease_descendants(curie: str) -> int:
    children = _obo_children(curie.split(":")[0])
    seen, stack = set(), [curie]
    while stack:
        x = stack.pop()
        for c in children.get(x, ()):
            if c not in seen:
                seen.add(c); stack.append(c)
    return len(seen)


@functools.lru_cache(maxsize=8)
def _term_count(prefix: str) -> int:
    """Total terms in an ontology — the Seco IC denominator N."""
    if prefix == "CHEBI":
        parents, children = _chebi()
        return len(set(parents) | set(children)) or 1
    if prefix == "GO":
        return len(_go_ns()) or 1
    if prefix in _OBO_FILES:
        children = _obo_children(prefix)
        return len(set(children) | {c for v in children.values() for c in v}) or 1
    return 1


def _descendant_count(curie: str):
    if curie.startswith("CHEBI:"):
        return _descendants(curie)
    if curie.startswith("GO:"):
        return _go_descendants(curie)
    if curie.split(":")[0] in _OBO_FILES:
        return _disease_descendants(curie)
    return None


def information_content(curie: str | None):
    """Seco intrinsic Information Content in [0,1]: 1 - log(|descendants|+1)/log(N). Higher = more
    specific (a leaf -> ~1.0, the root -> ~0.0). None for namespaces without a loaded hierarchy.
    The audit's principled, scale-free replacement for the magic DESC_THRESHOLD integers; exposed
    for the gold-sampling/analysis layer and used in the Outcome branch below."""
    import math
    if not curie:
        return None
    d = _descendant_count(curie)
    if d is None:
        return None
    n = _term_count(curie.split(":")[0])
    return 1.0 - math.log(d + 1) / math.log(n) if n > 1 else 1.0


def is_generic_surface(surface: str | None) -> bool:
    """True if the surface itself is a curator-blocklisted broad term (inflammation/disease/cancer/
    molecule/...), independent of grounding — a belt-and-suspenders catch for the relation/NER
    layers, so an un- or mis-grounded broad term still cannot become a precise node."""
    return bool(surface) and surface.strip().lower() in GENERIC_SURFACES


# --- DST-side entity precision (gold-driven 2026-06-24) -----------------------------------------
# The blind gold exposed a FALSE-edge class DISTINCT from GENERIC_SURFACES: the object is not a
# broad-but-real disease (cancer/inflammation) but a NON-ENTITY that fuzzy-grounded to a MONDO/HP/DOID
# Outcome — 12/30 false multi_microbe rows. Two sub-classes:
#   (1) anatomical / descriptive / state ADJECTIVES ('distal','rich','deep','healthy') — never a valid
#       spine node in ANY class (no metabolite/microbe/receptor is named 'distal'), so reject the
#       surface regardless of grounding.
#   (2) measurement-METRIC and experimental DIET-GROUP abbreviations ('OMD'=organic-matter-digestibility,
#       'HFm'=high-fat diet group) — ambiguous as bare tokens (a real metabolite abbreviates 'PC' =
#       phosphatidylcholine), so reject ONLY when the surface actually grounded to an Outcome
#       namespace. That is the precise discriminator: a metric/label that resolved to a DISEASE is wrong.
# Positive enumeration, curated for low false-positive — real disease abbreviations (IBD/T2D/CKD/NAFLD)
# are deliberately absent.
NONENTITY_ADJECTIVES = frozenset({
    # anatomical / positional
    "distal", "proximal", "dorsal", "ventral", "lateral", "medial", "superficial", "deep",
    "anterior", "posterior", "superior", "inferior", "apical", "basal",
    # descriptive / experimental-state (never a standalone node)
    "rich", "poor", "lean", "raw", "fresh", "total", "healthy", "normal",
    "control", "treated", "untreated", "fed", "fasted", "dietary",
})
OUTCOME_NOISE_ABBREV = frozenset({
    # animal/nutrition measurement metrics (the corpus is animal-science-heavy)
    "omd", "adg", "fcr", "dmi", "adfi", "ndf", "adf", "bw", "adwg", "ge", "me", "dm", "cp",
    # experimental diet-/treatment-group labels
    "hfm", "hfd", "lfd", "hf", "lf", "con", "ctrl", "nc", "pc",
})
_OUTCOME_PREFIXES = ("MONDO:", "DOID:", "HP:")


def _is_outcome_grounding(grounding: str | None) -> bool:
    return bool(grounding) and grounding.startswith(_OUTCOME_PREFIXES)


def is_nonspecific_outcome_surface(surface: str | None, grounding: str | None = None) -> bool:
    """True if the surface is a NON-ENTITY that the gold showed hallucinating as a MONDO/HP/DOID
    Outcome — an adjective (rejected regardless of grounding) or a metric/diet-group abbreviation
    (rejected only when it actually grounded to an Outcome namespace, so real metabolite abbreviations
    are not killed). Distinct from is_generic_surface (broad-but-real terms); curated positive set."""
    if not surface:
        return False
    s = surface.strip().lower()
    if s in NONENTITY_ADJECTIVES:
        return True
    if s in OUTCOME_NOISE_ABBREV and _is_outcome_grounding(grounding):
        return True
    return False


# --- Non-entity garbage surfaces (gate-hardening 2026-06-29) -------------------------------------
# A function/stop word or a generic microbial-community collective noun that NER/grounding occasionally
# emits as an edge endpoint. The multi_microbe spot-verify exposed two such rows that slipped EVERY
# existing gate: row 18 dst='did' (mis-grounded to a SPECIFIC ChEBI leaf CHEBI:52027, so the
# granularity gate is a structural no-op) and row 22 dst='flora'. Never a valid spine node in ANY
# class — rejected by SURFACE, independent of grounding. Positive enumeration, curated for zero
# real-entity collateral (no real metabolite/microbe/receptor/outcome is named by these tokens).
_FUNCTION_WORDS = frozenset({
    "is", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "done", "has", "have", "had",
})
_GENERIC_COMMUNITY_NOUNS = frozenset({"flora", "microflora"})


def is_garbage_entity_surface(surface: str | None) -> bool:
    """True if the surface is a NON-ENTITY token that must never be a spine node — a function/stop
    word ('did','was') or a generic microbial-community collective noun ('flora','microflora').
    Caught by surface, independent of (mis)grounding. Distinct from is_generic_surface (broad-but-REAL
    Outcome/Pathway terms) and is_nonspecific_outcome_surface (adjective/metric grounding to an
    Outcome). Empty/None is a no-op (False), like classify()."""
    if not surface:
        return False
    s = surface.strip().lower()
    return s in _FUNCTION_WORDS or s in _GENERIC_COMMUNITY_NOUNS


# --- Dirty-synonym surface hygiene (2026-06-29, NER/grounding gold) ------------------------------
# The grounding gold surfaced a false-grounding class the node-level rules structurally CANNOT catch:
# a dirty / cross-class synonym attached to an otherwise-SPECIFIC, legitimate node. The node passes
# role-branch / descendant-threshold / type-mismatch-DAG / IC (it is a real leaf); only the SURFACE is
# wrong, so every node-keyed rule is a no-op. Two confirmed sub-classes (live in ner_automaton_v7):
#   (1) generic functional descriptor — a role/functional word an ontology lists as a synonym OF a
#       specific molecule: 'chelator' -> CHEBI:30769 (citric acid). Never a standalone specific entity
#       in any class -> reject by SURFACE, any grounding. (agonist/antagonist/inhibitor are caught
#       upstream as CHEBI role-branch NODES; 'chelator' is a synonym attached to citric acid, NOT a
#       role node, so the role-ancestor rule never sees it.)
#   (2) cross-class macromolecule name — a protein name dirtily attached to a Metabolite ChEBI/HMDB
#       node: 'collagen' -> CHEBI:3815, 'osteoprotegerin' -> HMDB:HMDB0247278 (a fatty acid carrying
#       corrupted protein synonyms). These surfaces do NOT also ground to UniProt in mirror_v3
#       (verified), so cross-referencing cannot discriminate them. Rejected ONLY when grounded to a
#       Metabolite namespace (CHEBI/HMDB), so a future CORRECT protein (UniProt) grounding of the same
#       surface survives — recall-safe.
# Positive enumeration (project rule shape; same as GENERIC_SURFACES / NONENTITY_ADJECTIVES). Recall-
# validated absent from the truly-specific gold surfaces.
_DIRTY_FUNCTIONAL_DESCRIPTORS = frozenset({
    "chelator", "chelating agent", "chelating agents", "sequestrant", "sequestrants",
    "ligand", "ligands",
})
_CROSS_CLASS_PROTEIN_SURFACES = frozenset({
    # structural / secreted proteins + cytokines dirtily attached to a Metabolite ChEBI/HMDB node
    # (the surface is a protein; only rejected when METABOLITE-grounded, so a UniProt grounding lives)
    "collagen", "osteoprotegerin", "tgf-beta", "tgf-β", "tgfβ",
})
_METABOLITE_NAMESPACES = ("CHEBI:", "HMDB:")


# --- Protein-role common-word homographs (2026-07-05, v10 protein-role lane activation) ----------
# The Enzyme/Transporter/TF lexicons (EC + UniProt, mirror_v4) contain gene names that ARE common
# English words ('basic'->a SLC transporter, 'fused'->STK36 kinase, 'twist'->TWIST1, 'clock'->CLOCK,
# 'slack'/'slick'->KCNT1/2). Unlike the OPEN metabolite/outcome collision space (non-convergent, see
# _TEXT_NOISE_SURFACES), the protein-role lexicon is BOUNDED (34,730 surfaces): a one-time full scan
# (/usr/share/dict/words oracle; excluded -ase/-in/... enzyme morphology + gene-symbol caps/digits)
# found EXACTLY these 21 and CONVERGES. Recall-safe: each gene's canonical SYMBOL surface
# (TWIST1/CLOCK/KCNT1 — caps/digits) is a SEPARATE mirror row that survives; only the bare-lowercase
# common-word homograph is dropped, and only when grounded to a protein namespace (EC:/UniProt), so no
# metabolite/microbe/outcome sense of the same word is touched. RULE SHAPE: negative deny-set, but
# CONVERGENT because the protein-role surface space is finite and fully scanned (contrast the open
# common-English collision space of _TEXT_NOISE_SURFACES, which the code itself flags non-convergent).
_PROTEIN_ROLE_HOMOGRAPH_SURFACES = frozenset({
    "basic", "boris", "clock", "coaster", "dream", "fringe", "fused", "helios", "notum", "oasis",
    "paris", "pilot", "porcupine", "simple", "slack", "slick", "sphinx", "sting", "tramp", "trica",
    "twist",
})


# --- Bare generic EC-class words (2026-07-06, v10 enzyme-lane precision remediation) -------------
# The Enzyme lane (mirror_v4 / Expasy ENZYME) lists bare EC-CLASS words ('synthase','transferase',
# 'aminotransferase') as a surface of ONE arbitrary specific EC. A bare class word denotes a catalytic
# CLASS, not that specific enzyme, so it mis-grounds — the double-blind audit (id71/80/82/99/100)
# caught bare 'synthase'->uroporphyrinogen-III-methylase, bare 'aminotransferase'->an arbitrary
# transaminase, bare 'epimerase'->a transaminase, etc. (Enzyme->Metabolite 0/4 kept-correct).
# Recall-safe: a REAL specific enzyme mention is multi-word / qualified ('tryptophan synthase',
# 'alanine aminotransferase', 'allene oxide synthase') — a DIFFERENT surface NOT in this set, so it
# survives. Only the single bare word grounded to EC: is dropped. Bounded + convergent (EC top-level
# class names), the analog of object_hygiene_ok dropping bare 'receptor'/'metabolites'.
_BARE_EC_CLASS_WORDS = frozenset({
    "synthase", "transferase", "aminotransferase", "transaminase", "reductase", "dehydrogenase",
    "oxidase", "hydrolase", "isomerase", "ligase", "synthetase", "epimerase", "lyase", "esterase",
    "peptidase",
    # round-2: bare class-words the fresh 100-sample surfaced as kept-precision-misses
    # ('atpase'/'phosphotransferase'->arbitrary specific EC) plus proactive siblings. Dropped now for
    # EC or uniProt groundings — a bare class-word denotes a catalytic CLASS, never that one specific
    # protein (round-2 also saw bare enzyme surfaces mis-ground to a specific UniProt entry).
    "atpase", "phosphotransferase", "kinase", "phosphatase", "mutase", "aldolase",
})


# --- Truncated EC class CURIEs (2026-07-27, Met<->Enzyme prerequisite 1) ---------------------------
# A full Enzyme Commission number has FOUR components: `EC:1.1.1.1` is alcohol dehydrogenase.
# `EC:1.1.1.` is the CLASS of NAD+-dependent oxidoreductases — thousands of enzymes, not one node.
# Measured on the gated v27 pool: **60,616 endpoints = 10.35% of Metabolite<->Enzyme lane rows**
# carry one, led by `EC:1.1.1.` (13,068), `EC:3.1.1.` (7,194), `EC:2.3.1.` (5,460).
#
# This is a curie-level defect, which is why the existing rules miss it. `_BARE_EC_CLASS_WORDS`
# catches a bare SURFACE ("synthase") grounded to EC; this catches a specific-looking surface
# grounded to a truncated CURIE. The surface can be perfectly good — the identifier is the class.
# An edge to a class node is not wrong so much as unusable: it cannot be joined, counted, or
# checked against a database entry, which is the whole contract of a grounded graph.
_EC_FULL = re.compile(r"^EC:\d+\.\d+\.\d+\.\d+$", re.I)


# A Metabolite endpoint must be grounded in a SMALL-MOLECULE namespace, and must not be a HOST
# PEPTIDE HORMONE regardless of which namespace happens to list it.
#
# Why it is a curie-level policy and not a prefix rule. `UniProtKB:P41159` (leptin) and
# `CHEBI:80270` (GLP-1) are the same molecule class — host peptide hormones — split only by which
# ontology curated them. That is not a biology distinction, and a prefix rule encodes the accident.
# Measured on the 529,171 A*-scoped candidates: the prefix half catches 13,277 UniProtKB-in-
# metabolite-slot rows (4.02%), and would MISS 3,452 GLP-1 occurrences (`CHEBI:80270`, four surface
# forms). GLP-1 is the ONLY CHEBI-grounded host peptide present, so the two halves together are the
# whole exposure: 16,729 candidates.
#
# The biology the spine asserts: a microbe produces neither leptin nor GLP-1. GLP-1 sits DOWNSTREAM
# of the receptor (butyrate -> FFAR2 -> GLP-1 secretion), not inside the Microbe->Metabolite hop.
# Admitting host peptides makes `Microbe PRODUCES leptin` representable, which is a lane-definition
# failure rather than an extraction error — the sentences are usually fine.
#
# Recall fence, asserted first in the tests: this is scoped to the METABOLITE slot only. A
# UniProtKB CURIE in a RECEPTOR slot is the normal, correct case and must pass untouched — the
# receptor lanes are built on UniProtKB.
_METABOLITE_NAMESPACES = ("CHEBI:", "HMDB:", "LIPIDMAPS:")
_HOST_PEPTIDE_CURIES = frozenset({
    "CHEBI:80270",      # glucagon-like peptide-1 (GLP-1) — the only CHEBI-grounded host peptide
                        # measured in the A*-scoped set (3,452 occurrences, 4 surface forms).
})


def _metabolite_class_gate_enabled() -> bool:
    """Resolved at CALL time via `resolve_flag` — a pin read at import is inert (the failure class
, not an experiment."""
    from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag
    return resolve_flag("EVIDENCE_GRAPH_METABOLITE_CLASS_GATE",
                        bool(FLAG_DEFAULTS["EVIDENCE_GRAPH_METABOLITE_CLASS_GATE"]))


def metabolite_slot_reason(grounding: str | None, node_class) -> str | None:
    """Why this grounding may not occupy a METABOLITE slot, or None if it may.

    Returns 'host_peptide:<curie>' or 'non_metabolite_namespace:<curie>'. A no-op for every other
    node class — the gate is slot-scoped by construction, which is what protects the receptor lanes.
"""
    if grounding is None or node_class is None:
        return None
    if getattr(node_class, "value", node_class) != "Metabolite":
        return None                      # RECALL FENCE: only the Metabolite slot is gated
    g = str(grounding).strip()
    if g in _HOST_PEPTIDE_CURIES:
        return f"host_peptide:{g}"
    if not g.upper().startswith(tuple(n.upper() for n in _METABOLITE_NAMESPACES)):
        return f"non_metabolite_namespace:{g}"
    return None


def is_truncated_ec_curie(grounding: str | None) -> bool:
    """True when an `EC:` CURIE is a CLASS prefix rather than a complete four-part EC number.

    Recall-safe by construction: a complete `EC:a.b.c.d` always passes, and a non-EC CURIE is a
    no-op. Only an EC identifier that cannot denote a single enzyme is rejected."""
    if not grounding:
        return False
    g = str(grounding).strip()
    if not g.upper().startswith("EC:"):
        return False
    return not _EC_FULL.match(g)


def is_dirty_synonym_surface(surface: str | None, grounding: str | None = None) -> bool:
    """True if the surface is a dirty / cross-class synonym attached to an otherwise-specific node — the
    NER/grounding-gold FP class no node-level rule can catch (the node is a real leaf; only the surface
    is wrong). Two tiers: a generic FUNCTIONAL DESCRIPTOR ('chelator'/'ligand') is rejected by surface
    regardless of grounding; a CROSS-CLASS PROTEIN name ('collagen'/'osteoprotegerin') is rejected ONLY
    when grounded to a Metabolite namespace (CHEBI/HMDB), so a correct UniProt grounding survives
    (recall-safe). Distinct from is_generic_surface (broad-but-real Outcome/Pathway terms),
    is_garbage_entity_surface (function/community words), and the role-branch classify rule (synonyms
    that are THEMSELVES role nodes). Empty/None surface -> False (no-op)."""
    if not surface:
        return False
    s = surface.strip().lower()
    if s in _DIRTY_FUNCTIONAL_DESCRIPTORS:
        return True
    if (s in _CROSS_CLASS_PROTEIN_SURFACES
            and bool(grounding) and grounding.startswith(_METABOLITE_NAMESPACES)):
        return True
    if (s in _PROTEIN_ROLE_HOMOGRAPH_SURFACES
            and bool(grounding) and grounding.upper().startswith(("EC:", "UNIPROT"))):
        return True
    if (s in _BARE_EC_CLASS_WORDS and bool(grounding)
            and grounding.upper().startswith(("EC:", "UNIPROT"))):
        return True
    return False


# --- Generic text-noise / lab-vocab surface hygiene (2026-06-30, fresh v7-blind measurement) -----
# The UNIFORM-fulltext recall blind (vs the entity-rich curated sample) exposed an FP class the dirty-
# synonym rule above does not cover: the dict-NER matches a common English word / grammatical fragment
# or a lab/method/reagent token that an ontology dirtily lists as a synonym of some chemical/phenotype.
# Measured POST-GATE survivors on the 60-sentence fresh blind: bit/result/optimum/amplify/stationary/
# fluoro (English-word fragments) and HMM/BSA/PMN/Aldrich/dichlorofluorescin/DCs/HAI/nanoparticles
# (lab/method/reagent vocab). Every one passes role-branch/descendant/type-mismatch/IC/generic/adjective
# (the node is a real leaf; only the surface is text noise) — the uniform-sample analog of `chelator`.
#
# RULE SHAPE (named per the project's positive-vs-negative discipline): NEGATIVE SYSTEM (deny-list,
# default-allow) — the noise vocabulary is a bounded, mechanically pattern-matched domain set, exactly
# like dict_ner.STOPWORDS / AMBIGUOUS_ABBREV and GENERIC_SURFACES / NONENTITY_ADJECTIVES. A positive
# allow-list of valid surfaces is impossible (millions). The set is curated from the Measured survivors
# (not guessed), and DELIBERATELY EXCLUDES: (a) the kept-ambiguous short entities same=SAMe / pro=proline
# / apc=activated-protein-C (dict_ner.STOPWORDS comment — a recall fence) and (b) clinically-real
# borderline terms aspiration (pulmonary aspiration) / frequency. Recall-validated absent from the
# truly-specific gold surfaces.
_TEXT_NOISE_SURFACES = frozenset({
    # common English words / grammatical fragments mis-grounded via a dirty ontology synonym
    "bit", "result", "results", "optimum", "amplify", "stationary", "fluoro",
    # lab / method / reagent / instrument vocabulary (uniform fulltext is method-heavy)
    "hmm", "hmms", "bsa", "pmn", "pmns", "aldrich", "dichlorofluorescin", "dcfhda", "dcfh-da",
    "nanoparticle", "nanoparticles", "elisa", "pcr",
    # iter-2 canary-90-read survivors (2026-07-03, feat/canary-quality-loop): common words / a
    # physics term / an "unclassified" fragment an ontology dirtily lists as a ChEBI/UniProt synonym.
    # `great`->UniProt (a common adjective, "a great influence"), `electron`->CHEBI:10545
    # ("electron-dense"), `duration`->CHEBI:8093 ("sleep duration"), `und`->CHEBI ("Ru und" =
    # unclassified). Recall fence: none is a spine entity; all absent from the specific gold surfaces.
    "great", "electron", "duration", "und",
    # overnight double-blind audit (2026-07-04, seeds 7040101-04, 42.5% pooled gateable FP): common
    # English words / method verbs mis-grounded to a ChEBI/HMDB/HP/MONDO synonym — confirmed by an
    # independent adversarial verifier as NEVER a spine entity in any namespace (recall-safe blanket
    # deny). `action`->CHEBI:5133 ("probiotic action"), `program`->CHEBI:39384 ("ClustalW program"),
    # `injection`/`scan`->HMDB/MONDO (GC-MS method words), `position`/`affected`/`unaffected`/`onset`
    # ->HP (generic words grounded as phenotypes — the Outcome-namespace analog of the metabolite
    # gap), `bind`->MONDO (a verb). DELIBERATELY NARROW-SCOPED elsewhere (see the two conditional sets):
    # `frequency` stays a bare-surface KEEP (clinical fence) and is denied ONLY when HP-grounded.
    "action", "program", "injection", "scan", "position", "affected", "unaffected", "onset", "bind",
    # iter-6 (2026-07-04, rounds 2-3 fresh-seed survivors): more generic English words / method verbs /
    # modifiers dirtily grounded to a ChEBI/HP/MONDO synonym — same TYPE as iter-4, all verifier-confirmed
    # unconditional (never a spine entity). Incl. `lost`/`fell` (the round-1 pair the iter-4 edit missed).
    # NOTE: this deny-list is DEMONSTRABLY NON-CONVERGENT (each fresh-seed round surfaces ~15 NEW such
    # words — the collision space is the whole common-English lexicon); these are the confirmed RECURRING
    "lost", "fell", "rare", "sharp", "severity", "profound", "bilateral", "obligate", "choice", "spin",
    "transit", "image", "generalized", "periodic", "polycyclic", "trigger", "trial", "beyond",
})
# Adversarial-review fences: REMOVED from the unconditional set because the bare surface
# has a legitimate spine-entity sense OUTSIDE the gold — `nor` (=noradrenaline, ChEBI), `dcs`
# (=D-cycloserine, a Drug). Their noise senses (conjunction / dendritic cells) are low-yield and are
# left to other gates; protecting the real entity wins (loss-averse).
# Conditional noise: `hai` mis-grounds to a ChEBI metabolite (hemagglutination-inhibition assay) but
# also = healthcare-associated infection (MONDO Outcome) and HAI-1/SPINT1 (UniProt protein) — so deny
# it ONLY when grounded to a Metabolite namespace, mirroring the cross-class-protein conditional.
_NOISE_WHEN_METABOLITE_GROUNDED = frozenset({
    "hai",
    # iter-2: `mic` = minimum inhibitory concentration (an assay metric, like `hai`),
    # mis-grounded to CHEBI:59059 on "16 x MIC". Metabolite-conditional so a real MICA/MICB protein
    # (UniProt) sense of the acronym survives.
    "mic",
    # iter-3 (2026-07-03, seed-3000 read): `stool` = biospecimen (CHEBI:50599 feces), recurred across
    # 3 seeds as a Microbe->Metabolite endpoint — never a produced metabolite; `ets` = electron
    # transport system (CHEBI:168398 on "ETS activity"). Both metabolite-conditional so an Outcome/
    # ETS-transcription-factor (UniProt) sense survives. NOTE: `age` (advanced glycation end-products),
    # `mtx` (methotrexate), `bcg`, `dcs` (D-cycloserine), `apc` (activated protein C) are DELIBERATELY
    # NOT added — each has a real spine sense, so their contextual mis-grounding is left to Stage-B RE.
    "stool", "ets",
    # overnight double-blind audit (2026-07-04, seeds 7040101-04): surfaces with a real sense OUTSIDE
    # the metabolite namespace (protein / food / anatomy / instrument-code) that dirtily list a ChEBI/
    # HMDB synonym — denied ONLY when Metabolite-grounded so the real sense survives (recall-safe).
    # `dsm`->CHEBI:38624 (culture-collection strain code "DSM 17202T" / the DSM manual — recurred x3,
    # the strongest cross-seed signal), `phospholipase`->HMDB (an enzyme, real as UniProt), `soy`/
    # `ginseng`->CHEBI/HMDB (foods, not molecules), `body fat`->CHEBI:17759 (a body-composition
    # measure), `adrenal`->CHEBI:28918 (the gland adjective), `hydrochloride`->CHEBI:17883 (a salt-
    # suffix counterion), `pro-drug`/`prodrug`->CHEBI:15765 (a chemical-role class), `alpha`->CHEBI:669
    # (cut from "alpha-Proteobacterium"/"alpha-receptor"), `aim`->CHEBI:3416 ("the aim of this study";
    # metabolite-scoped to spare the rare AIM/CD5L protein sense). DELIBERATELY EXCLUDES `pro` (=proline,
    # CHEBI-grounded — a metabolite-conditional deny would kill real proline; left to Stage-B).
    "dsm", "phospholipase", "soy", "ginseng", "body fat", "adrenal", "hydrochloride",
    "pro-drug", "prodrug", "alpha", "aim",
    # iter-6 (rounds 2-3): more non-metabolite senses (tissue / food / enzyme / process) dirtily grounded
    # to a ChEBI/HMDB synonym — metabolite-conditional so the real Outcome/protein sense survives.
    "adipose", "soybean", "faecal", "nitrogenase", "cytochrome p450", "signal transduction", "neural tissue",
    # Met<->Enzyme fragment-surface hygiene (2026-07-28, operator-approved after the lane census).
    # `cat` is the reporter-gene / enzyme abbreviation CHLORAMPHENICOL ACETYLTRANSFERASE (and, in
    # other prose, catalase). It is never a metabolite. Measured on the gated v27 Met<->Enzyme lane
    # (585,690 rows): the surface `cat` occurs 12,044 times and grounds to CHEBI:32402 as a METABOLITE
    # in 12,044 of 12,044 — a single sense, no competing grounding, and the sampled sentences are
    # uniformly "chloramphenicol acetyltransferase (CAT) gene" / "the bacterial CAT reporter".
    # Metabolite-CONDITIONAL, not unconditional, so a legitimate Enzyme-side or UniProt `cat`
    # (catalase, EC 1.11.1.6) survives untouched — the same recall fence as `hai`/`mic`/`dsm`.
    # DELIBERATELY EXCLUDES the amino-acid codes `trp` / `his` / `arg`: those are real metabolites in
    # metabolomics prose, a blanket deny there is a RECALL decision we have not measured, and a false
    # DROP is permanent and invisible while a false KEEP costs $0.000192 downstream.
    "cat",
})
# Virus / pathogen acronyms an ontology dirtily lists as a ChEBI/HMDB metabolite synonym (Measured FP
# on the canary 90-read: `hiv` -> CHEBI:30772 on "...among HIV-Positive Patients..."). A virus is never
# a Metabolite, so deny ONLY when Metabolite-grounded — a correct Outcome (a MONDO viral infection) or
# Microbe grounding of the same acronym survives (recall-safe, identical shape to `hai`). Bounded,
# mechanically pattern-matched negative set (project rule shape). Recall fence: excludes any acronym
# with a real small-molecule sense.
_VIRUS_ACRONYMS_WHEN_METABOLITE = frozenset({
    "hiv", "siv", "hcv", "hbv", "hpv", "hsv", "ebv", "cmv", "htlv", "rsv", "sars", "mers", "sars-cov-2",
})

# Outcome-namespace generic-word guard (2026-07-04 overnight double-blind audit). The metabolite
# conditional set above has no Outcome analog, so common English words dirtily listed as an HP/MONDO/
# DOID synonym passed unguarded — the single biggest contributor to the 42.5% measured gateable FP
# (position/affected/onset->HP were promoted to the UNCONDITIONAL set; the ones below keep a real
# sense in ANOTHER namespace, so they are denied ONLY when grounded to an Outcome namespace):
#   `frequency`->HP:0040279 ("high frequency stimulation") — the clinical-borderline fence keeps the
#     BARE surface (see TestKeptEntitiesProtected), so this is Outcome-scoped, not unconditional.
#   `cyclic`->HP:0025304 ("cyclic dipeptides") — a chemical adjective, real inside compound names.
#   `march`->DOID:0080327 ("between March 2000 and May 2001") — the calendar month; the rare MARCH
#     RING-finger gene (UniProt) survives because the deny is Outcome-scoped.
# DELIBERATELY EXCLUDES the citation-residue proper nouns (`lamb`->LAMB syndrome, `cain`, journal
# `trauma`) — those are a garbled-reference-dump / SBD failure, not an entity-deny target; and the
# real HP phenotype `narrow mouth` (flask-opening homograph) — left to Stage-B context reasoning.
_OUTCOME_NAMESPACES = ("HP:", "MONDO:", "DOID:")
_NOISE_WHEN_OUTCOME_GROUNDED = frozenset({
    "frequency", "cyclic", "march",
    # iter-6 (rounds 2-3): `ige` (immunoglobulin E — an antibody/molecule, mis-grounded to a MONDO
    # disease; recurred x2) and `ssa` (succinic semialdehyde — a real CHEBI metabolite, mis-grounded to
    # a MONDO disease). Outcome-scoped so the real molecule sense (CHEBI/UniProt) survives.
    "ige", "ssa",
})


def is_text_noise_surface(surface: str | None, grounding: str | None = None) -> bool:
    """True if the surface is generic TEXT NOISE — a common English word / grammatical fragment or a
    lab/method/reagent token an ontology dirtily lists as a synonym, NEVER a spine entity. The uniform-
    fulltext analog of is_dirty_synonym_surface (chelator/collagen). Most terms are surface-only (any
    grounding); the `_NOISE_WHEN_METABOLITE_GROUNDED` set (e.g. `hai`) is denied ONLY when grounded to
    a Metabolite namespace (CHEBI/HMDB), so a correct Outcome/protein grounding of the same surface
    survives (recall-safe). DELIBERATELY excludes kept-ambiguous short entities (same/pro/apc), clinical
    terms (aspiration/frequency), and the review fences (nor=noradrenaline, dcs=D-cycloserine).
    Empty/None -> False (no-op)."""
    if not surface:
        return False
    s = surface.strip().lower()
    if s in _TEXT_NOISE_SURFACES:
        return True
    if (bool(grounding) and grounding.startswith(_METABOLITE_NAMESPACES)
            and (s in _NOISE_WHEN_METABOLITE_GROUNDED or s in _VIRUS_ACRONYMS_WHEN_METABOLITE)):
        return True
    if (bool(grounding) and grounding.startswith(_OUTCOME_NAMESPACES)
            and s in _NOISE_WHEN_OUTCOME_GROUNDED):
        return True
    return False


# --- CHEBI brand-name↔common-word collision gate (2026-07-04 overnight audit, iter-5) ------------
# The measured ~43% Stage-A gateable FP is dominated by common English words dirtily mapped to an
# ontology synonym. A blanket common-word deny is RECALL-CATASTROPHIC (drops 43/304 gold incl.
# acetate/butyrate/propionate — real metabolites ARE dictionary words). The ONE recall-safe general
# signal: a (surface, CHEBI-curie) that CHEBI lists ONLY as a `BRAND NAME` (drug brand) and never as
# a chemical NAME/SYNONYM/IUPAC, where the surface is also a common English word (`Action`/`Beyond`/
# `Trigger`/`Velocity` = drug brands that are everyday words). Measured 0/304 gold entities dropped;
# 9,058/616,933 pool pairs (1.47%). RULE SHAPE: negative system keyed by the exact (curie, surface)
# grounding — recall-safe by construction (a real metabolite grounds via a chemical name, not a
# brand-name-only synonym). Cache built by scripts/build_brandname_deny.py from CHEBI's type metadata.
#
# GUARDED BEHIND ``EVIDENCE_GRAPH_BRANDNAME_GATE`` (default OFF): it is a new graph-wide recall-affecting
# mechanism (high blast radius per the risk policy) and the auto-generated list carries a residual
# drug-brand caveat (`benzedrine`->amphetamine is a real reference) — so production default stays OFF
# pending an operator review; measured ON for the audit report.
_BRANDNAME_DENY: frozenset | None = None


def _brandname_deny() -> frozenset:
    global _BRANDNAME_DENY
    if _BRANDNAME_DENY is None:
        import json
        from pathlib import Path
        p = Path(__file__).resolve().parents[1] / BRANDNAME_DENY
        try:
            data = json.loads(p.read_text())
            _BRANDNAME_DENY = frozenset((c, s) for c, s in data.get("pairs", []))
        except (OSError, ValueError):
            _BRANDNAME_DENY = frozenset()
    return _BRANDNAME_DENY


def is_brandname_collision_surface(surface: str | None, grounding: str | None = None) -> bool:
    """True if (surface, grounding) is a CHEBI brand-name↔common-word collision (see cache). Recall-safe
    by (curie, surface) keying. NO-OP unless ``EVIDENCE_GRAPH_BRANDNAME_GATE`` is set (default OFF)."""
    import os
    if not os.environ.get("EVIDENCE_GRAPH_BRANDNAME_GATE"):
        return False
    if not surface or not grounding:
        return False
    return (str(grounding), surface.strip().lower()) in _brandname_deny()


# --- Context-aware homograph gate (2026-07-03, canary 90-read) -----------------------------------
# The endpoint gates above are CONTEXT-FREE (surface+grounding only). A second FP class is only wrong
# Given the source sentence: the same surface is a legitimate spine entity in one context and noise in
# another. Measured on the canary: `com` -> CHEBI:17905 (coenzyme M) matched from the URL fragment
# `https://ocsseurope.novogene.com/oauth/login` — but `CoM` IS real in a methanogen paper, so a
# context-free deny would kill the true entity. Hence a gate that reads the sentence and rejects ONLY
# the URL/e-mail-fragment occurrence. RULE SHAPE: negative system, but each rule requires POSITIVE
# contextual evidence of the noise sense (loss-averse: absence of evidence keeps the pair).
#
# Deliberately does NOT try to disambiguate deep abbreviation homographs (`mcr` -> mineralocorticoid
# receptor when the sentence means the colistin-resistance enzyme; `mer` -> human MERTK when it means
# an archaeal reductase): distinguishing those from a CORRECT abbreviation grounding (`sphk` ->
# sphingosine kinase, `il1ra` -> IL-1 receptor antagonist) needs contradicting-context reasoning that
# a surface rule cannot do safely — blocking them would violate the project's recall fence (cf. the
# deliberately-kept `apc`=activated-protein-C in the text-noise doc). Those are left to Stage-B RE,
# which sees the full context. This gate targets ONLY the safely-decidable context homographs.
# Matches a whole URL (scheme or www), a bare domain with a common TLD, or an e-mail — enough to
# recover the host + path so a short surface sitting inside it (`com` in `novogene.com`) is caught.
_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s()<>]+"
    r"|\b[\w.-]+\.(?:com|org|net|gov|edu|io|co|uk|de|cn|fr|jp|info|biz)\b(?:/[^\s()<>]*)?"
    r"|@[\w.-]+\.\w+",
    re.I,
)


def context_homograph_reasons(
    surface: str | None, grounding: str | None, node_class: str | None, sentence: str | None
) -> list[str]:
    """Reasons a matched (surface, grounding) is a mis-grounding GIVEN ``sentence`` — the context-aware
    companion to endpoint_specificity_reasons (which is context-free). Empty list = clean. Currently
    one rule: a short surface that occurs as a whole component of a URL / e-mail (a domain label, path
    segment, or handle) is a tokenisation artefact, not the entity it grounded to (`com` in
    `...novogene.com/...`). Recall-safe: fires only when the surface literally sits inside a URL/e-mail
    span in THIS sentence, so a normal prose mention of the same surface (real coenzyme M) is untouched."""
    reasons: list[str] = []
    if not surface or not sentence:
        return reasons
    low = surface.strip().lower()
    if not low:
        return reasons
    alpha = re.sub(r"[^a-z0-9]", "", low)
    # URL-fragment rule: short tokens only — a long surface is not a URL-fragment collision.
    if 1 <= len(alpha) <= 5:
        comp = re.compile(r"(?<![a-z0-9])" + re.escape(low) + r"(?![a-z0-9])", re.I)
        for m in _URL_RE.finditer(sentence):
            if comp.search(m.group(0)):
                reasons.append(f"url_fragment:{low}")
                break
    # study / chemical-modifier group homograph (independent of the URL length guard): a "<1-3 letter> group" surface grounded as a
    # Metabolite is a modifier abbreviation (Ts=tosyl, Ac=acetyl) or an experimental-group label
    # ("...decrease in the TS group..." -> CHEBI:51094 tosyl) — never a spine metabolite endpoint. The
    # abbreviation prefix is required (real metabolites are not named "XY group"), and it is denied only
    # for a Metabolite grounding, so an Outcome/Pathway "... group" survives.
    if node_class == "Metabolite" and grounding and str(grounding).startswith(_METABOLITE_NAMESPACES) \
            and re.match(r"^[a-z]{1,3}\s+group$", low):
        reasons.append(f"modifier_group:{low}")
    return reasons


def classify(curie: str | None) -> tuple[bool, str]:
    """Return (keep: bool, reason). Keep True = specific enough to be a graph node.
    See TYPE_ERROR_REASONS / GRANULARITY_REASONS for the axis of each reject reason."""
    if not curie:
        return True, "ungrounded"            # handled elsewhere; specificity gate is a no-op
    if curie.startswith("CHEBI:"):
        if _has_role_ancestor(curie):
            return False, "chebi_role_class"
        if curie in DOMAIN_KEEP_CHEBI:
            return True, "domain_functional_class"
        if _descendants(curie) >= DESC_THRESHOLD:
            return False, "chebi_generic_class"
        return True, "chebi_specific"
    if curie.startswith("GO:"):
        ns = _go_ns().get(curie, "unknown")
        if ns in GO_REJECT_NS:
            return False, f"go_{ns}"
        # biological_process: a specific mechanistic endpoint (IL-10 production, bile
        # acid synthesis) is a leaf; a generic process (metabolism, immune response,
        # gene expression) heads a huge subtree -> flag as a granularity roll-up, not a
        # base-layer edge target. Same descendant mechanism as the ChEBI class rule.
        if curie not in DOMAIN_KEEP_GO:
            # GO's OWN roll-up flag catches generic MECHANISMS (phosphorylation/binding/transport/
            # signal-transduction) that the descendant count alone misses — generic by KIND, not by
            # subtree size (N4 GO-slim companion, ONTOLOGY_AUDIT §4.3).
            if curie in _generic_slim_go():
                return False, "go_generic_slim"
            if _go_descendants(curie) >= DESC_THRESHOLD_GO:
                return False, "go_generic_bp"
        return True, "go_biological_process"
    if curie.startswith("NCBITaxon:"):
        return (False, "taxon_root") if curie in TAXON_ROOTS else (True, "taxon_specific")
    if curie.split(":")[0] in _OBO_FILES:    # MONDO / DOID outcomes — previously ungated)
        if curie in DISEASE_ROOTS:
            return False, "disease_root"
        if _disease_descendants(curie) >= DESC_THRESHOLD_DISEASE:
            return False, "disease_generic_class"
        return True, "disease_specific"
    return True, "specific_other"            # UniProtKB / IUPHAR / etc. -> specific


def is_specific(curie: str | None) -> bool:
    return classify(curie)[0]


def axis(curie: str | None) -> str:
    """'type_error' | 'granularity' | 'keep' | 'ungrounded' for a single CURIE."""
    reason = classify(curie)[1]
    if reason == "ungrounded":
        return "ungrounded"
    if reason in TYPE_ERROR_REASONS:
        return "type_error"
    if reason in GRANULARITY_REASONS:
        return "granularity"
    return "keep"


def is_type_error(curie: str | None, node_class: "str | None" = None) -> bool:
    """True iff this CURIE is a deterministic ontology TYPE error for ``node_class``.

    ``node_class`` (added 2026-08-06, default None = the historical class-blind behaviour, so every
    existing caller is byte-for-byte unchanged) exists because ONE of the rejections below stopped
    being class-independent:

     GO ``cellular_component`` is in ``GO_REJECT_NS`` and that was CORRECT for as long as the only
    class a CC term could land in was ``Pathway`` — a cellular component is not a pathway, so the
    binding was a type error no matter the sentence. On 2026-08-05 the mirror was re-typed so CC
    terms become ``NodeClass.COMPLEX`` (mirror_v21/v22), which makes ``GO:0072559`` *NLRP3
    inflammasome complex* a CORRECT Complex grounding — while this predicate went on calling it a
    type error and ``build_candidate_pairs`` silently dropped every Complex pair.

    That is why the Complex class minted **0 endpoints** across three Stage-A runs (two 85-paper,
    one 740-paper) even after PAIR_CONFIG was wired. The guard was right when written and became
    wrong when the class underneath it moved — the doc/code-drift shape the project documentation records,
    here in a predicate rather than a docstring.

    So: a GO cellular_component CURIE is a type error for every class EXCEPT ``Complex``, which is
    the class the ontology says it belongs to. ``molecular_function`` is unaffected and still
    rejected everywhere — those terms are enzyme ACTIVITIES, no node class admits them, and
    mirror_v21 stopped ingesting them entirely.
"""
    if axis(curie) != "type_error":
        return False
    if node_class == "Complex" and curie and _is_protein_complex(curie):
        return False
    return True


GO_COMPLEX_ROOT = "GO:0032991"  # 'protein-containing complex'


@functools.lru_cache(maxsize=1)
def _go_cc_parents() -> dict:
    """GO ``is_a`` parent map, needed to test membership of the complex subtree."""
    par: dict = {}
    obo = _DUMPS / "go-basic.obo"
    if not obo.exists():
        return par
    tid, ps, obs = None, set(), False
    for raw in obo.open(encoding="utf-8"):
        line = raw.rstrip()
        if line.startswith("[") and line.endswith("]"):
            if tid and not obs:
                par[tid] = ps
            tid, ps, obs = None, set(), False
        elif line.startswith("id: GO:"):
            tid = line[4:].strip()
        elif line.startswith("is_a:"):
            ps.add(line[5:].strip().split("!")[0].strip())
        elif line.startswith("is_obsolete:") and line.split(":", 1)[1].strip() == "true":
            obs = True
    if tid and not obs:
        par[tid] = ps
    return par


@functools.lru_cache(maxsize=100_000)
def _is_protein_complex(curie: str) -> bool:
    """True iff ``curie`` is at or under GO:0032991 'protein-containing complex'.

     Why a subtree and not a descendant threshold. GO cellular_component holds TWO different
    kinds of thing — macromolecular ASSEMBLIES ('NLRP3 inflammasome complex') and cellular
    LOCATIONS ('membrane', 'cytosol', 'extracellular region'). Only the first is what the Complex
    node class names. Admitting all of CC (the first version of this fence, 2026-08-06) reproduced
    the umbrella defect the external expert flagged for Pathway: a 740-paper run minted
    `'membrane' -> 'healthy'` and `'antibody' -> 'healthy'` alongside the real inflammasomes.

    A descendant-count threshold — the obvious fix, and the one already used for GO-BP roll-ups —
    is REFUTED here by one row: `GO:0005576` *extracellular region* has **0 descendants** in
    go-basic, exactly like `GO:0072559` *NLRP3 inflammasome complex*. Generality is not subtree size
    in a filtered ontology, so no threshold separates them. Measured on the real mint distribution:
    the subtree test keeps 734 mints (every inflammasome term, immunoglobulin/pore/SUMO complexes)
    and drops 878 (extracellular region, intracellular, mucus layer, tight junction, membrane,
    mitochondrion, cytosol, plasma membrane, ER, cell wall, host cell).

    Positive-system enumeration: admit the one subtree that IS
    the concept, rather than deny a growing list of locations.
"""
    par = _go_cc_parents()
    if curie == GO_COMPLEX_ROOT:
        return True
    seen, stack = set(), [curie]
    while stack:
        x = stack.pop()
        for a in par.get(x, ()):  # noqa: SIM118
            if a == GO_COMPLEX_ROOT:
                return True
            if a not in seen:
                seen.add(a)
                stack.append(a)
    return False


def edge_passes(src_grounding: str | None, dst_grounding: str | None) -> bool:
    """SHIPPED-graph gate: an edge survives iff BOTH endpoints are specific (no type
    error AND no granularity roll-up). Ungrounded endpoints are a no-op here (kept) —
    they are handled as a separate quarantine tier by the build step."""
    return is_specific(src_grounding) and is_specific(dst_grounding)


def edge_gold_candidate(src_grounding: str | None, dst_grounding: str | None) -> bool:
    """GOLD-sampling pool: drop only deterministic TYPE errors (role/location/activity/
    taxon-root) on either endpoint; RETAIN granularity-generic and ungrounded edges so
    the human can rate `specific_enough` on the contested boundary. Sampling from the
    `edge_passes` set instead would make that axis degenerate (all-TRUE) and the gold
    could not validate the granularity thresholds."""
    return not is_type_error(src_grounding) and not is_type_error(dst_grounding)


# ===== Semantic Validation Gate (iteration cycle 2, 2026-06-29) ==================================
# A config-driven rule engine for the NON-granularity FP classes the descendant thresholds cannot
# model (the eval-loop precision ceiling: mis-grounding / wrong-class / broad-functional-class /
# adjective). The ENGINE is general and principled; the CONFIG (which ancestor roots / adjectives /
# blocklist terms / generic heads) is the tunable surface the autonomous loop derives from the TUNE
# split ONLY — never from held-out cases (the overfitting guard).

@functools.lru_cache(maxsize=200_000)
def _chebi_ancestors(curie: str) -> frozenset:
    parents, _ = _chebi()
    seen, stack = set(), [curie]
    while stack:
        x = stack.pop()
        for p in parents.get(x, ()):
            if p not in seen:
                seen.add(p)
                stack.append(p)
    return frozenset(seen)


def _chebi_has_ancestor(curie: str | None, roots: frozenset) -> bool:
    """True if a Chebi CURIE is (inclusive) or descends from any of ``roots``."""
    if not curie or not curie.startswith("CHEBI:") or not roots:
        return False
    if curie in roots:
        return True
    return bool(_chebi_ancestors(curie) & roots)


@dataclass(frozen=True)
class SemanticConfig:
    """Tunable parameter set for the semantic gate (derived from the TUNE split by the eval-loop).
    All fields default empty/off so an unset config is a strict no-op (reversibility / parity)."""
    type_mismatch_roots: frozenset = frozenset()     # ChEBI ancestor CURIEs a Metabolite must NOT be under
    adjective_surfaces: frozenset = frozenset()      # adjective-only surfaces, rejected in ANY namespace
    functional_class_surfaces: frozenset = frozenset()  # broad functional-class surface terms
    generic_head_nouns: frozenset = frozenset()      # plural/community HEAD nouns ('microbes'/'bacteria')
    ic_floor: float | None = None                    # reject if Seco IC < floor (even if descendants pass)
    reject_high_rank_taxa: bool = False              # reject NCBITaxon endpoints above genus rank (Taxonomic-Rank Gate)
    type_mismatch_exempt: frozenset = frozenset()    # ChEBI CURIEs EXEMPT from type_mismatch — small-peptide METABOLITES ChEBI files under 'peptide' (16670) but which ARE bona-fide metabolites (glutathione/carnosine/...). Structurally indistinguishable from acronym-collision tripeptides (gga/lag), so a curated recall-safe carve-out.


def _class_name(node_class) -> str:
    if node_class is None:
        return ""
    name = getattr(node_class, "name", None)
    return (str(name) if name else str(node_class).split(".")[-1]).upper()


# --- Production semantic config (frozen, env-disableable) -----------------------------------------
_PROD_SEMANTIC_PATH = _ROOT / SEMANTIC_GATE_CONFIG
_SEMANTIC_OFF = {"off", "0", "false", "no", "disable", "disabled"}


@functools.lru_cache(maxsize=1)
def _load_prod_semantic_config_file() -> "SemanticConfig | None":
    if not _PROD_SEMANTIC_PATH.exists():
        return None
    d = json.loads(_PROD_SEMANTIC_PATH.read_text(encoding="utf-8"))
    # Required, not defaulted. This read used to be
    # `bool(d.get("reject_high_rank_taxa", False))` while `scripts/freeze_semantic_config.py`
    # read the SAME key with the OPPOSITE default (True) — so a config written without the key
    # meant "Taxonomic-Rank Gate OFF" to the live gate and "ON" to the freezer that regenerates it.
    # There is no correct shared default: False silently disables an enabled gate on the live path,
    # True silently enables a dropping gate that was never declared. Both directions are the
    # unsafe one for their own reader, which is the proof that the field must be DECLARED rather
    # than defaulted. Absent now raises. (the project documentation #4; gated by
    # tests/test_absent_is_not_a_verdict.py, which is what surfaced the disagreement.)
    if "reject_high_rank_taxa" not in d:
        raise KeyError(
            f"{_PROD_SEMANTIC_PATH} has no `reject_high_rank_taxa`. It is REQUIRED, not "
            f"defaulted: this reader and scripts/freeze_semantic_config.py used to assume "
            f"opposite values for it, so an absent key meant the Taxonomic-Rank Gate was OFF here "
            f"and ON there. Re-freeze with scripts/freeze_semantic_config.py, or add the key "
            f"explicitly.")
    return SemanticConfig(
        type_mismatch_roots=frozenset(d.get("type_mismatch_roots", [])),
        adjective_surfaces=frozenset(d.get("adjective_surfaces", [])),
        functional_class_surfaces=frozenset(d.get("functional_class_surfaces", [])),
        generic_head_nouns=frozenset(d.get("generic_head_nouns", [])),
        ic_floor=d.get("ic_floor"),
        reject_high_rank_taxa=bool(d["reject_high_rank_taxa"]),   # required; see the guard above
        type_mismatch_exempt=frozenset(d.get("type_mismatch_exempt", [])),
    )


def production_semantic_config() -> "SemanticConfig | None":
    """The frozen production SemanticConfig (``data/semantic_gate_config.json``) the LIVE specificity
    gate applies — enabled by default (iteration 2, 2026-06-29). Returns None (gate falls back to the
    threshold/garbage rules only) when the env kill-switch ``EVIDENCE_GRAPH_SEMANTIC_GATE`` is set to
    off/0/false (reversibility) or the frozen config is absent. The env var is re-read each call so a
    rollback takes effect without a process restart."""
    if os.environ.get("EVIDENCE_GRAPH_SEMANTIC_GATE", "on").strip().lower() in _SEMANTIC_OFF:
        return None
    return _load_prod_semantic_config_file()


def semantic_specificity_reasons(surface: str | None, grounding: str | None,
                                 node_class, config: SemanticConfig) -> list[str]:
    """Apply the semantic rules to ONE endpoint; return the `{rule}:{value}` reasons it should NOT be
    a node. Empty list = clean. Rules: (1) type-mismatch — a Metabolite grounded under a protein/
    macromolecule branch (`type_mismatch_roots`); (2) adjective-only surface (namespace-agnostic, the
    gap is_nonspecific_outcome_surface left for non-Outcome groundings); (3) broad functional-class
    surface; (4) generic taxonomic-plural HEAD noun (the last token, e.g. 'gut microbes'); (5) Seco-IC
    floor. Config-driven so the loop tunes WHICH roots/terms without touching this engine."""
    reasons: list[str] = []
    cls = _class_name(node_class)
    s = (surface or "").strip().lower()
    if (cls == "METABOLITE" and grounding not in config.type_mismatch_exempt
            and _chebi_has_ancestor(grounding, config.type_mismatch_roots)):
        reasons.append(f"type_mismatch:{grounding}")
    if s and s in config.adjective_surfaces:
        reasons.append(f"adjective_surface:{s}")
    if s and s in config.functional_class_surfaces:
        reasons.append(f"functional_class:{s}")
    if config.generic_head_nouns and s:
        toks = s.split()
        if toks and toks[-1] in config.generic_head_nouns:
            reasons.append(f"generic_head:{toks[-1]}")
    if config.ic_floor is not None and grounding:
        ic = information_content(grounding)
        if ic is not None and ic < config.ic_floor:
            reasons.append(f"ic_floor:{round(ic, 3)}")
    # (6) Taxonomic-Rank Gate: an NCBITaxon endpoint whose REAL rank is broader than genus (family/
    # order/class/phylum/kingdom) is a real-but-non-specific microbe. Keyed on the NCBITaxon prefix
    # (only organisms ground there), independent of node_class. Recall-safe: genus/species/strain/
    # serogroup/no-rank/clade/unknown are kept.
    # Rank TAG mode (default): high-rank taxa are KEPT (the rank is emitted as a tag at pair_to_dict, a
    # roll-up sub-layer) instead of dropped — 70.9% are sole-carriers. EVIDENCE_GRAPH_TAXON_RANK_TAG=0 restores
    # the legacy order-and-above drop (reversibility; the pre-committed 'no serve consumer -> keep dropping').
    if (config.reject_high_rank_taxa and taxon_rank_above_genus(grounding)
            and not resolve_flag("EVIDENCE_GRAPH_TAXON_RANK_TAG", default=True)):
        reasons.append(f"taxon_rank_above_genus:{grounding}")
    return reasons


# --- Partner-context carve-outs (Lane 2 gate-fix, 2026-07-11 negative-space drop-audit) ----------
# The context-FREE specificity gate drops a GENERIC endpoint (a chemical CLASS or a broad GO pathway)
# even when the edge is a REAL receptor-spine relation — the mission's core: SCFA->FFAR2/GPR43, bile
# acid->FXR, LPS->TLR4, AHR->immune signaling. Stage-A pairs are UNTYPED (no predicate until Stage-B),
# so the carve-out keys on the PARTNER endpoint's class+grounding: a grounded SPECIFIC Receptor partner
# LICENSES the generic endpoint to PASS THROUGH to the LLM tier (a downstream precision filter cannot
# recover a recall loss — the project documentation filtering posture). Recall-ONLY: the rescue never adds a drop, and
# fires only for a BOUNDED positive allow-list of cognate-ligand classes, so it cannot rescue
# 'proteins->receptor' or 'amino acids->receptor'. Rule shape: POSITIVE enumeration (bounded,
# case-by-case biological judgment). Reversible: EVIDENCE_GRAPH_PARTNER_RESCUE=0 (default ON = the fix active).
COGNATE_LIGAND_CLASS_SURFACES = frozenset({
    "short-chain fatty acid", "short-chain fatty acids", "scfa", "scfas",
    "medium-chain fatty acid", "medium-chain fatty acids", "mcfa", "mcfas",
    "long-chain fatty acid", "long-chain fatty acids", "lcfa", "lcfas",
    "fatty acid", "fatty acids", "free fatty acid", "free fatty acids",
    "bile acid", "bile acids", "secondary bile acid", "secondary bile acids",
    "primary bile acid", "primary bile acids", "conjugated bile acid", "conjugated bile acids",
    "lipopolysaccharide", "lipopolysaccharides", "lps", "endotoxin",
    "lipopeptide", "lipopeptides", "diacylated lipopeptide", "triacylated lipopeptide",
    "lipoprotein", "lipoproteins", "bacterial lipoprotein", "bacterial lipoproteins",
    "braun lipoprotein", "peptidoglycan", "peptidoglycans", "lipoteichoic acid", "flagellin",
    "muramyl dipeptide",
})
# GRANULARITY reason CODES eligible for the cognate-receptor rescue (never a TYPE_ERROR).
_LIGAND_RESCUE_CODES = frozenset({"chebi_generic_class", "functional_class"})
# A generic PATHWAY endpoint paired with a specific Receptor: rescue both the GO-classify granularity
# (go_generic_slim/bp) AND the broad-pathway surface blocklist (generic_surface: 'immune response',
# 'signaling', 'metabolism'). Restricted to a PATHWAY endpoint so it can never rescue a broad Outcome
# surface ('cancer'/'disease') that also trips generic_surface.
_GENERIC_PATHWAY_RESCUE_CODES = frozenset({"go_generic_slim", "go_generic_bp", "generic_surface"})


def is_specific_receptor(grounding: str | None, node_class) -> bool:
    """True iff the endpoint is a grounded, SPECIFIC Receptor — the licensing partner for the
    cognate-ligand and generic-GO carve-outs. An ungrounded 'receptor' does NOT license (bool check)."""
    return _class_name(node_class) == "RECEPTOR" and bool(grounding) and is_specific(grounding)


# Producer partners that license a cognate-ligand-class metabolite pass-through (re-audit 2026-07-11):
# a grounded Microbe (Microbe PRODUCES SCFA) or Enzyme (Enzyme CONVERTS -> bile acid). Extends carve-out
# (i) beyond the receptor-only (BINDS) partner to the PRODUCES/CONVERTS partner the re-audit proved was
# false-dropped ('Romboutsia produce SCFAs', 'cyp8b1 -> bile acids'). Recall-safe: same recall-first
# posture; the partner must be grounded, and the ligand set stays the bounded positive allow-list.
_LIGAND_PRODUCER_CLASSES = frozenset({"MICROBE", "ENZYME"})


def _licenses_ligand_class(grounding: str | None, node_class) -> bool:
    """True iff a PARTNER endpoint licenses a cognate-ligand-class metabolite to pass through — a
    specific Receptor (BINDS) OR a grounded Microbe/Enzyme (PRODUCES/CONVERTS)."""
    if is_specific_receptor(grounding, node_class):
        return True
    return _class_name(node_class) in _LIGAND_PRODUCER_CLASSES and bool(grounding)


def _reason_code(rest: str) -> str:
    """The rule code from a '<code>:<value>' reason body: 'chebi_generic_class:CHEBI:26666' ->
    'chebi_generic_class'; 'functional_class:short-chain fatty acid' -> 'functional_class'."""
    return rest.split(":", 1)[0]


def partner_context_rescues(reasons: list[str], *, src_grounding: str | None, src_surface: str | None,
                            src_class, dst_grounding: str | None, dst_surface: str | None,
                            dst_class) -> list[str]:
    """Remove GRANULARITY drop reasons that a grounded SPECIFIC-Receptor partner licenses as real
    receptor-spine edges (Lane 2 gate-fix). Two recall-only rescues (never add a drop):
      (i)   a cognate LIGAND-class metabolite (SCFA/bile acid/LPS...) whose PARTNER is a specific
            Receptor -> keep (SCFA->FFAR2, bile acid->FXR, LPS->TLR4).
      (iii) a generic GO Pathway whose PARTNER is a specific Receptor -> keep (AHR->immune signaling).
    No-op unless EVIDENCE_GRAPH_PARTNER_RESCUE (default ON). A TYPE_ERROR reason is never rescued."""
    if not reasons or not resolve_flag("EVIDENCE_GRAPH_PARTNER_RESCUE", default=True):
        return reasons
    # (i) a cognate ligand-class metabolite is licensed by a Receptor (BINDS) OR a Microbe/Enzyme
    #     producer (PRODUCES/CONVERTS); (iii) a generic Pathway is licensed ONLY by a specific Receptor.
    src_ligand_lic = _licenses_ligand_class(src_grounding, src_class)
    dst_ligand_lic = _licenses_ligand_class(dst_grounding, dst_class)
    src_recep = is_specific_receptor(src_grounding, src_class)
    dst_recep = is_specific_receptor(dst_grounding, dst_class)
    if not (src_ligand_lic or dst_ligand_lic or src_recep or dst_recep):
        return reasons
    out: list[str] = []
    for r in reasons:
        side, _, rest = r.partition(":")
        code = _reason_code(rest)
        surface = ((src_surface if side == "src" else dst_surface) or "").strip().lower()
        this_class = _class_name(src_class if side == "src" else dst_class)
        partner_ligand_lic = dst_ligand_lic if side == "src" else src_ligand_lic
        partner_is_receptor = dst_recep if side == "src" else src_recep
        if partner_ligand_lic and code in _LIGAND_RESCUE_CODES and surface in COGNATE_LIGAND_CLASS_SURFACES:
            continue                                   # carve-out (i): cognate ligand-class <-> receptor/producer
        if partner_is_receptor and this_class == "PATHWAY" and code in _GENERIC_PATHWAY_RESCUE_CODES:
            continue                                   # carve-out (iii): generic Pathway <- receptor
        out.append(r)
    return out


def endpoint_specificity_reasons(*, src_grounding: str | None, src_surface: str | None,
                                 dst_grounding: str | None, dst_surface: str | None,
                                 src_class=None, dst_class=None,
                                 semantic_config: SemanticConfig | None = None,
                                 sentence: str | None = None) -> list[str]:
    """Canonical specificity verdict for an edge's two endpoints — the SINGLE source consumed by the
    Neo4j load gate (``scripts.neo4j_load_spine.edge_specificity_reasons`` delegates here) AND the
    emit-chokepoint wrapper (``src.spine_pipeline.emit_edge_specificity_gated``). Returns the list of
    ``{side}:{reason}:{value}`` strings for which the endpoint should NOT enter the main graph; an
    empty list means clean. An endpoint trips on: a TYPE_ERROR/GRANULARITY grounding (classify
    keep=False), a curator-blocklisted broad surface (is_generic_surface), a non-entity adjective/
    metric that grounded to an Outcome (is_nonspecific_outcome_surface), or a function-word/
    community-noun garbage surface (is_garbage_entity_surface). Ungrounded endpoints are a no-op for
    the classify branch (handled by the separate grounding gate).

    When ``semantic_config`` is supplied (iteration cycle 2), the per-endpoint SEMANTIC rules also run
    (type-mismatch / adjective / functional-class / generic-head / IC-floor), using ``src_class`` /
    ``dst_class`` for the type-mismatch check. ``semantic_config=None`` is a strict no-op (parity)."""
    reasons: list[str] = []
    for side, grounding, surface, node_class in (
            ("src", src_grounding, src_surface, src_class),
            ("dst", dst_grounding, dst_surface, dst_class)):
        keep, reason = classify(grounding)
        if not keep:
            reasons.append(f"{side}:{reason}:{grounding}")
        if is_truncated_ec_curie(grounding):
            reasons.append(f"{side}:truncated_ec_class:{grounding}")
        if _metabolite_class_gate_enabled():
            r = metabolite_slot_reason(grounding, node_class)
            if r:
                reasons.append(f"{side}:{r}")
        if is_generic_surface(surface):
            reasons.append(f"{side}:generic_surface:{surface}")
        if is_nonspecific_outcome_surface(surface, grounding):
            reasons.append(f"{side}:nonentity_outcome_surface:{surface}")
        if is_garbage_entity_surface(surface):
            reasons.append(f"{side}:garbage_surface:{surface}")
        if is_dirty_synonym_surface(surface, grounding):
            reasons.append(f"{side}:dirty_synonym_surface:{surface}")
        if is_text_noise_surface(surface, grounding):
            reasons.append(f"{side}:text_noise_surface:{surface}")
        if is_brandname_collision_surface(surface, grounding):   # EVIDENCE_GRAPH_BRANDNAME_GATE (default OFF)
            reasons.append(f"{side}:brandname_collision:{surface}")
        if sentence:  # context-aware homograph gate (URL-fragment / modifier-group) — needs provenance
            for r in context_homograph_reasons(surface, grounding, node_class, sentence):
                reasons.append(f"{side}:{r}")
        if semantic_config is not None:
            for r in semantic_specificity_reasons(surface, grounding, node_class, semantic_config):
                reasons.append(f"{side}:{r}")
    # Lane 2 gate-fix: a grounded specific-Receptor partner rescues a cognate-ligand-class metabolite
    # or a generic-GO pathway (the receptor-spine edges) — recall-only, never adds a drop.
    return partner_context_rescues(
        reasons, src_grounding=src_grounding, src_surface=src_surface, src_class=src_class,
        dst_grounding=dst_grounding, dst_surface=dst_surface, dst_class=dst_class)

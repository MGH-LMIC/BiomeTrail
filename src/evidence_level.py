"""DESCRIPTIVE model-system / study-type tags for graph-edge FILTERING.

This is NOT a credibility, quality, or evidence-STRENGTH measure. It answers only "what model
system / study type produced this claim?" (human / mouse / rat / in-vitro / clinical-trial) so a
clinician can filter a cited traversal to the kind of evidence they care about. How *reliable* an
edge is — corroboration, study design, sample size — is the separate, methodological **Evidence
Strength Score** in `study_quality.py` (explicitly NOT journal impact factor; the evidence graph's answer to
Chirumbolo critique #3). Keeping these two axes apart is deliberate: conflating "what model system"
with "how trustworthy" was the conceptual error this module was demoted to fix.

REVIEWS are excluded by construction — the corpus harvest filters out review publication types
(`harvest_pubmed.py`), so there is no "Review" tag and every edge traces to a primary-evidence
sentence.

Tags (positive enumeration): Human, Animal, Mouse, Rat, In vitro, Clinical Trial, N/A.
Multi-tag (a translational study can be Human + Animal + In vitro); papers PubMed has not
MEDLINE-indexed get an explicit N/A (never silently dropped); an edge's tag set is the UNION over
its supporting papers. There is intentionally NO ranking / "best" function here — ordering implies
a credibility hierarchy, which belongs to the Evidence Strength Score, not to descriptive tags.
"""
from __future__ import annotations

# --- PubMed publication types (lowercased) — STUDY TYPE, primary only (reviews are pre-excluded) -
_PUBTYPE_CLINICAL_TRIAL = {
    "randomized controlled trial", "controlled clinical trial", "clinical trial",
    "clinical trial, phase i", "clinical trial, phase ii", "clinical trial, phase iii",
    "clinical trial, phase iv", "pragmatic clinical trial", "adaptive clinical trial",
    "equivalence trial", "clinical trial, veterinary",
}

# --- MeSH descriptor roots (lowercased; matched as exact OR "root,..." hierarchy prefix) --------
_MESH_HUMAN = {"humans"}
_MESH_MOUSE = {"mice"}                         # "Mice", "Mice, Inbred C57BL", "Mice, Knockout", …
_MESH_RAT = {"rats"}
_MESH_ANIMAL_OTHER = {
    "animals", "dogs", "swine", "sus scrofa", "rabbits", "zebrafish", "drosophila",
    "drosophila melanogaster", "caenorhabditis elegans", "primates", "macaca", "macaca mulatta",
    "sheep", "cattle", "guinea pigs", "chickens", "horses", "fishes",
}
_MESH_ANIMAL_MODEL = {"disease models, animal", "germ-free life", "specific pathogen-free organisms"}
_MESH_INVITRO = {
    "in vitro techniques", "cells, cultured", "cell line", "cell line, tumor", "caco-2 cells",
    "hek293 cells", "hep g2 cells", "ht29 cells", "organoids", "spheroids, cellular",
    "coculture techniques", "primary cell culture", "cell culture techniques",
}
_MESH_HUMAN_OBSERVATIONAL = {
    "cohort studies", "case-control studies", "cross-sectional studies", "prospective studies",
    "retrospective studies", "longitudinal studies", "follow-up studies",
}
_MESH_CLINICAL_TRIAL = {
    "randomized controlled trials as topic", "clinical trials as topic", "double-blind method",
    "random allocation", "placebos",
}

# Descriptive vocabulary the app's "Model System / Study Type" filter renders. No order = no ranking.
MODEL_SYSTEM_TAGS = ("Human", "Animal", "Mouse", "Rat", "In vitro", "Clinical Trial", "N/A")


def _mesh_hit(mesh: set[str], roots: set[str]) -> bool:
    """A MeSH descriptor matches a root if it equals it or descends from it ("Mice, Inbred C57BL"
    matches root "mice"). MeSH writes the hierarchy as "Descriptor, Qualifier"."""
    return any(m == r or m.startswith(r + ",") for m in mesh for r in roots)


def model_system_tags(mesh_terms, pub_types=None) -> set[str]:
    """Map a paper's MeSH descriptors + publication types to a DESCRIPTIVE set of model-system /
    study-type tags. Returns a non-empty set; {"N/A"} when nothing maps. NOT a credibility ranking."""
    mesh = {m.strip().lower() for m in (mesh_terms or []) if m and m.strip()}
    pubs = {p.strip().lower() for p in (pub_types or []) if p and p.strip()}
    tags: set[str] = set()

    if _mesh_hit(mesh, _MESH_HUMAN) or _mesh_hit(mesh, _MESH_HUMAN_OBSERVATIONAL):
        tags.add("Human")
    if _mesh_hit(mesh, _MESH_MOUSE):
        tags |= {"Animal", "Mouse"}
    if _mesh_hit(mesh, _MESH_RAT):
        tags |= {"Animal", "Rat"}
    if _mesh_hit(mesh, _MESH_ANIMAL_OTHER) or _mesh_hit(mesh, _MESH_ANIMAL_MODEL):
        tags.add("Animal")
    if _mesh_hit(mesh, _MESH_INVITRO):
        tags.add("In vitro")
    if (pubs & _PUBTYPE_CLINICAL_TRIAL) or _mesh_hit(mesh, _MESH_CLINICAL_TRIAL):
        tags.add("Clinical Trial")
        tags.add("Human")  # an interventional human clinical study is, by definition, human-system

    return tags or {"N/A"}


def edge_model_systems(per_pmid_tags) -> set[str]:
    """Aggregate the model-system tags for an edge = UNION over its supporting papers. Drops N/A if
    any real tag exists; {"N/A"} if none."""
    union: set[str] = set()
    for t in per_pmid_tags:
        union |= set(t)
    real = union - {"N/A"}
    return real or {"N/A"}

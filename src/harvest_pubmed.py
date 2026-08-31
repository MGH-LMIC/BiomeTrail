from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

if __package__ is None or __package__ == "":
    sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.artifact_utils import write_jsonl, write_manifest
from src.hyperparams_config import HP
from src.schema_utils import SchemaValidationError, load_schema, validate_record
from src.types import PaperRecord, to_dict

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
PMC_IDCONV = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
PUBMED_ESEARCH_MAX_IDS = 9998


# MINERVA-parity. MINERVA's harvest microbiome block is 4 BARE
# terms (microbiome / microbiota / dysbiosis / microbiome alterations) which
# trigger PubMed's Automatic Term Mapping -> MeSH explosion + All-Fields.
# Our [Title/Abstract]-only block missed ~26k microbiome papers MINERVA's net
# caught (MeSH-tagged but term not in title/abstract; measured 2026-06-07).
# Fold MINERVA's harvest block in VERBATIM (4 bare terms -> PubMed ATM = MeSH
# explosion + All-Fields) so the strict frame is a guaranteed SUPERSET of
# MINERVA's microbiome net. Measured 2026-06-07: explicit MeSH terms alone only
# closed the 26,177-paper gap to 13,361 (the residual is All-Fields/keyword-only
# hits); OR-ing MINERVA's bare terms in verbatim drives it to ~0 by construction.
# The imaging AND-clause in every profile absorbs the added recall's precision
# cost. Taxa-name broadening stays OUT of the strict frame
# per DESIGN_PRECISION_FIRST_V1 §6 (P6/P7 = separate named profile only) ->
# see MICROBIOME_TAXA_BLOCK below.
MICROBIOME_BLOCK = (
    "((microbiome[Title/Abstract]) OR (microbiota[Title/Abstract]) OR "
    "(gut microbiota[Title/Abstract]) OR (intratumoral microbiome[Title/Abstract]) OR "
    "(intratumoral microbiota[Title/Abstract]) OR (dysbiosis[Title/Abstract]) OR "
    "(microbiome alterations[Title/Abstract]) OR "
    "(alpha diversity[Title/Abstract]) OR (beta diversity[Title/Abstract]) OR "
    "(microbiota composition[Title/Abstract]) OR (microbiome abundance[Title/Abstract]) OR "
    "(microbial signature[Title/Abstract]) OR (microbial signatures[Title/Abstract]) OR "
    "(microbial community[Title/Abstract]) OR "
    "(16S rRNA[Title/Abstract]) OR (metagenomic*[Title/Abstract]) OR "
    "(metagenome[Title/Abstract]) OR (gut flora[Title/Abstract]) OR "
    "(bacteriome[Title/Abstract]) OR (mycobiome[Title/Abstract]) OR "
    "(virome[Title/Abstract]) OR (shotgun metagenomic*[Title/Abstract]) OR "
    "(fecal microbiota transplant*[Title/Abstract]) OR "
    "(microbial diversity[Title/Abstract]) OR "
    # MINERVA harvest block, verbatim — bare terms invoke PubMed ATM (MeSH
    # explosion incl. Gastrointestinal Microbiome + All-Fields). This sub-clause
    # makes MICROBIOME_BLOCK a strict superset of MINERVA's net; the
    # [Title/Abstract] terms above add specificity (16S/metagenomic/virome/...)
    # that MINERVA's 4-term block lacks.
    "(microbiome) OR (microbiota) OR (dysbiosis) OR (microbiome alterations))"
)

# "+more" taxa-name expansion. DELIBERATELY a separate profile,
# NOT folded into MICROBIOME_BLOCK: taxa-block broadening changes corpus
# identity (DESIGN_PRECISION_FIRST_V1 §6, P6/P7 -> separate named profile only;
# enforced by tests/test_harvest_pubmed_queries.py which asserts the strict
# query carries no seed taxa). High-yield genera appear in titles WITHOUT the
# word "microbiome" (e.g. "Fusobacterium nucleatum in colorectal cancer").
# Includes the genera behind the three thesis 3-hop closers (Ruminococcus,
# Peptostreptococcus, Eubacterium, Faecalibacterium) + common gut taxa +
# method terms beyond the strict block.
MICROBIOME_TAXA_BLOCK = (
    "((Faecalibacterium[Title/Abstract]) OR (Akkermansia[Title/Abstract]) OR "
    "(Fusobacterium[Title/Abstract]) OR (Prevotella[Title/Abstract]) OR "
    "(Bacteroides[Title/Abstract]) OR (Ruminococcus[Title/Abstract]) OR "
    "(Bifidobacterium[Title/Abstract]) OR (Roseburia[Title/Abstract]) OR "
    "(Eubacterium[Title/Abstract]) OR (Peptostreptococcus[Title/Abstract]) OR "
    "(Clostridium[Title/Abstract]) OR (Clostridioides[Title/Abstract]) OR "
    "(Lactobacillus[Title/Abstract]) OR "
    "(Enterococcus[Title/Abstract]) OR (Escherichia coli[Title/Abstract]) OR "
    "(ITS sequencing[Title/Abstract]) OR (amplicon sequencing[Title/Abstract]) OR "
    "(18S rRNA[Title/Abstract]) OR (metataxonomic*[Title/Abstract]))"
)

MICROBIOME_BLOCK_TAXA_EXPANDED = f"({MICROBIOME_BLOCK} OR {MICROBIOME_TAXA_BLOCK})"

NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK = (
    "NOT ((review[Publication Type]) OR "
    "(systematic review[Title/Abstract]) OR "
    "(meta-analysis[Title/Abstract]) OR "
    "(protocol[Title/Abstract]) OR "
    "(rationale and design[Title/Abstract]))"
)

# Metabolite-Receptor Spine — first PoC lane.
# Metabolic axis: SCFA -> FFAR2/FFAR3 -> GLP-1 / MASLD / T2D. Metabolite-centric:
# the SCFA + FFAR/incretin/outcome legs carry the mechanism; the microbe producer
# (Faecalibacterium, Roseburia, ...) is recovered downstream by NER. Microbiome leg
# uses the taxa-expanded block so SCFA-producing genera named in titles without the
# word "microbiome" are still caught.
SCFA_METABOLITE_BLOCK = (
    "((short-chain fatty acid*[Title/Abstract]) OR "
    "(short chain fatty acid*[Title/Abstract]) OR (SCFA[Title/Abstract]) OR "
    "(SCFAs[Title/Abstract]) OR (butyrate[Title/Abstract]) OR "
    "(butyric acid[Title/Abstract]) OR (propionate[Title/Abstract]) OR "
    "(propionic acid[Title/Abstract]) OR (acetate[Title/Abstract]))"
)

FFAR_INCRETIN_OUTCOME_BLOCK = (
    "((FFAR2[Title/Abstract]) OR (FFAR3[Title/Abstract]) OR "
    "(GPR43[Title/Abstract]) OR (GPR41[Title/Abstract]) OR "
    "(free fatty acid receptor[Title/Abstract]) OR (GLP-1[Title/Abstract]) OR "
    "(glucagon-like peptide[Title/Abstract]) OR (incretin*[Title/Abstract]) OR "
    "(enteroendocrine[Title/Abstract]) OR (PYY[Title/Abstract]) OR "
    "(peptide YY[Title/Abstract]) OR (MASLD[Title/Abstract]) OR "
    "(MASH[Title/Abstract]) OR (NAFLD[Title/Abstract]) OR (NASH[Title/Abstract]) OR "
    "(hepatic steatosis[Title/Abstract]) OR (type 2 diabetes[Title/Abstract]) OR "
    "(insulin resistance[Title/Abstract]) OR (glucose homeostasis[Title/Abstract]))"
)

MICROBE_SCFA_FFAR_GLP1_QUERY = (
    f"({MICROBIOME_BLOCK_TAXA_EXPANDED} "
    f"AND {SCFA_METABOLITE_BLOCK} "
    f"AND {FFAR_INCRETIN_OUTCOME_BLOCK}) "
    f"{NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK}"
)


# Metabolite-Receptor Spine — full FIVE-AXIS expansion (2026-06-11, operator-
# authorized scale-up). Broadens the corpus from the single metabolic PoC to all
# five spine output-systems: Gut-Brain, Immune, Metabolic, Cardiovascular, and
# Pharmacomicrobiomics. Shape mirrors the PoC: microbiome (taxa-expanded) AND a
# union of the five axes' metabolite / receptor / pathway / outcome signal terms.
# Deliberately broad (thousands of papers); the dictionary/grounding NER + generative
# relation gate + deterministic domain/hygiene + provenance gates carry precision downstream.
GUT_BRAIN_BLOCK = (
    "((serotonin[Title/Abstract]) OR (5-HT[Title/Abstract]) OR "
    "(GABA[Title/Abstract]) OR (gamma-aminobutyric acid[Title/Abstract]) OR "
    "(dopamine[Title/Abstract]) OR (tryptophan[Title/Abstract]) OR "
    "(kynurenine[Title/Abstract]) OR (indole[Title/Abstract]) OR "
    "(gut-brain axis[Title/Abstract]) OR (gut brain axis[Title/Abstract]) OR "
    "(microbiota-gut-brain[Title/Abstract]) OR (neuroinflammation[Title/Abstract]) OR "
    "(BDNF[Title/Abstract]) OR (vagus nerve[Title/Abstract]) OR "
    "(depression[Title/Abstract]) OR (anxiety[Title/Abstract]) OR "
    "(cognition[Title/Abstract]) OR (neurodegeneration[Title/Abstract]) OR "
    "(Parkinson*[Title/Abstract]) OR (Alzheimer*[Title/Abstract]) OR "
    "(autism[Title/Abstract]) OR "
    # extra neurotransmitters + kynurenine-pathway intermediates coverage gap)
    "(glutamate[Title/Abstract]) OR (glutamatergic[Title/Abstract]) OR "
    "(acetylcholine[Title/Abstract]) OR (cholinergic[Title/Abstract]) OR "
    "(norepinephrine[Title/Abstract]) OR (noradrenaline[Title/Abstract]) OR "
    "(histamine[Title/Abstract]) OR (glycine[Title/Abstract]) OR "
    "(kynurenic acid[Title/Abstract]) OR (quinolinic acid[Title/Abstract]) OR "
    "(xanthurenic acid[Title/Abstract]) OR (picolinic acid[Title/Abstract]) OR "
    "(3-hydroxykynurenine[Title/Abstract]) OR (anthranilic acid[Title/Abstract]))"
)

IMMUNE_BLOCK = (
    "((lipopolysaccharide[Title/Abstract]) OR (LPS[Title/Abstract]) OR "
    "(TLR4[Title/Abstract]) OR (TLR2[Title/Abstract]) OR "
    "(toll-like receptor*[Title/Abstract]) OR (NLRP3[Title/Abstract]) OR "
    "(inflammasome[Title/Abstract]) OR (regulatory T cell*[Title/Abstract]) OR "
    "(Treg[Title/Abstract]) OR (Th17[Title/Abstract]) OR "
    "(NF-kB[Title/Abstract]) OR (NF-kappaB[Title/Abstract]) OR "
    "(cytokine*[Title/Abstract]) OR (interleukin*[Title/Abstract]) OR "
    "(aryl hydrocarbon receptor[Title/Abstract]) OR (AhR[Title/Abstract]) OR "
    "(intestinal barrier[Title/Abstract]) OR (mucosal immunity[Title/Abstract]) OR "
    "(inflammatory bowel disease[Title/Abstract]) OR (colitis[Title/Abstract]))"
)

METABOLIC_AXIS_BLOCK = (
    "((short-chain fatty acid*[Title/Abstract]) OR (SCFA[Title/Abstract]) OR "
    "(butyrate[Title/Abstract]) OR (propionate[Title/Abstract]) OR "
    "(acetate[Title/Abstract]) OR (succinate[Title/Abstract]) OR "
    "(SUCNR1[Title/Abstract]) OR (GPR91[Title/Abstract]) OR "
    "(FFAR2[Title/Abstract]) OR (FFAR3[Title/Abstract]) OR "
    "(GPR43[Title/Abstract]) OR (GPR41[Title/Abstract]) OR (GLP-1[Title/Abstract]) OR "
    "(incretin*[Title/Abstract]) OR (bile acid*[Title/Abstract]) OR "
    "(FXR[Title/Abstract]) OR (TGR5[Title/Abstract]) OR "
    "(insulin resistance[Title/Abstract]) OR (type 2 diabetes[Title/Abstract]) OR "
    "(MASLD[Title/Abstract]) OR (NAFLD[Title/Abstract]) OR (obesity[Title/Abstract]))"
)

CARDIOVASCULAR_BLOCK = (
    "((trimethylamine N-oxide[Title/Abstract]) OR (TMAO[Title/Abstract]) OR "
    "(trimethylamine[Title/Abstract]) OR (phenylacetylglutamine[Title/Abstract]) OR "
    "(choline[Title/Abstract]) OR (carnitine[Title/Abstract]) OR "
    "(atherosclerosis[Title/Abstract]) OR (atherosclerotic[Title/Abstract]) OR "
    "(cardiovascular disease[Title/Abstract]) OR (heart failure[Title/Abstract]) OR "
    "(platelet[Title/Abstract]) OR (thrombosis[Title/Abstract]) OR "
    "(endothelial[Title/Abstract]) OR (hypertension[Title/Abstract]))"
)

PHARMACOMICROBIOMICS_BLOCK = (
    "((pharmacomicrobiomics[Title/Abstract]) OR (drug metabolism[Title/Abstract]) OR "
    "(xenobiotic*[Title/Abstract]) OR (levodopa[Title/Abstract]) OR "
    "(L-DOPA[Title/Abstract]) OR (digoxin[Title/Abstract]) OR "
    "(irinotecan[Title/Abstract]) OR (5-fluorouracil[Title/Abstract]) OR "
    "(sulfasalazine[Title/Abstract]) OR (immune checkpoint[Title/Abstract]) OR "
    "(immunotherapy[Title/Abstract]) OR (PD-1[Title/Abstract]) OR "
    "(PD-L1[Title/Abstract]) OR (checkpoint inhibitor*[Title/Abstract]) OR "
    "(drug response[Title/Abstract]) OR (chemotherapy[Title/Abstract]) OR "
    "(beta-glucuronidase[Title/Abstract]) OR (antibiotic*[Title/Abstract]))"
)

# Cross-axis pathophysiology (2026-06-11, operator pre-flight): vitamins, hormones,
# fertility/reproduction, neurotransmitters, and drug-diet/nutrient interactions — broadens
# the corpus beyond the five core axes into shared endocrine / reproductive / nutrient
# mechanisms (e.g. calcium chelating drug absorption).
VITAMIN_HORMONE_REPRO_DRUGDIET_BLOCK = (
    "((vitamin[Title/Abstract]) OR (folate[Title/Abstract]) OR (folic acid[Title/Abstract]) OR "
    "(vitamin B12[Title/Abstract]) OR (cobalamin[Title/Abstract]) OR (vitamin D[Title/Abstract]) OR "
    "(vitamin K[Title/Abstract]) OR (riboflavin[Title/Abstract]) OR (biotin[Title/Abstract]) OR "
    "(hormone[Title/Abstract]) OR (estrogen[Title/Abstract]) OR (oestrogen[Title/Abstract]) OR "
    "(testosterone[Title/Abstract]) OR (cortisol[Title/Abstract]) OR (thyroid[Title/Abstract]) OR "
    "(leptin[Title/Abstract]) OR (ghrelin[Title/Abstract]) OR (steroid hormone[Title/Abstract]) OR "
    "(fertility[Title/Abstract]) OR (reproduction[Title/Abstract]) OR (pregnancy[Title/Abstract]) OR "
    "(polycystic ovary[Title/Abstract]) OR (endometriosis[Title/Abstract]) OR (preeclampsia[Title/Abstract]) OR "
    "(neurotransmitter*[Title/Abstract]) OR "
    "(drug-nutrient interaction*[Title/Abstract]) OR (drug-diet interaction*[Title/Abstract]) OR "
    "(food-drug interaction*[Title/Abstract]) OR (nutrient absorption[Title/Abstract]) OR "
    "(drug bioavailability[Title/Abstract]) OR (chelation[Title/Abstract]))"
)

# Trace minerals / micronutrients coverage gap): microbe-mineral interplay —
# zinc/iron/selenium absorption, hepcidin/ferritin iron regulation, metallothionein.
MINERAL_MICRONUTRIENT_BLOCK = (
    "((zinc[Title/Abstract]) OR (magnesium[Title/Abstract]) OR "
    "(iron[Title/Abstract]) OR (selenium[Title/Abstract]) OR "
    "(copper[Title/Abstract]) OR (manganese[Title/Abstract]) OR "
    "(calcium[Title/Abstract]) OR (molybdenum[Title/Abstract]) OR "
    "(iodine[Title/Abstract]) OR (ferritin[Title/Abstract]) OR "
    "(hepcidin[Title/Abstract]) OR (metallothionein[Title/Abstract]) OR "
    "(trace element*[Title/Abstract]) OR (micronutrient*[Title/Abstract]) OR "
    "(mineral absorption[Title/Abstract]))"
)

# Omega-3/6 PUFAs + eicosanoids coverage gap): a major metabolite class the
# five core axes omitted; microbiome modulates and is modulated by dietary PUFAs.
PUFA_LIPID_BLOCK = (
    "((omega-3[Title/Abstract]) OR (omega-6[Title/Abstract]) OR "
    "(n-3 fatty acid*[Title/Abstract]) OR (n-6 fatty acid*[Title/Abstract]) OR "
    "(polyunsaturated fatty acid*[Title/Abstract]) OR (PUFA[Title/Abstract]) OR "
    "(docosahexaenoic acid[Title/Abstract]) OR (eicosapentaenoic acid[Title/Abstract]) OR "
    "(arachidonic acid[Title/Abstract]) OR (linoleic acid[Title/Abstract]) OR "
    "(alpha-linolenic acid[Title/Abstract]) OR (conjugated linoleic acid[Title/Abstract]) OR "
    "(eicosanoid*[Title/Abstract]))"
)

SPINE_FIVE_AXES_SIGNAL_BLOCK = (
    f"({GUT_BRAIN_BLOCK} OR {IMMUNE_BLOCK} OR {METABOLIC_AXIS_BLOCK} "
    f"OR {CARDIOVASCULAR_BLOCK} OR {PHARMACOMICROBIOMICS_BLOCK} "
    f"OR {VITAMIN_HORMONE_REPRO_DRUGDIET_BLOCK} "
    f"OR {MINERAL_MICRONUTRIENT_BLOCK} OR {PUFA_LIPID_BLOCK})"
)

MICROBE_SPINE_FIVE_AXES_QUERY = (
    f"({MICROBIOME_BLOCK_TAXA_EXPANDED} "
    f"AND {SPINE_FIVE_AXES_SIGNAL_BLOCK}) "
    f"{NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK}"
)


# V1 mechanistic reuse-extensions, 2026-06-22) — the project documentation "Research
# Scope (V1 frozen)". A SEPARATE named profile, deliberately NOT folded into spine_five_axes:
# it changes corpus identity, so the scope freeze + the RUN_CONTEXT widening rule require it
# stand alone until the marginal-yield dry-run + a gated re-harvest justify merging. Each block
# is a SIGNAL block (AND-gated against the microbiome block in the query below).
ONCOLOGY_TOXICO_BLOCK = (
    "((carcinogen*[Title/Abstract]) OR (procarcinogen*[Title/Abstract]) OR "
    "(genotoxic*[Title/Abstract]) OR (mutagen*[Title/Abstract]) OR "
    "(carcinogenesis[Title/Abstract]) OR (DNA adduct*[Title/Abstract]) OR "
    "(nitrosamine*[Title/Abstract]) OR (N-nitroso*[Title/Abstract]) OR "
    "(polycyclic aromatic hydrocarbon*[Title/Abstract]) OR (benzopyrene[Title/Abstract]) OR "
    "(heterocyclic amine*[Title/Abstract]) OR (PhIP[Title/Abstract]) OR "
    "(aflatoxin*[Title/Abstract]) OR (mycotoxin*[Title/Abstract]) OR (ochratoxin*[Title/Abstract]) OR "
    "(beta-glucuronidase[Title/Abstract]) OR (azoreductase[Title/Abstract]) OR "
    "(nitroreductase[Title/Abstract]) OR (estrobolome[Title/Abstract]) OR "
    "(colorectal cancer[Title/Abstract]) OR (colorectal neoplasm*[Title/Abstract]) OR "
    "(gastric cancer[Title/Abstract]) OR (hepatocellular carcinoma[Title/Abstract]) OR "
    "(pancreatic cancer[Title/Abstract]) OR (breast cancer[Title/Abstract]) OR "
    "(endometrial cancer[Title/Abstract]) OR (cholangiocarcinoma[Title/Abstract]) OR "
    "(arsenic[Title/Abstract]) OR (cadmium[Title/Abstract]) OR (methylmercury[Title/Abstract]))"
)

GUT_KIDNEY_BLOCK = (
    "((uremic toxin*[Title/Abstract]) OR (uraemic toxin*[Title/Abstract]) OR "
    "(indoxyl sulfate[Title/Abstract]) OR (p-cresyl sulfate[Title/Abstract]) OR "
    "(p-cresol[Title/Abstract]) OR (phenyl sulfate[Title/Abstract]) OR "
    "(trimethylamine N-oxide[Title/Abstract]) OR (TMAO[Title/Abstract]) OR "
    "(chronic kidney disease[Title/Abstract]) OR (diabetic nephropathy[Title/Abstract]) OR "
    "(diabetic kidney disease[Title/Abstract]) OR (end-stage renal disease[Title/Abstract]) OR "
    "(IgA nephropathy[Title/Abstract]) OR (uremia[Title/Abstract]) OR "
    "(hemodialysis[Title/Abstract]) OR (chronic renal failure[Title/Abstract]))"
)

COLONIZATION_RESISTANCE_BLOCK = (
    "((colonization resistance[Title/Abstract]) OR (colonisation resistance[Title/Abstract]) OR "
    "(Clostridioides difficile[Title/Abstract]) OR (Clostridium difficile[Title/Abstract]) OR "
    "(pseudomembranous colitis[Title/Abstract]) OR (secondary bile acid*[Title/Abstract]) OR "
    "(deoxycholic acid[Title/Abstract]) OR (lithocholic acid[Title/Abstract]) OR "
    "(bile salt hydrolase[Title/Abstract]) OR (Clostridium scindens[Title/Abstract]) OR "
    "(spore germination[Title/Abstract]))"
)

SPINE_V1_EXTENSION_SIGNAL_BLOCK = (
    f"({ONCOLOGY_TOXICO_BLOCK} OR {GUT_KIDNEY_BLOCK} OR {COLONIZATION_RESISTANCE_BLOCK})"
)

MICROBE_SPINE_V1_EXTENSION_QUERY = (
    f"({MICROBIOME_BLOCK_TAXA_EXPANDED} "
    f"AND {SPINE_V1_EXTENSION_SIGNAL_BLOCK}) "
    f"{NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK}"
)


# B2 harvest-scope union — the FULL v23-pass corpus scope:
# spine_five_axes ∪ spine_v1_extensions. A SEPARATE named profile (positive enumeration;
# corpus-identity change), NOT a mutation of either source. Both source queries share the SAME
# microbiome anchor (MICROBIOME_BLOCK_TAXA_EXPANDED) and the SAME non-primary-article exclusion,
# so the union factors to ONE anchor AND (five-axes-signal OR v1-signal) with the exclusion applied
# ONCE — provably identical to ((five_axes) OR (v1_extensions)) by distribution
# [(M∧A)¬X ∨ (M∧B)¬X ≡ (M∧(A∨B))¬X], but without the duplicated anchor/exclusion. Operator B2
# decision; the one gate to the full v23 Stage-A rebuild.
MICROBE_SPINE_FIVE_AXES_PLUS_V1_QUERY = (
    f"({MICROBIOME_BLOCK_TAXA_EXPANDED} "
    f"AND ({SPINE_FIVE_AXES_SIGNAL_BLOCK} OR {SPINE_V1_EXTENSION_SIGNAL_BLOCK})) "
    f"{NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK}"
)


# Community / SynCom coverage profile (Track 3, 2026-06-29). Keyed on multi-microbial COLLECTIVE
# markers to RAISE the community-membership coverage baseline (the ~3.4% genuine-collective rate is a
# profile (corpus-identity change, positive enumeration; like spine_v1_extensions). Microbiome-gated
# (taxa-expanded) so the corpus stays on the mammalian-host spine; the collective markers fire in
# off-domain ecosystems too (aquaculture/fermentation/soil), so the harvest MUST be run through the
# paper-level Domain_Context_Gate (src.domain_context_gate.paper_domain_verdict) at Stage-2.5 to
# guarantee zero non-mammalian leakage (validated: tests/test_domain_context_gate.py
# ::TestSynComProfileZeroLeakage). The query AND-gate alone cannot exclude a shrimp/wine SynCom paper.
COLLECTIVE_MARKER_BLOCK = (
    "((synthetic community[Title/Abstract]) OR (synthetic communities[Title/Abstract]) OR "
    "(SynCom[Title/Abstract]) OR (SynComs[Title/Abstract]) OR "
    "(defined consortium[Title/Abstract]) OR (defined consortia[Title/Abstract]) OR "
    "(microbial consortium[Title/Abstract]) OR (microbial consortia[Title/Abstract]) OR "
    "(bacterial consortium[Title/Abstract]) OR (co-culture[Title/Abstract]) OR "
    "(coculture[Title/Abstract]) OR (co-cultivation[Title/Abstract]) OR "
    "(syntrophy[Title/Abstract]) OR (syntrophic[Title/Abstract]) OR "
    "(cross-feeding[Title/Abstract]) OR (cross feeding[Title/Abstract]) OR "
    "(metabolic interaction*[Title/Abstract]) OR (interspecies[Title/Abstract]))"
)

MICROBE_SYNCOM_QUERY = (
    f"({MICROBIOME_BLOCK_TAXA_EXPANDED} "
    f"AND {COLLECTIVE_MARKER_BLOCK}) "
    f"{NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK}"
)


QUERY_PROFILES: dict[str, str] = {
    # Metabolite-Receptor Spine — full five-axis scale-up:
    "spine_five_axes": MICROBE_SPINE_FIVE_AXES_QUERY,
    # Metabolite-Receptor Spine — active PoC lane:
    "metabolic_scfa_ffar_glp1": MICROBE_SCFA_FFAR_GLP1_QUERY,
    # V1 mechanistic reuse-extensions, 2026-06-22): oncology/toxico + gut-kidney + CDI
    # colonization resistance. SEPARATE profile (corpus-identity change); see Research Scope.
    "spine_v1_extensions": MICROBE_SPINE_V1_EXTENSION_QUERY,
    # Community/SynCom coverage profile (Track 3, 2026-06-29): collective-marker keyed; Domain_Context_
    # Gate enforces zero non-mammalian leakage at Stage-2.5.
    "syncom_community": MICROBE_SYNCOM_QUERY,
    # B2 harvest-scope union: spine_five_axes ∪ spine_v1_extensions — the full v23-pass
    # corpus. SEPARATE named profile (corpus-identity change), factored to one anchor + one exclusion.
    "spine_five_axes_plus_v1": MICROBE_SPINE_FIVE_AXES_PLUS_V1_QUERY,
}


def build_query(base_query: str, language: str | None = "english") -> str:
    query = f"({base_query})"
    if language:
        query = f"{query} AND ({language}[Language])"
    return query


def _sleep_for_ncbi(api_key: str | None) -> None:
    # NCBI guidance is stricter without an API key; keep calls polite for large runs.
    time.sleep(0.12 if api_key else 0.34)


def _parse_json_body(body: str) -> dict[str, Any]:
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        # NCBI occasionally returns control characters inside otherwise valid JSON.
        return json.loads(body, strict=False)


def _date_to_ncbi(value: date) -> str:
    return value.strftime("%Y/%m/%d")


def _midpoint_date(start_date: date, end_date: date) -> date:
    return start_date + timedelta(days=(end_date - start_date).days // 2)


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


# --- Incremental-harvest piece 2: load a PRIOR PMID set for the opt-in diff filter ----------------
def _read_pmid_lines(path: str | Path) -> list[str]:
    """Read a one-PMID-per-line file (blank lines ignored). Shared by the sidecar reader and the
    ``--exclude-pmids`` reader (the manifest sidecar IS this format)."""
    out: list[str] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            pmid = line.strip()
            if pmid:
                out.append(pmid)
    return out


def pmids_from_manifest(manifest_path: str | Path) -> list[str]:
    """Read the harvested-PMID set a prior harvest manifest points at (piece 1's sidecar). Uses the
    manifest's ``outputs['harvested_pmids']`` pointer when present, else the ``<stem>.pmids.txt``
    naming convention beside the manifest."""
    manifest_path = Path(manifest_path)
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    pointer = payload.get("outputs", {}).get("harvested_pmids")
    sidecar = (
        manifest_path.with_name(pointer)
        if pointer
        else manifest_path.with_name(manifest_path.stem + ".pmids.txt")
    )
    if not sidecar.exists():
        raise FileNotFoundError(
            f"manifest {manifest_path.name} has no harvested-PMID sidecar ({sidecar.name}); "
            "it predates incremental-harvest piece 1 or the sidecar was moved.")
    return _read_pmid_lines(sidecar)


def load_prior_pmids(
    *,
    exclude_pmids_file: str | Path | None = None,
    since_manifest: str | Path | None = None,
) -> set[str]:
    """Union the prior-PMID sources for the diff filter: an explicit one-per-line ``--exclude-pmids``
    file and/or a ``--since-manifest`` harvest manifest (via its PMID sidecar). No source -> empty set
    (the filter is then a no-op, i.e. default OFF)."""
    prior: set[str] = set()
    if exclude_pmids_file:
        prior.update(_read_pmid_lines(exclude_pmids_file))
    if since_manifest:
        prior.update(pmids_from_manifest(since_manifest))
    return prior


# --- T10 (domino C-1): harvest reproducibility, all behind a default-OFF flag ---------------
# The legacy esearch pull has no `sort`, so a capped/paged harvest is not reproducible across
# days; and the date-bisection fills the target earliest-first and returns before it queries the
# recent half (dropping it entirely on any capped large harvest). Both fixes ship behind
# EVIDENCE_GRAPH_HARVEST_REPRODUCIBLE so the deployed harvest is reproduced byte-for-byte until flipped.
_TRUE_FLAGS = {"1", "true", "yes", "on"}


def _harvest_reproducible_enabled(flag: bool | None = None) -> bool:
    """Resolve the reproducible-harvest switch. Explicit bool wins; else read the env flag
    (default OFF = legacy earliest-first, sort-less pull)."""
    if flag is not None:
        return flag
    return os.environ.get("EVIDENCE_GRAPH_HARVEST_REPRODUCIBLE", "").strip().lower() in _TRUE_FLAGS


def _esearch_sort_key() -> str:
    """The deterministic esearch sort key (tunable knob). Default `pmid` per the T10 spec; the
    operator can override to a documented value (e.g. `pub_date`) via EVIDENCE_GRAPH_HARVEST_SORT
    without a code change if NCBI rejects `pmid` at scale (verify on the network before flipping)."""
    return os.environ.get("EVIDENCE_GRAPH_HARVEST_SORT", "pmid").strip() or "pmid"


def _esearch_base_params(
    *,
    query: str,
    start_date: date,
    end_date: date,
    api_key: str | None,
    sort: str | None = None,
) -> dict[str, Any]:
    """Shared esearch parameter block. `sort` is added ONLY when provided (reproducible path);
    the default keeps the legacy sort-less params byte-for-byte."""
    params: dict[str, Any] = {
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "mindate": _date_to_ncbi(start_date),
        "maxdate": _date_to_ncbi(end_date),
        "datetype": "pdat",
    }
    if sort:
        params["sort"] = sort
    if api_key:
        params["api_key"] = api_key
    return params


def _proportional_split(target: int, left_avail: int, right_avail: int) -> tuple[int, int]:
    """Allocate `target` ids across two disjoint date halves proportional to their availability,
    capped by each half's availability, spilling any un-allocatable remainder to the other half.
    Guarantees left+right == min(target, left_avail+right_avail) so no half is silently dropped."""
    total_avail = left_avail + right_avail
    if total_avail <= 0 or target <= 0:
        return 0, 0
    capped = min(target, total_avail)
    left = min(round(capped * left_avail / total_avail), left_avail)
    right = capped - left
    if right > right_avail:  # right can't hold its share -> overflow back to the left
        overflow = right - right_avail
        right = right_avail
        left = min(left + overflow, left_avail)
    elif right < 0:
        right = 0
    return int(left), int(right)


def _http_get_json(
    url: str,
    params: dict[str, Any],
    timeout: int = HP.Fetch.HTTP_TIMEOUT_SECONDS,  # was 45
    max_retries: int = HP.Fetch.HTTP_MAX_RETRIES,  # was 6
    method: str = "GET",
) -> dict[str, Any]:
    encoded = urllib.parse.urlencode(params)
    attempt = 0
    while True:
        try:
            # POST when the query string is long: the MINERVA-parity + taxa
            # microbiome blocks make the esearch term exceed the GET URL limit
            # (HTTP 414). NCBI E-utilities accept the same params via POST body.
            if method == "POST":
                request = urllib.request.Request(url, data=encoded.encode("utf-8"))
            else:
                request = urllib.request.Request(f"{url}?{encoded}")
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8")
                return _parse_json_body(body)
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {429, 500, 502, 503, 504}
            if not retryable or attempt >= max_retries:
                raise

            retry_after = exc.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                sleep_s = min(HP.Fetch.HARVEST_RATELIMIT_BACKOFF_CAP, float(retry_after))
            else:
                sleep_s = min(HP.Fetch.HARVEST_RATELIMIT_BACKOFF_CAP, float(2**attempt))
            time.sleep(sleep_s)
            attempt += 1
        except urllib.error.URLError:
            if attempt >= max_retries:
                raise
            time.sleep(min(HP.Fetch.HARVEST_TRANSIENT_BACKOFF_CAP, float(2**attempt)))
            attempt += 1
        except (http.client.RemoteDisconnected, ConnectionError, TimeoutError):
            # Transient connection drops. RemoteDisconnected is raised by getresponse() and is
            # NOT wrapped in URLError by urllib, so the URLError clause above misses it — this is
            # exactly what aborted the 226k all-years harvest mid-run (~1,130 PMC idconv calls).
            # Retry with backoff instead of losing the whole in-memory harvest.
            if attempt >= max_retries:
                raise
            time.sleep(min(HP.Fetch.HARVEST_TRANSIENT_BACKOFF_CAP, float(2**attempt)))
            attempt += 1
        except json.JSONDecodeError:
            if attempt >= max_retries:
                raise
            time.sleep(min(HP.Fetch.HARVEST_TRANSIENT_BACKOFF_CAP, float(2**attempt)))
            attempt += 1
        except http.client.IncompleteRead:
            if attempt >= max_retries:
                raise
            time.sleep(min(HP.Fetch.HARVEST_TRANSIENT_BACKOFF_CAP, float(2**attempt)))
            attempt += 1


def _esearch_count(
    *,
    query: str,
    start_date: date,
    end_date: date,
    api_key: str | None,
) -> int:
    params = _esearch_base_params(
        query=query, start_date=start_date, end_date=end_date, api_key=api_key,
    )
    params.update({"retmax": 0, "retstart": 0})
    payload = _http_get_json(f"{EUTILS_BASE}/esearch.fcgi", params, method="POST")
    _sleep_for_ncbi(api_key)
    return int(payload.get("esearchresult", {}).get("count", 0) or 0)


def _esearch_ids_window(
    *,
    query: str,
    start_date: date,
    end_date: date,
    target_total: int,
    api_key: str | None,
    sort: str | None = None,
) -> list[str]:
    base_params = _esearch_base_params(
        query=query, start_date=start_date, end_date=end_date, api_key=api_key, sort=sort,
    )

    idlist: list[str] = []
    page_size = HP.Harvest.ESEARCH_PAGE_SIZE  # was 5000
    retstart = 0
    while retstart < target_total:
        batch_size = min(page_size, target_total - retstart)
        payload = _http_get_json(
            f"{EUTILS_BASE}/esearch.fcgi",
            {**base_params, "retstart": retstart, "retmax": batch_size},
            method="POST",
        )
        _sleep_for_ncbi(api_key)
        batch_ids = payload.get("esearchresult", {}).get("idlist", [])
        if not batch_ids:
            break
        idlist.extend(str(x) for x in batch_ids)
        retstart += len(batch_ids)
    return idlist


def _collect_pmids_for_range(
    *,
    query: str,
    start_date: date,
    end_date: date,
    target_total: int,
    api_key: str | None,
    reproducible: bool | None = None,
    known_count: int | None = None,
) -> list[str]:
    if target_total <= 0 or start_date > end_date:
        return []

    rep = _harvest_reproducible_enabled(reproducible)
    sort = _esearch_sort_key() if rep else None  # deterministic paged-pull order when reproducible

    # `known_count` lets the balanced recursion reuse the count its parent already fetched for the
    # proportional split, so the reproducible path issues no more count calls than the legacy one.
    total_available = (
        known_count
        if known_count is not None
        else _esearch_count(query=query, start_date=start_date, end_date=end_date, api_key=api_key)
    )
    if total_available <= 0:
        return []

    target_total = min(target_total, total_available)
    if total_available <= PUBMED_ESEARCH_MAX_IDS and target_total <= PUBMED_ESEARCH_MAX_IDS:
        return _esearch_ids_window(
            query=query,
            start_date=start_date,
            end_date=end_date,
            target_total=target_total,
            api_key=api_key,
            sort=sort,
        )

    if start_date >= end_date:
        return _esearch_ids_window(
            query=query,
            start_date=start_date,
            end_date=end_date,
            target_total=min(target_total, PUBMED_ESEARCH_MAX_IDS),
            api_key=api_key,
            sort=sort,
        )

    mid_date = _midpoint_date(start_date, end_date)
    right_start = mid_date + timedelta(days=1)

    if rep:
        # Balanced bisection: split the target across BOTH halves proportional to availability so a
        # capped harvest can never drop the recent half (the legacy recursion returns as soon as the
        # earlier half fills the target). Counts are fetched once per half and threaded down.
        left_avail = _esearch_count(
            query=query, start_date=start_date, end_date=mid_date, api_key=api_key
        )
        right_avail = _esearch_count(
            query=query, start_date=right_start, end_date=end_date, api_key=api_key
        )
        left_target, right_target = _proportional_split(target_total, left_avail, right_avail)
        left_ids = _collect_pmids_for_range(
            query=query,
            start_date=start_date,
            end_date=mid_date,
            target_total=left_target,
            api_key=api_key,
            reproducible=rep,
            known_count=left_avail,
        )
        # spill any left-half shortfall into the right half so the total target is still met
        right_target += left_target - len(left_ids)
        right_ids = _collect_pmids_for_range(
            query=query,
            start_date=right_start,
            end_date=end_date,
            target_total=right_target,
            api_key=api_key,
            reproducible=rep,
            known_count=right_avail,
        )
        return _dedupe_preserve_order(left_ids + right_ids)[:target_total]

    # Legacy earliest-first recursion (reproduced byte-for-byte when the flag is off).
    left_ids = _collect_pmids_for_range(
        query=query,
        start_date=start_date,
        end_date=mid_date,
        target_total=target_total,
        api_key=api_key,
        reproducible=rep,
    )
    remaining = target_total - len(left_ids)
    if remaining <= 0:
        return left_ids[:target_total]

    right_ids = _collect_pmids_for_range(
        query=query,
        start_date=right_start,
        end_date=end_date,
        target_total=remaining,
        api_key=api_key,
        reproducible=rep,
    )
    return _dedupe_preserve_order(left_ids + right_ids)[:target_total]


# ── EXHAUSTIVE-LEAF PARTITION ────────────────────────────────────────────────────────────────────
# Why a second algorithm rather than a fix to the one above. `_collect_pmids_for_range` is
# TARGET-driven: it is handed a number of ids to collect and stops when it has them. An exhaustive
# harvest is COVERAGE-driven: it must return every record in the window, and "how many" is an
# OUTPUT rather than an input. Those are different algorithms, and conflating them is precisely how
# completeness leaked — every truncation site above (`[:target_total]`, `min(target_total,
# PUBMED_ESEARCH_MAX_IDS)`, the legacy `if remaining <= 0: return left_ids`) is CORRECT for a
# target-driven pull and silently lossy for a coverage-driven one.
#
# The two measured loss mechanisms this closes, which fire under different conditions:
#   (A) the legacy earliest-first recursion returns as soon as the EARLY half fills the target and
#       never queries the recent half — so a capped harvest drops the most recent papers, which is
#       exactly the 2024-2025 shape. Documented in this module's own T10 comment since 2026-07-01,
#       fixed behind `EVIDENCE_GRAPH_HARVEST_REPRODUCIBLE`, and that flag defaults to off — so the fix has
#       never run. the project documentation: correct code that nothing calls.
#   (B) the `start_date >= end_date` branch truncates at `PUBMED_ESEARCH_MAX_IDS` and returns, so a
#       single calendar day holding more than 9,998 records loses the remainder with no signal at
#       all. That branch is the ONLY terminal case that can silently drop, and it is unreachable
#       from the partition below, which reports an irreducible leaf instead of trimming it.
#
# Why the partition is complete by construction, not by hope: `mindate`/`maxdate` under
# `datetype=pdat` are INCLUSIVE, so [start, mid] and [mid+1, end] are disjoint and their union is
# exactly [start, end]. Induction over the recursion gives a leaf set that tiles the window with no
# gap and no overlap; `verify_partition` asserts that tiling rather than trusting it.

PARTITION_IRREDUCIBLE = "irreducible_single_day"


def partition_date_range(
    *,
    query: str,
    start_date: date,
    end_date: date,
    api_key: str | None,
    known_count: int | None = None,
    max_ids: int | None = None,
) -> list[dict[str, Any]]:
    """Bisect [start_date, end_date] until EVERY leaf holds <= `max_ids` records.

     `max_ids` resolves to the module global at CALL time, never as a default argument. A default
    binds at import, so `monkeypatch.setattr(hp, "PUBMED_ESEARCH_MAX_IDS", 5)` — the way every
    existing harvest test forces bisection — would have been silently ignored and the tests would
    have exercised the 9,998 path while claiming to test the split. That is the same shape as a
    pinned flag read from the wrong place: the knob appears to move and the code never sees it.

    Returns leaves in chronological order, each ``{"start", "end", "count", "irreducible"}``.
    A leaf is `irreducible` only when it spans ONE day and still exceeds `max_ids` — the finest
    granularity `pdat` offers, so no further date split exists. Such a leaf is REPORTED, never
    trimmed: a silent trim is the exact failure this function replaces, and the project documentation makes a
    drop experimental data that carries its gate and reason rather than vanishing.

    Cost: one count call per half per internal node, each threaded down as `known_count` so no
    range is ever counted twice. A 2-year window of ~150k records settles at ~32 leaves.
"""
    cap = PUBMED_ESEARCH_MAX_IDS if max_ids is None else max_ids
    if start_date > end_date:
        return []
    total = (
        known_count
        if known_count is not None
        else _esearch_count(query=query, start_date=start_date, end_date=end_date, api_key=api_key)
    )
    if total <= 0:
        # A zero-count leaf, not a pruned branch. Dropping empty ranges is the obvious move and
        # it quietly destroys the instrument: once the leaf set no longer TILES the window,
        # `verify_partition` cannot tell "this fortnight held no papers" from "this fortnight was
        # lost", and those are the two cases the whole check exists to separate. Emitting the empty
        # span keeps coverage verifiable by construction and costs nothing — the recursion stops
        # here (0 <= cap), so an empty decade collapses to ONE leaf, and `collect_pmids_exhaustive`
        # issues no page call for it.
        return [{"start": start_date, "end": end_date, "count": 0, "irreducible": False}]
    if total <= cap:
        return [{"start": start_date, "end": end_date, "count": total, "irreducible": False}]
    if start_date >= end_date:
        # One day, still over the cap. `pdat` has no finer unit, so this is the honest floor of a
        # date-only partition. Surfacing it as a typed leaf lets the caller quantify the exposure;
        # the previous code trimmed here and returned a short list indistinguishable from a
        # complete one.
        return [{"start": start_date, "end": end_date, "count": total, "irreducible": True}]

    mid_date = _midpoint_date(start_date, end_date)
    right_start = mid_date + timedelta(days=1)
    left_avail = _esearch_count(
        query=query, start_date=start_date, end_date=mid_date, api_key=api_key
    )
    right_avail = _esearch_count(
        query=query, start_date=right_start, end_date=end_date, api_key=api_key
    )
    return partition_date_range(
        query=query, start_date=start_date, end_date=mid_date, api_key=api_key,
        known_count=left_avail, max_ids=cap,
    ) + partition_date_range(
        query=query, start_date=right_start, end_date=end_date, api_key=api_key,
        known_count=right_avail, max_ids=cap,
    )


def verify_partition(
    leaves: list[dict[str, Any]], *, start_date: date, end_date: date,
    max_ids: int | None = None,
) -> dict[str, Any]:
    """Assert the leaf set TILES [start_date, end_date]: contiguous, disjoint, no gap, no overlap.

     This is the instrument, and it is built so it can fail. the project documentation instances 11 and 13:
    an instrument is verified by a test that could return a NEGATIVE, and "the code ran" is not
    that test. A partition that silently omitted a fortnight would still return a plausible pile of
    PMIDs; only an explicit tiling check can tell a complete harvest from a confident short one.
    Returns a report rather than raising, so a caller can record the defect and continue.
"""
    cap = PUBMED_ESEARCH_MAX_IDS if max_ids is None else max_ids
    problems: list[str] = []
    if not leaves:
        return {"ok": False, "problems": ["empty partition"], "covered_days": 0,
                "expected_days": (end_date - start_date).days + 1, "irreducible": []}
    ordered = sorted(leaves, key=lambda leaf: (leaf["start"], leaf["end"]))
    if ordered[0]["start"] != start_date:
        problems.append(f"first leaf starts {ordered[0]['start']}, window starts {start_date}")
    if ordered[-1]["end"] != end_date:
        problems.append(f"last leaf ends {ordered[-1]['end']}, window ends {end_date}")
    for prev, nxt in zip(ordered, ordered[1:]):
        if prev["end"] >= nxt["start"]:
            problems.append(f"overlap: {prev['start']}..{prev['end']} vs {nxt['start']}..{nxt['end']}")
        elif prev["end"] + timedelta(days=1) != nxt["start"]:
            problems.append(f"gap between {prev['end']} and {nxt['start']}")
    for leaf in ordered:
        if leaf["start"] > leaf["end"]:
            problems.append(f"inverted leaf {leaf['start']}..{leaf['end']}")
    covered = sum((leaf["end"] - leaf["start"]).days + 1 for leaf in ordered)
    return {
        "ok": not problems,
        "problems": problems,
        "covered_days": covered,
        "expected_days": (end_date - start_date).days + 1,
        "leaf_count": len(ordered),
        "sum_leaf_counts": sum(int(leaf["count"]) for leaf in ordered),
        "irreducible": [
            {"start": str(leaf["start"]), "end": str(leaf["end"]), "count": leaf["count"],
             "unreachable": max(0, int(leaf["count"]) - cap)}
            for leaf in ordered if leaf.get("irreducible")
        ],
    }


def collect_pmids_exhaustive(
    *,
    query: str,
    start_date: date,
    end_date: date,
    api_key: str | None,
    sort: str | None = None,
    known_count: int | None = None,
    max_ids: int | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Every PMID in the window, plus a report that says whether that claim is TRUE.

    The report is not decoration. A harvest that returns 135,000 of 152,000 records looks exactly
    like a harvest that returns all 135,000 there were — the caller cannot tell them apart from the
    id list, which is how ~10% went missing without anyone noticing. `shortfall` is the number that
    distinguishes them, and it is computed against a root count fetched INDEPENDENTLY of the walk.

     `root_count` drift is expected and is NOT a defect: PubMed reindexes continuously, so records
    can enter a closed historical window between the root count and the leaf counts. A NEGATIVE
    shortfall (we hold more than root said) is normal. Only a POSITIVE shortfall is a loss, and it
    is attributable — `irreducible_unreachable` names the part no date split can reach.
"""
    cap = PUBMED_ESEARCH_MAX_IDS if max_ids is None else max_ids
    root_count = (
        known_count
        if known_count is not None
        else _esearch_count(query=query, start_date=start_date, end_date=end_date, api_key=api_key)
    )
    leaves = partition_date_range(
        query=query, start_date=start_date, end_date=end_date, api_key=api_key,
        known_count=root_count, max_ids=cap,
    )
    report = verify_partition(leaves, start_date=start_date, end_date=end_date, max_ids=cap)

    ids: list[str] = []
    for leaf in leaves:
        # A leaf is paged to its OWN full count, never to a residual target — that residual is the
        # target-driven truncation this function exists to avoid. An irreducible leaf is capped at
        # `max_ids` because the API cannot serve past it; the unreachable remainder is already
        # itemised in the report.
        want = min(int(leaf["count"]), cap)
        if want <= 0:
            continue                      # empty span: present for the tiling proof, costs no call
        ids.extend(
            _esearch_ids_window(
                query=query, start_date=leaf["start"], end_date=leaf["end"],
                target_total=want, api_key=api_key, sort=sort,
            )
        )
    unique = _dedupe_preserve_order(ids)
    unreachable = sum(item["unreachable"] for item in report["irreducible"])
    report.update({
        "root_count": root_count,
        "fetched": len(ids),
        "unique": len(unique),
        "duplicates": len(ids) - len(unique),
        "shortfall": root_count - len(unique),
        "irreducible_unreachable": unreachable,
        "complete": bool(report["ok"]) and (root_count - len(unique)) <= 0,
    })
    return unique, report


def _http_get_text(
    url: str,
    params: dict[str, Any],
    timeout: int = HP.Fetch.HTTP_TIMEOUT_SECONDS,  # was 45
    max_retries: int = HP.Fetch.HTTP_MAX_RETRIES,  # was 6
) -> str:
    encoded = urllib.parse.urlencode(params)
    req_url = f"{url}?{encoded}"
    attempt = 0
    while True:
        try:
            with urllib.request.urlopen(req_url, timeout=timeout) as response:
                return response.read().decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {429, 500, 502, 503, 504}
            if not retryable or attempt >= max_retries:
                raise

            retry_after = exc.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                sleep_s = min(HP.Fetch.HARVEST_RATELIMIT_BACKOFF_CAP, float(retry_after))
            else:
                sleep_s = min(HP.Fetch.HARVEST_RATELIMIT_BACKOFF_CAP, float(2**attempt))
            time.sleep(sleep_s)
            attempt += 1
        except urllib.error.URLError:
            if attempt >= max_retries:
                raise
            time.sleep(min(HP.Fetch.HARVEST_TRANSIENT_BACKOFF_CAP, float(2**attempt)))
            attempt += 1
        except http.client.IncompleteRead:
            if attempt >= max_retries:
                raise
            time.sleep(min(HP.Fetch.HARVEST_TRANSIENT_BACKOFF_CAP, float(2**attempt)))
            attempt += 1


def esearch_pubmed(
    *,
    query: str,
    from_year: int,
    to_year: int,
    retmax: int,
    api_key: str | None,
    reproducible: bool | None = None,
    report_sink: dict[str, Any] | None = None,
) -> list[str]:
    """PMIDs for [from_year, to_year]. UNCAPPED pulls take the exhaustive-leaf partition.

     The rule shape is a positive system, and it is named here on purpose.
    Exhaustive coverage is enumerated for exactly ONE condition — `retmax <= 0` — rather than
    switched on globally with exceptions. The reasoning: an uncapped pull means "give me
    everything", so returning less is a bug under any reading and needs no flag to justify fixing.
    A CAPPED pull is a legitimate request for a subset and keeps its existing behaviour byte for
    byte. Shipping this behind another default-OFF flag would have reproduced the very failure that
    caused the loss — `EVIDENCE_GRAPH_HARVEST_REPRODUCIBLE` has carried the fix for mechanism (A) since
    2026-07-01 and has never once been on.

    `report_sink`, when passed, is updated in place with the completeness report. It is an optional
    out-param rather than a changed return type so no existing caller breaks; a caller that wants
    to know whether the harvest was COMPLETE has to be able to ask, because the id list alone
    cannot tell a full harvest from a short one.
"""
    rep = _harvest_reproducible_enabled(reproducible)
    start_date = date(from_year, 1, 1)
    end_date = date(to_year, 12, 31)
    total_available = _esearch_count(
        query=query,
        start_date=start_date,
        end_date=end_date,
        api_key=api_key,
    )
    target_total = total_available if retmax <= 0 else min(retmax, total_available)
    if target_total <= 0:
        return []
    if retmax <= 0:
        ids, report = collect_pmids_exhaustive(
            query=query,
            start_date=start_date,
            end_date=end_date,
            api_key=api_key,
            sort=_esearch_sort_key() if rep else None,
            known_count=total_available,
        )
        if report_sink is not None:
            report_sink.update(report)
        if not report["complete"]:
            # LOUD, because the whole defect class is a short harvest that looks complete. This
            # but they decide KNOWING, which is the part that was missing.
            print(
                f"[harvest]  INCOMPLETE: {report['unique']:,} unique of {report['root_count']:,} "
                f"counted (shortfall {report['shortfall']:,}; "
                f"{report['irreducible_unreachable']:,} unreachable by any date split; "
                f"tiling_ok={report['ok']} problems={report['problems'][:3]})",
                file=sys.stderr,
            )
        return ids
    return _collect_pmids_for_range(
        query=query,
        start_date=start_date,
        end_date=end_date,
        target_total=target_total,
        api_key=api_key,
        reproducible=rep,
        known_count=total_available,
    )


def _first_text(parent: ET.Element, xpath: str) -> str:
    elem = parent.find(xpath)
    if elem is None:
        return ""
    return "".join(elem.itertext()).strip()


def _extract_article_year(article: ET.Element) -> int | None:
    for path in (
        "MedlineCitation/Article/ArticleDate/Year",
        "MedlineCitation/Article/Journal/JournalIssue/PubDate/Year",
        "MedlineCitation/DateCompleted/Year",
    ):
        raw = _first_text(article, path)
        if raw.isdigit():
            return int(raw)
    return None


def _extract_abstract(article: ET.Element) -> str:
    parts = []
    for node in article.findall("MedlineCitation/Article/Abstract/AbstractText"):
        txt = "".join(node.itertext()).strip()
        if txt:
            parts.append(txt)
    return " ".join(parts)


def _extract_doi_from_xml(article: ET.Element) -> str | None:
    for node in article.findall("PubmedData/ArticleIdList/ArticleId"):
        if node.attrib.get("IdType") == "doi":
            txt = "".join(node.itertext()).strip()
            return txt or None
    return None


def efetch_pubmed_details(pmids: list[str], api_key: str | None) -> list[dict[str, Any]]:
    if not pmids:
        return []

    articles: list[dict[str, Any]] = []
    chunk_size = HP.Fetch.EFETCH_PUBMED_CHUNK_SIZE  # was 150
    for i in range(0, len(pmids), chunk_size):
        chunk = pmids[i : i + chunk_size]
        params: dict[str, Any] = {
            "db": "pubmed",
            "id": ",".join(chunk),
            "retmode": "xml",
        }
        if api_key:
            params["api_key"] = api_key

        # Per-chunk isolation: a single malformed-XML or failed-fetch chunk must NOT abort the
        # whole efetch and discard every already-parsed article (a 94k-harvest robustness fix,
        # mirroring src/pubmed_efetch.py's partial-result survival). Skip the bad chunk + log.
        try:
            xml_blob = _http_get_text(f"{EUTILS_BASE}/efetch.fcgi", params)
            _sleep_for_ncbi(api_key)
            root = ET.fromstring(xml_blob)
        except Exception as exc:
            print(f"[efetch] WARNING: chunk {i // chunk_size} ({len(chunk)} PMIDs) failed "
                  f"({type(exc).__name__}: {exc}); skipping.", file=sys.stderr)
            continue

        for article in root.findall("PubmedArticle"):
            pmid = _first_text(article, "MedlineCitation/PMID")
            if not pmid:
                continue

            parsed = {
                "pmid": pmid,
                "title": _first_text(article, "MedlineCitation/Article/ArticleTitle"),
                "abstract": _extract_abstract(article),
                "journal": _first_text(article, "MedlineCitation/Article/Journal/Title")
                or _first_text(article, "MedlineCitation/Article/Journal/ISOAbbreviation"),
                "issn": _first_text(article, "MedlineCitation/Article/Journal/ISSN") or None,
                "year": _extract_article_year(article),
                "language": _first_text(article, "MedlineCitation/Article/Language") or None,
                "doi": _extract_doi_from_xml(article),
            }
            articles.append(parsed)
    return articles


def resolve_pmcid_and_doi(pmids: list[str], timeout: int = HP.Fetch.HTTP_TIMEOUT_SECONDS) -> dict[str, dict[str, str | None]]:  # timeout was 45
    mapping: dict[str, dict[str, str | None]] = {}
    if not pmids:
        return mapping

    chunk_size = HP.Fetch.IDCONV_CHUNK_SIZE  # was 200
    for i in range(0, len(pmids), chunk_size):
        chunk = pmids[i : i + chunk_size]
        params = {"ids": ",".join(chunk), "format": "json"}
        try:
            payload = _http_get_json(PMC_IDCONV, params, timeout=timeout)
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError,
                TimeoutError, json.JSONDecodeError) as exc:
            # PMC idconv is ENRICHMENT-only: a chunk that fails after _http_get_json's retries
            # must NOT abort the harvest (this is what killed the 226k run). Degrade gracefully —
            # those pmids get no pmcid/doi, log it, and continue with the rest.
            sys.stderr.write(
                f"WARNING: PMC idconv chunk {i // chunk_size} failed after retries "
                f"({type(exc).__name__}); {len(chunk)} pmids left without pmcid/doi.\n")
            continue
        _sleep_for_ncbi(api_key=None)
        for record in payload.get("records", []):
            pmid = record.get("pmid")
            if not pmid:
                continue
            mapping[str(pmid)] = {
                "pmcid": record.get("pmcid"),
                "doi": record.get("doi"),
            }
    return mapping


def collect_papers(
    *,
    query: str,
    from_year: int,
    to_year: int,
    retmax: int,
    api_key: str | None,
    exclude_pmids: set[str] | None = None,
    report_sink: dict[str, Any] | None = None,
) -> list[PaperRecord]:
    retrieval_date = datetime.now(timezone.utc).isoformat()
    # Thread the completeness report through to the manifest. Building a report and leaving it
    # unread is the failure this repo keeps paying for — and it was found AGAIN
    # this morning in `BatchResult.error`, captured by the validator and read by nobody. A harvest
    # that returned 39,399 of 43,660 looks exactly like a complete harvest of 39,399 from the
    # output file alone; the manifest is where a later reader can actually check.
    pmids = esearch_pubmed(
        query=query,
        from_year=from_year,
        to_year=to_year,
        retmax=retmax,
        api_key=api_key,
        report_sink=report_sink,
    )
    # Incremental-harvest piece 2 (opt-in diff filter): drop PMIDs already in the prior set BEFORE
    # efetch, so excluded papers cost no fetch. Default (exclude_pmids=None) keeps every esearch PMID
    # -> byte-identical to the legacy harvest.
    if exclude_pmids:
        pmids = [p for p in pmids if p not in exclude_pmids]
    articles = efetch_pubmed_details(pmids, api_key)
    pmc_map = resolve_pmcid_and_doi(pmids)

    results: list[PaperRecord] = []
    for article in articles:
        pmid = article["pmid"]
        mapped = pmc_map.get(pmid, {})
        doi = article.get("doi") or mapped.get("doi")
        rec = PaperRecord(
            pmid=pmid,
            pmcid=mapped.get("pmcid"),
            doi=doi,
            title=article.get("title") or "",
            abstract=article.get("abstract") or "",
            journal=article.get("journal"),
            issn=article.get("issn"),
            year=article.get("year"),
            language=article.get("language"),
            query=query,
            retrieval_date=retrieval_date,
            source="pubmed",
        )
        results.append(rec)
    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Harvest Metabolite-Receptor Spine papers from PubMed "
        "(microbiome × metabolite/receptor/pathway/outcome query profiles; "
        "default profile 'custom' uses --query)."
    )
    parser.add_argument(
        "--query-profile",
        choices=["custom", *sorted(QUERY_PROFILES.keys())],
        default="custom",
        help="Preset query profile. Use 'custom' to provide --query explicitly.",
    )
    parser.add_argument(
        "--query",
        default=None,
        help="PubMed query body used when --query-profile=custom.",
    )
    parser.add_argument("--language", default=HP.Harvest.LANGUAGE, help="Optional language filter.")  # was "english"
    parser.add_argument("--from-year", type=int, default=HP.Harvest.FROM_YEAR)  # default 1900 = the production 6-19 floor (was an arbitrary 2015 template leftover)
    parser.add_argument("--to-year", type=int, default=datetime.now().year)
    parser.add_argument("--retmax", type=int, default=HP.Harvest.RETMAX)  # was 200
    parser.add_argument("--output", default="artifacts/papers.jsonl")
    parser.add_argument("--manifest-dir", default="artifacts/manifests")
    parser.add_argument("--ncbi-api-key-env", default="NCBI_API_KEY")
    parser.add_argument("--validate-schema", action="store_true")
    # Incremental-harvest piece 2 (opt-in diff filter; both default None = legacy full harvest).
    parser.add_argument(
        "--exclude-pmids",
        default=None,
        help="Path to a one-PMID-per-line file; those PMIDs are dropped from this harvest "
        "(diff-harvest). Default off.",
    )
    parser.add_argument(
        "--since-manifest",
        default=None,
        help="Path to a prior harvest manifest; its harvested-PMID sidecar is excluded from this "
        "harvest (diff-harvest since that run). Default off.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_query = QUERY_PROFILES[args.query_profile] if args.query_profile != "custom" else args.query
    query = build_query(base_query, args.language)
    api_key = os.getenv(args.ncbi_api_key_env)

    # Incremental-harvest piece 2: build the prior-PMID exclude set from the opt-in flags. Both unset
    # -> empty set -> None passed -> legacy full harvest (byte-identical).
    exclude_pmids = load_prior_pmids(
        exclude_pmids_file=args.exclude_pmids,
        since_manifest=args.since_manifest,
    )

    coverage: dict[str, Any] = {}
    records = collect_papers(
        query=query,
        from_year=args.from_year,
        to_year=args.to_year,
        retmax=args.retmax,
        api_key=api_key,
        exclude_pmids=exclude_pmids or None,
        report_sink=coverage,
    )

    if args.validate_schema:
        schema = load_schema("papers.schema.json")
        for idx, rec in enumerate(records):
            try:
                validate_record(to_dict(rec), schema)
            except SchemaValidationError as exc:
                raise SchemaValidationError(f"papers[{idx}] invalid: {exc}") from exc

    count = write_jsonl(args.output, records)

    metrics = {
        "papers_fetched": count,
        "with_abstract": sum(1 for p in records if p.abstract),
        "with_pmcid": sum(1 for p in records if p.pmcid),
        "query": query,
        # ── esearch COVERAGE, not just yield ─────────────────────────────────────────────────────
        # `papers_fetched` answers "how many did we get", which is the question that cannot detect
        # this defect: 39,399 fetched reads identically whether 39,399 or 43,660 existed. These
        # fields answer "how many were THERE", so a later reader can subtract. Empty dict on a
        # CAPPED run — a cap is a deliberate subset and has no completeness claim to make.
        "esearch_root_count": coverage.get("root_count"),
        "esearch_unique_returned": coverage.get("unique"),
        "esearch_shortfall": coverage.get("shortfall"),
        "esearch_complete": coverage.get("complete"),
        "esearch_partition_ok": coverage.get("ok"),
        "esearch_leaf_count": coverage.get("leaf_count"),
        "esearch_irreducible_unreachable": coverage.get("irreducible_unreachable"),
    }
    params = {
        "query_profile": args.query_profile,
        "base_query": base_query,
        "from_year": args.from_year,
        "to_year": args.to_year,
        "retmax": args.retmax,
        "language": args.language,
        "api_key_used": bool(api_key),
        # incremental-harvest piece 2 provenance (absent-flag runs record nulls / 0)
        "exclude_pmids_file": args.exclude_pmids,
        "since_manifest": args.since_manifest,
        "excluded_prior_pmids": len(exclude_pmids),
    }
    outputs = {"papers": str(Path(args.output).resolve())}
    # Incremental-harvest piece 1: persist the exact set of harvested PMIDs (those actually written
    # to the corpus) to a manifest sidecar so a later diff-harvest has a prior set to exclude.
    harvested_pmids = _dedupe_preserve_order([r.pmid for r in records])
    write_manifest(
        manifest_dir=args.manifest_dir,
        stage="harvest_pubmed",
        params=params,
        metrics=metrics,
        outputs=outputs,
        command=" ".join(sys.argv),
        pmids=harvested_pmids,
    )

    print(json.dumps({"output": args.output, "metrics": metrics}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

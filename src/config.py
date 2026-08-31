""""do all input-file version control in one config.py; use the variable from argparse; less confusion").

Bump a version HERE, once, and every consumer + the anti-drift tripwire moves together — no more
scattered defaults drifting from v3 to v14 across a dozen files. Consumers source their argparse
DEFAULT from these constants (a caller can still override on the CLI). Env vars override for ad-hoc runs.

NOT sourced here (deliberately): intentionally-FROZEN benchmark pins — e.g. `f8_measure.py` stays on
`ner_automaton_v3.pkl` as a frozen baseline. Those must NOT move on a canonical bump, so they keep their
own hardcoded path. Everything on the LIVE extraction/build path uses the constants below.
"""
import os

_G = "artifacts/grounding"

# --- Canonical grounding artifacts (the drift surface the tripwire guards) ---
# v11 = v10 + 2,981 PURELY ADDITIVE surface rows onto CURIEs v10 ALREADY held; 0 rows
# removed (asserted in scripts/build_pathway_lane_curation.py; 2,817,458 -> 2,820,439). It closes the
# ungrounded gate's #1 recall leak: the mirror ingests OBO labels + EXACT synonyms only, so the
# COLLOQUIAL surfaces the corpus writes ("NF-κB signaling", "Th17 cell differentiation") never entered —
# while the NER automaton DOES match them (it unions data/spine_lexicon/, whose 41 Pathway entries all
# carry "grounding": null). NER matched -> pair entered the pool -> mirror could not ground it -> the
# ungrounded gate dropped it. 64.7% of that gate's false drops were Pathway.
#   tranche 1 (91)    synonym closure — a lexicon entry's CURIE propagated to its own co-synonyms
#   tranche 2 (29)    curated GO adds — every CURIE verified non-obsolete + biological_process in
#                     go-basic.obo AND already a Pathway CURIE in v10. No new CURIEs MINTED.
#   tranche 3 (2,861) legacy binomials — NCBI reclassified e.g. Bacteroides->Phocaeicola vulgatus and the
#                     mirror ingests scientific-name only, so the name the LITERATURE writes was lost.
# AUTOMATON STAYS v17, PROVEN: all 120 tranche-1/2 surfaces already exist in ner_automaton_v17 (they are
# hand-lexicon surfaces, and the automaton = mirror ∪ lexicon), so its matchable set does not move and no
# re-extraction is needed. All 2,861 tranche-3 surfaces are ABSENT from v17 -> inert for the current pool;
# Refused mappings are recorded in the curation's `excluded_traps` (e.g. "AMPK signaling" -> GO:0061762 is
# CAMKK-AMPK specifically; "intestinal permeability" is the INVERSE of GO:0030277). Reversible: v10 kept.
# v12 = v11 + exactly 2 SURFACE-ALIAS rows onto CURIEs v11 ALREADY held (0 minted, 0 lost):
#   'endothelial activation' -> GO:0042118 (v11 had it only as 'endothelial cell activation')
#   'ampk signaling'         -> WikiPathways:WP1403 (v11 had it only spelled out in full)
# These were the 2 residual ungrounded-gate false drops that were groundable all along — the CURIE
# existed, in an admitted namespace, and the gate dropped the pair only because the alias row was
# missing. The 2026-07-14 pathway curation missed WP1403 because it searched GO and never queried the
# sibling admitted namespace (WikiPathways) in the same database. Curation-instrument failure, not an
# ontology gap. Curation record: data/spine_lexicon/recall_fix_synonym_closure_20260714.json.
# AUTOMATON STAYS v17: both surfaces are already in data/spine_lexicon/pathways.json and the automaton
# is (mirror ∪ lexicon), so the matchable set does not move — this supplies a GROUNDING for a surface
# that already MATCHED. No rebuild, no re-extraction. Reversible: mirror_v11 retained.
# v14 = v13 + the cytokine-lane prep: 24 cytokine surfaces rebound Metabolite/Pathway ->
# Cytokine/UniProtKB + 14 same-class B_WRONG_SENSE repoints (scripts/build_mirror_v14.py; row count
# unchanged). v13 retained as the rollback (the cytokine rebind DELETEs Metabolite rows = a data-loss-class
# op, the one reversibility exception). PROMOTED to canonical 2026-07-15 after the automaton rebuild (v18)
# verified clean: 24/24 cytokines bind Cytokine/UniProt, 0 regression, +2,840 surfaces (v11 pathway adds
# finally realized). Cross-class B denies + needs-mint + uncertain remain operator-gated (mirror_v14_build.json).
# v15 = v14 + the Reactome (CC0) pathway ingest. ADDITIVE:
# +2,672 net-new Pathway surfaces grounded to external Reactome:R-HSA-* ids (2,883 Homo sapiens rows
# parsed; 194 collided with GO — GO kept, canonical priority; 6 collided with WikiPathways — Wiki kept;
# 0 minted). Fills the Pathway lane's #1 recall leak (NF-κB / TLR / inflammasome / interleukin-signaling
# pathways were absent from a GO+WikiPathways-only mirror). 2,820,419 -> 2,823,091 rows; Pathway 97,165 ->
# 99,837. v14 retained as rollback (additivity asserted: 0 rows removed). PROMOTED canonical 2026-07-15
# after the automaton rebuild (v19) verified clean: 0 v18 surfaces lost, 24/24 cytokines + butyrate/ffar2/
# akkermansia/tca unregressed, Reactome leak-surfaces now matchable (mirror_v15_build.json).
# (wrong-sense bindings removed: sod/eps/mci/pdac/dig cross-class, sodium-methoxide, ros-Receptor, mdr/apc/
# cre/fbs/plga/gut-microflora/oxa/app/hpd/afp/hydro/mde/bdb, + endotoxic-shock/low-birth-weight reclass-
# fallbacks whose target ids do not exist) + 2 MINT (ros->CHEBI:26523 reactive oxygen species as Metabolite;
# acylcarnitine->CHEBI:17387 O-acylcarnitine) + 3 REPOINT/RECLASS (LPC->CHEBI:60479, 6-hydroxymelatonin->
# CHEBI:2198, beta-thalassemia->Outcome/MONDO:0019402). 2,823,091 -> 2,823,070 rows (delta -21). v15 retained
# as the ONE rollback (mirror_v14 DELETED per the one-backup disk rule). PROMOTED canonical 2026-07-16 after
# the v20 rebuild verified clean: -21 (only denied surfaces), 24/24 cytokines + anchors + Reactome intact,
# 0 unexpected loss (artifacts/grounding/mirror_v16_build via scripts/build_mirror_v16.py).
# v17 = v16 + HGNC (CC0) cytokine-LIGAND ingest. ADDITIVE:
# +837 net-new Cytokine surfaces (Cytokine 24 -> 861; 135 cytokine proteins), ALL grounded to UniProtKB
# (every ligand gene had exactly one uniprot_id); 0 mint. Positive-system ligand allow-list (Interleukins/
# Chemokine-ligands/Interferons/TNF-superfamily/CSF/IL6-type/TAFA) EXCLUDES receptors/IRF/SOCS/kinases; the
# as gene aliases (higm1/xlhed/xhed/hed/ed1) were DENIED. 19 cross-class immunology homographs (lta/ccl4/naf/
# rankl/...) coexist by design — the validator disambiguates per sentence (mirror_v17_build.json).
# v18 = v17 + Reactome-HIERARCHY colloquial-pathway grounding.
# ADDITIVE +4 (glp-1 secretion/incretin secretion/dopaminergic signaling/immune-checkpoint signaling ->
# Reactome parents GO lacks). FINDING: 34/41 colloquial lexicon surfaces were ALREADY grounded (mostly GO
# Biological-Process — 'nf-κb signaling'->GO:0007249, 'IL-10 production'->GO:0032613), so the prior "0/44
# colloquial" figure was STALE. 7 true residual (PYY secretion/intestinal permeability/vagus/HPA axis + 3
# diseases misclassed as Pathway: atherosclerosis/thrombosis/endothelial dysfunction). Sense-mismatches
# REFUSED (Th17 diff != IL-17 signaling; bile-acid signaling != metabolism). 0 mint. PROMOTED canonical
# 2026-07-16 after the v22 rebuild verified clean; v16 retained as the ONE rollback (mirror_v15 DELETED).
# PROMOTED 2026-07-27 alongside automaton v26, which was built from this mirror — the two
# move together or the automaton describes a vocabulary the mirror no longer has.
# v20 = v19 minus the 47 operator-approved two-vote TIER-0 denies (10 CONTEXT-FREE-48
# exemplars + 37 from the 656 re-audit). Anchors verified 10/10. v19 = the one rollback.
# PROMOTED 2026-08-05 — v21, alongside automaton v27 which was built from it.
# v21 = v20 with the GO sub-ontologies separated: 4,075 cellular_component CURIEs re-typed
# Pathway -> Complex (the new node class), 10,052 molecular_function CURIEs deleted (enzyme
# ACTIVITIES; NODE_GROUNDING does not admit GO for Enzyme and 0 ever grounded a served row).
# biological_process is untouched.
#
# Built by migration, not rebuild, and that is load-bearing. The public dumps are transient
# and hmdb_metabolites.xml / the lipid maps sdf / chebi names.tsv
# / the PubChem dump are DELETED. `scripts/build_grounding_mirror.py` skips absent sources
# SILENTLY, so a from-scratch rebuild would emit a mirror missing 717,010 HMDB + 49,702 LIPIDMAPS
# surfaces — 62.6% of Metabolite — and look like it succeeded. Use
# scripts/migrate_mirror_v20_to_v21.py. Do NOT "just rebuild the mirror".
#
# an internal label set): recall control 127/130 = 97.7% KEPT — IDENTICAL to v20/v26, zero
# newly-broken correct bindings — while wrong bindings removed went 2/41 = 4.9% -> 10/41 = 24.4%
# [13.8%, 39.3%]. an internal audit artifact
# Reversible: export EVIDENCE_GRAPH_MIRROR=.../mirror_v20.sqlite (v20 untouched on disk).
# Superseded same day by v22 = v21 + 10 inflammasome-family colloquial Complex surfaces
# . v21 was DELETED 2026-08-06: it is a pure INTERMEDIATE,
# reproducible on demand by `python scripts/migrate_mirror_v20_to_v21.py` from v20 (retained), and
# nothing reads it as a production input — only the two migration scripts touch it. Keeping three
# mirrors on disk while two docs disagreed about which was "the rollback" was itself the confusion.
# The rollback is v20 (+ ner_automaton_v26); the regeneration path to v21 is one command.
# PROMOTED 2026-08-18 (v22 -> v23). v23 was BUILT 2026-08-13 and left unpromoted for 5 days, so the
# served graph and every Stage-A path kept running on the PRE-adjudication vocabulary. It carries
# (a) the TIER-3 class adjudication — 188/188 UniProt class conflicts judged by 4 independent blind
# Opus judges, 182 applied; UniProt-accession conflicts 188 -> 11 — and (b) nothing else: row count
# 2,807,342 -> 2,807,100 (-242). v22 retained as the ONE rollback.
CANONICAL_MIRROR = os.environ.get("EVIDENCE_GRAPH_MIRROR", f"{_G}/mirror_v23.sqlite")
# v13 = v12 MINUS 22 confirmed-A_GARBAGE dirty (class,surface,curie) triples
# (206,415 pool pairs): cohort->propyzamide, donor->hydrogen-donor, muscle->MUSK, now->a protein, ...
# The original 50 A_GARBAGE were re-reviewed (blind judge + Opus); 28 were RECLASSIFIED to B/C (real
# entities bound to wrong CURIEs) and KEPT — only 22 unanimous-garbage triples were denied. Triple-keyed
# (lca->lithocholic-acid survives). Additivity asserted (build_mirror_v13.py); H5 in src/mirror_hygiene.py
# re-blocks on rebuild (data/mirror_dirty_triples.json). Reversible: mirror_v12 retained; export
# EVIDENCE_GRAPH_MIRROR=.../mirror_v12.sqlite to roll back. NOTE: the SERVED pool (pairs_v17_final, v12-grounded)
# is unchanged — realizing the deny in the served graph needs a re-extraction (operator-gated).
# v17 = v16 vocabulary REBUILT with build-time mirror hygiene (src/mirror_hygiene.py):
# 1,006 dirty rows blocked at the source (adjective 'oral'->ethanol / 'fecal'->feces; HP frequency
# modifier 'frequent'->Outcome; microbe-head 'gut bacteria'->Metabolite; enzyme 'lysozyme'->Metabolite)
# at ZERO gold-recall cost (an internal label set: strict 0.7411 -> 0.7411). Verified
# end-to-end: those surfaces no longer match in v17 while butyrate / SAMe / sphingoid base / coenzyme /
# Akkermansia / FFAR2 / propionate all survive.
# ROLLBACK (changed 2026-07-13): ner_automaton_v3..v16 were DELETED in the artifact cleanup — only the
# canonical pair (v17 + mirror_v10) is kept on disk. v16 is not a file any more; it is a REBUILD, and the
# rebuild is exact because v16 IS v17 without the hygiene screen:
#     EVIDENCE_GRAPH_MIRROR_HYGIENE=0 python scripts/build_ner_dictionary.py \
#         --db artifacts/grounding/mirror_v10.sqlite --out artifacts/grounding/ner_automaton_v16.pkl
# then point at it with EVIDENCE_GRAPH_AUTOMATON. (ner_automaton_v3 + mirror_v3 ARE retained: scripts/f8_measure.py
# pins v3 as a FROZEN benchmark, and mirror_v3 cannot be rebuilt byte-identically — its upstream ontology
# releases have moved on — so deleting the pair would have made that benchmark unreproducible forever.)
# v18 = NER automaton REBUILT from mirror_v14. Realizes the
# cytokine rebind (Cytokine class = 24 surfaces -> UniProt) + the 14 B-repoints (tca -> taurocholic ...) +
# the v11 pathway adds. 2,453,749 distinct surfaces (v17 = 2,450,909; +2,840, 0 loss). Verified clean:
# 24/24 cytokines bind Cytokine/UniProt; butyrate/ffar2/akkermansia/tca unregressed. Canonical 2026-07-15.
# (v17 is a REBUILD from mirror_v13 if ever needed: build_ner_dictionary.py --db mirror_v13 --out ...v17.)
# v19 = NER automaton REBUILT from mirror_v15 (the Reactome ingest). 2,456,393 distinct
# surfaces (v18 = 2,453,749; +2,644, 0 loss). Pathway surfaces 96,653 -> 99,323 (+2,670; 2 Reactome
# surfaces hygiene-screened). Verified clean end-to-end: 0 v18 surfaces lost, 24/24 cytokines unchanged,
# butyrate/ffar2/akkermansia/tca/propionate unregressed, and the Reactome leak surfaces (inflammasomes,
# toll-like receptor cascades, NF-κB activation, IL-10 signaling) now match. Canonical 2026-07-15.
# (v18 is a REBUILD from mirror_v14 if ever needed: build_ner_dictionary.py --db mirror_v14 --out ...v18.)
# v20 = NER automaton REBUILT from mirror_v16 (the B-remap rulings). 2,456,372 distinct
# surfaces (v19 = 2,456,393; -21 = exactly the denied surfaces, 0 unexpected loss, 0 gained). Verified
# clean: 24/24 cytokines + butyrate/ffar2/akkermansia/tca/propionate + the Reactome leak surfaces all
# intact; ros now Metabolite/CHEBI:26523, acylcarnitine/LPC/6-hydroxymelatonin repointed, beta-thalassemia
# Outcome, all denied wrong-bindings (sod/mci/pdac/fbs/hydro/bdb/...) gone. Canonical 2026-07-16.
# (v19 is the one rollback; ner_automaton_v18 DELETED per the one-backup disk rule.)
# v21 = NER automaton REBUILT from mirror_v17 (HGNC cytokines). 2,457,190 distinct surfaces
# (v20 = 2,456,372; +818 = 837 cytokine rows minus 19 that attach to existing homograph surfaces; 0 v20 loss),
# Cytokine class 24 -> 861. Intermediate (superseded by v22).
# v22 = NER automaton REBUILT from mirror_v18 (colloquial-pathway grounding). CANONICAL.
# 2,457,190 distinct (identical surface set; 4 Pathway keys re-grounded null->Reactome), Pathway 99,323 ->
# 99,327. Match-smoke CLEAN: il6/tnf/cxcl8 -> Cytokine/UniProt; lta -> {Cytokine:P01374, Metabolite:CHEBI:
# 73572} (homograph coexists); glp-1 secretion -> Reactome:R-HSA-381771; butyrate/ffar2/akkermansia/
# propionate/depression all unregressed. Promoted 2026-07-16; v20 retained as the one rollback (v19/v21 deletable).
# v25 = NER automaton REBUILT from mirror_v19 with the OUTCOME mirror-hygiene (+1,002 always-
# spurious Outcome (surface,CURIE) triples from the Path-B short-acronym mining; data/mirror_dirty_triples.json).
# 2,456,088 distinct surfaces (v24 = 2,457,086; -998 = the removed spurious surfaces). REGRESSION-VERIFIED
# surgically clean: every non-Outcome lane BYTE-IDENTICAL to v24 (Microbe 1,266,310 / Metabolite 871,920 /
# Receptor 8,509 / Pathway 99,359 / Drug / Enzyme / Cytokine / TF / Transporter all Δ0); ONLY Outcome changed
# (139,577 -> 138,568, -1,009 spurious entries: plan/mrs/rad/pig/ens/park/nec... removed, real disease survives
# rollback (v24 intermediate, deletable). Promoted canonical 2026-07-22.
# PROMOTED 2026-07-27: v26 = mirror_v20 (v19 - the 47 two-vote TIER-0 denies) recompiled.
# Verified by scripts/verify_automaton_v26.py: 47/47 denied bindings gone, 12/12 anchors
# resolving, 50 surfaces lost and ALL 50 accounted for by data/mirror_dirty_triples.json
# (43 from this batch + 7 earlier-recorded denies that mirror_v19 predated), 0 unexpected.
# v25 = the one rollback.
# PROMOTED 2026-08-05: v27 = mirror_v21 compiled, + the GO:0030277 barrier TIER-0 ruling.
# 2,440,221 kept surfaces (v26: 2,456,088). Per-class: Microbe 1,266,310 (Δ0) / Metabolite 871,887 /
# Outcome 138,552 / Pathway 76,101 (was 99,359 — the MF/CC split) / Receptor 8,484 /
# **Complex 6,908 (NEW class)** / Drug 37,017 / Enzyme 22,225 / TF 6,011 / Transporter 5,865 /
# Cytokine 861.
#
#   recall control  127/130 = 97.7% KEPT  — IDENTICAL to v26, ZERO newly-broken correct bindings
#   precision        2/41 = 4.9%  ->  10/41 = 24.4% [13.8%, 39.3%] wrong bindings removed
#   the 8 newly-removed: 6x GO:0030277 (the barrier ruling) + 2x WP4919 (a deny staged 2026-08-04
#   that only takes effect at an automaton rebuild).
# The 3 lost-correct endpoints are IDENTICAL under v26 and v27 — kit-time drift, not a regression.
# an internal audit artifact · scripts/validate_against_emma_gold.py
#
# NOT fixed by this promotion and still measured open: UMBRELLA (5), GENE_NOT_PROTEIN (3),
# bare SPAN_DEFECT (3), CIRCULAR (2). Those need the span-extension and gene-context guards.
# v26 = the one rollback: export EVIDENCE_GRAPH_AUTOMATON=.../ner_automaton_v26.pkl (and the mirror with it).
# Superseded same day by v28 = mirror_v22 compiled. Complex 6,918 surfaces (v27: 6,908).
# Re-validated on the same expert set: recall control UNCHANGED at 127/130 = 97.7% (zero
# newly-broken correct bindings), wrong bindings removed 10/41 = 24.4% -> 11/41 = 26.8%
# [15.7%, 41.9%]. The extra removal is E062 — bare 'inflammasomes' -> Reactome:R-HSA-622312,
# measured 542 -> 0 endpoints on the 85-paper Stage-A slice.
# Complex STILL mints 0 endpoints: Reactome's "The NLRP3 inflammasome" (article included) is
# LONGER than the GO-derived "nlrp3 inflammasome", so leftmost-longest picks Pathway. That is an
# PROMOTED 2026-08-18 (v28 -> v29), the automaton compiled from mirror_v23.
# This is what realizes the 2026-08-10 ORGANISM-AS-OUTCOME DENY. v28 was built 2026-08-05 —
# BEFORE that ruling — so `(Outcome, vibrio cholerae, DOID:1498)` and `(Outcome, legionella,
# DOID:10457)` were denied in data/mirror_dirty_triples.json and still matched at NER time for 8
# days. Verified by probe: v28 gives vibrio cholerae -> [Microbe, Outcome/DOID:1498]; v29 gives
# [Microbe] only, with the NCBITaxon arm intact (the deny is (class,surface,curie)-keyed, so it is
# collision-safe by construction). v28 retained as the ONE rollback.
# v30 = v29 + the `candida glabrata` Outcome deny COMPILED. Key-diff v29->v30:
# 2,439,611 -> 2,439,611 distinct surfaces, 0 lost / 0 gained, exactly ONE arm-set change
# ('candida glabrata' loses Outcome/MONDO:0022636, keeps Microbe/NCBITaxon:5478). v29 = rollback.
# The rebuild is NOT optional bookkeeping: tests/test_deny_realized_in_canonical_automaton.py fails
# whenever a denied triple is still matchable here, which is the gate the 2026-08-10 ruling lacked.
CANONICAL_AUTOMATON = os.environ.get("EVIDENCE_GRAPH_AUTOMATON", f"{_G}/ner_automaton_v30.pkl")

# --- Canonical extraction inputs ---
# READ `CORPUS_COUNTS` below before quoting any paper count, and before assuming this constant
# Names the corpus production ran on. It does not. The v27 production pool was extracted from
# `artifacts/papers_v23_union_fulltext.jsonl` (241,436 papers) — evidenced by line 1 of
# `artifacts/stage_a/pool_v27_run.log`: `[config] corpus=artifacts/papers_v23_union_fulltext.jsonl`.
# That file has since been DELETED. The path below is the SUPERSEDED v17-era index (210,069 records,
# mtime 2026-06-20), i.e. a DIFFERENT and SMALLER corpus, one generation behind the pool every
# downstream measurement is taken against.
#
# This is the failure the retired POOL_* constants documented, in its worse form: those pointed at
# files that were GONE, so `tests/test_config_paths_exist.py` caught them. This one points at a file
# that EXISTS, so that test passes — its own docstring says it "catches a pointer into the void, not
# a pointer at the wrong thing". Thirteen-plus consumers default to it, including
# `scripts/run_stage_a_sharded.sh:25`, `capture_stagea_drops.py`, `audit_verbgate_drops.py` and
# `build_stagea_audit_inputs.py`, so any audit that used the default measured the WRONG CORPUS.
# It is NOT repointed here because the v23 index no longer exists; regenerating it from
# `CORPUS_FULLTEXT` WAS DELETED 2026-08-06, constant and file both. See the module `__getattr__`
# at the bottom of this file — reading it now raises with instructions instead of resolving to the
# wrong corpus. This follows the POOL_* precedent recorded below verbatim: "a superseded pool is not
# a constant with a stale value — it is a constant that should not exist, because every consumer
# that defaults to it silently reads the wrong generation."
#
# The caches that matter are retained. `download_pmc_fulltext` skips on `--text-dir`, not on the
# JSONL it emits, so the deleted index was never the thing that made a re-fetch cheap:
#   artifacts/full_text/jats_xml        90,656 files (live count, 2026-08-19)
#   artifacts/full_text/text_tablefree  100,343 files (live count, 2026-08-19)
# Regenerate a CURRENT (v23) corpus index when one is actually needed:
#   python -m src.download_pmc_fulltext --papers <CORPUS_HARVEST_MANIFEST> \
#          --output artifacts/papers_v23_union_fulltext.jsonl --text-dir <TEXT_DIR>
TEXT_DIR = os.environ.get("EVIDENCE_GRAPH_TEXT_DIR", "artifacts/full_text/text_tablefree")

# The v23 PMID manifest is the ONLY surviving first-party record of the production harvest.
CORPUS_HARVEST_MANIFEST = "artifacts/manifests/harvest_pubmed_20260717T030713Z.pmids.txt"
# Its sibling JSON carries the FUNNEL (papers_fetched / with_abstract / with_pmcid). It is the
# first-party record of the latest harvest: 2026-07-17T03:07:13Z, query profile
# `spine_five_axes_plus_v1`, 1900-2026, English. There is NO later harvest manifest on disk —
# activity dated 2026-07-27 is the v27 POOL BUILD, not a harvest.
CORPUS_HARVEST_MANIFEST_JSON = "artifacts/manifests/harvest_pubmed_20260717T030713Z.json"
CORPUS_FULLTEXT_MANIFEST_JSON = "artifacts/manifests/download_pmc_fulltext_20260717T101923Z.json"

# PMID -> PMCID. Rebuilt 2026-08-06 by scripts/build_pmid_pmc_crosswalk.py from the then-cached JATS
# headers (82,412 pairs, 0 conflicts; a historical build count, not the current cache census) AFTER
# the deleted v17 corpus index took the only on-disk mapping with
# it — `paper_nodes.jsonl` carries pmid and no PMC id. Needed by anything that has a served row and
# wants its source text, because both full-text caches are PMC-keyed while every edge is PMID-keyed.
PMID_PMC_CROSSWALK = "artifacts/pmid_pmc_crosswalk.json"

# "centralize the number so no confusion ever happens." Seven different paper counts were in
# circulation across readme, status, progress, gate_registry, deliverables and this file — every one
# of them TRUE of a different frame, none of them saying which. A reader picked the nearest number
# and was wrong by 31,367 papers.
#
# THE RULE: never write a paper count as a literal anywhere. Import the entry and quote
# `value` WITH its `frame`. A count with no frame is not a measurement, it is a rumour.
# `tests/test_corpus_counts.py` re-counts every entry whose artifact is on disk and fails on drift,
# so these numbers cannot rot the way the ones they replace did.
CORPUS_COUNTS: dict[str, dict] = {
    "esearch_matched": {
        "value": 257_624,
        "frame": "papers PubMed's esearch reported as MATCHING the v23 union query — an upstream "
                 "count, never downloaded. Always >= harvested.",
        "artifact": None,          # count-only re-query; no first-party artifact retained
        "as_of": "2026-07-16",
        "verifiable": False,
    },
    "harvested_v23": {
        "value": 241_436,
        "frame": " CANONICAL 'corpus size'. Distinct PMIDs actually harvested by the v23 union "
                 "profile (spine_five_axes_plus_v1 = 11 signal blocks). This is the number to quote "
                 "when asked how big the corpus is, and it is the input the v27 production pool was "
                 "extracted from.",
        "artifact": CORPUS_HARVEST_MANIFEST,
        "as_of": "2026-07-17",
        "verifiable": True,        # line count of the manifest
    },
    "with_abstract_v23": {
        "value": 235_006,
        "frame": "harvested papers carrying an abstract (97.3%). THESE ARE EXTRACTED FROM. "
                 "run_stage_a_pairs.py:17/:319 use full text WHEN PRESENT, **else title+abstract**, and for an OA paper the abstract is PREPENDED to the body (paper_text_utils.py:59). Measured: 63% of distinct PMIDs in a 1.5M-row pool slice have no cached full text, and the pool mix (37% with text) mirrors the corpus OA rate (38.0%) — which is only possible if every paper is extracted.",
        "artifact": CORPUS_HARVEST_MANIFEST_JSON,
        "as_of": "2026-07-17",
        "verifiable": False,       # a manifest FIELD, not a countable record set
    },
    "with_pmcid_v23": {
        "value": 118_234,
        "frame": "harvested papers that have a PMC id at all (49.0%) — i.e. the CEILING on full "
                 "text, before any fetch succeeds or fails. Frequently misremembered as 'how much "
                 "full text we have'; it is not, it is 26,587 higher.",
        "artifact": CORPUS_HARVEST_MANIFEST_JSON,
        "as_of": "2026-07-17",
        "verifiable": False,
    },
    "fulltext_oa_v23": {
        "value": 91_647,
        "frame": "of the harvested v23 papers, those whose full text was ACTUALLY OBTAINED "
                 "(reused_existing 80,694 + downloaded 10,953). DO NOT use this as THE extraction denominator: data/gate_registry.json:134 asserts 'pairs are extracted from full text only' and that is FALSE against the code — abstract-only papers are extracted too. This number is the denominator for a FULL-TEXT-specific rate; harvested_v23 is the denominator for a per-paper rate over everything.",
        # First-party: the fetch manifest records the two addends. Upgraded from 'recorded in
        "artifact": "artifacts/manifests/download_pmc_fulltext_20260717T101923Z.json",
        "as_of": "2026-07-17",
        "verifiable": False,       # derived from two manifest fields, not a record count
    },
    "fulltext_fetch_failed_v23": {
        "value": 26_587,
        "frame": "papers WITH a PMCID whose full-text fetch FAILED (118,234 - 91,647). 'failed' "
                 "is a MISLEADING metric name and it misled this project on 2026-08-06: it reads as "
                 "transient, but the fetch SUCCEEDS at the HTTP level and returns valid JATS — the "
                 "article simply carries no <body> because it is NOT in the PMC open-access subset. "
                 "That is a LICENCE condition and is permanent. MEASURED AND REFUTED as a recall "
                 "opportunity: a seeded random sample of 150 (PMC ids 21,409-13,315,891, so not "
                 "age-biased) recovered 0 papers — Wilson 95% CI [0%, 2.5%], i.e. at most ~670 of "
                 "26,966 are reachable. See an internal audit report "
                 " CONSEQUENCE: `with_pmcid_v23` is NOT a full-text ceiling. 91,647 is not 78% of "
                 "a reachable 118,234 — it is essentially all PMC will give us.",
        "artifact": "artifacts/manifests/download_pmc_fulltext_20260717T101923Z.json",
        "as_of": "2026-07-17",
        "verifiable": False,
    },
    "jats_xml_gap_v23": {
        "value": 10_953,
        "frame": " papers whose TEXT was written by the 2026-07-17 v23 fetch but whose JATS XML "
                 "was NOT retained. Verified two independent ways: the fetch manifest's "
                 "`downloaded: 10953`, and the file-date histogram (jats_xml stops at 2026-07-07; "
                 "text_tablefree gained 4 on 07-16 + 10,949 on 07-17). CONSEQUENCE: any repair that "
                 "needs the source XML — e.g. the JATS-flatten space injection — structurally "
                 "could not reach these at that time, capping the 2026-07-17 repair frame at "
                 "82,412/93,350 = 88.3%. The live caches have since grown, so this historical "
                 "ratio must not be used as the current repair ceiling.",
        "artifact": "artifacts/manifests/download_pmc_fulltext_20260717T101923Z.json",
        "as_of": "2026-07-17",
        "verifiable": False,
    },
    "jats_on_disk": {
        "value": 90_656,
        "frame": "JATS XML files currently cached on disk. LOWER than fulltext_oa_v23 because the "
                 "cache is a live directory, not a frozen record — do not read a gap between these "
                 "two as data loss without checking mtimes.",
        "artifact": "artifacts/full_text/jats_xml",
        "as_of": "2026-08-19",
        "verifiable": True,        # directory entry count
    },
    "legacy_v17_index": {
        "value": 210_069,
        "frame": " SUPERSEDED, AND THE ARTIFACT IS DELETED. Records in the "
                 "2026-06-20 index that `CORPUS_FULLTEXT` used to name. NOT the production corpus "
                 "and NOT a current corpus size — one harvest generation behind the v27 pool. "
                 "Retained here ONLY so the number stays identifiable: it appears in the FROZEN "
                 "deliverables/week3to5 checkpoint, where it was correct, and anyone "
                 "meeting it in an old doc needs to be able to look it up and see it is dead.",
        "artifact": None,          # file deleted; nothing to re-count against
        "as_of": "2026-06-20",
        "verifiable": False
    },
    "text_tablefree_on_disk": {
        "value": 100_343,
        "frame": "table-free TEXT files on disk (`artifacts/full_text/text_tablefree`). A THIRD "
                 "full-text-ish number, distinct from both fulltext_oa_v23 (91,647 papers) and "
                 "jats_on_disk (90,656 XML files) — it is the post-parse text tier, and it is "
                 "LARGER than the JATS count because it accumulated across parses. Any census "
                 "described as 'full-corpus' must say WHICH of these three it walked.",
        "artifact": "artifacts/full_text/text_tablefree",
        "as_of": "2026-08-19",
        "verifiable": True,
    },
    "papers_contributing_to_pool_v27": {
        "value": 210_985,
        "frame": "papers contributing >=1 GATED row to pairs_v27_final. NEAR-COLLISION with the "
                 "legacy index's 210,069 — two unrelated quantities that differ by 916 and will be "
                 "read as the same number by anyone skimming. The v23-pool equivalent is 183,069.",
        "artifact": None,
        "as_of": "2026-07-27",
        "verifiable": False,
    },
    "production_pool_corpus": {
        "value": 241_436,
        "frame": "the corpus the v27 production pool was ACTUALLY extracted from, per line 1 of "
                 "artifacts/stage_a/pool_v27_run.log. Same population as harvested_v23; the index "
                 "file itself (artifacts/papers_v23_union_fulltext.jsonl) has been DELETED, which "
                 "is why this entry names a log rather than the corpus.",
        "artifact": "artifacts/stage_a/pool_v27_run.log",
        "as_of": "2026-07-27",
        "verifiable": False,       # log line, not a countable record set
    },
}

# Convenience: the one number that answers "how big is the corpus?".
CORPUS_PAPERS = CORPUS_COUNTS["harvested_v23"]["value"]          # 241,436
CORPUS_PAPERS_FULLTEXT = CORPUS_COUNTS["fulltext_oa_v23"]["value"]  # 91,647 — extraction denominator

# --- Canonical Stage-A candidate pools ---
# Five constants retired 2026-08-03, and the reason is the point. POOL_FINAL, POOL_TABLEFREE,
# POOL_GENUS, POOL_FINAL_V17 and POOL_FINAL_V23 all pointed at files that no longer exist on disk —
# v4/v11/v17/v23-era pools, superseded twice over and since deleted. Three scripts used them as an
# argparse DEFAULT, so a direct invocation failed on a missing file, and two authoritative docs
# still described them as present.
#
# Nothing caught it: `tests/test_doc_references.py` downgrades gitignored `artifacts/` references to
# a WARNING by design, so a config constant naming a deleted artifact was invisible. That hole is
# now closed by `tests/test_config_paths_exist.py`, which resolves every path constant in this file
# and fails when one does not exist.
#
# The production pool is v27, and it is the ONLY one named here. A superseded pool is not a
# constant with a stale value — it is a constant that should not exist, because every consumer that
# defaults to it silently reads the wrong generation.
POOL_FINAL_V27 = "artifacts/stage_a/pairs_v27_final.jsonl"   # gated, 5.4 GB, FROZEN_ARTIFACTS #3
POOL_RAW_V27 = "artifacts/stage_a/pairs_v27_raw.jsonl"       # ungated, 7.5 GB

# --- Canonical SERVED-graph artifacts (2026-07-13 re-audit) ---
# Each of these was HARDCODED at 2-4 separate sites (neo4j_load_spine --edges, build_served_graph
# --edges/--out, load_strength_neo4j argv default, sample_served_gold --in). That is precisely the
# multi-copy drift this file exists to prevent: repoint the load target in one place and every consumer
# follows, instead of a grep across scripts.
SPINE_EDGES_VERIFIED = "artifacts/slice/spine_edges_verified.jsonl"      # entailment-verified load target
SPINE_EDGES_SERVED_GATED = "artifacts/slice/spine_edges_served_gated.jsonl"  # materialized best-gated set

# --- (:Paper) node store ---
# The file-backed mirror of the (:Paper) node set — one record per cited PMID, carrying the PAPER facts
# (mesh, pub_types, and the nullable STREAM-3ii study_design/sample_size/assay_tier/tier_evidence_span).
# REQUIRED by scripts/build_served_graph.py + scripts/neo4j_load_spine.py: those paths now MATCH the
# paper facts out of this store instead of accepting them as an optional `mesh=` kwarg that could be —
# and for weeks WAS — silently forgotten (study_type_rank was None on 100% of served edges). Produced,
# idempotently, by `python scripts/migrate_paper_nodes.py`. See src/paper_node.py.
PAPER_STORE = "artifacts/paper_nodes.jsonl"

# --- Canonical shared caches / grounding inputs (2026-07-13 re-audit) ---
MESH_CACHE = "artifacts/pubmed_mesh_cache.jsonl"        # incrementally-appended; 3 sites hardcoded it
TAXONOMY_DUMPS_DIR = "artifacts/grounding/dumps"        # NCBI taxonomy dumps (grounding_specificity)
TAXONOMY_NODES_DMP = f"{TAXONOMY_DUMPS_DIR}/nodes.dmp"
BRANDNAME_DENY = "artifacts/grounding/chebi_brandname_deny.json"  # brandname deny cache
# HAND-AUTHORED config (data/, per the Workspace Protocol) — same precedent as PROOFLAYER_POLICY below.
SEMANTIC_GATE_CONFIG = "data/semantic_gate_config.json"  # production semantic-gate thresholds

# --- ProofLayer serve layer ---
# The policy pack is HAND-AUTHORED config (data/, per the Workspace Protocol), not machine output;
# the receipts it produces are machine-generated artifacts (artifacts/, gitignored + regenerable).
PROOFLAYER_POLICY = "data/prooflayer_policy.json"
PROOFLAYER_RECEIPT_DIR = "artifacts/prooflayer"

# Bare version tags — for the anti-drift tripwire + human-readable display.
MIRROR_VERSION = os.path.basename(CANONICAL_MIRROR)          # resolves from CANONICAL_MIRROR, e.g. "mirror_v19.sqlite"
AUTOMATON_VERSION = os.path.basename(CANONICAL_AUTOMATON)    # resolves from CANONICAL_AUTOMATON, e.g. "ner_automaton_v23.pkl"

__all__ = [
    "CANONICAL_MIRROR", "CANONICAL_AUTOMATON", "TEXT_DIR",
    "POOL_FINAL_V27", "POOL_RAW_V27", "MIRROR_VERSION", "AUTOMATON_VERSION",
    "PROOFLAYER_POLICY", "PROOFLAYER_RECEIPT_DIR",
    "SPINE_EDGES_VERIFIED", "SPINE_EDGES_SERVED_GATED", "PAPER_STORE",
    "MESH_CACHE", "TAXONOMY_DUMPS_DIR", "TAXONOMY_NODES_DMP", "BRANDNAME_DENY",
    "SEMANTIC_GATE_CONFIG",
    "CORPUS_HARVEST_MANIFEST", "CORPUS_COUNTS", "CORPUS_PAPERS", "CORPUS_PAPERS_FULLTEXT",
]

# --- Retired constants: fail LOUDLY at use, not silently at read -------------------------------
# A plain deletion would raise `ImportError` at module load, taking down importers that never touch
# the name on the path they actually run. A module `__getattr__` (PEP 562) keeps imports working and
# raises only when something genuinely reads the retired name — at which point the message says what
# happened and what to do instead. That is the difference between a tripwire and a landmine.
_RETIRED_CONSTANTS: dict[str, str] = {
    "CORPUS_FULLTEXT": (
        "RETIRED 2026-08-06 — constant AND file both deleted.\n"
        "It named artifacts/papers_spine_all_years_fulltext.jsonl (210,069 records, 2026-06-20), a\n"
        "SUPERSEDED v17-era index. The v27 production pool was extracted from the v23 corpus\n"
        "(241,436 papers) — see artifacts/stage_a/pool_v27_run.log line 1 — so every consumer that\n"
        "defaulted to this constant measured a DIFFERENT, SMALLER, OLDER corpus than the pool it\n"
        "was reasoning about, and silently produced a plausible number.\n"
        "\n"
        "WHAT TO USE INSTEAD:\n"
        "  * corpus SIZE -> config.CORPUS_PAPERS (241,436) or config.CORPUS_COUNTS\n"
        "  * the PMID list -> config.CORPUS_HARVEST_MANIFEST\n"
        "  * cached full text -> config.TEXT_DIR (live count in CORPUS_COUNTS) / "
        "artifacts/full_text/jats_xml\n"
        "  * a corpus INDEX -> regenerate one; there is no current index on disk:\n"
        "      python -m src.download_pmc_fulltext --papers <CORPUS_HARVEST_MANIFEST> \\\n"
        "             --output artifacts/papers_v23_union_fulltext.jsonl --text-dir <TEXT_DIR>\n"
    ),
}


def __getattr__(name: str):  # PEP 562
    msg = _RETIRED_CONSTANTS.get(name)
    if msg is not None:
        raise AttributeError(f"src.config.{name} is RETIRED.\n\n{msg}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

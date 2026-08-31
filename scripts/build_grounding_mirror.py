"""Build the offline SQLite ontology grounding mirror from public dumps.

One-time ETL (re-runnable on a refresh cadence). Provide whichever dumps you have; absent
sources are skipped. Sources ingest in namespace-priority order (insert or ignore → first
CURIE wins). Class filters are applied AT INGEST (microbial lineage, OBO namespace), so the
mirror is born clean and a lookup miss == rejection — the live exact-match-or-null contract
without the network. Drop it in with ``GroundingGate(adapters=sqlite_adapters(db))``.

    python scripts/build_grounding_mirror.py \
        --db artifacts/grounding/mirror.sqlite \
        --names-dmp taxdump/names.dmp --nodes-dmp taxdump/nodes.dmp \
        --chebi-names chebi/names.tsv \
        --hmdb-xml hmdb/hmdb_metabolites.xml \
        --lipidmaps-sdf lipidmaps/structures.sdf \
        --pubchem-synonyms pubchem/CID-Synonym-filtered \
        --pubchem-allowed-cids pubchem/biological_cids.txt \
        --go-obo go-basic.obo --mondo-obo mondo.obo \
        --doid-obo doid.obo --hpo-obo hp.obo \
        --reactome-pathways ReactomePathways.txt --wikipathways-gmt wikipathways.gmt \
        --uniprot-tsv uniprot_human_receptors.tsv

Metabolite namespace priority is ChEBI > HMDB > LIPID MAPS > PubChem, enforced by ingest order
below (insert or ignore → first CURIE wins). HMDB and LIPID MAPS entries with a ChEBI xref emit a
CHEBI: CURIE so their surfaces unify under the ChEBI identity; PubChem is restricted to a
biologically relevant CID allow-list (ChEBI/HMDB-xref'd CIDs) and junk/stopword-screened to avoid
false-positive grounding from its dirty synonym lists.

Public dumps (transient — deletable after the build; the mirror itself is ~150-400 MB).
All Tier-1 grounding sources below are open-license (KEGG is intentionally EXCLUDED — its
academic license forbids redistribution of the mirror):
  NCBI taxdump : https://ftp.ncbi.nlm.nih.gov/pub/taxonomy/taxdump.tar.gz   (names.dmp + nodes.dmp)
  ChEBI names  : https://ftp.ebi.ac.uk/pub/databases/chebi/flat_files/names.tsv.gz  (moved from Flat_file_tab_delimited/, which now 404s)
  HMDB         : https://hmdb.ca/system/downloads/current/hmdb_metabolites.zip   (hmdb_metabolites.xml; free for academic use, download page requires a free account/agreement)
  LIPID MAPS   : https://www.lipidmaps.org/files/?file=LMSD&ext=sdf.zip   (LMSD structures SDF — lipids + bile acids; license CC BY 4.0)
  PubChem      : https://ftp.ncbi.nlm.nih.gov/pubchem/Compound/Extras/CID-Synonym-filtered.gz   (CID<TAB>synonym; public domain — U.S. NLM/NCBI)
                 allowed-cids = the CIDs carrying a ChEBI/HMDB xref (e.g. from PubChem CID-ChEBI / CID-HMDB cross-reference tables) — the biologically relevant subset
  GO           : https://purl.obolibrary.org/obo/go/go-basic.obo
  MONDO        : https://purl.obolibrary.org/obo/mondo.obo
  DOID         : https://purl.obolibrary.org/obo/doid.obo   (Human Disease Ontology; license CC0 1.0)
  HPO          : https://purl.obolibrary.org/obo/hp.obo   (Human Phenotype Ontology; Custom HPO consortium license — attribution + NO modification of content/logical relationships; NOT CC0. Used here as a name->CURIE index only; ids HP:...)
  Reactome     : https://reactome.org/download/current/ReactomePathways.txt   (id<TAB>name<TAB>species; license CC0 1.0)
  WikiPathways : https://data.wikipathways.org/current/gmt/   (per-organism GMT, e.g. wikipathways-<date>-gmt-Homo_sapiens.gmt; license CC0 1.0)
  UniProt      : REST (reviewed + organism_id:9606 + (keyword:KW-0675 OR go:0038023)),
                 fields=accession,gene_names, format=tsv
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(_ROOT))

from src.grounding_mirror import connect, init_db, load_canonical, load_rows  # noqa: E402
from src.grounding_mirror_sources import (  # noqa: E402
    parse_chebi_conjugate_relations,
    parse_chebi_names,
    parse_hmdb_xml,
    parse_lipidmaps_sdf,
    parse_ncbi_taxdump,
    parse_obo_names,
    parse_pubchem_subset,
    parse_reactome_pathways,
    parse_uniprot_tsv,
    parse_wikipathways_gmt,
)
from src.spine_ontology import NodeClass  # noqa: E402


def build_from_sources(
    db_path, *, names_dmp=None, nodes_dmp=None, chebi_names=None,
    hmdb_xml=None, lipidmaps_sdf=None, pubchem_synonyms=None, pubchem_allowed_cids=None,
    go_obo=None, mondo_obo=None, doid_obo=None, hpo_obo=None,
    reactome_pathways=None, wikipathways_gmt=None, uniprot_tsv=None,
    chebi_relations=None, detect_homonyms=None, obo_broad_synonyms=None,
) -> dict:
    """Ingest each provided source into the mirror at ``db_path``; absent sources skipped.
    Returns per-source insert counts plus ``total``. Classes are disjoint, so cross-source
    order only matters for within-class collisions (first-wins). The METABOLITE class spans
    four sources, so order is load-bearing: Chebi before HMDB before lipid maps before pubChem,
    so the ChEBI CURIE wins a shared surface (insert or ignore keeps the first). OUTCOME spans
    MONDO/DOID/HPO and PATHWAY spans GO/Reactome/WikiPathways; within each, first-seen wins.

    T6 entity-resolution layer (both default-OFF -> a legacy build is byte-for-byte unchanged):
      ``chebi_relations`` — a ChEBI OBO with conjugate acid/base relations; ingested into the
        ``canonical`` fold map so a surface can be folded acid->base at lookup time (counts["canonical"]).
      ``detect_homonyms`` — record every (class, surface) grounding to >1 CURIE in the ``homonym``
        table (the grounding table itself stays first-seen). Threaded into every load_rows call."""
    conn = connect(db_path)
    counts: dict = {}

    # OBO synonym-scope broadening (Lane 1 class 4, default-OFF, precision-guarded in the parser).
    # Explicit arg wins; else env EVIDENCE_GRAPH_OBO_BROAD_SYNONYMS ({1,true,yes,on} -> True).
    if obo_broad_synonyms is None:
        obo_broad_synonyms = os.getenv("EVIDENCE_GRAPH_OBO_BROAD_SYNONYMS", "").strip().lower() in {
            "1", "true", "yes", "on"
        }
    obo_broad_synonyms = bool(obo_broad_synonyms)

    def _load(rows) -> int:
        # Single seam so the detect_homonyms flag reaches every source uniformly (default-OFF).
        return load_rows(conn, rows, detect_homonyms=detect_homonyms)

    try:
        init_db(conn)
        if names_dmp and nodes_dmp:
            counts["ncbi"] = _load(parse_ncbi_taxdump(names_dmp, nodes_dmp))
        # METABOLITE priority chain: ChEBI -> HMDB -> LIPID MAPS -> PubChem (first CURIE wins).
        if chebi_names:
            counts["chebi"] = _load(parse_chebi_names(chebi_names))
        if hmdb_xml:
            counts["hmdb"] = _load(parse_hmdb_xml(hmdb_xml))
        if lipidmaps_sdf:
            counts["lipidmaps"] = _load(parse_lipidmaps_sdf(lipidmaps_sdf))
        if pubchem_synonyms:
            if pubchem_allowed_cids is None:
                print(
                    "WARNING: PubChem synonyms are being ingested WITHOUT a "
                    "pubchem_allowed_cids filter. The full CID-Synonym-filtered file "
                    "contains millions of short English words (fat, gel, mix, tin, zinc, …) "
                    "that will false-ground as metabolites. Pass --pubchem-allowed-cids "
                    "(ChEBI/HMDB-xref'd CID list) to restrict to the biological subset.",
                    file=sys.stderr,
                )
            counts["pubchem"] = _load(
                parse_pubchem_subset(
                    synonyms_path=pubchem_synonyms, allowed_cids=pubchem_allowed_cids
                ),
            )
        if uniprot_tsv:
            counts["uniprot"] = _load(parse_uniprot_tsv(uniprot_tsv))
        # PATHWAY chain: GO -> Reactome -> WikiPathways.
        #
        # 2026-08-05 ROOT-CAUSE FIX. This call used to be a single un-namespaced ingest:
        #     parse_obo_names(go_obo, namespace="GO", node_class=NodeClass.PATHWAY)
        # `namespace="GO"` filters the CURIE PREFIX, not the OBO `namespace:` field, so the WHOLE
        # Gene Ontology landed in the Pathway class — 10,052 molecular_function terms (enzyme
        # ACTIVITIES) and 4,075 cellular_component terms (STRUCTURES and COMPLEXES) alongside the
        # 24,136 biological_process terms. GO is 96.4% of the mirror's Pathway class, so 36.9% of
        # Pathway CURIEs were never processes at all.
        #
        # Found by tracing an external pathologist's headline note — "Processes are being confused
        #
        # Scope of the repair, stated honestly: this is LATENT, not realized. A full census of
        # the 612,606-row served graph found 0 of 193,606 Pathway endpoints are MF or CC — those
        # surfaces do not occur in the corpus. This hardens future ingest; it does not undo
        # an internal audit artifact
        #
        # POSITIVE-SYSTEM ENUMERATION: each GO sub-ontology is
        # named and given a destination, or it is not ingested. molecular_function is DELIBERATELY
        # NOT INGESTED — those terms are enzyme activities, NODE_GROUNDING does not admit GO for
        # NodeClass.ENZYME (it is EC / KEGG_KO / UniProt / BRENDA), and 0 of them ever grounded a
        # served row. Admitting them "for coherence" is how Pathway got polluted in the first place.
        if go_obo:
            counts["go_biological_process"] = _load(parse_obo_names(
                go_obo, namespace="GO", node_class=NodeClass.PATHWAY,
                obo_namespaces={"biological_process"},
                include_broad_scopes=obo_broad_synonyms))
            # cellular_component -> Complex. The class was added 2026-08-05 on the same expert
            # evidence ("inflammasomes are multiprotein complexes"); see src/spine_ontology.py.
            counts["go_cellular_component"] = _load(parse_obo_names(
                go_obo, namespace="GO", node_class=NodeClass.COMPLEX,
                obo_namespaces={"cellular_component"},
                include_broad_scopes=obo_broad_synonyms))
        if reactome_pathways:
            counts["reactome"] = _load(parse_reactome_pathways(reactome_pathways))
        if wikipathways_gmt:
            counts["wikipathways"] = _load(parse_wikipathways_gmt(wikipathways_gmt))
        # OUTCOME chain: MONDO -> DOID -> HPO.
        if mondo_obo:
            counts["mondo"] = _load(parse_obo_names(
                mondo_obo, namespace="MONDO", node_class=NodeClass.OUTCOME,
                include_broad_scopes=obo_broad_synonyms))
        if doid_obo:
            counts["doid"] = _load(parse_obo_names(
                doid_obo, namespace="DOID", node_class=NodeClass.OUTCOME,
                include_broad_scopes=obo_broad_synonyms))
        if hpo_obo:
            counts["hpo"] = _load(parse_obo_names(
                hpo_obo, namespace="HP", node_class=NodeClass.OUTCOME,
                include_broad_scopes=obo_broad_synonyms))
        # T6 conjugate-fold map (into the separate `canonical` table, not `grounding`).
        if chebi_relations:
            counts["canonical"] = load_canonical(conn, parse_chebi_conjugate_relations(chebi_relations))
    finally:
        conn.close()
    counts["total"] = sum(counts.values())
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the offline SQLite ontology grounding mirror.")
    ap.add_argument("--db", default=str(_ROOT / "artifacts" / "grounding" / "mirror.sqlite"))
    ap.add_argument("--names-dmp")
    ap.add_argument("--nodes-dmp")
    ap.add_argument("--chebi-names")
    ap.add_argument("--hmdb-xml", help="HMDB hmdb_metabolites.xml (streamed)")
    ap.add_argument("--lipidmaps-sdf", help="LIPID MAPS LMSD structures SDF (lipids + bile acids)")
    ap.add_argument("--pubchem-synonyms", help="PubChem CID-Synonym-filtered TSV (CID<TAB>synonym)")
    ap.add_argument("--pubchem-allowed-cids",
                    help="biological CID allow-list: file with one CID per line (ChEBI/HMDB-xref'd)")
    ap.add_argument("--uniprot-tsv")
    ap.add_argument("--go-obo")
    ap.add_argument("--mondo-obo")
    ap.add_argument("--doid-obo", help="Human Disease Ontology doid.obo (OUTCOME, DOID: ids)")
    ap.add_argument("--hpo-obo", help="Human Phenotype Ontology hp.obo (OUTCOME, HP: ids)")
    ap.add_argument("--reactome-pathways", help="Reactome ReactomePathways.txt (Homo sapiens kept)")
    ap.add_argument("--wikipathways-gmt", help="WikiPathways GMT (Homo sapiens, WPxxxx ids)")
    ap.add_argument("--chebi-relations",
                    help="ChEBI OBO with conjugate acid/base relations (T6 canonical fold map; "
                         "acid->base). Absent -> no fold map (legacy split identities).")
    ap.add_argument("--detect-homonyms", action="store_true",
                    help="record (class, surface) grounding to >1 CURIE in the homonym table "
                         "(T6; grounding stays first-seen). Off -> no homonym rows (legacy).")
    ap.add_argument("--obo-broad-synonyms", action="store_true",
                    help="Lane 1 class 4: also ingest RELATED/BROAD/NARROW OBO synonyms (default "
                         "EXACT-only). Precision-guarded against the signed-inverse band. Reversible "
                         "(rebuild). Also settable via EVIDENCE_GRAPH_OBO_BROAD_SYNONYMS=1.")
    args = ap.parse_args(argv)

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    counts = build_from_sources(
        args.db, names_dmp=args.names_dmp, nodes_dmp=args.nodes_dmp,
        chebi_names=args.chebi_names, hmdb_xml=args.hmdb_xml,
        lipidmaps_sdf=args.lipidmaps_sdf,
        pubchem_synonyms=args.pubchem_synonyms, pubchem_allowed_cids=args.pubchem_allowed_cids,
        uniprot_tsv=args.uniprot_tsv,
        go_obo=args.go_obo, mondo_obo=args.mondo_obo,
        doid_obo=args.doid_obo, hpo_obo=args.hpo_obo,
        reactome_pathways=args.reactome_pathways, wikipathways_gmt=args.wikipathways_gmt,
        chebi_relations=args.chebi_relations, detect_homonyms=args.detect_homonyms,
        obo_broad_synonyms=args.obo_broad_synonyms,
    )
    size_mb = Path(args.db).stat().st_size / 1e6 if Path(args.db).exists() else 0.0
    print({"db": args.db, "counts": counts, "size_mb": round(size_mb, 1),
           "elapsed_s": round(time.time() - t0, 1)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

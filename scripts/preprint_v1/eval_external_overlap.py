#!/usr/bin/env python3
"""Reproduce the Phase 2 external-resource comparisons on the frozen local inputs."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.preprint_v1 import gutmgene_overlap, mimedb_overlap, minerva_overlap
from scripts.preprint_v1.external_crosswalk import (
    CHEBI, GRAPH, GRAPH_SHA256, HGNC, HMDB, MIRROR, ROOT, SNAPSHOT, SNAPSHOT_SHA256,
    TAXONOMY_NAMES, UNIPROT, Crosswalk, Graph, sha256,
)
from scripts.preprint_v1.input_checksums import DOWNLOADS


def _require(condition, diagnostic):
    if not condition:
        raise ValueError(diagnostic)


def _assert_comparison_counts(results):
    for family, hosts in results["gutmgene"]["relationships"].items():
        for host, scopes in hosts.items():
            for scope, row in scopes.items():
                where = f"gutMGene {family}/{host}/{scope}"
                _require(row["shared_pairs"] + row["source_only_pairs"] == row["source_normalized_pairs"],
                         f"{where}: source pair set does not reconcile")
                _require(row["shared_pairs"] + row["biometrail_only_pairs"] == row["graph_comparable_pairs"],
                         f"{where}: release pair set does not reconcile")
                _require(row["source_resolved_unique_pairs"] + row["source_unresolved_unique_pairs"]
                         == row["source_unique_pairs"], f"{where}: source mapping census does not reconcile")
    for table, row in results["mimedb"]["entities"].items():
        _require(row["source_ids_resolved"] + sum(row["unmapped_reasons"].values())
                 == row["source_unique_ids"], f"MiMeDB {table}: accession mapping census does not reconcile")
        _require(row["source_identity_keys_in_graph"] <= row["source_identity_keys_resolved"]
                 <= row["source_unique_identity_keys"], f"MiMeDB {table}: source identity counts are inconsistent")
        _require(row["graph_identity_keys_in_source"] <= row["graph_unique_identity_keys"] <= row["graph_nodes"],
                 f"MiMeDB {table}: release identity counts are inconsistent")
    comparisons = results["minerva"]["associations"]
    for frame in ("all_associations", "mapped_taxon", "both_endpoints_mapped", "distinct_mapped_identity_pairs"):
        row = comparisons[frame]
        partition = row["partition"]
        _require(sum(partition.values()) == row["denominator"], f"MINERVA {frame}: partition does not sum")
        _require(partition["full"] + partition["two_hop_partial"] == row["two_hop_prefix"],
                 f"MINERVA {frame}: full and partial counts do not sum to prefix count")
    _require(comparisons["all_associations"]["denominator"] == results["minerva"]["source_frame"]["distinct_association_pairs"],
             "MINERVA original association denominator disagrees with its source frame")


def collect(root: Path = ROOT) -> dict:
    downloads = {}
    for name, source_url, _, expected in DOWNLOADS:
        path = Path("data/external") / name
        actual = sha256(root / path)
        _require(actual == expected, f"Source CSV no longer matches its Phase 1 digest: {path}")
        downloads[path.as_posix()] = {"sha256": actual, "source_url": source_url}
    graph = Graph.load(root)
    crosswalk = Crosswalk.load(root)
    chemistry = crosswalk.chemistry
    graph_classes = Counter(node.primary for node in graph.nodes.values())
    graph_namespaces = {}
    for node in graph.nodes.values():
        namespace = node.curie.split(":", 1)[0] if node.curie and ":" in node.curie else "unkeyed"
        graph_namespaces.setdefault(node.primary, Counter())[namespace] += 1

    results = {
        "analysis": "BiomeTrail preprint Phase 2 external resource overlap",
        "verified_on": "2026-11-27",
        "external_inputs": downloads,
        "byok_v14": {
            "graph": {"path": GRAPH.as_posix(), "sha256": GRAPH_SHA256},
            "snapshot": {"path": SNAPSHOT.as_posix(), "sha256": SNAPSHOT_SHA256},
            "schema": graph.schema,
            "nodes": len(graph.nodes),
            "relationships": len(graph.edges),
            "nodes_by_primary_class": dict(graph_classes),
            "stored_namespaces_by_primary_class": {key: dict(value) for key, value in graph_namespaces.items()},
        },
        "crosswalk": {
            "source_digests": {path.as_posix(): sha256(root / path)
                               for path in (MIRROR, TAXONOMY_NAMES, CHEBI, HMDB, HGNC, UNIPROT)},
            "conjugate_fold_entries": len(chemistry.folds),
            "full_structure_keys_in_local_index": len(chemistry.structure_keys),
            "ambiguous_full_structure_keys_in_local_index": sum(
                len(keys) > 1 for keys in chemistry.structure_keys.values()
            ),
            "taxa": "Reported atomic NCBI IDs normalized to their namespace. Name-only records use exact, "
                    "unambiguous NCBI name/synonym or mirror surfaces with a current local taxon ID. Rank is preserved.",
            "chemical": "ChEBI and HMDB IDs use the local cross-references and frozen ChEBI conjugate folds. "
                        "A full stereospecific InChIKey can bridge local structure indexes. Exact chemical names "
                        "are used only for rows without supplied IDs or structure keys.",
            "protein_targets": "Approved human HGNC Entrez, official symbols, aliases and UniProt gene references. "
                               "EC identifiers are functional classes. Mouse genes require species-specific evidence.",
            "overlap_interpretation": "Release membership is checked after identity resolution. "
                                      "Topological paths and pair intersections measure resource coverage.",
        },
        "gutmgene": gutmgene_overlap.evaluate(graph, crosswalk, root),
        "mimedb": mimedb_overlap.evaluate(graph, crosswalk, root),
        "minerva": minerva_overlap.evaluate(graph, crosswalk, root),
    }
    _assert_comparison_counts(results)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", action="store_true", help="Send metrics to stdout for coverage review.")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports/preprint_v1",
                        help="Destination for generated Phase 2 artifacts.")
    parser.add_argument("--input-root", required=True, type=Path,
                        help="Root containing the separately acquired frozen data and artifacts.")
    args = parser.parse_args()
    metrics = collect(args.input_root.resolve())
    if args.inspect:
        print(json.dumps(metrics, ensure_ascii=False, indent=2, sort_keys=True))
        return
    from scripts.preprint_v1.phase2_publication import write_outputs

    write_outputs(metrics, args.output_dir)


if __name__ == "__main__":
    main()

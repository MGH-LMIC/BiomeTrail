#!/usr/bin/env python3
"""Reconcile the extraction-time dictionary and October Table 6 census on stdout."""

from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3


import os

ROOT = Path(os.environ.get('BIOMETRAIL_INPUT_ROOT', Path(__file__).resolve().parents[2])).resolve()
GROUNDING = Path("artifacts/grounding")
EXTRACTION_MIRROR = GROUNDING / "mirror_v20.sqlite"
OCTOBER_MIRROR = GROUNDING / "mirror_v23.sqlite"
INDEX = GROUNDING / "ner_automaton_v26.pkl"
INDEX_RECEIPT = GROUNDING / "ner_automaton_v26_stats.json"
POOL_RUN_LOG = Path("artifacts/stage_a/pool_v27_run.log")
OCTOBER_RECEIPT = Path("artifacts/audit/dictionary_census_20261014.json")
RELEASE_SNAPSHOT = Path("artifacts/audit/public_release_20261011/byok-v14-release/snapshot.json")
RELEASE_DB = RELEASE_SNAPSHOT.parent / "data/graph.sqlite"
FROZEN_ARTIFACTS = "docs/FROZEN_ARTIFACTS.md"
UNIPROT_PREFIXES = ("UniProt", "UniProtKB")
CHEMICAL_NAMESPACES = ("CHEBI", "HMDB", "LIPIDMAPS")


def read_json(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def sha256(path):
    digest = hashlib.sha256()
    with (ROOT / path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def open_readonly(path):
    return sqlite3.connect((ROOT / path).as_uri() + "?mode=ro&immutable=1", uri=True)


def uniprot_counts(prefixes):
    alias, canonical = (prefixes.get(prefix, set()) for prefix in UNIPROT_PREFIXES)
    return {
        "UniProt_accessions": len(alias),
        "UniProtKB_accessions": len(canonical),
        "stored_prefixed_identifiers": len(alias) + len(canonical),
        "in_both_prefixes": len(alias & canonical),
        "distinct_accessions": len(alias | canonical),
    }


def mirror_census(path):
    classes = defaultdict(lambda: {"namespaces": {}})
    proteins_by_class = defaultdict(lambda: defaultdict(set))
    proteins = defaultdict(set)

    with closing(open_readonly(path)) as mirror:
        schema = mirror.execute("PRAGMA table_info(grounding)")
        primary_key = [name for _, name, _, _, _, pk in schema if pk]
        if primary_key != ["node_class", "surface_lower"]:
            raise ValueError(f"Unexpected grounding primary key in {path}: {primary_key}")

        for cls, prefix, rows, identifiers in mirror.execute("""
            SELECT node_class, substr(curie, 1, instr(curie, ':') - 1) AS prefix,
                   count(*), count(DISTINCT curie)
            FROM grounding GROUP BY node_class, prefix ORDER BY node_class, prefix
        """):
            if not prefix:
                raise ValueError(f"Missing CURIE prefix in {path}, class {cls}")
            if prefix.lower().startswith("uniprot") and prefix not in UNIPROT_PREFIXES:
                raise ValueError(f"Unexpected UniProt prefix in {path}: {prefix}")
            classes[cls]["namespaces"][prefix] = {"rows": rows, "distinct_identifiers": identifiers}

        for cls, curie in mirror.execute("""
            SELECT DISTINCT node_class, curie FROM grounding
            WHERE curie GLOB 'UniProt:*' OR curie GLOB 'UniProtKB:*'
        """):
            prefix, accession = curie.split(":", 1)
            proteins_by_class[cls][prefix].add(accession)
            proteins[prefix].add(accession)

        distinct_surfaces, stored_curies = mirror.execute("""
            SELECT count(DISTINCT surface_lower), count(DISTINCT curie) FROM grounding
        """).fetchone()
        metabolite_ids = {
            curie for (curie,) in mirror.execute("""
                SELECT DISTINCT curie FROM grounding WHERE node_class = 'Metabolite'
            """)
        }

    class_memberships = Counter()
    same_class_prefix_overlap = set()
    for cls, prefixes in proteins_by_class.items():
        alias, canonical = (prefixes.get(prefix, set()) for prefix in UNIPROT_PREFIXES)
        class_memberships.update(alias | canonical)
        same_class_prefix_overlap.update(alias & canonical)
        classes[cls]["uniprot"] = uniprot_counts(prefixes)

    for summary in classes.values():
        namespaces = summary["namespaces"].values()
        summary["distinct_surfaces"] = sum(ns["rows"] for ns in namespaces)
        summary["stored_curies"] = sum(ns["distinct_identifiers"] for ns in namespaces)
        summary["normalized_identifiers"] = (
            summary["stored_curies"] - summary.get("uniprot", {}).get("in_both_prefixes", 0)
        )

    uniprot = uniprot_counts(proteins)
    uniprot["overlap_within_at_least_one_class"] = len(same_class_prefix_overlap)
    uniprot["overlap_only_across_classes"] = uniprot["in_both_prefixes"] - len(same_class_prefix_overlap)
    uniprot["accessions_by_number_of_classes"] = dict(sorted(Counter(class_memberships.values()).items()))
    return {
        "path": str(path),
        "sha256": sha256(path),
        "rows": sum(summary["distinct_surfaces"] for summary in classes.values()),
        "distinct_surfaces": distinct_surfaces,
        "stored_curies": stored_curies,
        "normalized_identifiers": stored_curies - uniprot["in_both_prefixes"],
        "class_count": len(classes),
        "uniprot": uniprot,
        "classes": dict(classes),
    }, metabolite_ids


def frozen_sha(path):
    line_prefix = f"| `{path}` |"
    for line in (ROOT / FROZEN_ARTIFACTS).read_text(encoding="utf-8").splitlines():
        if line_prefix in line:
            return line.split("|")[3].strip().strip("`")
    raise ValueError(f"Missing freeze record for {path}")


def matching_index(mirror):
    with (ROOT / POOL_RUN_LOG).open(encoding="utf-8") as stream:
        run_config = stream.readline().rstrip("\n")
    if f"automaton={INDEX} " not in run_config:
        raise ValueError(f"Unexpected first configuration line in {POOL_RUN_LOG}")

    receipt = read_json(INDEX_RECEIPT)
    kept = receipt["kept_surfaces"]
    screened = receipt["screened_out"]
    if mirror["sha256"] != frozen_sha(EXTRACTION_MIRROR):
        raise ValueError("Extraction mirror SHA-256 differs from the freeze record")
    if (
        receipt["total_mirror_rows"] != mirror["rows"]
        or kept + screened != mirror["rows"]
        or sum(receipt["by_class"].values()) != kept
        or sum(receipt["lexicon_by_class"].values()) != receipt["lexicon_surfaces"]
    ):
        raise ValueError("The v26 receipt totals do not reconcile with the extraction mirror")

    artifact_present = (ROOT / INDEX).is_file()
    index_sha = frozen_sha(INDEX)
    if artifact_present and sha256(INDEX) != index_sha:
        raise ValueError("Matching index SHA-256 differs from the freeze record")
    return {
        "path": str(INDEX),
        "available_locally": artifact_present,
        "frozen_sha256": index_sha,
        "freeze_record": FROZEN_ARTIFACTS,
        "receipt": str(INDEX_RECEIPT),
        "receipt_sha256": sha256(INDEX_RECEIPT),
        "pool_run_log": str(POOL_RUN_LOG),
        "pool_run_log_sha256": sha256(POOL_RUN_LOG),
        "pool_run_configuration_line": run_config,
        "distinct_surface_forms": receipt["distinct_surfaces_in_trie"],
        "screened_in_mirror_rows": kept,
        "screened_out_mirror_rows": screened,
        "screened_in_mirror_rows_by_class": receipt["by_class"],
        "screened_in_curated_entries": receipt["lexicon_surfaces"],
        "screened_in_curated_entries_by_class": receipt["lexicon_by_class"],
        "curated_lexicon_union": receipt["lexicon_union"],
        "reject_ambiguous_abbreviations": receipt["reject_ambiguous_abbrev"],
        "min_surface_length": receipt["min_len"],
        "after_union_surface_forms_by_class": None,
        "after_union_identifiers_by_class": None,
        "after_union_counts_by_namespace": None,
        "after_union_counts_limitation": (
            "The receipt records only the global trie-key union. The per-class inputs precede "
            "the union and the serialized v26 trie was retired on 2026-08-25."
        ),
    }


def compare_october_receipt(mirror, release_classes):
    receipt = read_json(OCTOBER_RECEIPT)
    reproduced_totals = {
        "rows": mirror["rows"],
        "surfaces": mirror["distinct_surfaces"],
        "identifiers": mirror["stored_curies"],
        "served_nodes": sum(release_classes.values()),
        "served_classes": len(release_classes),
    }
    reproduced_classes = {
        cls: {
            "surfaces": summary["distinct_surfaces"],
            "identifiers": summary["stored_curies"],
            "namespaces": {prefix: counts["rows"] for prefix, counts in summary["namespaces"].items()},
            "served_nodes": release_classes[cls],
        }
        for cls, summary in mirror["classes"].items()
    }
    if (
        receipt["mirror"] != OCTOBER_MIRROR.name
        or receipt["release_db"] != str(RELEASE_DB)
        or receipt["totals"] != reproduced_totals
        or receipt["classes"] != reproduced_classes
    ):
        raise ValueError("Computed v23 census differs from the October Table 6 receipt")


def release_primary_classes():
    graph_sha = sha256(RELEASE_DB)
    snapshot = read_json(RELEASE_SNAPSHOT)
    if graph_sha != snapshot["files"]["data/graph.sqlite"]["sha256"]:
        raise ValueError("Release graph SHA-256 differs from the byok-v14 snapshot")
    with closing(open_readonly(RELEASE_DB)) as graph:
        classes = Counter(json.loads(node)["node_class"] for (node,) in graph.execute("SELECT node_json FROM nodes"))
    if sum(classes.values()) != snapshot["counts"]["nodes"]:
        raise ValueError("Release class counts do not sum to the byok-v14 snapshot node count")
    return {
        "release": "byok-v14",
        "path": str(RELEASE_DB),
        "sha256": graph_sha,
        "snapshot": str(RELEASE_SNAPSHOT),
        "nodes": sum(classes.values()),
        "class_count": len(classes),
        "nodes_by_primary_class": dict(sorted(classes.items())),
    }, classes


def metabolite_census(mirror):
    summary = mirror["classes"]["Metabolite"]
    by_namespace = {
        prefix: counts["distinct_identifiers"] for prefix, counts in summary["namespaces"].items()
    }
    return {
        "Metabolite_class_stored_curies": summary["stored_curies"],
        "chemical_namespace_identifiers": sum(by_namespace[prefix] for prefix in CHEMICAL_NAMESPACES),
        "identifiers_by_namespace": by_namespace,
    }


def main():
    extraction, extraction_metabolite_ids = mirror_census(EXTRACTION_MIRROR)
    october, october_metabolite_ids = mirror_census(OCTOBER_MIRROR)
    release, release_classes = release_primary_classes()
    compare_october_receipt(october, release_classes)
    out = {
        "definitions": {
            "mirror_counts": (
                "One grounding row per class and stored lowercased surface. Global counts use "
                "distinct values across classes. Namespace counts use the stored CURIE prefix, "
                "which can differ from the upstream source of a name."
            ),
            "identifier_normalization": (
                "UniProt and UniProtKB are one namespace, keyed by the exact accession suffix. "
                "Class memberships are preserved. ChEBI conjugate folding is outside this census."
            ),
        },
        "extraction": {"mirror": extraction, "matching_index": matching_index(extraction)},
        "october_census": {
            "date": "2026-10-14",
            "receipt": str(OCTOBER_RECEIPT),
            "receipt_sha256": sha256(OCTOBER_RECEIPT),
            "raw_counts_reproduced": True,
            "mirror": october,
        },
        "release_primary_classes": release,
        "metabolite_class_identifier_reconciliation": {
            "extraction_mirror": metabolite_census(extraction),
            "october_mirror": metabolite_census(october),
            "shared_stored_curies": len(extraction_metabolite_ids & october_metabolite_ids),
            "extraction_only_stored_curies": len(extraction_metabolite_ids - october_metabolite_ids),
            "october_only_stored_curies": len(october_metabolite_ids - extraction_metabolite_ids),
        },
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()

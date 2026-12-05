"""Census the frozen candidate and release artifacts without loading pipeline code."""

import gzip
import hashlib
import json
import re
import sqlite3
import subprocess
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path


import os

ROOT = Path(os.environ.get('BIOMETRAIL_INPUT_ROOT', Path(__file__).resolve().parents[2])).resolve()
ART = Path("artifacts")
STAGE_A = ART / "stage_a"
AUDIT = ART / "audit"
RELEASE_ROOT = AUDIT / "public_release_20261011"
RELEASE = RELEASE_ROOT / "byok-v14-release"
CLONE = RELEASE_ROOT / "actual_graph_clone_export"
BATCHES = (
    "astar_bake", "astar_bake_rec", "astar_bake_ext",
    "astar_bake_met_tranche1", "bake_trans_micout",
)
TRANCHE = ART / "astar_bake_met_tranche1"
CONSTRUCTION_RUN = ART / "run_manifests/astar_bake_20260813T052733Z.json"
POOL_HASHES = {
    "raw": "0688cd35018107029a6f998d5cda3e3542ae62b99a6075f1088f68b067339f2f",
    "final": "d3424853d0dc07a3aae38a57925952e8920b43e55578c18fc123515a788d8238",
}
RELEASE_HASH = "892172453506f9ac42302353c63b3c7680ceb1fc03c2469aaa88240426ae95b9"
FAMILY_REVISIONS = {
    "astar_bake": "29da1e33eedb81aceb6454acabd606e379041a74",
    "astar_bake_met_tranche1": "aeb1f8c5478f4dd3d71c97d8c8b334575744d307",
}
FAMILY_PATH = "data/spine_lexicon/metabolites.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads((ROOT / path).read_bytes())


def sha256(path):
    digest = hashlib.sha256()
    with (ROOT / path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def pair_census(path, family_revision=None):
    """Count candidate or assertion rows and identities under their stored endpoint types."""
    digest = hashlib.sha256()
    buckets, predicates, gates = Counter(), Counter(), Counter()
    family_matches = Counter()
    if family_revision:
        entries = json.loads(subprocess.check_output(["git", "show", f"{family_revision}:{FAMILY_PATH}"], cwd=ROOT))
        entries = [entry for entry in entries if isinstance(entry, dict)]
        family_curies = {entry["grounding"] for entry in entries if entry.get("grounding")}
        family_surfaces = {name.strip().lower() for entry in entries
                           for name in (entry.get("synonyms") or [entry.get("canonical")]) if name}
    metabolites = set()
    rows = metabolite_rows = ungrounded_metabolite_endpoints = 0
    with (ROOT / path).open("rb") as stream:
        for rows, line in enumerate(stream, 1):
            digest.update(line)
            row = json.loads(line)
            src, dst = row["src_class"], row["dst_class"]
            buckets[row.get("lane") or f"{src}->{dst}"] += 1
            if "edge_type" in row:
                predicates[row["edge_type"]] += 1
            if "_gate" in row:
                gates[row["_gate"]] += 1
            if "Metabolite" in (src, dst):
                metabolite_rows += 1
                for endpoint, node_class in (("src", src), ("dst", dst)):
                    if node_class == "Metabolite":
                        if curie := row[f"{endpoint}_grounding"]:
                            metabolites.add(curie)
                        else:
                            ungrounded_metabolite_endpoints += 1
                        if family_revision:
                            surface = (row[endpoint] or "").lower()
                            if curie in family_curies:
                                family_matches["curie"] += 1
                            elif surface in family_surfaces:
                                family_matches["surface_only"] += 1
                            else:
                                family_matches["neither"] += 1
    result = {
        "path": str(path),
        "sha256": digest.hexdigest(),
        "rows": rows,
        "rows_by_lane_or_ordered_class_pair": buckets,
        "rows_by_predicate": predicates,
        "rows_by_gate": gates,
        "rows_with_metabolite_endpoint": metabolite_rows,
        "distinct_typed_metabolite_curies": len(metabolites),
        "metabolite_curies_by_namespace": namespace_counts(metabolites),
        "ungrounded_metabolite_endpoints": ungrounded_metabolite_endpoints,
    }
    if family_revision:
        require(not family_matches["neither"], f"{path}: candidate rows disagree with the historical metabolite family")
        result["historical_metabolite_family_match"] = {
            "git_commit": family_revision,
            "family_path": FAMILY_PATH,
            "distinct_family_curies": len(family_curies),
            "distinct_family_surfaces": len(family_surfaces),
            "metabolite_endpoint_matches": family_matches,
            "distinct_candidate_metabolite_curies_outside_family_curies": len(metabolites - family_curies),
        }
    return result, metabolites


def namespace_counts(curies):
    return Counter(curie.split(":", 1)[0] for curie in curies)


def log_witness(path, pattern):
    """Identify a receipt by the named artifact and counts of this run."""
    matches = []
    for line_no, line in enumerate((ROOT / path).read_text().splitlines(), 1):
        if re.search(pattern, line):
            matches.append({"path": str(path), "line": line_no, "message": line})
    require(len(matches) == 1, f"{path}: expected one run receipt for {pattern}")
    return matches[0]


def pool_census():
    raw, raw_ids = pair_census(STAGE_A / "pairs_v27_raw.jsonl")
    final, final_ids = pair_census(STAGE_A / "pairs_v27_final.jsonl")
    for stage, census in (("raw", raw), ("final", final)):
        require(census["sha256"] == POOL_HASHES[stage], f"v27 {stage} fingerprint changed")
    receipt_path = AUDIT / "pool_v27_funnel.json"
    receipt = read_json(receipt_path)
    require(receipt["filtered_out"] == final["path"], "v27 gate receipt names a different pool")
    outcome_drops, _ = pair_census(Path(receipt["outcome_ood_drops_path"]))
    unresolved = receipt["spec_gate_dropped"]
    class_drops = receipt["class_gate_dropped"]
    outcome_scope = outcome_drops["rows"]
    require(raw["rows"] == receipt["raw_pairs"], "raw v27 count disagrees with receipt")
    require(raw["rows"] - unresolved == receipt["spec_gate_kept"], "specificity tally does not reconcile")
    require(outcome_scope == receipt["outcome_ood_dropped"], "outcome-scope drop tally does not reconcile")
    require(final["rows"] == receipt["final_kept"] == raw["rows"] - unresolved - class_drops - outcome_scope,
            "v27 gate counts do not partition the raw pool")
    require(receipt["triage_recovered"] == 0, "v27 receipt includes triage recoveries")
    require(final_ids <= raw_ids, "final typed metabolite CURIEs missing from raw pool")
    log = STAGE_A / "pool_v27_run.log"
    return {
        "raw": raw,
        "filtered": final,
        "raw_extraction_receipts": [
            log_witness(log, r"^\[config\] corpus=artifacts/papers_v23_union_fulltext\.jsonl "),
            log_witness(log, rf"^\[done\] total pairs:\s+{raw['rows']}\s+-> {re.escape(raw['path'])}$"),
        ],
        "filter_receipt": str(receipt_path),
        "drops_by_gate": {
            "unresolved_identifier_or_nonspecific_endpoint": unresolved,
            "class_consistency": class_drops,
            "outcome_scope": outcome_scope,
        },
        "outcome_scope_drop_records": outcome_drops,
    }, final_ids


def scope_census(batch, pool):
    scope_path = ART / batch / "scope.json"
    scope = read_json(scope_path)
    require(Path(scope["pool"]).name == Path(pool["path"]).name and scope["pool_rows"] == pool["rows"],
            f"{batch} points at a different pool")
    require(sum(scope["per_lane"].values()) == scope["candidates"], f"{batch} scope lanes do not sum")
    candidates, candidate_ids = pair_census(ART / batch / "candidates.jsonl", FAMILY_REVISIONS.get(batch))
    emitted, emitted_ids = pair_census(ART / batch / "spine_edges_verified.jsonl")
    observed_lanes = candidates["rows_by_lane_or_ordered_class_pair"].copy()
    drops = None
    if batch == "bake_trans_micout":
        drops, _ = pair_census(ART / batch / "tautological_selfpair_drops.jsonl")
        require(drops["rows_by_gate"] == {"tautological_selfpair": drops["rows"]},
                f"{batch} has unexpected candidate drop reasons")
        observed_lanes.update(drops["rows_by_lane_or_ordered_class_pair"])
    require(observed_lanes == scope["per_lane"], f"{batch} retained candidate lanes do not match scope receipt")
    retained_ids = emitted_ids
    selected = emitted
    if batch == "astar_bake_met_tranche1":
        selected, retained_ids = tranche_verification(emitted)
    return {
        "batch": batch,
        "scope_receipt": str(scope_path),
        "scope_log_witness": log_witness(ART / batch / "run.log",
                                         rf"scope: {pool['rows']:,} pool rows -> {scope['candidates']:,} A\*-scoped candidates"),
        "scoped_rows": scope["candidates"],
        "scoped_rows_by_lane": scope["per_lane"],
        "candidate_file": candidates,
        "post_scope_candidate_drops": drops,
        "emitted_assertion_file": emitted,
        "endpoint_lineage_assertion_file": selected["path"],
    }, candidate_ids, retained_ids


def tranche_verification(emitted):
    relverify = TRANCHE / "relverify"
    selected, selected_ids = pair_census(relverify / "spine_edges_typegated.jsonl")
    negatives, _ = pair_census(relverify / "relverify_drops.jsonl")
    path = AUDIT / "domain_review_20260921/relverify_lineage_probe.json"
    lineage = read_json(path)
    for key, census in (("raw", emitted), ("typegated", selected), ("dropped_by_verifier", negatives)):
        fingerprint = lineage["input_fingerprints"][key]
        require(census["sha256"] == fingerprint["sha256"] and census["rows"] == fingerprint["rows"],
                f"tranche verifier {key} fingerprint changed")
    omitted = emitted["rows_by_predicate"] - selected["rows_by_predicate"]
    require(omitted == lineage["omitted_by_type"] and sum(omitted.values()) == emitted["rows"] - selected["rows"],
            "tranche post-verification removals do not reconcile")
    emitted["posthoc_verification"] = {
        "all_negative_verdict_rows": negatives["rows"],
        "negative_verdict_file": negatives["path"],
        "typegated_assertion_file": selected,
        "omitted_rows_by_predicate": omitted,
        "row_identity_comparison_receipt": str(path),
    }
    return selected, selected_ids


def release_census():
    database = RELEASE / "data/graph.sqlite"
    snapshot = read_json(RELEASE / "snapshot.json")
    require(sha256(database) == RELEASE_HASH == snapshot["files"]["data/graph.sqlite"]["sha256"],
            "byok-v14 database fingerprint changed")
    classes, roles, lanes = Counter(), Counter(), Counter()
    metabolite_names, metabolite_curies = set(), set()
    canonical_by_name, topology = {}, Counter()
    with closing(sqlite3.connect((ROOT / database).as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        for canonical, name, curie, value in conn.execute("SELECT canonical, name, grounding, node_json FROM nodes"):
            canonical_by_name[name] = canonical
            node = json.loads(value)
            primary = node.get("primary_class") or node["node_class"]
            classes[primary] += 1
            roles.update(set(node["also_valid_classes"]) - {primary})
            if primary == "Metabolite":
                metabolite_names.add(name)
                metabolite_curies.add(curie)
        incident = 0
        for src, kind, dst, lane in conn.execute("SELECT src, kind, dst, json_extract(render_json, '$.lane') FROM edges"):
            topology[canonical_by_name[src], kind, canonical_by_name[dst]] += 1
            lanes[lane] += 1
            incident += src in metabolite_names or dst in metabolite_names
    counts = {"nodes": sum(classes.values()), "links": sum(lanes.values())}
    require(counts == snapshot["counts"], "byok-v14 census differs from snapshot")
    require(len(metabolite_curies) == classes["Metabolite"] and None not in metabolite_curies,
            "byok-v14 metabolite rows are not one-to-one with non-null CURIEs")
    qa_path = AUDIT / "qa_three_arm_v2_20261014/metabolite_scope.json"
    qa = read_json(qa_path)
    excluded = set().union(*map(set, qa["excluded_metabolites"].values()))
    require(excluded <= metabolite_names and len(metabolite_names - excluded) == qa["eligible_metabolites"],
            "October QA sampling filter differs from the released node names")
    return {
        "path": str(database),
        "sha256": RELEASE_HASH,
        "biological_entity_rows": counts["nodes"],
        "aggregated_relationship_rows": counts["links"],
        "entity_rows_by_primary_class": classes,
        "additional_role_counts": roles,
        "distinct_primary_metabolite_curies": len(metabolite_curies),
        "primary_metabolite_curies_by_namespace": namespace_counts(metabolite_curies),
        "relationships_with_primary_metabolite_endpoint": incident,
        "relationships_by_stored_lane": lanes,
        "post_release_qa_sampling": {
            "receipt": str(qa_path),
            "eligible_primary_metabolite_names": len(metabolite_names - excluded),
            "excluded_primary_metabolite_names": len(excluded),
        },
    }, metabolite_curies, topology


def clone_run_census(release, release_ids, release_topology):
    manifest = CLONE / "manifest.json"
    expected = read_json(manifest)
    for name, info in expected["files"].items():
        require(sha256(CLONE / name) == info["sha256_gzip"], f"scientific export changed: {name}")
    clone_metabolites = {}
    with gzip.open(ROOT / CLONE / "nodes.jsonl.gz", "rb") as stream:
        for node_rows, row in enumerate(map(json.loads, stream), 1):
            properties = row["properties"]
            if "Metabolite" in row["labels"] and properties.get("primary_class") in (None, "Metabolite"):
                clone_metabolites[row["id"]] = properties["grounding"]
    require(node_rows == release["biological_entity_rows"] and set(clone_metabolites.values()) == release_ids,
            "scientific export and byok-v14 entity census disagree")
    run_families = {}
    groups_by_metabolite = defaultdict(set)
    incident = 0
    unstamped = 0
    relationships_by_batch = Counter()
    clone_topology = Counter()
    with gzip.open(ROOT / CLONE / "relationships.jsonl.gz", "rb") as stream:
        for row_count, row in enumerate(map(json.loads, stream), 1):
            clone_topology[row["source_id"], row["edge_type"], row["target_id"]] += 1
            groups = set()
            for run_id in row["properties"]["run_manifest_ids"]:
                if run_id not in run_families:
                    path = ART / f"run_manifests/astar_bake_{run_id}.json"
                    run_families[run_id] = read_json(path)["artifacts"]["out"]["name"]
                groups.add(run_families[run_id])
            unstamped += not groups
            relationships_by_batch.update(groups)
            for endpoint in ("source_id", "target_id"):
                if row[endpoint] in clone_metabolites:
                    groups_by_metabolite[clone_metabolites[row[endpoint]]].update(groups)
            incident += row["source_id"] in clone_metabolites or row["target_id"] in clone_metabolites
    require(row_count == release["aggregated_relationship_rows"] and incident == release["relationships_with_primary_metabolite_endpoint"],
            "scientific export and byok-v14 relationship census disagree")
    require(clone_topology == release_topology, "scientific export and byok-v14 directed topology disagree")
    require(set(run_families.values()) == set(BATCHES), "scientific export has unexpected run families")
    require(set(groups_by_metabolite) == release_ids and all(groups_by_metabolite.values()),
            "a released metabolite has no incident relationship with a run stamp")
    membership = Counter(group for groups in groups_by_metabolite.values() for group in groups)
    base_ids = {curie for curie, groups in groups_by_metabolite.items() if BATCHES[0] in groups}
    combinations = Counter(" + ".join(sorted(groups)) for groups in groups_by_metabolite.values())
    return {
        "source_receipt": str(manifest),
        "source_neo4j_dump_sha256": expected["source_dump_sha256"],
        "neo4j_export_node_rows": node_rows,
        "neo4j_export_relationship_rows": row_count,
        "directed_relationship_topology_matches_release": True,
        "run_manifests_referenced": len(run_families),
        "run_manifests_by_batch": Counter(run_families.values()),
        "relationship_rows_without_run_stamp": unstamped,
        "relationship_rows_with_batch_stamp": relationships_by_batch,
        "metabolite_curies_incident_to_relationship_with_batch_stamp": membership,
        "metabolite_curies_by_exact_batch_stamp_combination": combinations,
        "metabolite_curies_without_initial_batch_stamp": len(release_ids - base_ids),
        "metabolite_curies_without_initial_batch_stamp_with_tranche_stamp": sum(
            BATCHES[3] in groups_by_metabolite[curie] for curie in release_ids - base_ids
        ),
    }, base_ids


def report():
    pool, pool_ids = pool_census()
    release, release_ids, release_topology = release_census()
    clone, clone_base_ids = clone_run_census(release, release_ids, release_topology)
    batches = []
    in_candidates, in_assertions = set(), set()
    for batch in BATCHES:
        census, candidate_ids, assertion_ids = scope_census(batch, pool["filtered"])
        census["new_metabolite_curies_in_assertions_vs_previous_batches"] = len(assertion_ids - in_assertions)
        census["cumulative_assertion_metabolite_curies"] = len(in_assertions | assertion_ids)
        census["assertion_metabolite_curies_in_release"] = len(assertion_ids & release_ids)
        if batch == BATCHES[0]:
            require(clone_base_ids == assertion_ids, "initial batch metabolite sets disagree across witnesses")
        in_candidates.update(candidate_ids)
        in_assertions.update(assertion_ids)
        batches.append(census)
    require(release_ids == in_assertions and release_ids <= in_candidates <= pool_ids,
            "candidate, assertion and released metabolite identity sets no longer reconcile")
    run = read_json(CONSTRUCTION_RUN)
    for kind, path in (("pool", Path(pool["filtered"]["path"])), ("candidates", TRANCHE / "candidates.jsonl")):
        fingerprint = run["artifacts"][kind]
        with (ROOT / path).open("rb") as stream:
            sha1_head = hashlib.sha1(stream.read(1_048_576)).hexdigest()
        require(fingerprint["name"] == path.name and fingerprint["size_bytes"] == (ROOT / path).stat().st_size
                and fingerprint["sha1_head"] == sha1_head,
                f"principal construction run {kind} input identity disagrees with retained artifact")
    return {
        "pool": pool,
        "batches": batches,
        "principal_construction_run": {
            "manifest": str(CONSTRUCTION_RUN),
            "sha256": sha256(CONSTRUCTION_RUN),
            "run_id": run["run_id"],
            "git_commit": run["git"]["sha"],
            "git_dirty": run["git"]["dirty"],
            "input_manifest_fingerprints_checked": "file name, byte size, and SHA-1 of first MiB",
        },
        "metabolite_identity_reconciliation": {
            "distinct_curies_across_retained_candidate_files": len(in_candidates),
            "candidate_curies_absent_from_release": len(in_candidates - release_ids),
            "distinct_curies_across_selected_assertion_files": len(in_assertions),
            "selected_assertion_curie_set_matches_released_primary_metabolite_curie_set": True,
        },
        "release": release,
        "scientific_clone_run_lineage": clone,
    }


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, sort_keys=True))

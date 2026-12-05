"""Compare frozen graph entities with the two local MiMeDB 2.0 catalog exports."""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from pathlib import Path

from scripts.preprint_v1.external_crosswalk import Crosswalk, Graph, Match, ROOT, normalize_hmdb, sha256


SOURCE_DIR = Path("data/external/mimedb")
MICROBES = SOURCE_DIR / "mimedb_microbes_v2.csv"
METABOLITES = SOURCE_DIR / "mimedb_metabolites_v2.csv"
TAXON_ID = re.compile(r"[1-9][0-9]*")
FULL_INCHIKEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
HMDB_ID = re.compile(r"HMDB[0-9]+")
RELATION_COUNT = re.compile(r"[0-9]+")
TEXT_CUES = {
    "pmid": re.compile(r"\bPMID[:=\s]+([0-9]+)\b", re.I),
    "rhea_reaction": re.compile(r"\bRHEA(?: reaction)?[ :]+([0-9]+)\b", re.I),
    "microbe_accession": re.compile(r"\bMMDBm[0-9]+\b", re.I),
    "metabolite_accession": re.compile(r"\bMMDBc[0-9]+\b", re.I),
    "biospecimen_word": re.compile(r"\bbio[ -]?specimens?\b", re.I),
    "specimen_word": re.compile(r"\bspecimens?\b", re.I),
    "sample_word": re.compile(r"\bsamples?\b", re.I),
    "specimen_matrix_word": re.compile(r"\b(?:feces|faeces|stool|fecal|faecal|plasma|serum|urine)\b", re.I),
}


def _load(root: Path, source: Path, id_column: str, required: set[str]) -> tuple[dict, dict]:
    path = root / source
    records: dict[str, dict[str, str]] = {}
    present: Counter[str] = Counter()
    csv_rows = 0
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        columns = reader.fieldnames or []
        missing = {id_column, "name", *required} - set(columns)
        if missing or len(columns) != len(set(columns)):
            raise ValueError(f"Invalid MiMeDB header in {source}, missing columns: {sorted(missing)}")
        for csv_rows, raw in enumerate(reader, 1):
            if None in raw or None in raw.values():
                raise ValueError(f"Malformed MiMeDB row in {source} at CSV line {reader.line_num}")
            row = {column: _null_as_empty(value) for column, value in raw.items()}
            accession = row[id_column]
            if not accession or not row["name"]:
                raise ValueError(f"MiMeDB row lacks a source ID or name in {source} at line {reader.line_num}")
            if accession in records and records[accession] != row:
                raise ValueError(f"MiMeDB {source}: conflicting duplicate accession {accession}")
            records[accession] = row
            present.update(column for column, value in row.items() if value)

    return records, {
        "path": source.as_posix(),
        "sha256": sha256(path),
        "source_id_column": id_column,
        "columns": columns,
        "csv_rows": csv_rows,
        "distinct_source_ids": len(records),
        "non_null_rows_by_column": {column: present[column] for column in columns},
        "null_rows_by_column": {column: csv_rows - present[column] for column in columns},
    }


def _null_as_empty(value: str) -> str:
    value = value.strip()
    return "" if value.casefold() == "null" else value


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _entity_overlap(
    graph_node_keys: list[str | None], matches: dict[str, tuple[str, Match]], csv_rows: int,
) -> tuple[dict, set[str], set[str]]:
    keys_by_source_identity: dict[str, set[str]] = defaultdict(set)
    for identity, match in matches.values():
        keys = keys_by_source_identity[identity]
        if match.key is not None:
            keys.add(match.key)

    graph_keys = {key for key in graph_node_keys if key is not None}
    mapped: set[str] = set()
    in_graph: set[str] = set()
    overlap_keys: set[str] = set()
    unmapped_reasons: Counter[str] = Counter()
    for accession, (identity, match) in matches.items():
        if len(keys_by_source_identity[identity]) > 1:
            unmapped_reasons["source_identity_conflict"] += 1
        elif match.key is None:
            unmapped_reasons[match.reason or "unmapped"] += 1
        else:
            mapped.add(accession)
            if match.key in graph_keys:
                in_graph.add(accession)
                overlap_keys.add(match.key)

    resolved_identities = {matches[accession][0] for accession in mapped}
    shared_identities = {matches[accession][0] for accession in in_graph}
    shared_graph_nodes = sum(key in overlap_keys for key in graph_node_keys)
    return {
        "source_rows": csv_rows,
        "source_unique_ids": len(matches),
        "source_unique_identity_keys": len(keys_by_source_identity),
        "source_ids_resolved": len(mapped),
        "source_identity_keys_resolved": len(resolved_identities),
        "source_ids_in_graph": len(in_graph),
        "source_identity_keys_in_graph": len(shared_identities),
        "graph_nodes": len(graph_node_keys),
        "graph_unkeyed_nodes": graph_node_keys.count(None),
        "graph_unique_identity_keys": len(graph_keys),
        "graph_nodes_in_source": shared_graph_nodes,
        "graph_identity_keys_in_source": len(overlap_keys),
        "source_id_mapping_rate": _rate(len(mapped), len(matches)),
        "source_identity_key_mapping_rate": _rate(len(resolved_identities), len(keys_by_source_identity)),
        "source_id_overlap_rate": _rate(len(in_graph), len(matches)),
        "source_identity_key_overlap_rate": _rate(len(shared_identities), len(keys_by_source_identity)),
        "graph_node_overlap_rate": _rate(shared_graph_nodes, len(graph_node_keys)),
        "graph_identity_key_overlap_rate": _rate(len(overlap_keys), len(graph_keys)),
        "mapping_methods": dict(sorted(Counter(matches[accession][1].method for accession in mapped).items())),
        "mapping_methods_in_graph": dict(sorted(Counter(matches[accession][1].method for accession in in_graph).items())),
        "unmapped_reasons": dict(sorted(unmapped_reasons.items())),
        "overlapping_graph_identity_keys": sorted(overlap_keys),
    }, mapped, in_graph


def _stratify(records: dict, group, mapped: set[str], in_graph: set[str]) -> dict:
    buckets: dict[str, Counter[str]] = defaultdict(Counter)
    for accession, row in records.items():
        bucket = buckets[group(row)]
        bucket["source_ids"] += 1
        bucket["resolved"] += accession in mapped
        bucket["in_graph"] += accession in in_graph
    return {label: dict(counter) for label, counter in sorted(buckets.items())}


def _presence(value: str | re.Match[str] | None) -> str:
    return "present" if value else "missing"


def _record_field(row: dict, column: str) -> str:
    return row.get(column, "") or "missing"


def _identifier_field(value: str, pattern: re.Pattern) -> str:
    if pattern.fullmatch(value):
        return "valid"
    return "invalid" if value else "missing"


def _species_name(row: dict) -> str:
    if not row.get("species"):
        return "species_missing"
    return "same" if row["name"].casefold() == row["species"].casefold() else "different"


def _microbe_diagnostics(records: dict, mapped: set[str], in_graph: set[str]) -> dict:
    return {
        "by_ncbi_tax_id": _stratify(records, lambda row: _identifier_field(row["ncbi_tax_id"], TAXON_ID), mapped, in_graph),
        "by_explicit_strain": _stratify(records, lambda row: _presence(row.get("strain", "")), mapped, in_graph),
        "by_superkingdom": _stratify(records, lambda row: _record_field(row, "superkingdom"), mapped, in_graph),
        "by_habitat": _stratify(records, lambda row: _record_field(row, "habitat"), mapped, in_graph),
        "by_name_vs_species": _stratify(records, _species_name, mapped, in_graph),
    }


def _metabolite_diagnostics(records: dict, mapped: set[str], in_graph: set[str]) -> dict:
    inchikeys_by_hmdb: dict[str, set[str]] = defaultdict(set)
    cmmc_paired = cmmc_disagreements = 0
    for row in records.values():
        hmdb, key, cmmc = row["hmdb_id"].upper(), row["moldb_inchikey"].upper(), row.get("cmmc_inchikey", "").upper()
        if HMDB_ID.fullmatch(hmdb) and FULL_INCHIKEY.fullmatch(key):
            inchikeys_by_hmdb[hmdb].add(key)
        if key and cmmc:
            cmmc_paired += 1
            cmmc_disagreements += key != cmmc
    return {
        "by_full_inchikey": _stratify(records, lambda row: _identifier_field(row["moldb_inchikey"].upper(), FULL_INCHIKEY), mapped, in_graph),
        "by_hmdb_id": _stratify(records, lambda row: _identifier_field(row["hmdb_id"].upper(), HMDB_ID), mapped, in_graph),
        "by_classification": _stratify(records, lambda row: _record_field(row, "classification"), mapped, in_graph),
        "by_metabolite_type": _stratify(records, lambda row: _record_field(row, "metabolite_type"), mapped, in_graph),
        "by_rhea_reaction_comment": _stratify(records, lambda row: _presence(TEXT_CUES["rhea_reaction"].search(row.get("comment", ""))), mapped, in_graph),
        "hmdb_accessions_with_multiple_full_inchikeys": sum(len(keys) > 1 for keys in inchikeys_by_hmdb.values()),
        "cmmc_and_main_inchikey_pairs": cmmc_paired,
        "cmmc_main_inchikey_disagreements": cmmc_disagreements,
    }


def _hmdb_structure_status(row: dict, local_structures: dict[str, str]) -> str:
    accession = normalize_hmdb(row["hmdb_id"])
    if accession is None:
        return "no_valid_hmdb_source_accession"
    source_key = row["moldb_inchikey"].upper()
    if not FULL_INCHIKEY.fullmatch(source_key):
        return "no_valid_source_full_inchikey"
    local_key = local_structures.get(accession)
    if local_key is None:
        return "no_local_hmdb_full_key"
    if source_key == local_key:
        return "exact_full_key"
    if source_key[:14] == local_key[:14]:
        return "same_connectivity_different_full_key"
    return "different_connectivity"


def _structure_diagnostics(
    records: dict,
    matches: dict[str, tuple[str, Match]],
    crosswalk: Crosswalk,
    graph_keys: set[str],
    mapped: set[str],
    in_graph: set[str],
) -> dict:
    full_key_witnesses: dict[str, Match] = {}
    witness_status: dict[str, str] = {}
    hmdb_vs_full = Counter(agree=0, disagree=0, no_unique_structure_key=0, unresolved_hmdb=0)
    eligible_names = name_hits = graph_name_hits = 0
    name_graph_keys: set[str] = set()
    name_misses: Counter[str] = Counter()

    for accession, row in records.items():
        inchikey = row["moldb_inchikey"].upper()
        status = _identifier_field(inchikey, FULL_INCHIKEY)
        if status != "valid":
            witness_status[inchikey] = status
            continue
        if inchikey not in full_key_witnesses:
            full_key_witnesses[inchikey] = crosswalk.chemical("", inchikey=inchikey)
        structure = full_key_witnesses[inchikey]
        witness_status[inchikey] = (
            "unique_local_structure_key" if structure.key else structure.reason or "unresolved_structure"
        )

        hmdb = row["hmdb_id"]
        if HMDB_ID.fullmatch(hmdb.upper()):
            accession_match = crosswalk.chemical("", hmdb=hmdb)
            if not structure.key:
                hmdb_vs_full["no_unique_structure_key"] += 1
            elif not accession_match.key:
                hmdb_vs_full["unresolved_hmdb"] += 1
            else:
                hmdb_vs_full["agree" if structure.key == accession_match.key else "disagree"] += 1

        if matches[accession][1].reason == "full_inchikey_absent_from_local_index":
            eligible_names += 1
            candidate = crosswalk.chemical(row["name"])
            if candidate.key is None:
                name_misses[candidate.reason or "unmapped"] += 1
            else:
                name_hits += 1
                if candidate.key in graph_keys:
                    graph_name_hits += 1
                    name_graph_keys.add(candidate.key)

    return {
        "by_full_inchikey_index_witness": _stratify(
            records, lambda row: witness_status[row["moldb_inchikey"].upper()], mapped, in_graph,
        ),
        "by_local_hmdb_full_inchikey_agreement": _stratify(
            records, lambda row: _hmdb_structure_status(row, crosswalk.chemistry.hmdb_structures), mapped, in_graph,
        ),
        "hmdb_vs_full_inchikey": dict(hmdb_vs_full),
        "exact_name_only_sensitivity": {
            "eligible_source_ids": eligible_names,
            "source_ids_with_unique_name_candidate": name_hits,
            "source_ids_with_graph_candidate": graph_name_hits,
            "distinct_candidate_graph_identity_keys": len(name_graph_keys),
            "unmapped_reasons": dict(sorted(name_misses.items())),
            "included_in_overlap": False,
            "scope": "Distinct source accessions unresolved because their full InChIKey is absent from the local index. The probe uses exact normalized name or alias alone and cannot corroborate the source structure.",
        },
    }


def _relation_count_metadata(records: dict, microbe_count: int) -> dict:
    counts = []
    for accession, row in records.items():
        count = row["microbe_relations"]
        if count:
            if not RELATION_COUNT.fullmatch(count):
                raise ValueError(f"MiMeDB {accession} has a non-integer microbe_relations field: {count!r}")
            counts.append(int(count))
    return {
        "source_column": "microbe_relations",
        "numeric_source_ids": len(counts),
        "zero_source_ids": counts.count(0),
        "positive_source_ids": sum(count > 0 for count in counts),
        "null_source_ids": len(records) - len(counts),
        "sum_reported_counts": sum(counts) if counts else None,
        "max_reported_count": max(counts, default=None),
        "source_ids_above_local_microbe_count": sum(count > microbe_count for count in counts),
        "pair_provenance": None,
    }


def _flags(records: dict, columns: list[str]) -> dict:
    flags = {}
    for column in ("detected", "quantified", "predicted", "expected"):
        if column in columns:
            values = Counter(row[column] for row in records.values())
            unknown = values.keys() - {"1", "0", ""}
            if unknown:
                raise ValueError(f"Unexpected MiMeDB {column} flag values: {sorted(unknown)}")
            flags[column] = {
                "true_source_ids": values["1"],
                "false_source_ids": values["0"],
                "null_source_ids": values[""],
            }
    return flags


def _text_cues(records: dict, column: str) -> dict:
    text = [row[column] for row in records.values() if row[column]]
    counts = {}
    for cue, pattern in TEXT_CUES.items():
        source_ids = 0
        tokens = set()
        for value in text:
            hits = pattern.findall(value)
            source_ids += bool(hits)
            tokens.update(hit.casefold() for hit in hits)
        counts[cue] = {"source_ids": source_ids, "distinct_tokens": len(tokens)}
    return counts


def _unavailable_relationship(reason: str) -> dict:
    return {
        "available": False,
        "source_pairs": None,
        "source_mapped_pairs": None,
        "overlap_pairs": None,
        "graph_only_pairs": None,
        "provenance": None,
        "reason": reason,
    }


def _class_keys(graph: Graph, crosswalk: Crosswalk, primary: str, entity_type: str) -> list[str | None]:
    return [crosswalk.graph_key(node, entity_type) for node in graph.nodes.values() if node.primary == primary]


def evaluate(graph: Graph, crosswalk: Crosswalk, root: Path = ROOT) -> dict:
    """Count entity intersections and the evidence present in these specific export files."""
    microbes, microbe_file = _load(root, MICROBES, "microbe_id", {"ncbi_tax_id"})
    metabolites, metabolite_file = _load(root, METABOLITES, "mime_id", {"hmdb_id", "moldb_inchikey", "microbe_relations"})

    taxon_matches = {}
    for accession, row in microbes.items():
        taxid = row["ncbi_tax_id"]
        identity = f"NCBITaxon:{taxid}" if TAXON_ID.fullmatch(taxid) else f"MiMeDB:{accession}"
        taxon_matches[accession] = identity, crosswalk.taxon(row["name"], taxid)
    chemical_matches = {}
    for accession, row in metabolites.items():
        inchikey = row["moldb_inchikey"].upper()
        identity = f"InChIKey:{inchikey}" if FULL_INCHIKEY.fullmatch(inchikey) else f"MiMeDB:{accession}"
        chemical_matches[accession] = identity, crosswalk.chemical(row["name"], hmdb=row["hmdb_id"], inchikey=inchikey)

    graph_taxa = _class_keys(graph, crosswalk, "Microbe", "taxon")
    graph_chemicals = _class_keys(graph, crosswalk, "Metabolite", "chemical")
    taxon, taxon_mapped, taxon_in_graph = _entity_overlap(graph_taxa, taxon_matches, microbe_file["csv_rows"])
    chemical, chemical_mapped, chemical_in_graph = _entity_overlap(graph_chemicals, chemical_matches, metabolite_file["csv_rows"])

    text_field_cues = {}
    for entity, file, records in (("microbe", microbe_file, microbes), ("metabolite", metabolite_file, metabolites)):
        for column in ("description", "comment"):
            if column in file["columns"]:
                text_field_cues[f"{entity}.{column}"] = _text_cues(records, column)

    return {
        "input_files": {"microbe": microbe_file, "metabolite": metabolite_file},
        "entity_counting": {
            "source_id": "Distinct MiMeDB accession per entity catalog.",
            "source_identity_key": {
                "microbe": "Exact NCBI Taxonomy ID or MiMeDB accession when unavailable.",
                "metabolite": "Full MolDB InChIKey or MiMeDB accession when unavailable.",
            },
            "source_resolution": "Accession-level resolution requires a mapping on that record. The identity-key tally admits a key when at least one accession resolves and the resolved graph-comparison keys agree.",
            "graph_denominator": "Nodes with Microbe or Metabolite as their primary class, and the distinct comparable identity keys of those nodes.",
        },
        "entities": {"microbe": taxon, "metabolite": chemical},
        "coverage_diagnostics": {
            "microbe": _microbe_diagnostics(microbes, taxon_mapped, taxon_in_graph),
            "metabolite": {
                **_metabolite_diagnostics(metabolites, chemical_mapped, chemical_in_graph),
                **_structure_diagnostics(
                    metabolites, chemical_matches, crosswalk, {key for key in graph_chemicals if key is not None},
                    chemical_mapped, chemical_in_graph,
                ),
            },
        },
        "embedded_metadata": {
            "microbe_relations": _relation_count_metadata(metabolites, len(microbes)),
            "metabolite_flags": _flags(metabolites, metabolite_file["columns"]),
            "text_field_cues": text_field_cues,
            "text_field_cue_scope": "Counts identify lexical tokens in catalog descriptions or comments. They do not establish study-specific endpoint relations, specimens, or measurements.",
        },
        "relationships": {
            "microbe_metabolite": _unavailable_relationship(
                "The two entity catalogs contain no pair table or endpoint cross-reference field. "
                "The microbe_relations field gives one integer per metabolite without microbe IDs, direction or pair-level evidence."
            ),
            "metabolite_host_target": _unavailable_relationship(
                "The two entity catalogs contain no host-target endpoints or joinable relationship records."
            ),
        },
        "biospecimen": {
            "available": False,
            "structured_columns": [],
            "specimen_records": None,
            "metabolite_biospecimen_pairs": None,
            "quantitative_measurement_records": None,
            "provenance": None,
            "reason": "The two catalogs contain no specimen identifier, specimen matrix field, measured value, unit, or study-linked biospecimen records. Detected and quantified are metabolite-level flags.",
        },
    }

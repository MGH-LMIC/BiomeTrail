"""Compare typed endpoint identities in the local gutMGene v2.0 tables and byok-v14."""
from __future__ import annotations

import csv
import hashlib
import io
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from scripts.preprint_v1.external_crosswalk import Crosswalk, Graph, Match, ROOT


SOURCE_DIR = Path("data/external/gutmgene")
TABLES = {
    "microbe_metabolite": ("Gut Microbe-Microbial metabolite.csv", "taxon"),
    "metabolite_host_target": ("Microbial metabolite-Host Gene.csv", "target"),
}
TAXON_FIELDS = ("Gut Microbiota", "Gut Microbiota NCBI ID")
CHEMICAL_FIELDS = ("Metabolite", "Metabolite ChEBI", "Metabolite HMDB", "Metabolite PubChem CID")
GENE_FIELDS = ("Gene", "Gene ID")
TARGET_CLASSES = frozenset({"Receptor", "Enzyme", "Transporter", "Cytokine"})
ENTITY_CLASSES = {"taxon": {"Microbe"}, "chemical": {"Metabolite"}, "target": TARGET_CLASSES}
COMPARABLE_PREFIXES = {
    "taxon": ("NCBITaxon:",),
    "chemical": ("CHEBI:", "HMDB:"),
    "target": ("HGNC:", "NCBIGene:"),
}

Signature = tuple[str, ...]
Pair = tuple[str, str]


@dataclass(frozen=True)
class SourceEntity:
    signature: Signature
    match: Match


@dataclass(frozen=True)
class SourceRow:
    partner: SourceEntity
    chemical: SourceEntity
    host: str
    mode: str
    alteration: str

    @property
    def signature(self) -> tuple[Signature, Signature]:
        return self.partner.signature, self.chemical.signature

    @property
    def keys(self) -> Pair | None:
        partner, chemical = self.partner.match.key, self.chemical.match.key
        if partner is not None and chemical is not None:
            return partner, chemical
        return None


@dataclass(frozen=True)
class ProjectedEdge:
    partner: str
    chemical: str
    keys: Pair | None
    comparable: bool
    lane: str
    predicate: str


def _counter(values: Iterable[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _read_rows(root: Path, filename: str, partner_kind: str, crosswalk: Crosswalk) -> tuple[list[SourceRow], dict]:
    relative = SOURCE_DIR / filename
    source_bytes = (root / relative).read_bytes()
    reader = csv.DictReader(io.StringIO(source_bytes.decode("utf-8-sig"), newline=""), strict=True)
    cols = reader.fieldnames or []
    is_taxon = partner_kind == "taxon"
    partner_fields = TAXON_FIELDS if is_taxon else (*GENE_FIELDS, "Alteration")
    required = {"human/mouse", "Associative mode", *CHEMICAL_FIELDS, *partner_fields}
    missing = required - set(cols)
    if missing or len(cols) != len(set(cols)):
        raise ValueError(f"{relative} has missing or duplicate CSV headers. Missing: {sorted(missing)}")

    records = []
    missing_ids = Counter()
    for row in reader:
        if None in row or None in row.values():
            raise ValueError(f"{relative} has the wrong field count at CSV line {reader.line_num}")
        values = {key: value.strip() for key, value in row.items()}
        host = values["human/mouse"].casefold() or "unspecified"
        chemical_signature = tuple(values[key] for key in CHEMICAL_FIELDS)
        chemical_name, chebi, hmdb, _ = chemical_signature
        chemical = SourceEntity(
            chemical_signature, crosswalk.chemical(chemical_name, chebi=chebi, hmdb=hmdb)
        )
        if is_taxon:
            taxon, identifier = (values[key] for key in TAXON_FIELDS)
            partner = SourceEntity((taxon, identifier), crosswalk.taxon(taxon, identifier))
        else:
            gene, identifier = (values[key] for key in GENE_FIELDS)
            partner = SourceEntity((gene, identifier, host), crosswalk.gene(gene, identifier, host))
        for field in (partner_fields[1], *CHEMICAL_FIELDS[1:]):
            missing_ids[field] += not values[field]
        records.append(SourceRow(partner, chemical, host, values["Associative mode"], values.get("Alteration", "")))

    return records, {
        "path": str(relative),
        "sha256": hashlib.sha256(source_bytes).hexdigest(),
        "csv_columns": cols,
        "input_rows": len(records),
        "rows_by_host": _counter(row.host for row in records),
        "missing_identifier_rows_by_column": dict(sorted(missing_ids.items())),
    }


def _is_comparable(kind: str, key: str) -> bool:
    return key.startswith(COMPARABLE_PREFIXES[kind])


def _project_graph(
    graph: Graph, graph_keys: dict[str, dict[str, str | None]]
) -> dict[str, list[ProjectedEdge]]:
    projected: dict[str, list[ProjectedEdge]] = {family: [] for family in TABLES}
    for edge in graph.edges:
        lane = edge.lane or f"{graph.nodes[edge.src].primary}->{graph.nodes[edge.dst].primary}"
        src_class, _, dst_class = lane.partition("->")
        if src_class == "Metabolite":
            chemical, partner, partner_class = edge.src, edge.dst, dst_class
        elif dst_class == "Metabolite":
            chemical, partner, partner_class = edge.dst, edge.src, src_class
        else:
            continue
        if partner_class == "Microbe":
            family, kind = "microbe_metabolite", "taxon"
        elif partner_class in TARGET_CLASSES:
            family, kind = "metabolite_host_target", "target"
        else:
            continue

        partner_key = graph_keys[kind].get(partner)
        chemical_key = graph_keys["chemical"].get(chemical)
        keys = None
        comparable = False
        if partner_key is not None and chemical_key is not None:
            keys = partner_key, chemical_key
            comparable = _is_comparable(kind, partner_key) and _is_comparable("chemical", chemical_key)
        projected[family].append(ProjectedEdge(partner, chemical, keys, comparable, lane, edge.kind))
    return projected


def _source_eligibility(rows: list[SourceRow], released: set[str]) -> tuple[list[SourceRow], dict[str, int]]:
    eligible = [row for row in rows if row.chemical.match.key in released]
    unknown = sum(row.chemical.match.key is None for row in rows)
    return eligible, {
        "in_released_metabolites_rows": len(eligible),
        "outside_released_metabolites_rows": len(rows) - len(eligible) - unknown,
        "unknown_released_metabolite_eligibility_rows": unknown,
    }


def _graph_pair_counts(edges: list[ProjectedEdge], source_pairs: set[Pair]) -> dict[str, int]:
    resolved = [edge for edge in edges if edge.keys is not None]
    normalized_pairs = {edge.keys for edge in resolved}
    comparable_edges = [edge for edge in resolved if edge.comparable]
    comparable_pairs = {edge.keys for edge in comparable_edges}
    raw_pairs = {(edge.partner, edge.chemical) for edge in edges}
    resolved_raw_pairs = {(edge.partner, edge.chemical) for edge in resolved}
    return {
        "graph_projected_edge_rows": len(edges),
        "graph_projected_canonical_pairs": len(raw_pairs),
        "graph_resolved_edge_rows": len(resolved),
        "graph_unresolved_edge_rows": len(edges) - len(resolved),
        "graph_unresolved_canonical_pairs": len(raw_pairs - resolved_raw_pairs),
        "graph_normalized_pairs": len(normalized_pairs),
        "graph_comparable_edge_rows": len(comparable_edges),
        "graph_comparable_pairs": len(comparable_pairs),
        "graph_normalized_pairs_outside_comparable_namespaces": len(normalized_pairs - comparable_pairs),
        "shared_pairs": len(comparable_pairs & source_pairs),
        "biometrail_only_pairs": len(comparable_pairs - source_pairs),
    }


def _graph_group_counts(edges: list[ProjectedEdge], attribute: str, source_pairs: set[Pair]) -> dict:
    groups = defaultdict(list)
    for edge in edges:
        groups[getattr(edge, attribute)].append(edge)
    return {group: _graph_pair_counts(values, source_pairs) for group, values in sorted(groups.items())}


def _source_pair_membership(source_pairs: set[Pair], graph_pairs: set[Pair]) -> dict[str, int]:
    partners = {partner for partner, _ in graph_pairs}
    chemicals = {chemical for _, chemical in graph_pairs}
    unmatched_by_presence = {
        (True, True): "shared_endpoints_only",
        (False, True): "partner_absent",
        (True, False): "chemical_absent",
        (False, False): "both_endpoints_absent",
    }
    counts = dict.fromkeys(unmatched_by_presence.values(), 0)
    counts["shared_pair"] = len(source_pairs & graph_pairs)
    for partner, chemical in source_pairs - graph_pairs:
        counts[unmatched_by_presence[partner in partners, chemical in chemicals]] += 1
    return counts


def _potential_hidden_matches(rows: list[SourceRow], graph_only: set[Pair], kind: str) -> int:
    """Count unresolved rows that could match at least one currently one-sided graph pair."""
    indexes = {}
    for mouse in (False, True):
        pairs = graph_only
        if mouse and kind == "target":
            pairs = {pair for pair in graph_only if not pair[0].startswith("HGNC:")}
        indexes[mouse] = ({partner for partner, _ in pairs}, {chemical for _, chemical in pairs})
    count = 0
    for row in rows:
        partner, chemical = row.partner.match.key, row.chemical.match.key
        if partner is not None and chemical is not None:
            continue
        partners, chemicals = indexes[row.host == "mouse"]
        if partners and (partner is None or partner in partners) and (chemical is None or chemical in chemicals):
            count += 1
    return count


def _relationship_counts(
    rows: list[SourceRow],
    edges: list[ProjectedEdge],
    partner_kind: str,
    eligibility: dict[str, int],
    unknown_eligibility: list[SourceRow],
) -> dict:
    unique = {row.signature for row in rows}
    resolved = [row for row in rows if row.keys is not None]
    resolved_unique = {row.signature for row in resolved}
    source_pairs = {keys for row in resolved if (keys := row.keys) is not None}
    comparable_pairs = {edge.keys for edge in edges if edge.comparable and edge.keys is not None}
    only = comparable_pairs - source_pairs
    partner_keys = {row.partner.match.key for row in rows}
    chemical_keys = {row.chemical.match.key for row in rows}
    hidden_count = _potential_hidden_matches([*rows, *unknown_eligibility], only, partner_kind)
    return {
        "source_scope": eligibility,
        "source_rows": len(rows),
        "source_unique_pairs": len(unique),
        "source_resolved_rows": len(resolved),
        "source_shared_rows": sum(row.keys in comparable_pairs for row in resolved),
        "source_unresolved_rows": len(rows) - len(resolved),
        "source_resolved_unique_pairs": len(resolved_unique),
        "source_unresolved_unique_pairs": len(unique - resolved_unique),
        "source_normalized_pairs": len(source_pairs),
        "source_normalized_pairs_by_graph_membership": _source_pair_membership(source_pairs, comparable_pairs),
        "source_resolved_unique_pair_rate": _rate(len(resolved_unique), len(unique)),
        "source_shared_normalized_pair_rate": _rate(len(comparable_pairs & source_pairs), len(source_pairs)),
        "source_only_pairs": len(source_pairs - comparable_pairs),
        "source_rows_by_host": _counter(row.host for row in rows),
        "source_rows_by_associative_mode": _counter(row.mode or "unspecified" for row in rows),
        "source_rows_by_alteration": _counter(row.alteration for row in rows if row.alteration),
        **_graph_pair_counts(edges, source_pairs),
        "biometrail_only_pairs_with_shared_endpoints": sum(
            partner in partner_keys and chemical in chemical_keys for partner, chemical in only
        ),
        "source_unresolved_rows_that_could_match_graph_only_pairs": hidden_count,
        "biometrail_only_pairs_lower_bound": max(0, len(only) - hidden_count),
        "biometrail_only_pairs_upper_bound": len(only),
        "graph_by_lane": _graph_group_counts(edges, "lane", source_pairs),
        "graph_by_predicate": _graph_group_counts(edges, "predicate", source_pairs),
    }


def _entity_counts(source: list[SourceEntity], graph: dict[str, str | None], kind: str) -> dict:
    unique = {entity.signature: entity.match for entity in source}
    resolved = [match for match in unique.values() if match.key is not None]
    graph_keys = {key for key in graph.values() if key is not None}
    comparable_keys = {key for key in graph_keys if _is_comparable(kind, key)}
    source_keys = {match.key for match in resolved}
    shared = comparable_keys & source_keys

    by_method = defaultdict(Counter)
    for match in unique.values():
        by_method[match.method]["source_unique_entities"] += 1
        by_method[match.method]["source_resolved_unique_entities"] += match.key is not None
        by_method[match.method]["source_shared_unique_entities"] += match.key in shared

    return {
        "source_endpoint_rows": len(source),
        "source_unique_entities": len(unique),
        "source_resolved_endpoint_rows": sum(entity.match.key is not None for entity in source),
        "source_resolved_unique_entities": len(resolved),
        "source_resolved_not_in_graph_unique_entities": sum(match.key not in comparable_keys for match in resolved),
        "source_unresolved_unique_entities": len(unique) - len(resolved),
        "source_normalized_entities": len(source_keys),
        "source_resolved_unique_entity_rate": _rate(len(resolved), len(unique)),
        "source_shared_normalized_entity_rate": _rate(len(shared), len(source_keys)),
        "source_by_mapping_method": {method: dict(counts) for method, counts in sorted(by_method.items())},
        "source_unresolved_unique_entities_by_reason": _counter(
            match.reason or "unspecified" for match in unique.values() if match.key is None
        ),
        "graph_candidate_nodes": len(graph),
        "graph_unmapped_nodes": sum(key is None for key in graph.values()),
        "graph_normalized_entities": len(graph_keys),
        "graph_comparable_entities": len(comparable_keys),
        "shared_entities": len(shared),
        "source_only_entities": len(source_keys - shared),
        "biometrail_only_entities": len(comparable_keys - shared),
    }


def _entities(rows: dict[str, list[SourceRow]], graph_keys: dict[str, dict[str, str | None]]) -> dict:
    microbe_metabolite = rows["microbe_metabolite"]
    metabolite_host_target = rows["metabolite_host_target"]
    endpoints = {
        "taxon": [row.partner for row in microbe_metabolite],
        "chemical": [row.chemical for row in (*microbe_metabolite, *metabolite_host_target)],
        "target": [row.partner for row in metabolite_host_target],
    }
    return {kind: _entity_counts(source, graph_keys[kind], kind) for kind, source in endpoints.items()}


def _host_sensitivity(rows: list[SourceRow], graph_targets: dict[str, str | None]) -> dict:
    by_host = defaultdict(list)
    for row in rows:
        by_host[row.host].append(row)
    return {
        "filter": "gutMGene human/mouse = human, with the same frozen BiomeTrail graph population",
        "by_host": {
            host: {
                "source_rows": len(group),
                "target_unresolved_rows_by_reason": _counter(
                    row.partner.match.reason or "unspecified" for row in group if row.partner.match.key is None
                ),
                "targets": _entity_counts([row.partner for row in group], graph_targets, "target"),
            }
            for host, group in sorted(by_host.items())
        },
    }


def evaluate(graph: Graph, crosswalk: Crosswalk, root: Path = ROOT) -> dict:
    """Return reproducible set counts without modifying either input or the frozen graph."""
    source, sources = {}, {}
    for family, (filename, partner_kind) in TABLES.items():
        source[family], sources[family] = _read_rows(root, filename, partner_kind, crosswalk)

    graph_keys = {
        kind: {
            canonical: crosswalk.graph_key(node, kind)
            for canonical, node in graph.nodes.items() if classes & node.roles
        }
        for kind, classes in ENTITY_CLASSES.items()
    }
    released_nodes = {canonical for canonical, node in graph.nodes.items() if node.primary == "Metabolite"}
    released_chemicals = {
        key for canonical in released_nodes if (key := graph_keys["chemical"].get(canonical)) is not None
    }
    projected = _project_graph(graph, graph_keys)
    restricted_graph = {
        family: [edge for edge in edges if edge.chemical in released_nodes] for family, edges in projected.items()
    }
    restricted_nodes = {
        "taxon": {edge.partner for edge in restricted_graph["microbe_metabolite"]},
        "chemical": released_nodes,
        "target": {edge.partner for edge in restricted_graph["metabolite_host_target"]},
    }
    restricted_entity_keys = {
        kind: {canonical: graph_keys[kind].get(canonical) for canonical in canonical_keys}
        for kind, canonical_keys in restricted_nodes.items()
    }

    relationships: dict[str, dict] = {family: {} for family in TABLES}
    entities = {}
    for host_filter in ("overall", "human"):
        full_rows, restricted_rows = {}, {}
        for family, (_, partner_kind) in TABLES.items():
            all_rows = source[family]
            rows = all_rows if host_filter == "overall" else [row for row in all_rows if row.host == "human"]
            eligible, eligibility = _source_eligibility(rows, released_chemicals)
            unknown = [row for row in rows if row.chemical.match.key is None]
            full_rows[family], restricted_rows[family] = rows, eligible
            relationships[family][host_filter] = {
                "full": _relationship_counts(rows, projected[family], partner_kind, eligibility, []),
                "released_metabolites": _relationship_counts(
                    eligible, restricted_graph[family], partner_kind, eligibility, unknown
                ),
            }
        entities[host_filter] = {
            "full": _entities(full_rows, graph_keys),
            "released_metabolites": _entities(restricted_rows, restricted_entity_keys),
        }

    return {
        "sources": sources,
        "released_metabolite_scope": {
            "graph_primary_metabolite_nodes": len(released_nodes),
            "graph_normalized_chemical_keys": len(released_chemicals),
        },
        "entities": entities,
        "relationships": relationships,
        "host_gene_human_sensitivity": _host_sensitivity(source["metabolite_host_target"], graph_keys["target"]),
        "limitations": [
            "Exact source endpoint signatures use trimmed names and supplied IDs. Gene signatures preserve host identity. "
            "Normalized identities collapse aliases and duplicate evidence rows. A syntactically accepted identity may be absent from the graph.",
            "Pairs are ordered internally by endpoint type and compared irrespective of source direction, predicate, polarity, condition, and PMID. "
            "Graph lane and predicate counts retain their labels. Pair totals across lanes or predicates can overlap.",
            "The full graph entity census uses declared roles. Released-metabolite entity eligibility includes the primary Metabolite nodes "
            "and eligible taxon or target endpoints incident to those nodes in the projected graph.",
            "GutMGene rows enter the released-metabolite scope when their resolved chemical key occurs among primary Metabolite graph nodes. "
            "Rows with unresolved chemical identities have unknown eligibility.",
            "The human sensitivity uses gutMGene's row-level host labels and the same frozen graph as the overall comparison. "
            "EC terms describe enzyme activities and enter the graph-wide normalization census. Gene-comparable counts require a gene identity key.",
            "BiomeTrail-only counts compare resolved keys in comparable namespaces. Bounds allow up to one hidden match per unresolved source row "
            "consistent with available endpoint keys and source host, including rows of unknown released-metabolite eligibility. "
            "The bounds are conditional on the supplied snapshots and identity policy.",
        ],
    }

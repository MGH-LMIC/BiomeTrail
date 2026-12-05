"""Compare the local MINERVA v1 association export with frozen graph topology."""

from __future__ import annotations

import csv
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from scripts.preprint_v1.external_crosswalk import Crosswalk, Graph, Match, normalize_taxid, sha256
BROAD_DESCENDANT_THRESHOLD = 100  # Frozen ontology crosswalk setting


TARGET_ROLES = frozenset({"Receptor", "Enzyme", "Transporter", "Cytokine", "Pathway"})
ASSOCIATION_KINDS = frozenset({
    "ASSOCIATED_WITH", "NEGATIVELY_ASSOCIATED_WITH", "POSITIVELY_ASSOCIATED_WITH",
})
OUTCOME_DUMPS = {"MONDO": "mondo.obo", "DOID": "doid.obo", "HP": "hp.obo"}
BROAD_SUBSETS = frozenset({"disease_grouping", "metaclass", "merged_class", "not_a_disease"})
EXACT_SYNONYM = re.compile(r'^"((?:[^"\\]|\\.)*)" EXACT\b')
MAPPING_PROPERTY = re.compile(
    r'^(?:skos:)?(exactMatch|broadMatch|narrowMatch|relatedMatch|closeMatch) "?([^"}\s]+)'
)
MONDO_NON_EQUIVALENT = frozenset({
    "MONDO:relatedTo", "MONDO:broadMatch", "MONDO:narrowMatch",
    "MONDO:subClassOf", "MONDO:superClassOf",
})
PARTITIONS = ("full", "two_hop_partial", "direct_association_only", "gap")
TAXON_PARTITIONS = (*PARTITIONS, "no_source_associations")
GAP_REASONS = (
    "taxon_unresolved", "exact_taxon_absent_from_release", "release_taxon_without_two_hop_prefix",
)


@dataclass(frozen=True)
class SourceEntity:
    cui: str
    name: str
    official_name: str
    tax_id: str = ""


@dataclass(frozen=True)
class MinervaSource:
    microbes: dict[str, SourceEntity]
    diseases: dict[str, SourceEntity]
    pairs: set[tuple[str, str]]
    columns: dict[str, list[str]]
    zero_strength_rows: dict[str, int]


@contextmanager
def _csv_rows(path: Path, required: set[str]):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        columns = reader.fieldnames or []
        if len(columns) != len(set(columns)) or not required <= set(columns):
            raise ValueError(f"Unexpected MINERVA columns in {path.name}: {columns}")
        yield columns, reader


def _entities(path: Path) -> tuple[dict[str, SourceEntity], list[str]]:
    entities = {}
    cuis = set()
    with _csv_rows(path, {"id", "cui", "name", "official_name"}) as (columns, rows):
        for row in rows:
            row_id, cui = row["id"].strip(), row["cui"].strip().upper()
            if not row_id or row_id in entities:
                raise ValueError(f"Missing or duplicate MINERVA node ID in {path.name}: {row_id!r}")
            if cui and cui in cuis:
                raise ValueError(f"Duplicate MINERVA CUI in {path.name}: {cui}")
            cuis.add(cui)
            entities[row_id] = SourceEntity(cui, row["name"], row["official_name"], row.get("tax_id", "").strip())
    return entities, columns


def read_minerva(directory: Path) -> MinervaSource:
    microbes, microbe_columns = _entities(directory / "microbes.csv")
    diseases, disease_columns = _entities(directory / "diseases.csv")
    score_fields = ("strength_raw", "strength_IF")
    zero_strength = dict.fromkeys(score_fields, 0)
    pairs, ids = set(), set()
    with _csv_rows(directory / "strengths.csv", {"id", "id_microbe", "id_disease", *score_fields}) as (
        strength_columns, rows,
    ):
        for row in rows:
            row_id = row["id"].strip()
            pair = row["id_microbe"].strip(), row["id_disease"].strip()
            if not row_id or row_id in ids:
                raise ValueError(f"Missing or duplicate MINERVA association ID: {row_id!r}")
            if pair in pairs:
                raise ValueError(f"Found duplicate MINERVA association pair: {pair}")
            if pair[0] not in microbes or pair[1] not in diseases:
                raise ValueError(f"Association {row_id} points to a missing MINERVA endpoint: {pair}")
            for name in score_fields:
                score = float(row[name])
                if not math.isfinite(score):
                    raise ValueError(f"Non-finite {name} on MINERVA association {row_id}")
                zero_strength[name] += score == 0
            pairs.add(pair)
            ids.add(row_id)
    columns = {"microbes": microbe_columns, "diseases": disease_columns, "strengths": strength_columns}
    return MinervaSource(microbes, diseases, pairs, columns, zero_strength)


def _name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _identifier(value: str) -> str | None:
    value = value.strip().upper()
    if re.fullmatch(r"C\d{7}", value):
        return f"UMLS:{value}"
    prefix, _, local = value.partition(":")
    if prefix in {"UMLS", "UMLS_CUI"} and re.fullmatch(r"C\d{7}", local):
        return f"UMLS:{local}"
    if prefix == "MESH" and re.fullmatch(r"[CD]\d+", local):
        return value
    if prefix in OUTCOME_DUMPS and local.isdecimal():
        return value
    return None


@dataclass
class _OutcomeTerm:
    curie: str = ""
    names: set[str] = field(default_factory=set)
    aliases: set[str] = field(default_factory=set)
    parents: set[str] = field(default_factory=set)
    subsets: set[str] = field(default_factory=set)
    exact: set[str] = field(default_factory=set)
    non_equivalent: set[str] = field(default_factory=set)
    unqualified: set[str] = field(default_factory=set)
    obsolete: bool = False


def _term_reference(term: _OutcomeTerm, tag: str, value: str) -> None:
    if tag == "property_value":
        mapping = MAPPING_PROPERTY.match(value)
        if not mapping:
            return
        relation, raw_id = mapping.groups()
        target = term.exact if relation == "exactMatch" else term.non_equivalent
    else:
        raw_id, _, qualifier = value.partition(" ")
        if tag == "equivalent_to" or 'source="MONDO:equivalentTo"' in qualifier:
            target = term.exact
        elif any(f'source="{relation}"' in qualifier for relation in MONDO_NON_EQUIVALENT):
            target = term.non_equivalent
        else:
            target = term.unqualified
    identifier = _identifier(raw_id)
    if identifier:
        target.add(identifier)


def _obo_terms(path: Path, namespace: str):
    term = None
    prefix = f"{namespace}:"
    with path.open(encoding="utf-8") as source:
        for raw in source:
            line = raw.strip()
            if line.startswith("[") and line.endswith("]"):
                if term and term.curie.startswith(prefix) and not term.obsolete:
                    yield term
                term = _OutcomeTerm() if line == "[Term]" else None
            if term is None:
                continue
            tag, _, value = line.partition(": ")
            if tag == "id":
                term.curie = value
            elif tag == "name":
                term.names.add(_name(value))
            elif tag == "synonym":
                if match := EXACT_SYNONYM.match(value):
                    term.names.add(_name(match[1].replace(r'\"', '"')))
            elif tag == "alt_id":
                term.aliases.add(value.split()[0])
            elif tag == "is_a":
                term.parents.add(value.split()[0])
            elif tag == "subset":
                term.subsets.add(value.split()[0])
            elif tag == "is_obsolete":
                term.obsolete = value.split()[0] == "true"
            elif tag in {"xref", "property_value", "equivalent_to"}:
                _term_reference(term, tag, value)
    if term and term.curie.startswith(prefix) and not term.obsolete:
        yield term


def _equivalent_doid(terms: dict[str, _OutcomeTerm]) -> dict[str, str]:
    """Group one-to-one MONDO/DOID exact mappings, including an unambiguous MeSH bridge."""
    links, mesh = defaultdict(set), defaultdict(set)
    for curie, term in terms.items():
        if not curie.startswith(("MONDO:", "DOID:")):
            continue
        opposite = "DOID:" if curie.startswith("MONDO:") else "MONDO:"
        for xref in term.exact - term.non_equivalent:
            if xref.startswith(opposite) and xref in terms and curie not in terms[xref].non_equivalent:
                links[curie].add(xref)
                links[xref].add(curie)
            elif xref.startswith("MESH:"):
                mesh[xref].add(curie)

    mesh_links = defaultdict(set)
    for terms_by_mesh_id in mesh.values():
        if len(terms_by_mesh_id) != 2:
            continue
        left, right = sorted(terms_by_mesh_id)
        if (left.startswith("DOID:") and right.startswith("MONDO:")
                and left not in links and right not in links
                and right not in terms[left].non_equivalent and left not in terms[right].non_equivalent):
            # Accumulate independently so multiple eligible MeSH bridges stay ambiguous.
            mesh_links[left].add(right)
            mesh_links[right].add(left)

    links.update(mesh_links)
    return {
        curie: other for curie, targets in links.items()
        if curie.startswith("DOID:") and len(targets) == 1
        for other in targets if len(links[other]) == 1
    }


class OutcomeCrosswalk:
    def __init__(self, dumps: Path):
        terms = {
            term.curie: term
            for namespace, filename in OUTCOME_DUMPS.items()
            for term in _obo_terms(dumps / filename, namespace)
        }
        equivalent_doid = _equivalent_doid(terms)
        curie_claims = defaultdict(set)
        self.names = defaultdict(set)
        self.exact = defaultdict(set)
        self.non_equivalent = defaultdict(set)
        self.unqualified = defaultdict(set)
        children = defaultdict(set)
        for curie, term in terms.items():
            for parent in term.parents:
                children[parent].add(curie)

        def broad(curie: str) -> bool:
            if terms[curie].subsets & BROAD_SUBSETS:
                return True
            seen, stack = {curie}, [curie]
            while stack:
                added = children.get(stack.pop(), set()) - seen
                seen.update(added)
                if len(seen) - 1 > BROAD_DESCENDANT_THRESHOLD:
                    return True
                stack.extend(added)
            return False

        self.broad_keys = set()
        for curie, term in terms.items():
            key = equivalent_doid.get(curie, curie)
            for alias in {curie, *term.aliases}:
                curie_claims[alias].add(key)
            for name in term.names:
                if name:
                    self.names[name].add(key)
            for references, index in (
                (term.exact, self.exact),
                (term.non_equivalent, self.non_equivalent),
                (term.unqualified, self.unqualified),
            ):
                for external in references:
                    index[external].add(key)
            if broad(curie):
                self.broad_keys.add(key)
        # An obsolete ID can be split between active terms (e.g. DOID:0111612).
        self.ambiguous_curies = {curie for curie, keys in curie_claims.items() if len(keys) > 1}
        self.curie_keys = {
            curie: next(iter(keys)) for curie, keys in curie_claims.items() if len(keys) == 1
        }

    def resolve(self, identifier: str, name: str, official_name: str = "") -> Match:
        identifier = _identifier(identifier)
        if identifier in self.ambiguous_curies:
            return Match(None, "unmapped", "ambiguous_identifier")
        direct = self.curie_keys.get(identifier)
        if direct:
            return self._candidate(direct, "outcome_curie")
        exact = self.exact.get(identifier, set())
        non_equivalent = self.non_equivalent.get(identifier, set())
        if len(exact) > 1:
            return Match(None, "unmapped", "ambiguous_identifier")
        if non_equivalent and (not exact or exact & non_equivalent):
            return Match(None, "unmapped", "non_equivalent_xref")
        if exact:
            method = "mesh_exact_xref" if identifier.startswith("MESH:") else "umls_exact_xref"
            return self._candidate(next(iter(exact)), method)

        candidates = self.names.get(_name(name), set()) | self.names.get(_name(official_name), set())
        if len(candidates) > 1:
            return Match(None, "unmapped", "ambiguous_exact_name")
        if candidates:
            return self._candidate(next(iter(candidates)), "outcome_exact_name")
        reason = "unqualified_xref" if identifier in self.unqualified else "no_exact_outcome_candidate"
        return Match(None, "unmapped", reason)

    def _candidate(self, key: str, method: str) -> Match:
        if key in self.broad_keys:
            return Match(None, "unmapped", "broad_outcome")
        return Match(key, method)


def _resolve_taxon(row: SourceEntity, crosswalk: Crosswalk) -> Match:
    if row.tax_id:
        return crosswalk.taxon(row.name, row.tax_id)
    names = dict.fromkeys(_name(label).removesuffix(" (organism)") for label in (row.name, row.official_name))
    matches = [crosswalk.taxon(name) for name in names if name]
    resolved = {match.key for match in matches if match.key}
    if len(resolved) > 1 or any("ambiguous" in (match.reason or "") for match in matches):
        return Match(None, "unmapped", "ambiguous_exact_taxon_name")
    if resolved:
        return next(match for match in matches if match.key)
    reason = next((match.reason for match in matches if match.reason), "no_exact_taxon_candidate")
    return Match(None, "unmapped", reason)


@dataclass
class _TaxonRoute:
    metabolites: set[str] = field(default_factory=set)
    target_roles: set[str] = field(default_factory=set)
    outcomes: set[str] = field(default_factory=set)
    direct: set[str] = field(default_factory=set)
    outcomes_with_extra_hop: set[str] = field(default_factory=set)
    extra_hop_outcomes_by_role: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))


class DirectedRoutes:
    """Use stored source, destination and lane on every edge and preserve canonical joins."""

    def __init__(self, graph: Graph):
        self.metabolites = defaultdict(set)
        self.metabolite_targets = defaultdict(set)
        self.target_outcomes = defaultdict(set)
        self.direct_outcomes = defaultdict(set)
        self.target_steps = defaultdict(set)
        self.lane_edges = Counter()
        self._routes = {}
        for edge in graph.edges:
            src_role, _, dst_role = (edge.lane or "").partition("->")
            src, dst = graph.nodes[edge.src], graph.nodes[edge.dst]
            if src_role not in src.roles or dst_role not in dst.roles or edge.src == edge.dst:
                continue
            if src_role == src.primary == "Microbe":
                if dst_role == dst.primary == "Metabolite":
                    self.metabolites[edge.src].add(edge.dst)
                elif dst_role == dst.primary == "Outcome" and edge.kind in ASSOCIATION_KINDS:
                    self.direct_outcomes[edge.src].add(edge.dst)
                else:
                    continue
            elif src_role == src.primary == "Metabolite" and dst_role in TARGET_ROLES:
                self.metabolite_targets[edge.src].add((edge.dst, dst_role))
            elif src_role in TARGET_ROLES and dst_role == dst.primary == "Outcome":
                self.target_outcomes[edge.src, src_role].add(edge.dst)
            elif src_role in TARGET_ROLES and dst_role in TARGET_ROLES:
                self.target_steps[edge.src, src_role].add((edge.dst, dst_role))
            else:
                continue
            self.lane_edges[edge.lane] += 1

    def route(self, microbe: str) -> _TaxonRoute:
        if microbe not in self._routes:
            metabolites = self.metabolites.get(microbe, set())
            route = _TaxonRoute(metabolites=metabolites, direct=self.direct_outcomes.get(microbe, set()))
            for metabolite in metabolites:
                for target in self.metabolite_targets.get(metabolite, ()):
                    route.target_roles.add(target[1])
                    route.outcomes.update(self.target_outcomes.get(target, ()))
                    for intermediate in self.target_steps.get(target, ()):
                        found = self.target_outcomes.get(intermediate, ())
                        route.outcomes_with_extra_hop.update(found)
                        if found:
                            route.extra_hop_outcomes_by_role[intermediate[1]].update(found)
            route.outcomes_with_extra_hop.update(route.outcomes)
            self._routes[microbe] = route
        return self._routes[microbe]


def _summarize_association_frame(counts: Counter) -> dict:
    denominator = counts["denominator"]
    partition = {category: counts[category] for category in PARTITIONS}
    return {
        "denominator": denominator,
        "partition": partition,
        "partition_fraction": {category: _fraction(count, denominator) for category, count in partition.items()},
        "outgoing_metabolite": counts["outgoing_metabolite"],
        "two_hop_prefix": counts["two_hop_prefix"],
        "direct_association_independent_of_partition": counts["direct_association"],
        "full_with_one_extra_target_hop": counts["full_with_extra_hop"],
    }


def _fraction(n: int, denominator: int) -> float | None:
    return n / denominator if denominator else None


def _taxon_association_summary(ids: set[str], best: dict[str, int], extra: set[str]) -> dict:
    counts = Counter(TAXON_PARTITIONS[best.get(identifier, len(PARTITIONS))] for identifier in ids)
    partition = {category: counts[category] for category in TAXON_PARTITIONS}
    return {
        "denominator": len(ids),
        "partition": partition,
        "partition_fraction": {category: _fraction(count, len(ids)) for category, count in partition.items()},
        "full_with_one_extra_target_hop": len(ids & extra),
    }


def _taxon_association_frames(all_source_taxa, best, extra, taxon_keys, taxon_nodes) -> dict:
    frames = {}
    for scope, ids in (("all", all_source_taxa), ("participating", set(best))):
        matched = {identifier for identifier in ids if taxon_keys.get(identifier) in taxon_nodes}
        frames[f"{scope}_source_taxa"] = {
            "all": _taxon_association_summary(ids, best, extra),
            "release_mapped": _taxon_association_summary(matched, best, extra),
        }
        projected_ids, projected_best, projected_extra = set(), {}, set()
        for identifier in ids:
            key = taxon_keys.get(identifier)
            if not key:
                continue
            projected_ids.add(key)
            if identifier in best:
                projected_best[key] = min(best[identifier], projected_best.get(key, len(PARTITIONS)))
            if identifier in extra:
                projected_extra.add(key)
        frames[f"{scope}_exact_ncbitaxon"] = {
            "all": _taxon_association_summary(projected_ids, projected_best, projected_extra),
            "release_mapped": _taxon_association_summary(
                projected_ids & taxon_nodes.keys(), projected_best, projected_extra,
            ),
        }
    return frames


def score_associations(
    pairs, taxon_keys, outcome_keys, taxon_nodes, outcome_nodes, routes: DirectedRoutes, *, all_source_taxa=None,
) -> dict:
    frame_counts = {
        name: Counter() for name in (
            "all_associations", "mapped_taxon", "both_endpoints_mapped", "distinct_mapped_identity_pairs",
        )
    }
    gaps, funnel, alignment, target_roles = Counter(), Counter(), Counter(), Counter()
    extra_hop_roles, identity_pairs = Counter(), set()
    best_by_taxon, taxa_complete_with_extra_hop = {}, set()
    for microbe, disease in pairs:
        taxon_key, disease_key = taxon_keys.get(microbe), outcome_keys.get(disease)
        release_taxa, release_outcomes = taxon_nodes.get(taxon_key, set()), outcome_nodes.get(disease_key, set())
        matched_taxon, matched_outcome = bool(release_taxa), bool(release_outcomes)
        per_taxon = [routes.route(node) for node in release_taxa]
        has_metabolite = any(route.metabolites for route in per_taxon)
        prefix_roles = set().union(*(route.target_roles for route in per_taxon))
        has_prefix = bool(prefix_roles)
        reaches_outcome = any(route.outcomes for route in per_taxon)
        full = any(route.outcomes & release_outcomes for route in per_taxon)
        full_extra = any(route.outcomes_with_extra_hop & release_outcomes for route in per_taxon)
        direct = any(route.direct & release_outcomes for route in per_taxon)
        both_mapped = matched_taxon and matched_outcome
        identity_pair = taxon_key, disease_key
        include_projected = both_mapped and identity_pair not in identity_pairs
        if include_projected:
            identity_pairs.add(identity_pair)

        if full:
            category = "full"
        elif has_prefix:
            category = "two_hop_partial"
        elif direct:
            category = "direct_association_only"
        else:
            category = "gap"
            if not taxon_key:
                gaps["taxon_unresolved"] += 1
            elif not matched_taxon:
                gaps["exact_taxon_absent_from_release"] += 1
            else:
                gaps["release_taxon_without_two_hop_prefix"] += 1
        rank = PARTITIONS.index(category)
        best_by_taxon[microbe] = min(rank, best_by_taxon.get(microbe, len(PARTITIONS)))
        if full_extra:
            taxa_complete_with_extra_hop.add(microbe)

        for frame, applies in (
            ("all_associations", True),
            ("mapped_taxon", matched_taxon),
            ("both_endpoints_mapped", both_mapped),
            ("distinct_mapped_identity_pairs", include_projected),
        ):
            if applies:
                counts = frame_counts[frame]
                counts["denominator"] += 1
                counts[category] += 1
                counts["outgoing_metabolite"] += has_metabolite
                counts["two_hop_prefix"] += has_prefix
                counts["direct_association"] += direct
                counts["full_with_extra_hop"] += full_extra

        target_roles.update(prefix_roles)
        if full_extra and not full:
            extra_hop_roles.update({
                role for route in per_taxon for role, reachable in route.extra_hop_outcomes_by_role.items()
                if reachable & release_outcomes
            })
        alignment[matched_taxon, matched_outcome] += 1
        if not taxon_key:
            funnel["no_exact_taxon_candidate"] += 1
        elif not matched_taxon:
            funnel["exact_taxon_absent_from_release"] += 1
        elif not has_metabolite:
            funnel["release_taxon_without_outgoing_metabolite"] += 1
        elif not has_prefix:
            funnel["outgoing_metabolite_without_target_prefix"] += 1
        elif not disease_key:
            funnel["target_prefix_but_outcome_unresolved"] += 1
        elif not matched_outcome:
            funnel["target_prefix_but_exact_outcome_absent_from_release"] += 1
        elif full:
            funnel["full"] += 1
        elif not reaches_outcome:
            funnel["target_prefix_without_outgoing_outcome"] += 1
        else:
            funnel["target_prefix_reaches_other_outcomes"] += 1

    return {
        **{frame: _summarize_association_frame(counts) for frame, counts in frame_counts.items()},
        "taxa_against_own_associated_outcomes": _taxon_association_frames(
            set(best_by_taxon) if all_source_taxa is None else set(all_source_taxa),
            best_by_taxon, taxa_complete_with_extra_hop, taxon_keys, taxon_nodes,
        ),
        "diagnostics": {
            "gap_reasons": {reason: gaps[reason] for reason in GAP_REASONS},
            "first_unmet_stage_or_full": dict(sorted(funnel.items())),
            "endpoint_mapping": {
                "both": alignment[True, True],
                "taxon_only": alignment[True, False],
                "outcome_only": alignment[False, True],
                "neither": alignment[False, False],
            },
            "two_hop_prefix_by_target_role": {role: target_roles[role] for role in sorted(TARGET_ROLES)},
            "additional_full_with_extra_hop_by_intermediate_role": {
                role: extra_hop_roles[role] for role in sorted(TARGET_ROLES)
            },
            "source_pairs_repeated_after_identity_projection": alignment[True, True] - len(identity_pairs),
        },
    }


def _coverage(ids, matches, release) -> dict:
    candidates, matched, unresolved = Counter(), Counter(), Counter()
    matched_keys = set()
    for identifier in ids:
        match = matches[identifier]
        if match.key:
            candidates[match.method] += 1
            if match.key in release:
                matched_keys.add(match.key)
                matched[match.method] += 1
        else:
            unresolved[match.reason] += 1
    denominator = len(ids)
    return {
        "denominator": denominator,
        "exact_candidates": sum(candidates.values()),
        "exact_candidates_by_method": dict(sorted(candidates.items())),
        "release_matched": sum(matched.values()),
        "release_fraction": _fraction(sum(matched.values()), denominator),
        "release_matched_by_method": dict(sorted(matched.items())),
        "distinct_matched_release_concepts": len(matched_keys),
        "exact_candidate_absent_from_release": sum(candidates.values()) - sum(matched.values()),
        "unresolved_by_reason": dict(sorted(unresolved.items())),
    }


def _name_fallback_xref_counts(ids, diseases, matches, outcomes: OutcomeCrosswalk, release) -> dict:
    name_matches = disjoint = disjoint_present = 0
    for identifier in ids:
        match = matches[identifier]
        if match.method != "outcome_exact_name" or match.key not in release:
            continue
        name_matches += 1
        cui = _identifier(diseases[identifier].cui)
        unqualified = outcomes.unqualified.get(cui)
        if unqualified and match.key not in unqualified:
            disjoint += 1
            disjoint_present += any(key in release for key in unqualified)
    return {
        "release_name_fallback_matches": name_matches,
        "with_disjoint_unqualified_xrefs": disjoint,
        "with_disjoint_unqualified_xrefs_also_in_release": disjoint_present,
    }


def _taxon_coverage(ids, matches, release, routes: DirectedRoutes) -> dict:
    coverage = _coverage(ids, matches, release)
    counts, target_roles = Counter(), Counter()
    for identifier in ids:
        per_taxon = [routes.route(node) for node in release.get(matches[identifier].key, ())]
        counts["outgoing_metabolite"] += any(route.metabolites for route in per_taxon)
        roles = set().union(*(route.target_roles for route in per_taxon))
        counts["two_hop_prefix"] += bool(roles)
        counts["reaches_any_outcome"] += any(route.outcomes for route in per_taxon)
        target_roles.update(roles)
    return {
        **coverage,
        **counts,
        "two_hop_prefix_fraction_all": _fraction(counts["two_hop_prefix"], len(ids)),
        "two_hop_prefix_fraction_mapped": _fraction(counts["two_hop_prefix"], coverage["release_matched"]),
        "two_hop_prefix_by_target_role": {role: target_roles[role] for role in sorted(TARGET_ROLES)},
    }


def _provenance(path: Path, root: Path) -> dict:
    return {"path": path.relative_to(root).as_posix(), "sha256": sha256(path)}


def evaluate(graph: Graph, crosswalk: Crosswalk, root: Path) -> dict:
    """Build an aggregate-only comparison receipt from local inputs."""
    directory = root / "artifacts/minerva"
    grounding = root / "artifacts/grounding"
    dumps = grounding / "dumps"
    source = read_minerva(directory)
    old_prototype = directory / "crosswalk_poc.json"
    umls_crosswalk = grounding / "umls_crosswalk.json"
    outcomes = OutcomeCrosswalk(dumps)
    taxa_matches = {key: _resolve_taxon(row, crosswalk) for key, row in source.microbes.items()}
    outcome_matches = {
        key: outcomes.resolve(row.cui, row.name, row.official_name) for key, row in source.diseases.items()
    }

    taxon_nodes, outcome_nodes = defaultdict(set), defaultdict(set)
    for node in graph.nodes.values():
        if node.primary == "Microbe":
            if key := crosswalk.graph_key(node, "taxon"):
                taxon_nodes[key].add(node.canonical)
        elif node.primary == "Outcome":
            if key := outcomes.curie_keys.get(_identifier(node.curie or "")):
                outcome_nodes[key].add(node.canonical)

    routes = DirectedRoutes(graph)
    edge_microbes = Counter(microbe for microbe, _ in source.pairs)
    edge_diseases = Counter(disease for _, disease in source.pairs)
    comparisons = score_associations(
        source.pairs,
        {source_id: match.key for source_id, match in taxa_matches.items() if match.key},
        {source_id: match.key for source_id, match in outcome_matches.items() if match.key},
        taxon_nodes,
        outcome_nodes,
        routes,
        all_source_taxa=source.microbes,
    )
    taxon_associations = comparisons.pop("taxa_against_own_associated_outcomes")
    return {
        "source_frame": {
            "name": "MINERVA local v1 CSV export",
            "inputs": {
                name: _provenance(directory / f"{name}.csv", root) for name in source.columns
            },
            "columns": source.columns,
            "microbe_rows": len(source.microbes),
            "disease_rows": len(source.diseases),
            "distinct_association_pairs": len(source.pairs),
            "participating_microbes": len(edge_microbes),
            "participating_diseases": len(edge_diseases),
            "duplicate_source_ids_or_pairs": 0,
            "duplicate_nonempty_source_cuis": 0,
            "association_rows_with_zero_strength": source.zero_strength_rows,
            "microbe_tax_id_column_present": "tax_id" in source.columns["microbes"],
            "microbe_rows_with_valid_tax_id": sum(bool(normalize_taxid(row.tax_id)) for row in source.microbes.values()),
            "microbe_rows_with_valid_umls_cui": sum(bool(re.fullmatch(r"C\d{7}", row.cui)) for row in source.microbes.values()),
            "disease_rows_with_valid_umls_cui": sum(bool(re.fullmatch(r"C\d{7}", row.cui)) for row in source.diseases.values()),
            "association_frame": "One row per distinct source microbe ID and disease ID, across all strength values.",
        },
        "historical_prototype": {
            "input": _provenance(old_prototype, root),
            "reported": json.loads(old_prototype.read_text(encoding="utf-8")),
            "frame": "Historical ontology mirror name-grounding coverage, including all and participating "
                     "MINERVA nodes and top-N slices. It is a separate observation from frozen release overlap.",
        },
        "taxa": {
            "all_source_microbes": _taxon_coverage(source.microbes, taxa_matches, taxon_nodes, routes),
            "participating_microbes": _taxon_coverage(edge_microbes, taxa_matches, taxon_nodes, routes),
            "against_own_associated_outcomes": taxon_associations,
            "own_associated_outcomes_frame": "Each source taxon takes its highest supported category over "
                "its own MINERVA association pairs. The exact NCBITaxon frames count each resolved identifier "
                "once and combine associated outcomes from all source labels resolving to that identifier.",
        },
        "diseases": {
            "all_source_diseases": _coverage(source.diseases, outcome_matches, outcome_nodes),
            "participating_diseases": _coverage(edge_diseases, outcome_matches, outcome_nodes),
            "name_fallback_unqualified_xref_diagnostic": {
                frame: _name_fallback_xref_counts(ids, source.diseases, outcome_matches, outcomes, outcome_nodes)
                for frame, ids in (
                    ("all_source_diseases", source.diseases),
                    ("participating_diseases", edge_diseases),
                )
            },
            "outcome_dumps": {key: _provenance(dumps / name, root) for key, name in OUTCOME_DUMPS.items()},
            "legacy_umls_crosswalk": {
                **_provenance(umls_crosswalk, root),
                "recorded_stats": json.loads(umls_crosswalk.read_text(encoding="utf-8"))["stats"],
                "role": "The legacy file records unqualified links alongside exact links. The mapping uses "
                        "the local OBO relationship assertions to recover their scope.",
            },
            "policy": "Explicit exact or equivalent OBO xrefs first, followed by unique same-class normalized "
                      "labels or EXACT synonyms. The crosswalk leaves broad ontology subsets, terms with more "
                      "than 100 active descendants, conflicting names, and explicit non-equivalence unresolved. "
                      "It indexes active terms.",
            "release_primary_outcome_nodes": sum(node.primary == "Outcome" for node in graph.nodes.values()),
            "release_primary_outcome_nodes_with_active_ontology_id": sum(map(len, outcome_nodes.values())),
            "ambiguous_ontology_curie_aliases": len(outcomes.ambiguous_curies),
        },
        "associations": comparisons,
        "path_diagnostics": {
            "target_roles": sorted(TARGET_ROLES),
            "qualified_edge_rows_by_stored_lane": dict(sorted(routes.lane_edges.items())),
            "primary_route": "Stored directed Microbe→Metabolite→eligible target role→matched Outcome. "
                             "The incoming and outgoing lanes must agree on the role of a shared target node. "
                             "A two-hop partial ends at a target and applies independently of disease mapping.",
            "direct_association": "Directed Microbe→Outcome in the association lane, ignoring sign and strength. "
                                  "The direct-only category excludes pairs already counted as full or partial.",
            "extra_hop_sensitivity": "At most one additional directed edge between eligible targets before "
                                     "the final Outcome, using the same source denominator.",
            "interpretation": "Directed connectivity joins released assertions by canonical node identity. "
                              "Shared experimental context, host species, direction of effect, and causality "
                              "require separate evidence.",
        },
    }

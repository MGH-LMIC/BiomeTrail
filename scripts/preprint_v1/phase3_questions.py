"""Sample Phase 3-A questions from the local MINERVA association catalog."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TYPE_CHECKING

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.preprint_v1 import minerva_overlap as minerva
from scripts.preprint_v1.external_crosswalk import (
    DUMPS, GRAPH, GRAPH_SHA256, MIRROR, ROOT, SNAPSHOT, SNAPSHOT_SHA256, TAXONOMY_NAMES,
    Crosswalk, Graph, sha256, token,
)

if TYPE_CHECKING:
    from scripts.preprint_v1.phase3_corpus import ExactCorpusIndex


SEED = "biometrail-preprint-v1-phase3-a"
PHASE2_RECEIPT = Path("reports/preprint_v1/phase2_overlap.json")
MINERVA_DIRECTORY = Path("artifacts/minerva")
STRATUM_QUOTAS = {"full": 27, "two_hop_partial": 6, "direct_association_only": 6, "gap": 6}
CONTROL_QUOTA = 10
JULY_COVERAGE = {"scope": "july-v23", "documents": 241_436, "abstracts": 235_006, "full_texts": 91_647}
_BINOMIAL = re.compile(r"([a-z]+) ([a-z][a-z-]+)")
_UNSPECIFIED_SPECIES = frozenset({"sp", "spp", "bacterium", "archaeon"})


class CorpusCoMentions(Protocol):
    @property
    def coverage(self) -> dict: ...

    def co_mentions(self, microbe_variants: list[str], disease_variants: list[str]) -> dict: ...


@dataclass(frozen=True)
class _Pair:
    identity: tuple[str, str]
    source: tuple[str, str]
    order: str


def _hash(values: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


def _label(value: str, *, taxon: bool = False) -> str:
    label = " ".join(token(value).split())
    return re.sub(r" \(organism\)$", "", label, flags=re.I) if taxon else label


def _name_variants(source_rows, matches, graph_nodes, graph: Graph, *, taxon=False):
    aliases = defaultdict(set)
    for source_id, match in matches.items():
        if match.key:
            row = source_rows[source_id]
            aliases[match.key].update(_label(name, taxon=taxon) for name in (row.name, row.official_name))
    for key, nodes in graph_nodes.items():
        aliases[key].update(_label(graph.nodes[node].name, taxon=taxon) for node in nodes)
    return aliases


def _variant_lookup(source, taxa, diseases, taxon_nodes, outcome_nodes, graph, crosswalk, outcomes):
    taxon_variants = _name_variants(source.microbes, taxa, taxon_nodes, graph, taxon=True)
    outcome_variants = _name_variants(source.diseases, diseases, outcome_nodes, graph)
    for name, keys in crosswalk.taxonomy.ncbi_names.items():
        if len(keys) == 1:
            key = next(iter(keys))
            if key in taxon_variants:
                taxon_variants[key].add(name)
                match = _BINOMIAL.fullmatch(name)
                if match and match[2] not in _UNSPECIFIED_SPECIES:
                    taxon_variants[key].add(f"{match[1][0].upper()}. {match[2]}")
    for name, keys in outcomes.names.items():
        if len(keys) == 1:
            key = next(iter(keys))
            if key in outcome_variants:
                outcome_variants[key].add(name)
    def sorted_variants(lookup):
        return {
            key: sorted(variants - {""}, key=lambda name: (name.casefold(), name))
            for key, variants in lookup.items()
        }

    return sorted_variants(taxon_variants), sorted_variants(outcome_variants)


def _select(candidates, quota, seen_pairs, taxon_usage, outcome_usage, *, qualify):
    """Use endpoint reuse followed by seeded pair order within each stratum."""
    remaining = {candidate.identity: candidate for candidate in candidates if candidate.identity not in seen_pairs}
    selected = []

    def order(candidate):
        taxon, outcome = candidate.identity
        return taxon_usage[taxon] + outcome_usage[outcome], candidate.order, candidate.identity

    while remaining and len(selected) < quota:
        for candidate in sorted(remaining.values(), key=order):
            del remaining[candidate.identity]
            witness = qualify(candidate)
            if witness is not None:
                selected.append((candidate, witness))
                taxon, outcome = candidate.identity
                taxon_usage[taxon] += 1
                outcome_usage[outcome] += 1
                seen_pairs.add(candidate.identity)
                break
    return selected


def _control_check(corpus, coverage, taxon_variants, outcome_variants, pair):
    taxon, outcome = pair.identity
    left, right = taxon_variants[taxon], outcome_variants[outcome]
    if not left or not right:
        return None
    result = corpus.co_mentions(left, right)
    if result.get("coverage") != coverage:
        raise ValueError("Co-mention result has a different coverage receipt from the exact corpus index")
    count, microbes, diseases = (result.get(key) for key in ("co_mentions", "microbe_documents", "disease_documents"))
    if not (
        all(type(value) is int for value in (count, microbes, diseases))
        and 0 <= count <= min(microbes, diseases)
        and max(microbes, diseases) <= coverage["documents"]
    ):
        raise ValueError("Invalid document counts in the co-mention result")
    if count == 0 and microbes > 0 and diseases > 0:
        return {key: value for key, value in result.items() if key != "coverage"}
    return None


def sample_questions(
    source: minerva.MinervaSource,
    graph: Graph,
    crosswalk: Crosswalk,
    outcomes: minerva.OutcomeCrosswalk,
    *,
    corpus: CorpusCoMentions | None = None,
    corpus_blocker: str | None = None,
    seed: str = SEED,
) -> dict:
    """Use the Phase 2 identity and route rules, with separately verified literature controls."""
    taxa = {key: minerva._resolve_taxon(row, crosswalk) for key, row in source.microbes.items()}
    diseases = {key: outcomes.resolve(row.cui, row.name, row.official_name) for key, row in source.diseases.items()}
    taxon_nodes, outcome_nodes = defaultdict(set), defaultdict(set)
    for node in graph.nodes.values():
        if node.primary == "Microbe":
            if key := crosswalk.graph_key(node, "taxon"):
                taxon_nodes[key].add(node.canonical)
        elif node.primary == "Outcome":
            if key := outcomes.curie_keys.get(minerva._identifier(node.curie or "")):
                outcome_nodes[key].add(node.canonical)

    pairs, strata = {}, defaultdict(list)
    strict_counts, extra_hop_exclusions = Counter(), Counter()
    taxon_keys = {source_id: match.key for source_id, match in taxa.items() if match.key}
    outcome_keys = {source_id: match.key for source_id, match in diseases.items() if match.key}
    routes = minerva.DirectedRoutes(graph)
    for taxon_source, outcome_source in sorted(source.pairs):
        taxon, outcome = taxon_keys.get(taxon_source), outcome_keys.get(outcome_source)
        if not taxon or not outcome or (taxon, outcome) in pairs:
            continue
        identity, original = (taxon, outcome), (taxon_source, outcome_source)
        pair = _Pair(identity, original, _hash((seed, *identity)))
        pairs[identity] = pair
        if taxon in taxon_nodes and outcome in outcome_nodes:
            fields = minerva.score_associations([original], taxon_keys, outcome_keys, taxon_nodes, outcome_nodes, routes)
            frame = fields["distinct_mapped_identity_pairs"]
            partition = frame["partition"]
            category = next(category for category in minerva.PARTITIONS if partition[category] == 1)
            strict_counts[category] += 1
            if category != "full" and frame["full_with_one_extra_target_hop"]:
                extra_hop_exclusions[category] += 1
            else:
                strata[category].append(pair)

    taxon_variants, outcome_variants = _variant_lookup(
        source, taxa, diseases, taxon_nodes, outcome_nodes, graph, crosswalk, outcomes,
    )
    used, taxon_usage, outcome_usage = set(), Counter(), Counter()
    questions, counts, shortfalls = [], dict.fromkeys(("A", "B", "C"), 0), {}

    def question(pair, regime, category, witness=None):
        taxon, outcome = pair.identity
        microbe_id, disease_id = pair.source
        microbe, disease = source.microbes[microbe_id], source.diseases[disease_id]
        taxon_name = _label(microbe.official_name, taxon=True) or _label(microbe.name, taxon=True)
        outcome_name = _label(disease.official_name) or _label(disease.name)
        record = {
            "id": f"P3-{_hash(pair.identity)[:16]}",
            "regime": regime,
            "subregime": category,
            "question": f"What evidence links {taxon_name} to {outcome_name}, and what mechanism, if any, does it support?",
            "taxon_name": taxon_name,
            "taxon_id": taxon,
            "outcome_name": outcome_name,
            "outcome_id": outcome,
            "minerva_taxon_id": microbe_id,
            "minerva_outcome_id": disease_id,
            "minerva_taxon_cui": microbe.cui,
            "minerva_outcome_cui": disease.cui,
            "taxon_match_method": taxa[microbe_id].method,
            "outcome_match_method": diseases[disease_id].method,
            "taxon_variants": taxon_variants[taxon],
            "outcome_variants": outcome_variants[outcome],
            "graph_taxon_nodes": sorted(taxon_nodes.get(taxon, ())),
            "graph_outcome_nodes": sorted(outcome_nodes.get(outcome, ())),
        }
        if witness is not None:
            record["corpus_co_mentions"] = witness
        return record

    for category, quota in STRATUM_QUOTAS.items():
        regime = "A" if category == "full" else "B"
        selected = _select(strata[category], quota, used, taxon_usage, outcome_usage, qualify=lambda _: True)
        counts[regime] += len(selected)
        questions.extend(question(pair, regime, category) for pair, _ in selected)
        if len(selected) < quota:
            shortfalls[category] = quota - len(selected)

    coverage = corpus.coverage if corpus is not None else None
    tier_c = {
        "eligible_source_pairs_before_corpus_check": len(pairs.keys() - used),
        "coverage": coverage,
        "definition": (
            "At least one PMID contains a declared alias of each endpoint individually. No single PMID contains "
            "aliases of both endpoints across title, abstract, and full-text fields. The index matches contiguous "
            "token phrases within each field."
        ),
        "alias_policy": (
            "MINERVA names, release node names, unique exact ontology labels and synonyms, unique local NCBI "
            "taxonomy names, and their abbreviated binomials."
        ),
    }
    if corpus is None:
        tier_c["blocker"] = corpus_blocker or "An exact frozen July v23 text index is required for Tier C"
    elif (
        not coverage or not _verified_text_window(coverage)
        or type(coverage.get("documents")) is not int or coverage["documents"] <= 0
    ):
        tier_c["blocker"] = "The corpus index lacks exact verified document coverage"
    else:
        try:
            controls = _select(
                pairs.values(), CONTROL_QUOTA, used, taxon_usage, outcome_usage,
                qualify=lambda pair: _control_check(corpus, coverage, taxon_variants, outcome_variants, pair),
            )
        except (ValueError, sqlite3.Error) as error:
            tier_c["blocker"] = str(error)
        else:
            counts["C"] = len(controls)
            questions.extend(question(pair, "C", "zero_corpus_co_mention", witness) for pair, witness in controls)
            if len(controls) < CONTROL_QUOTA:
                tier_c["blocker"] = f"Found {len(controls)} qualifying controls out of {CONTROL_QUOTA} required"
    tier_c["status"] = "blocked" if "blocker" in tier_c else "complete"

    return {
        "status": "provisional" if shortfalls or "blocker" in tier_c else "complete",
        "seed": seed,
        "selection": (
            "Tier A uses the strict three-edge Phase 2 route. Tier B excludes pairs with a role-continuous "
            "four-edge route through an additional target. Each stratum prioritizes the least-used endpoint "
            "identities, then the SHA-256 order of the seed and normalized pair. Each normalized pair appears "
            "at most once in the pool."
        ),
        "counts": counts,
        "stratum_quotas": {**STRATUM_QUOTAS, "zero_corpus_co_mention": CONTROL_QUOTA},
        "eligible_counts": {category: len(strata[category]) for category in STRATUM_QUOTAS},
        "phase2_strict_partition": {category: strict_counts[category] for category in minerva.PARTITIONS},
        "tier_b_excluded_full_extra_hop": {
            category: extra_hop_exclusions[category] for category in minerva.PARTITIONS if category != "full"
        },
        "stratum_shortfalls": shortfalls,
        "tier_c": tier_c,
        "source_associations": len(source.pairs),
        "distinct_exact_source_identity_pairs": len(pairs),
        "questions": questions,
    }


def _select_ab(questions: list[dict]) -> list[dict]:
    a = [question for question in questions if question["regime"] == "A"][:2]
    b = {}
    for question in questions:
        if question["regime"] == "B":
            b.setdefault(question["subregime"], question)
    if len(a) != 2 or len(b) < 2:
        raise ValueError("Pilot preview requires two A questions and two different B strata")
    return [*a, *list(b.values())[:2]]


def preview_ab(pool: dict) -> list[dict]:
    """Inspect the A and B pilot questions before the corpus gate is resolved."""
    return [{**question, "pilot_status": "provisional"} for question in _select_ab(pool["questions"])]


def select_pilot(pool: dict) -> list[dict]:
    """Take two A questions, two different B strata, and one C question."""
    if pool["status"] != "complete":
        raise ValueError("A complete 2A/2B/1C pilot requires the verified question pool")
    c = next((question for question in pool["questions"] if question["regime"] == "C"), None)
    if c is None:
        raise ValueError("The supplied pool cannot provide a complete 2A/2B/1C pilot")
    return [*_select_ab(pool["questions"]), c]


def _checked_phase2_receipt(root: Path) -> tuple[dict, dict]:
    raw = (root / PHASE2_RECEIPT).read_bytes()
    phase2 = json.loads(raw)
    source = phase2["minerva"]
    inputs = {
        row["path"]: row["sha256"]
        for row in (*source["source_frame"]["inputs"].values(), *source["diseases"]["outcome_dumps"].values())
    }
    paths = {MINERVA_DIRECTORY / f"{name}.csv" for name in ("microbes", "diseases", "strengths")}
    paths.update(DUMPS / filename for filename in minerva.OUTCOME_DUMPS.values())
    for path in (MIRROR, TAXONOMY_NAMES):
        inputs[path.as_posix()] = phase2["crosswalk"]["source_digests"][path.as_posix()]
        paths.add(path)
    for path in sorted(paths):
        if inputs.get(path.as_posix()) != sha256(root / path):
            raise ValueError(f"Phase 2 input checksum mismatch: {path}")
    receipt = {
        "phase2": {"path": PHASE2_RECEIPT.as_posix(), "sha256": hashlib.sha256(raw).hexdigest()},
        "graph": {"path": GRAPH.as_posix(), "sha256": GRAPH_SHA256},
        "snapshot": {"path": SNAPSHOT.as_posix(), "sha256": SNAPSHOT_SHA256},
        "phase2_identity_inputs": inputs,
    }
    return source, receipt


def _verified_text_window(coverage: dict) -> bool:
    if coverage.get("scope") == "rehydrated-pinned-july-v23":
        return (
            coverage.get("identity_mode") == "file_backed"
            and coverage.get("authenticated") is True
            and coverage.get("rehydrated_verified") is True
            and coverage.get("exact_verified") is False
        )
    return coverage.get("exact_verified") is True


def _verified_july_index(corpus: ExactCorpusIndex) -> bool:
    from scripts.preprint_v1.phase3_corpus import ExactCorpusIndex

    if not isinstance(corpus, ExactCorpusIndex):
        return False
    coverage = corpus.coverage
    if not _verified_text_window(coverage) or not all(
        re.fullmatch(r"[0-9a-f]{64}", coverage.get(key) or "") for key in ("snapshot_sha256", "database_sha256")
    ):
        return False
    if coverage["scope"] == "rehydrated-pinned-july-v23":
        # The reader verifies both body pins and the acquisition receipt. Abstract coverage may change at EFetch.
        return (coverage.get("documents") == JULY_COVERAGE["documents"]
                and coverage.get("full_texts") == JULY_COVERAGE["full_texts"]
                and 0 <= coverage["abstracts"] <= coverage["documents"])
    return all(coverage.get(key) == value for key, value in JULY_COVERAGE.items())


def build_question_pool(
    root: Path = ROOT, corpus: ExactCorpusIndex | None = None, *, corpus_blocker: str | None = None,
) -> dict:
    phase2, provenance = _checked_phase2_receipt(root)
    if corpus is not None and not _verified_july_index(corpus):
        corpus = None
        corpus_blocker = "Tier C requires verified July v23 coverage and an independently checked database digest"
    pool = sample_questions(
        minerva.read_minerva(root / MINERVA_DIRECTORY), Graph.load(root), Crosswalk.load(root),
        minerva.OutcomeCrosswalk(root / DUMPS), corpus=corpus, corpus_blocker=corpus_blocker,
    )
    frame = phase2["associations"]["distinct_mapped_identity_pairs"]
    frozen = frame["partition"]
    if pool["phase2_strict_partition"] != frozen or pool["source_associations"] != phase2["source_frame"]["distinct_association_pairs"]:
        raise ValueError("Question sampler census disagrees with the frozen Phase 2 association frame")
    if sum(pool["tier_b_excluded_full_extra_hop"].values()) != frame["full_with_one_extra_target_hop"] - frozen["full"]:
        raise ValueError("Tier B exclusions disagree with the Phase 2 extra-target-hop sensitivity")
    return {**pool, "provenance": provenance}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-index", type=Path, help="SQLite database for the frozen July v23 literature index")
    parser.add_argument("--corpus-db-sha256", help="Database digest from an independently verified index build receipt")
    parser.add_argument("--input-root", type=Path, required=True)
    args = parser.parse_args()
    corpus = blocker = None
    with ExitStack() as stack:
        if args.corpus_index:
            from scripts.preprint_v1.phase3_corpus import ExactCorpusIndex

            try:
                corpus = stack.enter_context(ExactCorpusIndex(args.corpus_index, expected_sha256=args.corpus_db_sha256))
            except (ValueError, OSError, sqlite3.Error) as error:
                blocker = f"Could not open exact corpus index {args.corpus_index} ({error})"
        pool = build_question_pool(root=args.input_root.resolve(), corpus=corpus, corpus_blocker=blocker)
    print(json.dumps(pool, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

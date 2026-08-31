"""Load validated SpineEdges into a live Neo4j instance + run read-only traversals.

Reads a spine_edges.jsonl (rows: src, src_class, edge_type, dst, dst_class, pmid,
sentence), aggregates per distinct (src, edge_type, dst) triple (collecting pmids +
verbatim sentences as evidence), and MERGEs one labelled node per entity + one typed
relationship per triple — idempotent (re-running converges). Node labels +
relationship types are validated against the spine ontology before they touch Cypher;
entity names + evidence are passed as parameters, never interpolated.

    NEO4J_PASSWORD=... python scripts/neo4j_load_spine.py --traverse
    python scripts/neo4j_load_spine.py --dry-run     # validate + plan, no connection
    NEO4J_PASSWORD=... python scripts/neo4j_load_spine.py --wipe --traverse
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(_ROOT))

from src.artifact_utils import read_jsonl  # noqa: E402
from src.spine_ontology import EdgeType, NodeClass  # noqa: E402
from src.spine_relation import apply_microbe_source_fence_dicts  # noqa: E402
from src import spine_graph_queries as q  # noqa: E402
from src.study_quality import (  # noqa: E402
    assert_strength_not_degenerate, evidence_strength_score, extract_sample_size,
    modal_tripwire_enabled_by_default,
    is_mechanistic_edge, score_edge, strength_tier)
from src.evidence_level import model_system_tags  # noqa: E402
from src.faithfulness_cues import hedge_reason  # noqa: E402
from src.provenance_atom import attach_sentence_sha1s  # noqa: E402
from src.pubmed_efetch import fetch_publication_types, load_pubtypes_cache  # noqa: E402
from src.grounding_specificity import (  # noqa: E402
    endpoint_specificity_reasons, production_semantic_config, taxon_rank)
from src.citation_attribution import (  # noqa: E402
    classify_sentence_provenance, detect_reference_markers)
from src.evidence_conflict import (  # noqa: E402
    ContradictionInfo, contradiction_rate, find_contradictions)
from src.paper_node import (  # noqa: E402
    PaperStore, assert_paper_coverage, load_paper_store, orphan_pmids_query,
    paper_merge_statements, paper_schema_statements)
from src.config import MESH_CACHE, PAPER_STORE, SPINE_EDGES_VERIFIED  # noqa: E402

_LABELS = {c.value for c in NodeClass}
_RELS = {e.value for e in EdgeType}
MAX_SENTENCES = 25  # cap evidence list size per relationship

# T8 (domino C-4): default-OFF flag that wires the descriptive contradiction layer into the load
# path. When on, a signed edge whose opposing lane also exists on the same (src_id, dst_id) is stamped
# `contradicted`/`contradicting_pmids`/`net_support`; when off the merge params are byte-for-byte the
# pre-T8 legacy shape (the served graph is reproducible). Same switch gates the app surfacing.
_CONFLICT_SURFACING_ENV = "EVIDENCE_GRAPH_CONFLICT_SURFACING"
_TRUTHY = {"1", "true", "on", "yes"}


def conflict_surfacing_enabled(flag: bool | None = None) -> bool:
    """Resolve the conflict-surfacing switch: explicit ``flag`` wins; else env (default OFF)."""
    if flag is not None:
        return bool(flag)
    return os.environ.get(_CONFLICT_SURFACING_ENV, "").strip().lower() in _TRUTHY


# T8 measure-first: a REPORT-ONLY switch that computes + prints the build-time contradiction_rate
# (the direction-review V1 trigger metric) WITHOUT stamping the graph. This is the "measure the rate on
# the first v15 batch before deciding whether to surface" lane: the heavier app-side surfacing stays
# gated on EVIDENCE_GRAPH_CONFLICT_SURFACING, but the rate is observable at $0 with report-only on. Because
# merge_statement's stamp is guarded on conflict_surfacing_enabled() alone, passing a computed cmap under
# report-only mode never mutates the served edges.
_CONFLICT_REPORT_ENV = "EVIDENCE_GRAPH_CONFLICT_REPORT"


def conflict_report_enabled(flag: bool | None = None) -> bool:
    """Resolve the report-only switch: explicit ``flag`` wins; else env (default OFF). Independent of
    surfacing — report may be on while surfacing is off (measure the rate, do not stamp)."""
    if flag is not None:
        return bool(flag)
    return os.environ.get(_CONFLICT_REPORT_ENV, "").strip().lower() in _TRUTHY


# Elastic-provenance: default-OFF flag that abolishes the binary PRIMARY/SECONDARY
# isolation. When ON, SECONDARY (attributed-only) triples are NOT diverted to the audit file — they
# load into Neo4j too, DEMOTED + TAGGED (every edge already carries `e.provenance_tier` and the
# citation markers in `e.citation_context`, so a query filters on the tier instead of the graph
# hiding the edge). Default OFF reproduces the byte-for-byte current divert (reversible served graph).
_LOAD_SECONDARY_ENV = "EVIDENCE_GRAPH_LOAD_SECONDARY"


def load_secondary_enabled(flag: bool | None = None) -> bool:
    """Resolve the load-SECONDARY switch: explicit ``flag`` wins; else env (default OFF = divert)."""
    if flag is not None:
        return bool(flag)
    return os.environ.get(_LOAD_SECONDARY_ENV, "").strip().lower() in _TRUTHY


def _resolve_marker(marker: str, pmid, refmap: "dict | None") -> str:
    """Enrich a raw citation marker (``[30]``) with the resolved reference PMID(s) when a ref-map is
    supplied, else return the raw marker. A bare ``[30]`` is meaningless without resolution; with a
    ``refmap[citing_pmid][label] -> {pmid, citation}`` the loader stamps ``[30] => pmid:12345``."""
    if not refmap or not pmid:
        return marker
    refs = refmap.get(str(pmid)) or {}
    if not refs:
        return marker
    hits = []
    for label in re.findall(r"\d+", marker):
        r = refs.get(label)
        if r and r.get("pmid"):
            hits.append(f"pmid:{r['pmid']}")
    return f"{marker} => {','.join(hits)}" if hits else marker


def _citation_context_for_group(g: dict, refmap: "dict | None" = None) -> list:
    """The de-duplicated, ordered citation markers on an edge's evidence sentences (``e.citation_context``).

    Additive/always-on. Reads the per-sentence provenance pairs (which carry the citing pmid) so each
    marker can be resolved through ``refmap`` when present; falls back to the distinct sentence list
    (no pmid -> raw markers) for hand-built evidence. A ``list[str]`` (Neo4j-safe — never a list of
    maps). Capped at ``MAX_SENTENCES`` for store-size parity with the ``ev_*`` arrays."""
    prov = g.get("provenance") or []
    pairs = ([(p.get("pmid"), p.get("sentence")) for p in prov]
             if prov else [(None, s) for s in g.get("sentences", [])])
    seen: set = set()
    out: list = []
    for pmid, sent in pairs:
        for marker in detect_reference_markers(sent or ""):
            entry = _resolve_marker(marker, pmid, refmap)
            key = " ".join(entry.split())
            if key not in seen:
                seen.add(key)
                out.append(entry)
    return out[:MAX_SENTENCES]


def contradiction_map(groups: dict) -> dict:
    """Adapt the aggregated loader ``groups`` into ``{group_key: ContradictionInfo}`` by delegating to
    the generic ``evidence_conflict.find_contradictions`` (the INDRA Preassembler move, descriptive
    only — never drops or resolves). ``find_contradictions`` keys on ``(src_id, edge_type, dst_id)``;
    we re-join each 5-tuple group key ``(src_class, src_id, edge_type, dst_class, dst_id)`` back to its
    ContradictionInfo on that triple. Unsigned groups get no entry."""
    edge_list = [
        {"src_id": src_id, "dst_id": dst_id, "edge_type": rel, "pmids": g.get("pmids", [])}
        for (src_class, src_id, rel, dst_class, dst_id), g in groups.items()
    ]
    info = find_contradictions(edge_list)
    out: dict = {}
    for key in groups:
        src_class, src_id, rel, dst_class, dst_id = key
        ci = info.get((src_id, rel, dst_id))
        if ci is not None:
            out[key] = ci
    return out


def aggregate_edges(edges: list, pubtypes: dict | None = None, mesh: dict | None = None,
                    refmap: dict | None = None, papers: "PaperStore | None" = None) -> dict:
    """Group edge rows by node IDENTITY -> evidence (deduped pmids + verbatim sentences).

    The identity is the verified CURIE when present, else the surface name:
    ``src_id = e.get("src_grounding") or e["src"]`` (same for dst). This collapses
    synonym surfaces that ground to the same CURIE into one node, while ungrounded
    surfaces stay keyed on their text (we never invent a CURIE). Each group also
    retains the first-seen display name + grounding for the MERGE SET clause.

    ``papers`` (a ``src.paper_node.PaperStore``) is THE source of the per-PMID paper facts and is what
    every production caller now passes. It supplies BOTH ``mesh`` and ``pub_types`` from one object, so
    the two signals can no longer be half-wired: the loader's ``--mesh-cache`` path used to read only the
    ``mesh`` key and silently dropped the ``pub_types`` sitting in the very same file, while
    ``build_served_graph`` passed neither and left ``study_type_rank`` None on 100% of served edges.

    ``pubtypes`` / ``mesh`` (raw ``{pmid -> [...]}`` maps) remain as EXPLICIT overrides — they win over
    ``papers`` when supplied, which keeps the legacy ``--mesh-cache`` / ``--pubtypes-cache`` flags and the
    hand-built unit-test fixtures working unchanged. With all three absent the behavior is byte-for-byte
    the legacy one (``pub_types``/``mesh_terms`` never set, scoring degrades to corroboration-only)."""
    if papers is not None:
        # Explicit maps win; otherwise the paper facts come from the node store. `mesh_map()` /
        # `pub_types_map()` omit un-enriched papers, so an edge whose PMIDs are all un-enriched gets no
        # `mesh_terms` — identical to the legacy path, never a fabricated empty term list.
        if mesh is None:
            mesh = papers.mesh_map()
        if pubtypes is None:
            pubtypes = papers.pub_types_map()
    groups: dict = {}
    for e in edges:
        # Canonicalise the registry prefix so `UniProt:P03372` and `UniProtKB:P03372` are ONE id.
        # Applied here, at the aggregation key, so the collapse happens before grouping — two
        # spellings of one accession must land in the same group or the merge cannot fix them.
        src_id = canonical_curie(e.get("src_grounding")) or e["src"]
        dst_id = canonical_curie(e.get("dst_grounding")) or e["dst"]
        key = (e["src_class"], src_id, e["edge_type"], e["dst_class"], dst_id)
        g = groups.setdefault(key, {
            "provenance": [], "_seen": set(), "_primary_pmids": set(), "_cited_proxy_pmids": set(),
            "pmids": [], "sentences": [], "sample_sizes": [],
            "src_name": e["src"], "dst_name": e["dst"],
            "src_grounding": e.get("src_grounding"), "dst_grounding": e.get("dst_grounding"),
            # The third instance of this seam defect. `condition` (59.9% of bake rows
            # -> 0 served) and `substrate` (5.0% -> 0%) were the first two, fixed 2026-07-31. The
            # three RUN stamps were 100% populated on all 264,432 emitted edges and reached 0 of
            # 53,119 served relationships, because nothing here read them. Consequence: a served
            # edge could not be traced to the vocabulary or the run that produced it, which is
            # exactly the third-party reproducibility the paper claims for the data side.
            # Collected as group-level distinct sets, not only index-aligned arrays, because the
            # per-sentence arrays are capped at MAX_SENTENCES and a cap must never be able to hide
            # the fact that a triple was produced under two different vocabularies.
            "_vocab_versions": set(), "_gate_stacks": set(), "_run_manifests": set(),
            # its measured mis-binding rate. It was written on the emitted rows and DIED HERE —
            # aggregation never carried it, so 0 of 13,573 served edges had it. Ninth
            # declared-not-wired, and the first where the undelivered thing was a DISCLOSURE:
            # an edge served without its measured defect rate makes a stronger claim than we
            # authorised. Collected as a distinct set for the same reason as the run stamps.
            "_lane_qualities": set(),
        })
        pmid = e.get("pmid")
        sent = e.get("sentence")
        # PROVENANCE PAIR — the (pmid, sentence) LINK the evidence drill-down needs, deduped by
        # the PAIR (not by pmid or sentence independently). So a sentence asserted by two papers
        # is retained under BOTH pmids, and a paper contributing two sentences keeps both — the
        # mapping the old two-independent-lists store silently lost.
        #
        # P2 (citation provenance): classify EACH source sentence PRIMARY (the citing paper's own
        # finding) vs SECONDARY (an attributed restatement of another paper). The per-pair tag drives
        # the evidence drill-down; the set of PRIMARY-backing pmids drives the edge-level corroboration
        # guard (a triple corroborated only by attributed restatements has INFLATED multi-PMID support).
        # Collected for EVERY row, OUTSIDE the pair-dedup guard: two runs can contribute the same
        # (pmid, sentence) under different vocabularies, and the second is the one a dedup would
        # silently drop. The distinct set is what makes "which vocabulary produced this edge"
        # answerable; the index-aligned array below is the per-sentence view.
        if e.get("lane_quality"):
            g["_lane_qualities"].add(json.dumps(e["lane_quality"], sort_keys=True))
        if e.get("vocab_version"):
            g["_vocab_versions"].add(e["vocab_version"])
        if e.get("gate_stack_version"):
            g["_gate_stacks"].add(e["gate_stack_version"])
        if e.get("run_manifest_id"):
            g["_run_manifests"].add(e["run_manifest_id"])
        pair = (pmid, sent)
        if (pmid or sent) and pair not in g["_seen"]:
            g["_seen"].add(pair)
            attribution = classify_sentence_provenance(sent or "").provenance  # primary|cited_proxy|secondary
            # `condition` rides the provenance pair, not the edge. It is a pass-2 field scoped to
            # ONE cited sentence and `validate_edge` requires it to be a verbatim substring of THAT
            # sentence. An aggregated edge has many sentences, so a single edge-level value would
            # silently pick one and attach it to the others — turning a verifiable span into an
            # unfalsifiable label, which is the exact failure `condition` was designed to prevent
            # . Kept index-aligned with ev_pmids / ev_sentences instead.
            #
            # Added 2026-07-31. Before this, `condition` was populated on 59.9% of bake rows and
            # reached 0 of 25,751 served relationships — the property key did not exist in the store.
            # Same class as the ProofLayer receipt: a property that exists upstream and does not
            # survive to the artifact we ship.
            # `substrate` rides the pair for the SAME reason as `condition`: it is a pass-2 field
            # scoped to one cited sentence (the CONVERTS lane's dropped third endpoint — the ternary
            # fact flattened to a binary edge). Measured 2026-07-31: 5.0% of bake rows carried it and
            # 0% survived to the served graph. Same class as `condition`, found by the same audit.
            g["provenance"].append({"pmid": pmid, "sentence": sent, "attribution": attribution,
                                    "condition": e.get("condition"),
                                    "condition_kind": e.get("condition_kind"),
                                    "substrate": e.get("substrate"),
                                    "vocab_version": e.get("vocab_version")})
            if pmid:
                if attribution == "primary":
                    g["_primary_pmids"].add(pmid)
                elif attribution == "cited_proxy":
                    g["_cited_proxy_pmids"].add(pmid)
        if pmid and pmid not in g["pmids"]:           # distinct pmids — corroboration count
            g["pmids"].append(pmid)
        if sent and sent not in g["sentences"]:        # distinct sentences — sample-size parse
            g["sentences"].append(sent)
            n = extract_sample_size(sent)  # best-effort; None when no sample context
            if n is not None:
                g["sample_sizes"].append(n)

    # OPT-IN study-type enrichment: union each edge's pmid publication types.
    if pubtypes:
        for g in groups.values():
            union: list[str] = []
            for pmid in g["pmids"]:
                for pt in pubtypes.get(pmid, ()):  # missing pmid -> no types
                    if pt not in union:
                        union.append(pt)
            if union:
                g["pub_types"] = union

    # MeSH descriptor union -> ``mesh_terms``. DESCRIPTIVE ONLY as of 2026-07-13: the MeSH design rank it
    # used to feed was DROPPED from the strength score (95.2%-degenerate by data). ``mesh_terms`` is still
    # unioned because ``evidence_level.model_system_tags`` and the evidence drill-down read it — but
    # NOTHING in ``study_quality`` scores from it any more. Do not re-wire it into the score.
    if mesh:
        for g in groups.values():
            union_mesh: list[str] = []
            for pmid in g["pmids"]:
                for term in mesh.get(pmid, ()):  # missing pmid -> no terms
                    if term not in union_mesh:
                        union_mesh.append(term)
            if union_mesh:
                g["mesh_terms"] = union_mesh
                # model_systems: derive the descriptive context facet HERE, from the MeSH
                # union just built, via the already-imported `model_system_tags` (the import was DEAD —
                # the loader dropped the field entirely, so `/api/model-systems` read 0% on any loaded
                # graph even though coverage was computed at 48.6% pool / 58.5% served).
                # Scoped INSIDE `if union_mesh` deliberately: `model_system_tags([])` returns {"N/A"},
                # so stamping unconditionally would give EVERY edge a value and inflate coverage to
                # 100%. No MeSH => field absent (unknown), which is not the same claim as "N/A".
                g["model_systems"] = sorted(model_system_tags(union_mesh))

    # The paper-fact scoring inputs: the T1..T5 mechanistic assay tier and the reported
    # true_N, resolved per-edge as the MAX over the edge's cited PMIDs (``PaperStore.edge_assay_tier`` /
    # ``edge_true_n`` — MAX, not mean, so a weak corroborating paper cannot DILUTE a knockout-grade
    # demonstration). These REPLACE the MeSH design rank and the regex-parsed sample size.
    #
    # This is the ONE place they are resolved. Both scoring callers (``merge_statement`` here and
    # ``build_served_graph._served_record``) read ``g["assay_tier"]`` / ``g["true_n"]`` from the group —
    # they do NOT re-derive them. That is deliberate: the two scoring paths silently diverged once
    # before (build_served_graph forgot the ``mesh=`` kwarg and left study_type_rank None on 100% of
    # served edges while the Neo4j path passed it), and a single resolution point is what makes that
    # class of divergence unrepresentable.
    #
    # With no ``papers`` store the keys are never set -> the score degrades to the pre-2026-07-13
    # corroboration + verb-directness value, byte-for-byte. A missing label is never a fabricated tier.
    if papers is not None:
        for g in groups.values():
            tier = papers.edge_assay_tier(g["pmids"])
            n = papers.edge_true_n(g["pmids"])
            if tier is not None:
                g["assay_tier"] = tier
            if n is not None:
                g["true_n"] = n

    for g in groups.values():
        # P2: edge-level provenance — the triple is PRIMARY iff at least one supporting sentence is
        # the citing paper's own finding; SECONDARY (attributed-only) iff EVERY supporting sentence is
        # an attributed restatement. ``primary_support`` is the count of distinct pmids carrying a
        # primary sentence — the corroboration that is NOT citation-inflated (vs ``len(pmids)``).
        primary_pmids = g.pop("_primary_pmids", set())
        cited_proxy_pmids = g.pop("_cited_proxy_pmids", set())
        g["primary_support"] = len(primary_pmids)
        # 3-tier (P1.4): PRIMARY if any own-finding pmid; else CITED_PROXY if any marker-only pmid
        # (KEPT in the graph, excluded from primary_support so it can't inflate the strength score);
        # else SECONDARY (attributed-only, diverted by partition_by_provenance).
        g["provenance_class"] = ("primary" if primary_pmids
                                 else "cited_proxy" if cited_proxy_pmids else "secondary")
        # Elastic-provenance: additive citation_context markers (raw, or refmap-resolved). Computed
        # here (before partition_by_provenance) so a DEMOTED-but-kept SECONDARY edge also carries it.
        g["citation_context"] = _citation_context_for_group(g, refmap)
        # RUN STAMPS -> real keys, sorted for byte-stable re-runs. These are the group-level
        # DISTINCT sets, immune to MAX_SENTENCES: a triple built from two vocabularies reports two,
        # however many sentences got capped away.
        _lq = sorted(g.pop("_lane_qualities", set()))
        g["lane_quality"] = _lq[0] if len(_lq) == 1 else (json.dumps(_lq) if _lq else None)
        # scalar mirror: a JSON string cannot be filtered on in Cypher, and the ruling was that a
        # consumer must be able to FILTER by quality, not merely read it.
        try:
            g["lane_mis_binding_pct"] = json.loads(_lq[0])["mis_binding_pct"] if len(_lq) == 1 else None
        except Exception:
            g["lane_mis_binding_pct"] = None
        g["vocab_versions"] = sorted(g.pop("_vocab_versions", set()))
        g["gate_stack_versions"] = sorted(g.pop("_gate_stacks", set()))
        g["run_manifest_ids"] = sorted(g.pop("_run_manifests", set()))
        g.pop("_seen", None)   # internal pair-dedup helper, not part of the evidence contract
    return groups


def merge_statement(key: tuple, evidence: dict, *,
                    contradiction: "ContradictionInfo | None" = None,
                    conflict_surfacing: bool | None = None) -> tuple:
    """(cypher, params) idempotent MERGE for one aggregated triple. Labels + rel
    type are validated against the ontology (closed set) before interpolation;
    all values are parameters (no injection).

    T8: when ``conflict_surfacing`` resolves ON (flag/env ``EVIDENCE_GRAPH_CONFLICT_SURFACING``) AND a
    ``ContradictionInfo`` is supplied for this triple, three DESCRIPTIVE contradiction scalars are
    additionally stamped (``contradicted``/``contradicting_pmids``/``net_support``). Default OFF ->
    the params + cypher are byte-for-byte the pre-T8 shape (reproducible served graph).

    Nodes MERGE on a stable ``id`` (the CURIE when grounded, else the surface name)
    and SET ``name`` + ``grounding`` (grounding may be null) so the graph keys on a
    grounded identity rather than fragmenting across synonym surface forms."""
    src_class, src_id, rel, dst_class, dst_id = key
    # Canonicalise here too — defence in depth at the seam. `aggregate_edges`
    # already canonicalises when it BUILDS the key, so in the production path this is a no-op.
    # It is here because `merge_statement` is a public entry point: any other caller — a test, a
    # future re-aggregation, a one-off backfill — would otherwise mint a `UniProt:`-keyed node and
    # silently re-create the split. Found by the discriminator test, which passed a raw key and got
    # two different node ids back. `canonical_curie` is idempotent, so applying it twice is free.
    src_id, dst_id = canonical_curie(src_id), canonical_curie(dst_id)
    if src_class not in _LABELS or dst_class not in _LABELS:
        raise ValueError(f"unknown node label(s): {src_class!r}, {dst_class!r}")
    if rel not in _RELS:
        raise ValueError(f"unknown edge type: {rel!r}")
    # DESCRIPTIVE study-quality metadata (never filters): score the
    # already-accepted edge and SET the flattened scalar components. Neo4j can't
    # store a nested map on a property, so the audit components land as scalars.
    # The PAPER FACTS (assay_tier T1..T5 / true_N) are resolved ONCE, in ``aggregate_edges``, from the
    # (:Paper) store — never re-derived here. See the note there: the two scoring paths diverging is the
    # exact bug the (:Paper) node exists to make unrepresentable.
    _assay_tier = evidence.get("assay_tier")
    _true_n = evidence.get("true_n")
    sq = score_edge(
        pmids=evidence["pmids"],
        sentences=evidence["sentences"],
        assay_tier=_assay_tier,
        true_n=_true_n,
    )
    # Evidence Strength Score (critique #3): prestige-free numeric reliability, plus the hedge
    # uncertainty (critique #2) — an edge is 'hedged' only if NONE of its supporting sentences
    # asserts the relation confidently. Downgrades to the 'hypothesis' tier, never drops.
    _sents = evidence["sentences"]
    hedged = bool(_sents) and all(hedge_reason(s) for s in _sents)
    # Phase 1.1: corroboration uses the citation-DEFLATED primary_support (NOT raw pmid_support, which
    # counts attributed restatements). ``rel`` is the ontology-validated edge type from ``key`` above;
    # ``is_mechanistic_edge`` routes mechanistic edges around the (anti-correlated) EBM sample axis and
    # onto the assay tier.
    _primary_support = evidence.get("primary_support", len(set(evidence["pmids"])))
    _mechanistic = is_mechanistic_edge(rel)
    # true_n is NOT passed (dropped from the score 2026-07-14). It is still WRITTEN to the edge below
    # (``e.true_n = $true_n``) as a recorded paper fact — a fact we keep, not a term we weight.
    strength = evidence_strength_score(
        pmid_support=_primary_support, assay_tier=_assay_tier,
        hedged=hedged, mechanistic=_mechanistic,
        edge_type=rel, sentence_support=sq["sentence_support"])
    strength_t = strength_tier(strength, pmid_support=_primary_support, hedged=hedged)
    # PROVENANCE: positionally-aligned (pmid, sentence) arrays — ev_pmids[i] is the source PMID
    # of ev_sentences[i]. Neo4j can't store a list-of-maps property, so the pairing is carried by
    # two index-aligned arrays built from ONE ordered pair list (capped TOGETHER so alignment
    # survives the cap). Falls back to the distinct lists when no provenance is supplied
    # (hand-built evidence in unit tests). e.pmids stays the distinct set for corroboration.
    prov = evidence.get("provenance")
    if prov is not None:
        _capped = prov[:MAX_SENTENCES]
        ev_pmids = [p.get("pmid") for p in _capped]
        ev_sentences = [p.get("sentence") for p in _capped]
        # CONDITION, capped WITH the other two so all four arrays stay index-aligned.
        ev_conditions = [p.get("condition") for p in _capped]
        ev_condition_kinds = [p.get("condition_kind") for p in _capped]
        ev_substrates = [p.get("substrate") for p in _capped]
        ev_vocab_versions = [p.get("vocab_version") for p in _capped]
        support = len(prov)
    else:
        ev_pmids = list(evidence.get("pmids", []))
        ev_sentences = list(evidence.get("sentences", []))[:MAX_SENTENCES]
        ev_conditions = [None] * len(ev_sentences)
        ev_condition_kinds = [None] * len(ev_sentences)
        ev_substrates = [None] * len(ev_sentences)
        ev_vocab_versions = [None] * len(ev_sentences)
        support = len(evidence.get("sentences", []))
    # Group-level DISTINCT run stamps — cap-immune, unlike the index-aligned array above.
    vocab_versions = list(evidence.get("vocab_versions", []))
    gate_stack_versions = list(evidence.get("gate_stack_versions", []))
    run_manifest_ids = list(evidence.get("run_manifest_ids", []))
    # P1.2: index-aligned content anchors so ev_sentence_sha1s[i] re-verifies ev_sentences[i].
    ev_sentence_sha1s = attach_sentence_sha1s(ev_sentences)
    cypher = (
        # RANK TIER: every node stamps `taxon_rank` — the NCBI rank for an ABOVE-genus taxon
        # (family/order/class/phylum/kingdom), NULL for a specific genus/species/strain and for any
        # non-taxon node. High-rank taxa are KEPT (70.9% of their producer edges are sole-carriers), so
        # this property is what lets the serve layer put "high-level and detailed info hand in hand":
        #   detailed tier : MATCH (m:Microbe)-[e]->(x) WHERE m.taxon_rank IS NULL          // actionable
        #   roll-up tier  : MATCH (m:Microbe)-[e]->(x) WHERE m.taxon_rank is not null      // high-level
        # Key on the accession, label afterwards. This MERGE used to read
        # `MERGE (s:`{src_class}` {id: $src_id})`, keying identity on (LABEL, id). One protein with
        # two classes therefore minted two nodes and no edge on one joined to an edge on the other.
        # The class is now a LABEL ADDED to a node identified by its accession alone, so a
        # dual-role protein is ONE node carrying both labels — which is what the biology says.
        # `tests/test_merge_key_identity.py` asserts this mechanically; it was made to FAIL against
        # the previous template before this line changed.
        f"MERGE (s:`{SHARED_LABEL}` {{id: $src_id}}) SET s:`{src_class}`, "
        "s.name=$src_name, s.grounding=$src_grounding, s.taxon_rank=$src_taxon_rank "
        f"MERGE (d:`{SHARED_LABEL}` {{id: $dst_id}}) SET d:`{dst_class}`, "
        "d.name=$dst_name, d.grounding=$dst_grounding, d.taxon_rank=$dst_taxon_rank "
        f"MERGE (s)-[e:`{rel}`]->(d) "
        "SET e.pmids = $pmids, e.sentences = $sentences, "
        "e.ev_pmids = $ev_pmids, e.ev_sentences = $ev_sentences, "
        "e.ev_sentence_sha1s = $ev_sentence_sha1s, e.support = $support, "
        # Neo4j cannot store a NULL inside a list property, so the arrays are written as "" for a
        # missing condition and the index alignment with ev_sentences is preserved. `has_condition`
        # is the cheap boolean the serve layer filters on without unpacking the array.
        "e.ev_conditions = $ev_conditions, e.ev_condition_kinds = $ev_condition_kinds, "
        "e.has_condition = $has_condition, e.ev_substrates = $ev_substrates, "
        # RUN STAMPS. `vocab_versions` / `gate_stack_versions` / `run_manifest_ids`
        # are the cap-immune DISTINCT sets; `ev_vocab_versions` is index-aligned with ev_sentences.
        # Without these a served edge cannot be traced to the vocabulary or run that produced it.
        "e.lane_quality = $lane_quality, e.lane_mis_binding_pct = $lane_mis_binding_pct, "
        "e.vocab_versions = $vocab_versions, e.gate_stack_versions = $gate_stack_versions, "
        "e.run_manifest_ids = $run_manifest_ids, e.ev_vocab_versions = $ev_vocab_versions, "
        "e.study_quality_tier = $study_quality_tier, "
        "e.pmid_support = $pmid_support, "
        "e.corroboration_tier = $corroboration_tier, "
        # The two scoring terms. They REPLACE e.study_type_rank (the MeSH design rank,
        # dropped: 95.2%-degenerate by data) and e.max_sample_size (the regex parse, dropped: measured
        # broken at 0/369). Both are now paper facts, resolved as the MAX over the edge's cited PMIDs
        # from (:Paper). The retired props are NOT written as nulls — a null column that used to carry a
        # score is how the dead design term hid for weeks; the column is gone instead.
        "e.assay_tier = $assay_tier, "
        "e.true_n = $true_n, "
        "e.strength_score = $strength_score, e.strength_tier = $strength_tier, e.hedged = $hedged, "
        # P2 citation provenance: provenance ('primary'|'secondary') + primary_support (the
        # non-citation-inflated corroboration count). A query/app filters the primary-evidence graph
        # on e.provenance='primary'; primary_support vs pmid_support exposes corroboration inflation.
        "e.provenance = $provenance, e.primary_support = $primary_support, "
        # Elastic-provenance (additive, always-on): the demotion tier (PRIMARY|SECONDARY|CITED_PROXY)
        # + the raw/resolved citation markers on the evidence. A query keeps SECONDARY edges but can
        # filter/rank on e.provenance_tier instead of the graph hiding them.
        "e.provenance_tier = $provenance_tier, e.citation_context = $citation_context, "
        # model_systems: the DESCRIPTIVE evidence-context facet (Human/Animal/Mouse/Rat/
        # In vitro), unioned over the edge's cited PMIDs from MeSH. It was COMPUTED (48.6% pool /
        # 58.5% served) but never carried at load, so `/api/model-systems` read 0% on a loaded graph.
        # It does NOT gate, filter, or rank — the retired `assay_tier` stays retired; this is a
        # serve-time filter facet only (invariant guarded in tests/test_spine_ontology.py).
        "e.model_systems = $model_systems"
    )
    # T8 contradiction surfacing (default-OFF): additive descriptive scalars, never a gate. Only when
    # the switch is on AND this signed triple has an opposing lane do we extend the SET + params.
    _stamp_conflict = conflict_surfacing_enabled(conflict_surfacing) and contradiction is not None
    if _stamp_conflict:
        cypher += (", e.contradicted = $contradicted, "
                   "e.contradicting_pmids = $contradicting_pmids, e.net_support = $net_support")
    params = {
        "src_id": src_id, "dst_id": dst_id,
        "src_name": evidence["src_name"], "dst_name": evidence["dst_name"],
        "src_grounding": evidence.get("src_grounding"),
        "dst_grounding": evidence.get("dst_grounding"),
        # rank tier: the NCBI rank for an above-genus taxon; NULL = the specific/base tier.
        "src_taxon_rank": taxon_rank(evidence.get("src_grounding")),
        "dst_taxon_rank": taxon_rank(evidence.get("dst_grounding")),
        "pmids": evidence["pmids"],
        "sentences": evidence["sentences"][:MAX_SENTENCES],
        "ev_pmids": ev_pmids,
        "ev_sentences": ev_sentences,
        "ev_sentence_sha1s": ev_sentence_sha1s,
        "ev_conditions": [c or "" for c in ev_conditions],
        "ev_condition_kinds": [k or "" for k in ev_condition_kinds],
        # required travels with the edge instead of dying at this seam.
        "lane_quality": evidence.get("lane_quality"),
        "lane_mis_binding_pct": evidence.get("lane_mis_binding_pct"),
        "vocab_versions": vocab_versions,
        "gate_stack_versions": gate_stack_versions,
        "run_manifest_ids": run_manifest_ids,
        "ev_vocab_versions": [v or "" for v in ev_vocab_versions],
        "has_condition": any(bool(c) for c in ev_conditions),
        "ev_substrates": [x or "" for x in ev_substrates],
        "support": support,
        # flattened study-quality components (composite is the headline tier)
        "study_quality_tier": sq["composite_tier"],
        "pmid_support": sq["pmid_support"],
        "corroboration_tier": sq["corroboration_tier"],
        "assay_tier": sq["assay_tier"],
        "true_n": sq["true_n"],
        "strength_score": strength, "strength_tier": strength_t, "hedged": hedged,
        # P2 citation provenance (defaults keep hand-built test evidence valid + primary)
        "provenance": evidence.get("provenance_class", "primary"),
        "primary_support": evidence.get("primary_support", len(evidence.get("pmids", []))),
        # Elastic-provenance (additive): PRIMARY|SECONDARY|CITED_PROXY tier + citation markers.
        "provenance_tier": evidence.get("provenance_class", "primary").upper(),
        "citation_context": evidence.get("citation_context", []),
        # Sorted list (Neo4j has no set type); the field is UNORDERED by contract, so sorting is
        # display determinism, not semantics. Empty list when no cited PMID carries a MeSH tag.
        "model_systems": sorted(evidence.get("model_systems") or []),
    }
    if _stamp_conflict and contradiction is not None:
        params["contradicted"] = contradiction.contradicted
        params["contradicting_pmids"] = contradiction.contradicting_pmids
        params["net_support"] = contradiction.net_support
    return cypher, params


def edge_specificity_reasons(edge: dict) -> list:
    """gate verdict for one edge row: the reasons (if any) it should NOT enter the main graph.
    Thin dict adapter over the canonical ``grounding_specificity.endpoint_specificity_reasons`` (the
    SINGLE source, also consumed by the emit-chokepoint wrapper — no divergent generic-term lists).
    An endpoint trips on: a TYPE_ERROR/GRANULARITY grounding (classify keep=False), a
    curator-blocklisted broad surface, a non-entity adjective/metric grounded to an Outcome, or a
    function-word/community-noun garbage surface ('did'/'flora', gate-hardening 2026-06-29). Empty
    list = clean. Ungrounded endpoints are a no-op for the classify branch (the grounding gate owns
    them) — the gate never drops an edge merely for lacking a CURIE, only for being too broad /
    mis-typed / a non-entity surface."""
    return endpoint_specificity_reasons(
        src_grounding=edge.get("src_grounding"), src_surface=edge.get("src"),
        dst_grounding=edge.get("dst_grounding"), dst_surface=edge.get("dst"),
        src_class=edge.get("src_class"), dst_class=edge.get("dst_class"),
        semantic_config=production_semantic_config(),
        sentence=edge.get("sentence"))          # context homograph gate (URL/modifier-group)


def partition_by_specificity(edges: list) -> tuple:
    """Split edge rows into (loadable, audit_only). Audit-only edges carry a ``_specificity_reject``
    field and are written aside (never to the graph) so broad/mis-grounded claims are tiered, not
    silently lost — the project's audit-only discipline applied to the specificity axis."""
    loadable, audit = [], []
    for e in edges:
        reasons = edge_specificity_reasons(e)
        if reasons:
            audit.append({**e, "_specificity_reject": reasons})
        else:
            loadable.append(e)
    return loadable, audit


def partition_by_grounding(edges: list, allow_ungrounded: bool = False) -> tuple:
    """Split edge rows into (loadable, audit_only) on endpoint grounding completeness.

    An edge is diverted when ``src_grounding`` OR ``dst_grounding`` is falsy, or
    equals the sentinel strings ``'null'`` / ``'None'`` (artefacts of JSON serialisation
    that slip through as non-None truthy strings).  Diverted rows carry a
    ``_grounding_incomplete`` field listing the offending side(s), e.g.
    ``['src:Akkermansia', 'dst:FFAR2']``.

    ``allow_ungrounded=True`` disables the gate entirely and returns
    ``(edges, [])`` — identical to the pre-gate behaviour.  This mirrors the
    ``--allow-ungrounded`` CLI flag (parallel to ``--no-specificity-gate``)."""
    if allow_ungrounded:
        return list(edges), []
    _FALSY_STRINGS = {"null", "None"}
    loadable, audit = [], []
    for e in edges:
        missing = []
        for side in ("src", "dst"):
            grounding = e.get(f"{side}_grounding")
            if not grounding or grounding in _FALSY_STRINGS:
                missing.append(f"{side}:{e.get(side, '')}")
        if missing:
            audit.append({**e, "_grounding_incomplete": missing})
        else:
            loadable.append(e)
    return loadable, audit


_CLASS_DENYLIST: dict | None = None


def class_denylist(path: str | None = None) -> dict:
    """{node_class: frozenset(curies)} merged over every ``data/*_class_denylist.json``. Cached.

    One file per node class, discovered by glob rather than enumerated in code. Each class's
    denylist has its own licensing audit, its own measured false-drop rate and its own operator
    ruling, and keeping them in separate files keeps those provenances from being merged into an
    undifferentiated blob. Adding a class is adding a file — no code change, so a new class cannot
    be shipped by editing a list here and forgetting the artifact.

    Absent files => empty => the gate is a no-op. That is the correct degradation for a gate whose
    licence lives in a separate artifact: nothing on disk means nothing was licensed to drop."""
    global _CLASS_DENYLIST
    if _CLASS_DENYLIST is None or path:
        paths = ([Path(path)] if path else
                 sorted((Path(__file__).resolve().parents[1] / "data")
                        .glob("*_class_denylist.json")))
        merged: dict[str, frozenset] = {}
        for p in paths:
            try:
                d = json.loads(p.read_text())
                cls = d["node_class"]
                merged[cls] = frozenset(merged.get(cls, frozenset())) | frozenset(d["curies"])
            except (OSError, ValueError, KeyError):
                continue
        _CLASS_DENYLIST = merged
    return _CLASS_DENYLIST


def partition_by_class_membership(edges: list, denylist: dict | None = None) -> tuple:
    """Split edge rows into (loadable, audit_only) on CURIE class membership.

    A diverted row's endpoint is grounded CORRECTLY but the entity it denotes is not a member of the
    class assigned to it (`memory -> GO:0007613` is a right denotation of a thing that is not a
    Pathway). This is a THIRD defect axis, distinct from grounding completeness (does an id exist)
    and from specificity (is the claim too broad), and it gets its own partition for the same reason
    those do: one mechanism over three different errors took six blind-audit rounds to untangle.

    Checks both endpoint positions. Pathway is the SUBJECT of PathOut and the OBJECT of RecPath, and
    a subject-only check counted 1,908 of the 2,130 affected served triples — the frame error the
    licensing audit caught before sampling.

    Diverted rows carry `_class_membership_reject` naming the side, class and CURIE, so the drops
    remain inspectable evidence rather than silent losses."""
    dl = denylist if denylist is not None else class_denylist()
    if not dl:
        return list(edges), []
    loadable, audit = [], []
    for e in edges:
        bad = []
        for side in ("src", "dst"):
            cls = e.get(f"{side}_class") or e.get(f"{side}_label")
            cur = e.get(f"{side}_grounding") or e.get(f"{side}_id")
            if cls and cur and cur in dl.get(str(cls), ()):
                bad.append(f"{side}:{cls}:{cur}")
        if bad:
            audit.append({**e, "_class_membership_reject": bad})
        else:
            loadable.append(e)
    return loadable, audit


def partition_by_provenance(groups: dict) -> tuple:
    """Split AGGREGATED groups into (primary_evidenced, attributed_only).

    P2 corroboration-inflation guard. An ``attributed_only`` group has ``provenance_class ==
    'secondary'`` — EVERY supporting sentence is an attributed restatement of another paper ("Smith
    et al. reported ..."), so its apparent multi-PMID corroboration is INFLATED: one underlying
    primary finding restated across N citing papers reads as N independent edges. These are diverted
    from the primary-evidence graph (audit-only, never silently dropped — the bridge-hypothesis
    discipline applied to the citation axis). A group with >=1 primary supporting sentence stays in
    the primary graph (and still carries ``primary_support`` so partial inflation is visible)."""
    primary, attributed = {}, {}
    for key, g in groups.items():
        if g.get("provenance_class") == "secondary":
            attributed[key] = g
        else:
            primary[key] = g
    return primary, attributed


# NOTE: the old ``load_mesh_cache`` lived here and read ONLY the ``mesh`` key of
# artifacts/pubmed_mesh_cache.jsonl — silently dropping the ``pub_types`` in the very same file. It is
# DELETED, not deprecated: ``src.paper_node.PaperStore.from_mesh_cache`` is now the single reader of that
# file and it takes BOTH keys. Two readers of one file, each seeing a different half of it, is precisely
# the drift that made study_type_rank read None on 100% of served edges.


def load_refmap_cache(path: str) -> dict:
    """Load a ref-map JSONL (one ``{"pmid": <citing>, "refs": {"30": {"pmid", "doi", "citation"}}}``
    per line) into ``{citing_pmid -> {marker_label -> {...}}}`` for ``aggregate_edges(..., refmap=...)``.
    Opt-in (mirrors ``load_pubtypes_cache``); when ``--refmap-cache`` is absent the loader is never
    called and ``citation_context`` stores the raw ``[30]`` marker strings only. Build a ref-map from
    stored JATS XML via ``download_pmc_fulltext.parse_jats_references`` (the deferred follow-up)."""
    out: dict = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            pmid = d.get("pmid")
            if pmid:
                out[str(pmid)] = dict(d.get("refs") or {})
    return out


def build_statements(edges: list, pubtypes: dict | None = None, mesh: dict | None = None,
                     refmap: dict | None = None, papers: "PaperStore | None" = None) -> list:
    groups = aggregate_edges(edges, pubtypes=pubtypes, mesh=mesh, refmap=refmap, papers=papers)
    # T8: compute the cross-group contradiction map ONCE (only when the switch is on; empty otherwise,
    # so merge_statement's default-off path is unchanged and no extra work runs by default).
    cmap = contradiction_map(groups) if conflict_surfacing_enabled() else {}
    return [merge_statement(k, ev, contradiction=cmap.get(k)) for k, ev in groups.items()]


# Schema: per-label id-uniqueness constraints (Task 3, 2026-07-02).
# Every node is MERGEd on a stable `id` (the CURIE when grounded, else the surface name). A uniqueness
# constraint on `id` per NodeClass label makes that MERGE index-backed and forbids duplicate-id nodes
# (races / re-runs / mixed groundings). `CREATE CONSTRAINT ... IF NOT EXISTS` is idempotent, so a load
# can ensure the schema at startup and re-running never errors. Positive-system: constrain EVERY label.
SHARED_LABEL = "Entity"

# Node identity is the accession. One registry was prefixed two ways — `UniProt:`
# and `UniProtKB:` — and the split correlated with node_class, so the same protein minted two
# nodes. Measured: 188 accessions carry >1 class; a blind, family-independent pass judged 82.4%
# of them GENUINELY DUAL-ROLE (n=188), 96.3% on the served population. The dominant group is
# ligand-gated ion channels (GABA-A, nicotinic AChR, NMDA/AMPA/kainate, P2X, TRP, glycine), which
# bind a ligand AND conduct ions — both typings true. Deleting one typing would delete 155 true
# facts to remove 33 false ones, the recall-catastrophic shape that retired four gates here.
# MOVED TO src/curie_identity.py ON 2026-08-03. It used to be DEFINED here, in a script
# reachable only at load time, so every other layer that read a CURIE inherited the un-canonical
# form. That is how intersecting the mirror's Receptor and TranscriptionFactor CURIE sets returned
# 0 BY CONSTRUCTION and got reported as biology in STATUS item 23 and main.tex. Re-exported under
# the original name so existing callers and tests are unaffected.
from src.curie_identity import REGISTRY_ALIASES as _CURIE_CANON  # noqa: E402,F401
from src.curie_identity import canonical_curie  # noqa: E402,F401


def schema_constraint_statements(labels=None) -> list:
    """Idempotent id-uniqueness constraints, deterministically ordered.

     THE GLOBAL `:Entity(id)` constraint is the one that enforces identity. Per-label constraints
    cannot: they permit the same id under two labels, which is exactly how one accession became two
    nodes. The per-label constraints are RETAINED — they remain true under the new scheme and they
    index each label — but they are no longer the identity guarantee."""
    names = sorted(_LABELS if labels is None else labels)
    return [
        f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:`{SHARED_LABEL}`) REQUIRE n.id IS UNIQUE"
    ] + [
        f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:`{lbl}`) REQUIRE n.id IS UNIQUE"
        for lbl in names
    ]


def ensure_schema(session, labels=None) -> int:
    """Run the id-uniqueness constraints once (at load startup, before the merge loop). Returns the
    count applied. Idempotent — safe on every load."""
    stmts = schema_constraint_statements(labels)
    for cypher in stmts:
        session.run(cypher)
    return len(stmts)


# (:Paper) provenance nodes — the PAPER-FACT lane.
# DELIBERATELY SEPARATE from the spine-NodeClass schema above. A Paper is keyed on `pmid` (not `id`) and
# is NOT a member of spine_ontology.NodeClass, because NodeClass enumerates the legal ENDPOINTS of a
# spine edge and no spine edge may ever point at a Paper. There is no (:Claim) reification and no
# [:SUBJECT]/[:OBJECT] indirection: the claim stays a DIRECT edge and every existing traversal keeps its
# hop count. (:Paper) hangs off the side, joined on the foreign key the edge already carries — e.ev_pmids.
def ensure_paper_schema(session) -> int:
    """Idempotent ``(:Paper).pmid`` uniqueness constraint. Run once at load startup, before the Paper
    MERGE loop, so the MERGE is index-backed and a re-run can never fork a duplicate Paper."""
    stmts = paper_schema_statements()
    for cypher in stmts:
        session.run(cypher)
    return len(stmts)


def merge_paper_nodes(session, store: PaperStore) -> int:
    """MERGE one ``(:Paper)`` per PMID in ``store``. Idempotent (MERGE on pmid + coalesce-SET), so
    re-running converges and a later enrichment pass never NULLs a field an earlier pass populated."""
    n = 0
    for cypher, params in paper_merge_statements(store):
        session.run(cypher, **params)
        n += 1
    return n


def verify_paper_coverage_live(session) -> list:
    """THE TRIPWIRE, against the LIVE graph: every relationship's ``ev_pmids[]`` must resolve to a
    ``(:Paper)``. Returns the orphan PMIDs (empty == the invariant holds)."""
    rec = session.run(orphan_pmids_query()).single()
    return list(rec["orphan_pmids"]) if rec else []


def resolve_paper_store(edges: list, *, paper_store: str | None, mesh_cache: str | None) -> PaperStore:
    """The paper facts for ``edges`` — REQUIRED, never optional.

    Precedence: an existing ``--paper-store`` JSONL (the migration's output) is authoritative. Failing
    that, the store is built on the fly from ``--mesh-cache`` so a load is never blocked on a migration
    that has not run yet — but it is built with TOTAL coverage (``PaperStore.for_edges`` mints an
    un-enriched stub Paper for every cited PMID the cache does not know), so the structural invariant
    holds either way and ``assert_paper_coverage`` cannot be satisfied by accident. If NEITHER exists we
    fail loud rather than degrade to "no paper facts" — that degradation IS the bug this lane fixes."""
    if paper_store and os.path.exists(paper_store):
        store = load_paper_store(paper_store)
        print(f"paper store      : {len(store)} (:Paper) nodes ({paper_store})")
        return store
    if mesh_cache and os.path.exists(mesh_cache):
        store = PaperStore.for_edges(edges, mesh_cache=mesh_cache)
        print(f"paper store      : {len(store)} (:Paper) nodes derived from {mesh_cache} "
              f"(no {paper_store}; run scripts/migrate_paper_nodes.py to materialize it)")
        return store
    raise SystemExit(
        f"ERROR: no (:Paper) store. Looked for --paper-store {paper_store!r} and "
        f"--mesh-cache {mesh_cache!r}.\n"
        f"The per-PMID paper facts (mesh, pub_types, and the STREAM-3ii study_design/sample_size/"
        f"assay_tier) are REQUIRED — running without them is the silent failure this node exists to "
        f"prevent (study_type_rank was None on 100% of served edges).\n"
        f"    python scripts/migrate_paper_nodes.py --edges <edges> --out {PAPER_STORE}")


def _run_traversals(session) -> None:
    print("\n--- node label counts ---")
    cy, pa = q.node_label_counts()
    for rec in session.run(cy, **pa):
        print(f"  {rec['label']:<12} {rec['n']}")
    print("--- relationship type counts ---")
    cy, pa = q.edge_type_counts()
    for rec in session.run(cy, **pa):
        print(f"  {rec['edge_type']:<24} {rec['n']}")
    print("--- densest metabolite hub (distinct producers x distinct receptors) ---")
    cy, pa = q.densest_metabolite_hub(5)
    for rec in session.run(cy, **pa):
        print(f"  {rec['metabolite']:<26} producers={rec['producers']} receptors={rec['receptors']} density={rec['density']}")
    print("--- 4-hop traversals through the densest hub ---")
    cy, pa = q.four_hop_through_densest_hub(25)
    for rec in session.run(cy, **pa):
        print(f"  {rec['microbe']} -> {rec['hub']} -> {rec['receptor']} -> {rec['pathway']}")
    cy, pa = q.four_hop_paths(2000)
    total = len(list(session.run(cy, **pa)))
    print(f"--- total connected Microbe->Metabolite->Receptor->Pathway traversals: {total} ---")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--edges", default=SPINE_EDGES_VERIFIED)
    # No hardcoded URI default. This used to default to
    # `neo4j://localhost:7687`, which on this machine is `neo4j` — NOT the served graph.
    # The served graph is `neo4j` on:7688. A default that silently points a WRITE at
    # the wrong database is the same shape as the automaton-version pin that shipped three times:
    # correct code, wrong target, and nothing in the output says so. Caught by hand on 2026-08-04
    # while merging the cytokine increment; the next person would not necessarily catch it.
    # Required now — set NEO4J_URI or pass --uri. `--dry-run` never connects and so never needs it.
    ap.add_argument("--uri", default=os.environ.get("NEO4J_URI"))
    ap.add_argument("--user", default=os.environ.get("NEO4J_USER", "neo4j"))
    ap.add_argument("--password", default=os.environ.get("NEO4J_PASSWORD", ""))
    ap.add_argument("--database", default=os.environ.get("NEO4J_DATABASE", "neo4j"))
    ap.add_argument("--dry-run", action="store_true", help="validate + plan; no connection")
    ap.add_argument("--wipe", action="store_true", help="DETACH DELETE all nodes before load")
    ap.add_argument("--traverse", action="store_true", help="run read-only traversals after load")
    ap.add_argument("--no-specificity-gate", action="store_true",
                    help="bypass the W3-D3 specificity gate (load broad/mis-grounded edges too)")
    ap.add_argument("--no-class-gate", action="store_true",
                    help="bypass the TIER-1b class-membership denylist "
                         "(data/pathway_class_denylist.json). Present for A/B measurement of the "
                         "gate's own effect; the gate is ON by default because its false-drop rate "
                         "is measured (0/60 [0%%, 6.0%%], blind, family-independent).")
    ap.add_argument("--no-provenance-gate", action="store_true",
                    help="bypass the P2 citation-provenance gate (load attributed-only/SECONDARY "
                         "triples into the primary graph too; they always carry e.provenance anyway)")
    ap.add_argument("--allow-ungrounded", action="store_true",
                    help="bypass the grounding gate (load edges with ungrounded endpoints too; "
                         "default is strict — both src_grounding and dst_grounding must be present "
                         "and non-null, else the edge is diverted to audit-only)")
    ap.add_argument(
        "--pubtypes-cache",
        default=None,
        help="JSON cache (pmid -> [PublicationType,...]) from a PubMed efetch "
        "enrichment; activates the study_type_rank signal. The LOAD reads this "
        "cache only and never hits the network. Build it first with "
        "--enrich-pubtypes (one-liner: "
        "`python scripts/neo4j_load_spine.py --enrich-pubtypes "
        "--pubtypes-cache artifacts/pubtypes.json --dry-run`).",
    )
    ap.add_argument(
        "--enrich-pubtypes",
        action="store_true",
        help="EXPLICIT fetch step: call NCBI efetch for every edge PMID, write "
        "--pubtypes-cache, then proceed. This is the only path that touches the "
        "network; loading itself never does.",
    )
    ap.add_argument(
        "--paper-store",
        default=PAPER_STORE,
        help="(:Paper) node store JSONL (scripts/migrate_paper_nodes.py output) — THE source of the "
        "per-PMID paper facts (mesh, pub_types, and the nullable STREAM-3ii study_design / sample_size "
        "/ assay_tier / tier_evidence_span). REQUIRED: the load MERGEs one (:Paper) per cited PMID and "
        "reads the scoring signals out of it. When this file does not exist the store is derived from "
        "--mesh-cache instead; when NEITHER exists the load FAILS rather than silently scoring without "
        "paper facts.",
    )
    ap.add_argument(
        "--mesh-cache",
        default=MESH_CACHE,
        help="MeSH cache JSONL (one {pmid, mesh:[...], pub_types:[...]} per line, e.g. "
        "artifacts/pubmed_mesh_cache.jsonl). FALLBACK source for the (:Paper) store when --paper-store "
        "does not exist yet. Read-only, never hits the network. NOTE: this file also carries pub_types, "
        "which the old --mesh-cache path silently dropped (it read only the `mesh` key); the (:Paper) "
        "store now carries BOTH.",
    )
    ap.add_argument(
        "--refmap-cache",
        default=None,
        help="ref-map JSONL (pmid -> {marker_label -> {pmid,doi,citation}}) built from stored JATS "
        "XML via download_pmc_fulltext.parse_jats_references — resolves inline [30] markers in "
        "e.citation_context to the cited PMID. Read-only, never hits the network. When absent, "
        "citation_context stores the raw marker strings only.",
    )
    args = ap.parse_args(argv)

    edges = list(read_jsonl(args.edges))

    # --- I2 microbe-derived-source fence (graph assembly, runs on the FULL edge set) --------- #
    # A Metabolite-[INHIBITS|ACTIVATES|MODULATES]->Enzyme edge is kept only if the metabolite traces
    # to a Microbe-[PRODUCES|CONVERTS]->Metabolite origin; a host/dietary metabolite inhibiting a host
    # enzyme is generic feedback biology, not the microbe->host interface. Inert on the current frozen
    # graph (0 Metabolite->Enzyme edges) — this bites only on the NEXT extraction that fires the I2 lane.
    # Premise check before any set-dependent gate runs. See src/load_premise.py.
    # The I2 fence below reasons over the WHOLE edge set; fed one lane it deleted 4,492 MetEnz
    # edges and logged them as "host-derived". This refuses that input instead of explaining it.
    from src.load_premise import check_load_premise  # noqa: E402
    _premise = check_load_premise(edges)
    if _premise:
        print("[ABORT] SET-DEPENDENT GATE PREMISE NOT SATISFIED BY THIS INPUT:\n  "
              + "\n  ".join(_premise)
              + "\n A gate that reasons over a population cannot tell 'this population is "
                "degenerate' from 'you gave me part of the population'.", file=sys.stderr)
        return 2

    _pre_fence = len(edges)
    edges = apply_microbe_source_fence_dicts(edges)
    if len(edges) != _pre_fence:
        print(f"I2 source fence   : dropped {_pre_fence - len(edges)} host-derived Metabolite->Enzyme edge(s)")

    # --- OPT-IN study-type enrichment (separate from the load) -------------- #
    pubtypes: dict | None = None
    if args.enrich_pubtypes:
        if not args.pubtypes_cache:
            print("ERROR: --enrich-pubtypes requires --pubtypes-cache PATH.", file=sys.stderr)
            return 2
        all_pmids = sorted({e["pmid"] for e in edges if e.get("pmid")})
        print(f"enriching pubtypes for {len(all_pmids)} distinct PMIDs via NCBI efetch ...")
        api_key = os.environ.get("NCBI_API_KEY") or None
        pubtypes = fetch_publication_types(
            all_pmids, cache_path=args.pubtypes_cache, api_key=api_key
        )
        print(f"pubtypes resolved: {len(pubtypes)} / {len(all_pmids)} PMIDs "
              f"(cache: {args.pubtypes_cache})")
    elif args.pubtypes_cache:
        pubtypes = load_pubtypes_cache(args.pubtypes_cache)
        print(f"pubtypes cache    : {len(pubtypes)} PMIDs ({args.pubtypes_cache})")

    # --- (:Paper) node store — REQUIRED, not an optional kwarg ------------------ #
    # The per-PMID paper facts now arrive as a STORE, resolved once, and the load MERGEs a (:Paper) node
    # per cited PMID. This is the structural fix for the forgettable-kwarg bug: `aggregate_edges` used to
    # take `mesh=` / `pubtypes=` as optional arguments, and `build_served_graph` passed NEITHER — so
    # study_type_rank read None on 100% of served edges while the data sat on disk. A store you must
    # resolve (and a node you must MATCH) cannot be omitted the way a kwarg can.
    papers = resolve_paper_store(edges, paper_store=args.paper_store, mesh_cache=args.mesh_cache)
    print(f"paper facts      : {papers.enrichment_summary()}")

    # --- OPT-IN ref-map enrichment (resolve [30] -> cited PMID; read-only cache) --- #
    refmap: dict | None = None
    if args.refmap_cache:
        refmap = load_refmap_cache(args.refmap_cache)
        print(f"refmap cache      : {len(refmap)} citing PMIDs ({args.refmap_cache})")

    # --- Grounding gate: divert edges with ungrounded endpoints to audit-only (default strict) --- #
    if not args.allow_ungrounded:
        edges, ungrounded_audit = partition_by_grounding(edges)
        if ungrounded_audit:
            ug_path = Path(args.edges).with_name(
                Path(args.edges).stem + ".audit_only_ungrounded.jsonl")
            with ug_path.open("w", encoding="utf-8") as f:
                for e in ungrounded_audit:
                    f.write(json.dumps(e) + "\n")
            print(f"grounding gate   : {len(ungrounded_audit)} edges diverted to audit-only "
                  f"(ungrounded endpoints) -> {ug_path}")

    # --- TIER-1b class-membership gate: divert correctly-grounded, wrong-CLASS endpoints ----- #
    # Runs AFTER grounding (an ungrounded row has no CURIE to check) and BEFORE specificity, so the
    # three defect axes stay separately attributable in the logs. No-ops when the denylist file is
    # absent — a missing denylist means nothing was licensed to drop.
    if not args.no_class_gate:
        edges, class_audit = partition_by_class_membership(edges)
        print(f"class gate       : {len(class_audit)} edges diverted to audit-only "
              f"(correct grounding, wrong node class)")
        if class_audit:
            cpath = Path(args.edges).with_name(
                Path(args.edges).stem + ".audit_only_class_membership.jsonl")
            with cpath.open("w", encoding="utf-8") as f:
                for e in class_audit:
                    f.write(json.dumps(e) + "\n")
            print(f"class-gate audit-only edges -> {cpath}")

    # --- specificity gate: divert broad / mis-grounded edges to audit-only ----------- #
    if not args.no_specificity_gate:
        edges, audit_only = partition_by_specificity(edges)
        print(f"specificity gate : {len(audit_only)} edges diverted to audit-only "
              f"(broad MONDO/DOID outcome, generic surface, or mis-typed grounding)")
        if audit_only:
            audit_path = Path(args.edges).with_name(Path(args.edges).stem + ".audit_only_broad.jsonl")
            with audit_path.open("w", encoding="utf-8") as f:
                for e in audit_only:
                    f.write(json.dumps(e) + "\n")
            print(f"audit-only edges -> {audit_path}")

    # TRIPWIRE (mandatory, fails loud): every edge that will be LOADED must have a (:Paper) for EVERY
    # pmid in its ev_pmids[]. Runs on the POST-GATE set — the edges that actually become relationships —
    # and BEFORE any network write, so a broken paper-fact join can never reach the graph. A missing
    # Paper means study_type_rank / study_design / sample_size / assay_tier would silently read None for
    # that edge, which is the failure this whole lane exists to make impossible.
    assert_paper_coverage(edges, papers, context=f"neo4j_load_spine({args.edges})")

    groups = aggregate_edges(edges, pubtypes=pubtypes, refmap=refmap, papers=papers)

    # --- P2 citation-provenance gate: divert attributed-only (SECONDARY) triples to audit-only ----- #
    # Elastic-provenance (EVIDENCE_GRAPH_LOAD_SECONDARY): when ON, SKIP the divert — SECONDARY triples LOAD
    # too, demoted+tagged (e.provenance_tier='SECONDARY'). Default OFF = byte-for-byte current divert.
    if load_secondary_enabled():
        n_secondary = sum(1 for g in groups.values() if g.get("provenance_class") == "secondary")
        print(f"provenance gate  : EVIDENCE_GRAPH_LOAD_SECONDARY on — {n_secondary} SECONDARY triples KEPT "
              f"(demoted+tagged e.provenance_tier='SECONDARY'), not diverted")
    elif not args.no_provenance_gate:
        groups, attributed_only = partition_by_provenance(groups)
        print(f"provenance gate  : {len(attributed_only)} attributed-only (SECONDARY) triples diverted "
              f"from the primary graph (every supporting sentence is an attributed restatement — "
              f"corroboration-inflation guard)")
        if attributed_only:
            sec_path = Path(args.edges).with_name(Path(args.edges).stem + ".secondary_attributed.jsonl")
            with sec_path.open("w", encoding="utf-8") as f:
                for (src_class, src_id, rel, dst_class, dst_id), g in attributed_only.items():
                    f.write(json.dumps({
                        "src_class": src_class, "src": g["src_name"], "edge_type": rel,
                        "dst_class": dst_class, "dst": g["dst_name"],
                        "src_grounding": g.get("src_grounding"), "dst_grounding": g.get("dst_grounding"),
                        "pmids": g["pmids"], "pmid_support": len(g["pmids"]),
                        "primary_support": g["primary_support"], "provenance": g["provenance"],
                    }) + "\n")
            print(f"attributed-only  -> {sec_path}")

    # T8 conflict surfacing (default-OFF via EVIDENCE_GRAPH_CONFLICT_SURFACING): stamp the descriptive
    # contradiction scalars on signed edges + report the build-time contradiction rate (the direction
    # review's V1 trigger metric — ship the heavier surfacing only if it clears ~3%). Off by default ->
    # cmap is empty and the served merge params are byte-for-byte the pre-T8 shape.
    _surface = conflict_surfacing_enabled()
    if _surface or conflict_report_enabled():
        cmap = contradiction_map(groups)
        # NOT only signed: find_contradictions now also flags mechanistic opposites (ACTIVATES/INHIBITS,
        # ACTIVATES/ANTAGONIZES, INHIBITS/PROMOTES), so pass ALL edge dicts, not just the signed lane
        # (BROKEN #6 fix, 2026-07-16).
        edge_dicts = [
            {"src_id": src_id, "dst_id": dst_id, "edge_type": rel, "pmids": g.get("pmids", [])}
            for (src_class, src_id, rel, dst_class, dst_id), g in groups.items()]
        _mode = "surfacing" if _surface else "report-only (rate measured, edges NOT stamped)"
        print(f"conflict {_mode}: contradiction_rate={contradiction_rate(edge_dicts)} "
              f"({sum(1 for v in cmap.values() if v.contradicted)} contradicted / "
              f"{len(cmap)} contradiction-eligible triples)")
    else:
        cmap = {}
    # merge_statement stamps the contradiction scalars ONLY when surfacing is on (see the
    # `_stamp_conflict` guard in merge_statement). Under report-only mode cmap is populated for the
    # rate print above but the served edges are byte-for-byte the pre-T8 shape (never mutated).
    statements = [merge_statement(k, ev, contradiction=cmap.get(k)) for k, ev in groups.items()]
    # T7 build-time degeneracy tripwire (DEFAULT-OFF via EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE): fail loud
    # BEFORE any network write if the strength score collapsed onto one modal value while its
    # corroboration inputs vary (a weight masquerading as a signal). Off by default so a legitimately
    # thin single-PMID corpus loads unchanged; the honest-thin-data guard (input_signals) also skips
    # a corpus whose corroboration counts are themselves uniform.
    if statements:
        assert_strength_not_degenerate(
            scores=[p["strength_score"] for _, p in statements],
            input_signals=[(p.get("primary_support") or p.get("pmid_support") or 0)
                           for _, p in statements],
            enabled=modal_tripwire_enabled_by_default())
    print(f"edges in         : {len(edges)}")
    print(f"distinct triples : {len(statements)}")
    print(f"target           : {args.uri or '(unset)'} (db={args.database}, user={args.user})")

    if args.dry_run:
        print("[dry-run] validated; not connecting.")
        return 0
    # A write must name its target. No default — see the --uri argument comment.
    if not args.uri:
        print("ERROR: no Neo4j URI. This script WRITES; it will not guess a target.\n"
              "       Set NEO4J_URI or pass --uri explicitly.\n"
              "       On this machine two graphs run and they are NOT interchangeable:\n"
              "         neo4j://localhost:7688 -> neo4j (THE SERVED GRAPH)\n"
              "         neo4j://localhost:7687 -> neo4j (older; was the silent default)\n"
              "       Confirm with: docker ps --format '{{.Names}} | {{.Ports}}'",
              file=sys.stderr)
        return 2
    if not args.password:
        print("ERROR: set NEO4J_PASSWORD (or --password).", file=sys.stderr)
        return 2

    from neo4j import GraphDatabase
    driver = GraphDatabase.driver(args.uri, auth=(args.user, args.password))
    try:
        driver.verify_connectivity()
        with driver.session(database=args.database) as session:
            if args.wipe:
                # BATCHED. A single-transaction whole-graph delete OOMs: measured 2026-08-02 on a
                # 68,963-node / 55,480-rel graph against the container's DEFAULT heap (unset ->
                # JVM heuristic ~984 MiB old-gen), raising
                # Neo.TransientError.General.OutOfMemoryError at the NEXT statement. The delete
                # transaction rolled back, so nothing was actually removed — the failure looked
                # like a load failure and was a wipe failure. Peak heap for a single-tx delete
                # scales with the GRAPH; batched it scales with the BATCH.
                # `CALL {} IN TRANSACTIONS` is only legal in an auto-commit transaction, which is
                # what session.run() opens — do NOT move this inside an explicit tx.
                # Bounded limit-loop, not `IN TRANSACTIONS` (2026-08-03, after the second OOM).
                # `MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS` batches the
                # inner WRITES but the outer `MATCH (n)` is still ONE query streaming every node in
                # the graph, so peak heap scales with the GRAPH, not the batch. It OOM'd on a
                # 68,700-node graph against the default ~984 MiB heap, having deleted ~60,000
                # (:Paper) nodes first — leaving the graph half-wiped with its paper-fact join gone.
                # THIRD OOM, 2026-08-03. The paragraph above was WRONG and this is its
                # correction. It claimed the LIMIT-loop made "peak heap a function of the batch
                # size alone" — and the loop still OOM'd, leaving the graph in exactly the
                # half-wiped state the paragraph asserts it "cannot" produce: 8,700 nodes and
                # 53,119 relationships, every (:Paper) gone.
                #
                # The bound was on the WRONG UNIT. `$batch` counts NODES; peak heap is driven by
                # the RELATIONSHIPS those nodes drag in, and the two are not proportional here.
                # (:Paper) nodes are isolated — `ev_pmids[]` on the edge is the join, so no Paper
                # carries an edge. The planner therefore drains all ~61k cheap isolated Papers
                # first, which is why the loop reports healthy progress, and then hits the ~8.7k
                # entity nodes that hold ALL 53,119 relationships. One batch of 5,000 of THOSE
                # pulls tens of thousands of relationships into a single transaction. The batch
                # number never changed; the cost per batch rose ~50x at the boundary.
                #
                # So: delete RELATIONSHIPS in bounded batches FIRST, then the now-isolated nodes.
                # Both loops are then bounded by the quantity that actually consumes heap, and
                # `DELETE r` on a relationship cannot cascade.
                print("--wipe: bounded LIMIT-loop, relationships first, then nodes...")
                _WIPE_BATCH = 5000
                for _what, _q in (
                    ("relationships",
                     "MATCH -[r]-> WITH r LIMIT $b DELETE r RETURN count(*) AS c"),
                    ("nodes",
                     "MATCH (n) WITH n LIMIT $b DETACH DELETE n RETURN count(*) AS c"),
                ):
                    _rounds, _done = 0, 0
                    while True:
                        rec = session.run(_q, b=_WIPE_BATCH).single()
                        got = rec["c"] if rec else 0
                        if not got:
                            break
                        _rounds += 1
                        _done += got
                        if _rounds % 5 == 0:
                            print(f"  wiped ~{_done:,} {_what} ...")
                        if _rounds > 100_000:
                            raise SystemExit(
                                f"--wipe: refusing to loop forever; {_what} not draining")
                    print(f"  {_what}: {_done:,} deleted")
                # Verify the wipe actually emptied the graph. Without this the loader cannot tell
                # "wiped" from "delete silently rolled back", which is exactly the state that
                # produced the 2026-08-02 incident.
                left = session.run("MATCH (n) RETURN count(n) AS c").single()["c"]
                if left:
                    raise SystemExit(
                        f"ERROR: --wipe left {left} node(s) behind; the delete did not commit. "
                        f"Refusing to load onto a partially-wiped graph.")
                print("--wipe: verified empty (0 nodes)")
            ncon = ensure_schema(session)  # Task 3: idempotent id-uniqueness constraint per node label
            ncon += ensure_paper_schema(session)  # (:Paper).pmid IS UNIQUE — keyed on pmid, not id
            print(f"schema           : {ncon} id-uniqueness constraints ensured")
            # (:Paper) nodes FIRST, so the paper-fact join is satisfiable the moment an edge exists.
            npapers = merge_paper_nodes(session, papers)
            print(f"paper nodes      : {npapers} (:Paper) MERGEd (idempotent on pmid)")
            for cypher, params in statements:
                session.run(cypher, **params)
            # THE TRIPWIRE, re-asserted against the LIVE graph: no relationship may cite a pmid with no
            # (:Paper). The offline assert above proves it for THIS load; this proves it for the graph as
            # a whole (including edges a previous load left behind).
            orphans = verify_paper_coverage_live(session)
            if orphans:
                raise SystemExit(
                    f"ERROR: paper-fact join BROKEN in the live graph — {len(orphans)} cited PMID(s) "
                    f"have no (:Paper) node: {', '.join(map(str, orphans[:12]))}"
                    f"{' ...' if len(orphans) > 12 else ''}\n"
                    f"Re-run scripts/migrate_paper_nodes.py over every edge file this graph was loaded "
                    f"from, then re-verify.")
            print("paper join: OK — every e.ev_pmids[] resolves to a (:Paper)")
            n = session.run("MATCH (n) RETURN count(n) AS c").single()["c"]
            r = session.run("MATCH ()-[x]->() RETURN count(x) AS c").single()["c"]
            print(f"graph now        : {n} nodes, {r} relationships")
            if args.traverse:
                _run_traversals(session)
    finally:
        driver.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

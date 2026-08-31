"""Provenance-preserving extraction pipeline for the Metabolite-Receptor Spine.

The corrected flow — the extractor only ever sees verbatim source sentences, never
an LLM distillation:

    harvest -> [corpus acquisition / dedup] -> embedding index over source
    sentences -> retrieve candidate spans -> relation extraction on the VERBATIM
    sentence (single-sample generative classification in the locked teacher; the
    N-sample self-consistency path is retained but not the production config) ->
    deterministic domain/hygiene gates + ontology-grounding -> typed SpineEdge with
    PMID + exact span -> Neo4j

This module exposes the choke-point assembler (``emit_edge`` → ``validate_edge``) used by
the relation extractor, plus ``PIPELINE``: a COARSE capability/status manifest (not the runtime
graph). All ten stages are LIVE as of the v23 pass (see src.config.CORPUS_COUNTS for corpus size, dict-first grounded
NER over ``mirror_v3``, the locked 2-pass teacher). The authoritative per-stage status + live
module map live in `the project documentation`; run ``python -m src.spine_pipeline`` to print this
summary.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from src.artifact_utils import read_jsonl
from src.grounding_specificity import endpoint_specificity_reasons, production_semantic_config
from src.provenance_atom import (
    compute_sentence_sha1,
    provenance_admitted,
    verify_provenance_via_corpus,
)
from src.spine_ner import extract_spine_entities as _spine_ner_extract
from src.config import CORPUS_PAPERS, CORPUS_PAPERS_FULLTEXT
from src.spine_ontology import (
    EdgeType,
    NodeClass,
    OntologyError,
    SpineEdge,
    SpineNode,
    validate_edge,
)


class StageStatus(str, Enum):
    LIVE = "LIVE"        # ported engine code, works as-is for the spine
    PARTIAL = "PARTIAL"  # works for some entity classes; needs spine extension
    PENDING = "PENDING"  # spine-specific, not yet implemented


@dataclass(frozen=True)
class Stage:
    name: str
    status: StageStatus
    module: str
    note: str


# Coarse capability manifest (NOT the runtime graph). Authoritative per-stage status + the live
# module map live in the project documentation; this tuple is a quick `python -m src.spine_pipeline`
# status print. Corpus figures come from src.config.CORPUS_COUNTS (single source of truth,
# guarded by tests/test_corpus_counts.py) — never re-type a literal here.
PIPELINE: tuple[Stage, ...] = (
    Stage("harvest", StageStatus.LIVE, "src.harvest_pubmed",
          f"11-signal-block union (spine_five_axes_plus_v1), all years; {CORPUS_PAPERS:,} papers (v23)."),
    Stage("full_text_fetch", StageStatus.LIVE, "src.download_pmc_fulltext",
          f"efetch JATS pivot; body-only, {CORPUS_PAPERS_FULLTEXT:,} OA full texts (38.0% of harvest)."),
    Stage("sentence_segmentation", StageStatus.LIVE, "src.text_ner_minerva.split_sentences",
          "Split abstract / full text into source sentences carrying PMID + offsets."),
    Stage("embedding_index", StageStatus.PENDING, "src.feature_retrieval",
          "Radiomics-era dense-retrieval module; UNWIRED — no production importer, NOT in the "
          "dict-first funnel (retained as legacy capability; not used to build the spine graph)."),
    Stage("candidate_retrieval", StageStatus.LIVE, "src.dict_ner + src.relational_prefilter",
          "Per-sentence dict co-mention pairs, then the relevance pre-filter (drops ~23% noise)."),
    Stage("entity_ner", StageStatus.LIVE, "src.dict_ner (+ src.spine_ner, src.hybrid_ner)",
          "Dict-first over the full mirror_v3 vocabulary (Aho-Corasick), grounded at match time; "
          "GLiNER open-vocab A2 pass optional, not wired."),
    Stage("relation_extraction", StageStatus.LIVE, "src.spine_relation + scripts.run_spine_batch",
          "2-pass Design B on the VERBATIM sentence; locked teacher = 1 greedy sample "
          "(gemini-3.5-flash, lenient, no-entailment). Production spend pending a valid API key."),
    Stage("grounding", StageStatus.LIVE, "src.grounding_mirror (src.config.CANONICAL_MIRROR)",
          "Offline SQLite mirror, exact-match-or-null (never hallucinated); null-recovery TODO."),
    Stage("edge_assembly", StageStatus.LIVE, "src.spine_ontology.validate_edge",
          "Build SpineEdge + enforce grammar & provenance gates."),
    Stage("neo4j_load", StageStatus.LIVE, "scripts.neo4j_load_spine",
          "Load validated edges into Neo4j (read-only spine query layer to follow)."),
)


def load_corpus(papers_jsonl: str) -> list[dict]:
    """LIVE — read a harvested papers JSONL into memory."""
    return list(read_jsonl(papers_jsonl))


class ProvenanceForgeryError(OntologyError):
    """The cited sentence is NOT a verbatim substring of the paper's local full text — a synthesized
    sentence stamped with a real PMID, the exact hole the ``sentence_sha1`` anchor cannot close (a
    forged sentence self-hashes trivially). Subclasses ``OntologyError`` so the pipeline's existing
    ``except OntologyError`` audit-routing catches it and drops the edge like any other provenance
    failure. Raised only when a ``corpus_lookup`` is supplied AND the paper's full text is present but
    the sentence is absent (fail-closed); abstract-only papers fall back to the relaxed sha1 check."""


def default_vocab_version() -> str:
    """The vocabulary generation an edge is being built against, read from the CANONICAL constants at
    call time (not import time) so an env override of EVIDENCE_GRAPH_MIRROR/EVIDENCE_GRAPH_AUTOMATON is reflected."""
    from pathlib import Path
    from src.config import CANONICAL_MIRROR, CANONICAL_AUTOMATON
    return f"{Path(CANONICAL_MIRROR).stem}+{Path(CANONICAL_AUTOMATON).stem}"


def default_gate_stack_version() -> str:
    """The gate-stack generation an edge is being built against.

    Read from ``EVIDENCE_GRAPH_GATE_STACK_VERSION`` at CALL time. When unset it resolves to the literal
    ``"unpinned"`` rather than None: an edge whose gate stack was never declared is a DIFFERENT
    fact from an edge with no stamp at all, and the served graph must be able to tell them apart.
    Silence here is what let the v23-vs-v25 automaton drift and the unrecorded
    ``EVIDENCE_GRAPH_JATS_PROSE_FAITHFUL`` corpus parse both go unnoticed until a measurement contradicted
    itself."""
    import os
    from src.hyperparams_config import FLAG_DEFAULTS
    return os.environ.get("EVIDENCE_GRAPH_GATE_STACK_VERSION") or str(FLAG_DEFAULTS["EVIDENCE_GRAPH_GATE_STACK_VERSION"])


def default_run_manifest_id() -> str:
    """The run this edge belongs to, from ``EVIDENCE_GRAPH_RUN_MANIFEST_ID`` at call time.

    Resolves to ``"unmanifested"`` when unset — same reasoning as
    ``default_gate_stack_version``. The runner sets it; a library caller that does not is
    recorded honestly instead of silently."""
    import os
    from src.hyperparams_config import FLAG_DEFAULTS
    return os.environ.get("EVIDENCE_GRAPH_RUN_MANIFEST_ID") or str(FLAG_DEFAULTS["EVIDENCE_GRAPH_RUN_MANIFEST_ID"])


def emit_edge(
    *,
    src_id: str,
    src_class: NodeClass,
    src_name: str,
    edge_type: EdgeType,
    dst_id: str,
    dst_class: NodeClass,
    dst_name: str,
    pmid: str,
    sentence: str,
    confidence: float = 0.0,
    figure_id: Optional[str] = None,
    r_value: Optional[float] = None,
    src_grounding: Optional[str] = None,
    dst_grounding: Optional[str] = None,
    provenance: str = "primary",
    doc_version: Optional[str] = None,
    corpus_lookup: Optional[Callable[[str], Optional[str]]] = None,
    vocab_version: Optional[str] = None,
    gate_stack_version: Optional[str] = None,
    run_manifest_id: Optional[str] = None,
    condition: Optional[str] = None,
    condition_kind: Optional[str] = None,
    substrate: Optional[str] = None,
) -> SpineEdge:
    """LIVE — assemble a SpineEdge and enforce the grammar + provenance gates.

    Raises ``spine_ontology.OntologyError`` on any violation. This is the single
    choke point every candidate edge passes through before it can reach Neo4j.

    ``src_grounding``/``dst_grounding`` are the verified CURIEs. When present, the
    node's ``node_id`` becomes the CURIE (the stable identity Neo4j MERGEs on, so a
    synonym graph collapses to one grounded node) and ``grounding`` is stored; absent,
    ``node_id`` falls back to the surface id. The grammar/provenance gates are unchanged.

    T12 (Domino A): ``provenance``/``doc_version`` are FROZEN at this choke point. Before,
    ``emit_edge`` never forwarded them, so the primary/secondary citation decision defaulted
    to ``"primary"`` and was silently re-derived at LOAD (``neo4j_load_spine``) — fragile,
    because the emit-time context that actually knows whether the sentence is the paper's own
    finding or an attributed restatement was thrown away. Forwarding them makes the stamp
    authoritative from construction; ``validate_edge`` still enforces the enum. Both default to
    the pre-T12 values, so an emit call with neither argument is byte-for-byte unchanged.
"""
    edge = SpineEdge(
        src=SpineNode(node_id=(src_grounding or src_id), node_class=src_class,
                      name=src_name, grounding=src_grounding),
        edge_type=edge_type,
        dst=SpineNode(node_id=(dst_grounding or dst_id), node_class=dst_class,
                      name=dst_name, grounding=dst_grounding),
        pmid=pmid,
        sentence=sentence,
        confidence=confidence,
        figure_id=figure_id,
        r_value=r_value,
        provenance=provenance,
        doc_version=doc_version,
        # P1.2: stamp the content anchor at the choke point so every emitted edge is re-verifiable.
        sentence_sha1=compute_sentence_sha1(sentence),
        # BUILD PROVENANCE: default to the CANONICAL constants so an edge is attributable
        # even when a caller forgets to pass them — an unstamped edge is the failure this closes. A
        # caller that knows better (a replay, a back-fill against an older vocabulary) overrides.
        vocab_version=vocab_version if vocab_version is not None else default_vocab_version(),
        # All three stamps always present. gate_stack_version and run_manifest_id
        # previously defaulted to None, so "the edge is stamped" was true of one field out of
        # three and an unattributable edge looked identical to an attributed one. They now
        # resolve from the environment at call time, exactly like vocab_version — see
        # default_gate_stack_version / default_run_manifest_id for what "unset" resolves to.
        gate_stack_version=(gate_stack_version if gate_stack_version is not None
                            else default_gate_stack_version()),
        run_manifest_id=(run_manifest_id if run_manifest_id is not None
                         else default_run_manifest_id()),
        # Pass-2 structured fields. `condition` is verbatim-span enforced by validate_edge below;
        # parameter here — adding it would imply a producer exists.
        condition=condition,
        condition_kind=condition_kind,
        substrate=substrate,
    )
    validate_edge(edge)
    # B6: sentence->paper forgery guard, choke-pointed here. Active ONLY when a corpus_lookup is
    # supplied.
    #
    # No production caller supplies one. Corrected 2026-07-30; the previous wording claimed "the
    # production extract loop passes one over the local table-free full text" and that was FALSE.
    # Measured by AST enumeration of all five production `emit_edge_specificity_gated` call sites
    # (scripts/run_spine_batch.py:681,776 · src/spine_relation.py:1470,1853,2269) — none passes
    # corpus_lookup; `paper_text_utils.build_corpus_lookup`, the only factory for such a callable,
    # is imported by tests/test_corpus_lookup.py alone. Every edge is therefore admitted under the
    # relaxed hash-integrity arm, and SHA-1 CANNOT catch fabrication: a synthesized sentence
    # self-hashes trivially (demonstrated — substituting an invented sentence yields a digest that
    # re-verifies as True). See the project documentation and §3.7.
    #
    # The code is correct and is kept. Wiring corpus_lookup here at emit time would make the forgery
    # check real, and the local JATS corpus needed to do it already exists — that remains a live,
    # CLAIM, keep the capability).
    #
    # When armed, it is fail-closed ONLY when the paper's full text is present and the sentence is
    # absent; abstract-only / uncached papers fall back to the relaxed sha1 check and are admitted,
    # so no real edge is lost. A rejection is a provenance violation -> raise.
    if corpus_lookup is not None:
        verdict = verify_provenance_via_corpus(
            pmid=pmid, sentence=sentence, sentence_sha1=edge.sentence_sha1, corpus_lookup=corpus_lookup)
        if not provenance_admitted(verdict):
            raise ProvenanceForgeryError(
                f"sentence->paper provenance REJECTED ({verdict}) for PMID {pmid!r}: the cited sentence "
                f"is not a verbatim substring of the paper's local full text.")
    return edge


def emit_edge_specificity_gated(*, specificity_gate: bool = True, **kwargs) -> tuple[SpineEdge, list]:
    """Emit-chokepoint wrapper that adds an AUDIT-ROUTED specificity tier over ``emit_edge`` (#3,
    gate-hardening 2026-06-29). Grammar + provenance remain the ONLY raising invariants — ``emit_edge``
    still raises ``OntologyError`` on a malformed/unprovenanced edge. Specificity is a TIERING gate: a
    generic / mis-typed / garbage-surface endpoint does NOT raise and is NOT dropped; the edge is built
    and returned alongside its ``endpoint_specificity_reasons`` so the caller writes non-empty-reason
    edges to the audit sidecar (``spine_edges.audit_only_broad.jsonl``) instead of the served
    ``spine_edges.jsonl`` — the project's audit-only discipline, moved one step earlier than the load
    gate (which stays as idempotent defense-in-depth). ``specificity_gate=False`` returns empty reasons
    for full parity with the pre-gate emit path (reversibility)."""
    edge = emit_edge(**kwargs)
    if not specificity_gate:
        return edge, []
    reasons = endpoint_specificity_reasons(
        src_grounding=kwargs.get("src_grounding"), src_surface=kwargs.get("src_name"),
        dst_grounding=kwargs.get("dst_grounding"), dst_surface=kwargs.get("dst_name"),
        src_class=kwargs.get("src_class"), dst_class=kwargs.get("dst_class"),
        semantic_config=production_semantic_config())
    return edge, reasons


def extract_spine_entities(sentence: str) -> list:
    """LIVE — delegate to the dictionary NER in ``src.spine_ner``, which serves all six
    spine classes (Microbe/Metabolite/Receptor/Pathway/Outcome/Drug). Microbe and Outcome
    are ALSO produced by ``src.text_ner_minerva``; the dictionary spans are the precision
    seed, composed with the model proposals at the orchestration layer (``src.hybrid_ner``).
    Returns ``list[spine_ontology.SpineEntitySpan]``; each span's ``text`` is the verbatim
    substring at its ``[start:end]`` offsets.
"""
    return _spine_ner_extract(sentence)


def describe() -> str:
    lines = ["Metabolite-Receptor Spine pipeline (status):"]
    for i, st in enumerate(PIPELINE, 1):
        lines.append(f"  {i:>2}. [{st.status.value:<7}] {st.name:<22} {st.module}")
        lines.append(f"      {st.note}")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    print(describe())

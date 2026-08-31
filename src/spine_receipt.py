"""evidence-graph-native provenance receipt layer (serve-time, 2026-07-16).

Reimplements the CONCEPT shared by the external ``prooflayer`` package — an edge-borne, re-checkable
provenance RECEIPT (a claim bound to its PMID + verbatim sentence + a content hash, verifiable back to
the source) — NATIVELY over the evidence graph's own provenance structure: ``provenance_atom``'s sha1 anchor and
the served-edge schema. "Native" is the point: nothing here imports the external proprietary package,
so a fresh environment can never fail on a missing ``prooflayer`` install (the exact hole the external

SERVE-TIME / AUDIT ONLY. A receipt is built OVER an already-assembled, already-gated edge; it asserts
no new edge and never gates extraction. It makes an edge's provenance INDEPENDENTLY re-checkable:

  * ``build_edge_receipt(edge)`` -> a receipt {claim, evidence(pmid, sentence, sentence_sha1),
    receipt_id}. The ``receipt_id`` binds the claim + pmid + the sentence's content hash (NOT the raw
    sentence — the sentence is bound through its sha1), so any tamper of a bound field is detectable.
  * ``verify_edge_receipt(receipt, corpus_lookup=?)`` -> a verdict via a three-check ladder:
      1. RECEIPT_ID_MISMATCH  — a claim/pmid/sha1 field was altered (the body no longer hashes to id).
      2. SENTENCE_TAMPERED    — the verbatim sentence no longer hashes to its stored anchor.
      3. FORGERY_SUSPECT      — (only when a local corpus is supplied) the sentence is not a verbatim
                                substring of the paper's full text: a fully self-consistent but
                                FABRICATED receipt, which hashing alone cannot catch — only the source.
    All checks pass -> VALID.

The corpus/forgery check reuses ``provenance_atom.verify_sentence_provenance`` (no network; the caller
supplies a ``pmid -> local full text`` lookup), so the receipt layer and the construction-time forgery
guard share ONE fidelity primitive.
"""
from __future__ import annotations

import hashlib
import json
from typing import Callable, Optional

from src.provenance_atom import (
    compute_sentence_sha1,
    provenance_admitted,
    verify_sentence_provenance,
)

RECEIPT_VERSION = "evidence_graph-receipt-1"

# Verdicts (fail-first order matches the check ladder in ``verify_edge_receipt``).
RECEIPT_VALID = "VALID"
RECEIPT_ID_MISMATCH = "RECEIPT_ID_MISMATCH"
RECEIPT_SENTENCE_TAMPERED = "SENTENCE_TAMPERED"
RECEIPT_FORGERY_SUSPECT = "FORGERY_SUSPECT"


def _canonical(obj: dict) -> str:
    """Deterministic JSON for hashing (sorted keys, no incidental whitespace)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _receipt_id(claim: dict, pmid, sentence_sha1) -> str:
    """Content-address the receipt over its BOUND fields — claim + pmid + the sentence's sha1. The raw
    sentence is bound through its hash (``sentence_sha1``), so a sentence edit is caught by the sha1
    check rather than the id check, giving the two tampers distinct verdicts."""
    body = {"v": RECEIPT_VERSION, "claim": claim, "pmid": pmid, "sentence_sha1": sentence_sha1}
    return hashlib.sha1(_canonical(body).encode("utf-8")).hexdigest()


def build_edge_receipt(edge: dict) -> dict:
    """Build a re-checkable provenance receipt for one served-edge dict.

    The edge supplies the claim (src/dst identity + name + edge_type) and its evidence (pmid + verbatim
    sentence). The sentence content hash is taken from the edge's stored ``sentence_sha1`` when present
    (the anchor stamped at ``emit_edge``), else recomputed — so a receipt over an already-served edge
    reuses the exact anchor the graph carries."""
    sentence = edge.get("sentence")
    claim = {
        "src_id": edge.get("src_id") or edge.get("src_grounding") or edge.get("src"),
        "src_name": edge.get("src"),
        "edge_type": edge.get("edge_type"),
        "dst_id": edge.get("dst_id") or edge.get("dst_grounding") or edge.get("dst"),
        "dst_name": edge.get("dst"),
    }
    pmid = edge.get("pmid")
    sentence_sha1 = edge.get("sentence_sha1") or compute_sentence_sha1(sentence)
    return {
        "receipt_version": RECEIPT_VERSION,
        "claim": claim,
        "evidence": {"pmid": pmid, "sentence": sentence, "sentence_sha1": sentence_sha1},
        "receipt_id": _receipt_id(claim, pmid, sentence_sha1),
    }


def verify_edge_receipt(
    receipt: dict,
    *,
    corpus_lookup: Optional[Callable[[str], Optional[str]]] = None,
    normalize_ws: bool = True,
) -> dict:
    """Re-check a receipt end-to-end. Returns ``{"valid": bool, "verdict": str, "checks": {...}}``.

    Fail-first ladder: (1) the body still hashes to ``receipt_id`` (else RECEIPT_ID_MISMATCH); (2) the
    verbatim sentence still hashes to its stored ``sentence_sha1`` (else SENTENCE_TAMPERED); (3) when a
    ``corpus_lookup`` is supplied, the sentence is a verbatim substring of the paper's local full text
    (else FORGERY_SUSPECT). All pass -> VALID. Descriptive only — this never mutates the receipt or the
    graph."""
    claim = receipt.get("claim", {})
    evidence = receipt.get("evidence", {})
    pmid = evidence.get("pmid")
    sentence = evidence.get("sentence")
    stored_sha1 = evidence.get("sentence_sha1")

    if _receipt_id(claim, pmid, stored_sha1) != receipt.get("receipt_id"):
        return {"valid": False, "verdict": RECEIPT_ID_MISMATCH, "checks": {"receipt_id": False}}

    if compute_sentence_sha1(sentence) != stored_sha1:
        return {"valid": False, "verdict": RECEIPT_SENTENCE_TAMPERED,
                "checks": {"receipt_id": True, "sentence_sha1": False}}

    if corpus_lookup is not None:
        prov = verify_sentence_provenance(
            sentence=sentence, sentence_sha1=stored_sha1,
            fulltext=corpus_lookup(pmid), normalize_ws=normalize_ws)
        if not provenance_admitted(prov):
            return {"valid": False, "verdict": RECEIPT_FORGERY_SUSPECT,
                    "checks": {"receipt_id": True, "sentence_sha1": True, "provenance": prov}}

    return {"valid": True, "verdict": RECEIPT_VALID,
            "checks": {"receipt_id": True, "sentence_sha1": True}}


__all__ = [
    "RECEIPT_VERSION",
    "RECEIPT_VALID",
    "RECEIPT_ID_MISMATCH",
    "RECEIPT_SENTENCE_TAMPERED",
    "RECEIPT_FORGERY_SUSPECT",
    "build_edge_receipt",
    "verify_edge_receipt",
]

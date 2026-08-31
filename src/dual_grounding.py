"""Production wiring for the context-aware dual-grounding / class-overlap resolver (Lane 3, 2026-07-11).

The generic ACTION ROUTER lives in ``src.dual_grounding_prototype.resolve_class_overlap`` — a seam-
parameterized, side-effect-free function (design note: the project documentation: "the
resolver is a thin router over machinery that already exists; production wiring injects the real objects
through the seams ``removes_list=`` and ``class_gate=``"). This module supplies those PRODUCTION seams
and the extraction-time entry point ``resolve_span_candidates`` that
``run_stage_a_pairs._to_spine_spans`` calls in place of the unconditional ``ns.candidates`` fan-out.

Seams (the real machinery the design note names):
  * removes_list -> the adjudicated disease->Metabolite homograph rows in
    ``data/spine_lexicon/recall_fix_*.json`` ``removes`` (Opus-adjudicated wf_23d1b18b; the Outcome
    grounding is retained). Every recall_fix remove is a Metabolite row, so the seam keys
    (surface_lower, curie) and fires ONLY for ``node_class == Metabolite``.
  * class_gate    -> ``grounding_validator.build_class_gate`` ``class_inconsistent`` (recall-safe Rule C
    disease-word -> non-synonym-ChEBI, plus M/O/Q; rule P excluded per its labeler-scale caveat) — the
    GENERAL rule for NEW homographs the adjudicated list has not yet seen.

Recall-safe by construction: the router's DEFAULT action is KEEP_ALL and it never drops the last
survivor; a class is removed ONLY when the adjudicated removes-list OR the recall-safe class-gate fires.
Reversible: ``EVIDENCE_GRAPH_DUAL_GROUNDING=0`` restores the raw fan-out (default ON = the resolver active).
"""
from __future__ import annotations

import functools
import glob
import json
from pathlib import Path
from typing import Optional

from src.dual_grounding_prototype import resolve_class_overlap
from src.hyperparams_config import resolve_flag

_ROOT = Path(__file__).resolve().parents[1]
_LEXICON = _ROOT / "data" / "spine_lexicon"
_METABOLITE = "Metabolite"


@functools.lru_cache(maxsize=1)
def _removes_pairs() -> frozenset:
    """(surface_lower, curie) rows adjudicated as spurious disease->Metabolite homographs, unioned
    across every ``data/spine_lexicon/recall_fix_*.json`` ``removes`` list. Absent/malformed files are
    skipped (empty set => the seam is a no-op — recall-safe, never a crash)."""
    out: set = set()
    for f in glob.glob(str(_LEXICON / "recall_fix_*.json")):
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for r in d.get("removes", []) or []:
            surf = (r.get("surface") or "").strip().lower()
            cur = (r.get("curie") or "").strip()
            if surf and cur:
                out.add((surf, cur))
    return frozenset(out)


@functools.lru_cache(maxsize=1)
def production_removes_list():
    """The removes-list SEAM ``(surface_lower, node_class, curie) -> bool``: True iff the grounding is an
    adjudicated spurious disease->Metabolite homograph (recall_fix ``removes``). Metabolite-scoped, so the
    Outcome grounding of the same surface is always retained."""
    pairs = _removes_pairs()

    def _removes(surface_lower: str, node_class: str, curie: Optional[str]) -> bool:
        return node_class == _METABOLITE and bool(curie) and (surface_lower, curie) in pairs

    return _removes


@functools.lru_cache(maxsize=1)
def production_class_gate():
    """The class-gate SEAM ``(surface, curie, node_class) -> bool``: ``grounding_validator`` Rule C/M/O/Q
    (rule P excluded — labeler-scale caveat). True iff the grounding is a recall-safe cross-ontology class
    error (a disease-word surface grounded to a non-synonym ChEBI, etc.)."""
    from src.grounding_validator import build_class_gate  # local import: heavy, lazy dumps
    gate = build_class_gate(enable_rule_p=False)

    def _gate(surface: str, curie: Optional[str], node_class: str) -> bool:
        return bool(surface) and bool(curie) and gate(surface, curie, node_class or "")

    return _gate


def resolve_span_candidates(surface: str, candidates: list, sentence: str = "",
                            ner_class: Optional[str] = None) -> list:
    """Resolve a surface's multi-class candidate list CONTEXT-AWARELY — the production entry point for
    ``run_stage_a_pairs._to_spine_spans``. Returns the surviving ``[(node_class, curie), ...]``:
      * role polysemy (simvastatin = Drug + Metabolite, one ChEBI family) is kept in FULL;
      * an adjudicated disease homograph's spurious Metabolite is dropped (the Outcome is retained);
      * a genuinely ambiguous surface with no matching trigger falls to the recall-safe KEEP_ALL default.
    No-op (raw fan-out) for a single candidate or when ``EVIDENCE_GRAPH_DUAL_GROUNDING`` is off (default ON)."""
    cands = list(candidates or [])
    if len(cands) <= 1 or not resolve_flag("EVIDENCE_GRAPH_DUAL_GROUNDING", default=True):
        return cands
    res = resolve_class_overlap(
        surface, cands, sentence_context=sentence or "", ner_assigned_class=ner_class,
        removes_list=production_removes_list(), class_gate=production_class_gate())
    return list(res.kept)


__all__ = ["resolve_span_candidates", "production_removes_list", "production_class_gate"]

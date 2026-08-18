"""Autonomous eval-loop core (#4, gate-hardening 2026-06-29).

gold, plus measurement of the domain gate — with the anti-overfitting guarantee baked in: thresholds
are grid-searched against a TUNE split and the reported number is computed once on a HELD-OUT split
the search never saw. Operator targets: Precision >= 0.90 AND Recall >= 0.80
(precision-first — off-domain/garbage FP removal is the priority). Ontology-bias guard: Seco IC
agreement is cross-monitored so the descendant thresholds (40/50/150) do not skew to one ontology.

This module is pure logic; ``scripts/eval_loop.py`` wires it to the gold artifacts, writes the
The LLM domain tier (prompt refinement) is an opt-in extension gated on explicit spend — the committed
autonomous path tunes the deterministic thresholds (free, reproducible).
"""
from __future__ import annotations

import random
from contextlib import contextmanager
from typing import Iterable, Sequence

import src.grounding_specificity as gs


# --- metrics -------------------------------------------------------------------------------------
def prf(verdicts: Sequence[bool], labels: Sequence[bool]) -> dict:
    """Precision/recall for a binary KEEP gate. ``verdict`` True = gate keeps (predicts positive);
    (of what the gate keeps, how much is truly good). When the gate predicts no positives, precision
    is 1.0 by convention (vacuously no false positives) and recall 0.0."""
    tp = sum(1 for v, l in zip(verdicts, labels) if v and l)
    fp = sum(1 for v, l in zip(verdicts, labels) if v and not l)
    fn = sum(1 for v, l in zip(verdicts, labels) if not v and l)
    tn = sum(1 for v, l in zip(verdicts, labels) if not v and not l)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    # full precision — rounding is a presentation concern handled at report time, not in the metric.
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": precision, "recall": recall, "f1": f1}


def seeded_split(n: int, tune_frac: float, seed: int) -> tuple[list[int], list[int]]:
    """Deterministic TUNE/HELD-OUT index split — the reproducible anti-overfitting partition. Same
    (n, tune_frac, seed) always yields the same disjoint, exhaustive split."""
    idx = list(range(n))
    random.Random(seed).shuffle(idx)
    k = round(n * tune_frac)
    return sorted(idx[:k]), sorted(idx[k:])


# --- specificity gate evaluation at variable thresholds ------------------------------------------
@contextmanager
def thresholds(desc: int, desc_go: int, desc_disease: int):
    """Temporarily set the three descendant thresholds on the grounding_specificity module so the
    real ``classify`` logic (role/namespace/surface checks included) is exercised at candidate
    thresholds, then restore. The cached descendant COUNTS are threshold-independent, so this only
    changes the >= comparison — no cache invalidation needed."""
    old = (gs.DESC_THRESHOLD, gs.DESC_THRESHOLD_GO, gs.DESC_THRESHOLD_DISEASE)
    gs.DESC_THRESHOLD, gs.DESC_THRESHOLD_GO, gs.DESC_THRESHOLD_DISEASE = desc, desc_go, desc_disease
    try:
        yield
    finally:
        gs.DESC_THRESHOLD, gs.DESC_THRESHOLD_GO, gs.DESC_THRESHOLD_DISEASE = old


def _row_keep(row: dict, semantic_config=None) -> bool:
    """Gate KEEP iff the edge's endpoints raise no specificity reason (the same canonical verdict the
    load gate and emit wrapper use). ``semantic_config`` adds the iteration-2 semantic rules."""
    return not gs.endpoint_specificity_reasons(
        src_grounding=row.get("src_grounding"), src_surface=row.get("src"),
        dst_grounding=row.get("dst_grounding"), dst_surface=row.get("dst"),
        src_class=row.get("src_class"), dst_class=row.get("dst_class"),
        semantic_config=semantic_config)


def specificity_verdicts(rows: Iterable[dict], *, desc: int, desc_go: int, desc_disease: int,
                         semantic_config=None) -> list[bool]:
    with thresholds(desc, desc_go, desc_disease):
        return [_row_keep(r, semantic_config) for r in rows]


# Standard ChEBI "not a small-molecule metabolite" candidate roots (general ontology facts, NOT
# derived from any held-out case): protein / peptide / polypeptide / glycoprotein / nucleic acid /
# information biomacromolecule. The loop selects the RECALL-SAFE subset on TUNE.
CANDIDATE_MISMATCH_ROOTS = ("CHEBI:36080", "CHEBI:16670", "CHEBI:15841",
                            "CHEBI:17089", "CHEBI:33696", "CHEBI:33695")


def derive_type_mismatch_roots(tune_rows: Sequence[dict], tune_labels: Sequence[bool],
                               candidates=CANDIDATE_MISMATCH_ROOTS) -> frozenset:
    """Select the RECALL-SAFE subset of the standard macromolecule roots on TUNE. The rule "a
    Metabolite-typed endpoint grounded under the protein / peptide / nucleic-acid branch is a
    type-mismatch" is a GENERAL ontology truth (proteins are not small-molecule metabolites); a root
    is included iff it drops ZERO truly-specific (operator T) Metabolite endpoints in TUNE — i.e. it
    is provably recall-safe. No held-out, no per-ID enumeration; the rule generalizes by construction
    (it applies to any term under the branch, TUNE or unseen)."""
    kept = []
    for root in candidates:
        roots = frozenset({root})
        hits_good = 0
        for r, lab in zip(tune_rows, tune_labels):
            if not lab:
                continue
            for surf_g, cls in ((r.get("dst_grounding"), r.get("dst_class")),
                                (r.get("src_grounding"), r.get("src_class"))):
                if gs._class_name(cls) == "METABOLITE" and gs._chebi_has_ancestor(surf_g, roots):
                    hits_good += 1
        if hits_good == 0:                  # recall-safe on TUNE -> include the general branch
            kept.append(root)
    return frozenset(kept)


# Default grid centered on the shipped (40, 50, 150). Bounded — 4 x 4 x 3 = 48 combos.
DEFAULT_GRID = {
    "desc": [25, 40, 55, 70],
    "desc_go": [35, 50, 65, 80],
    "desc_disease": [100, 150, 200],
}


def grid_search(rows: Sequence[dict], labels: Sequence[bool], grid: dict | None = None,
                *, target_p: float = 0.90, min_r: float = 0.80) -> tuple[dict, list[dict]]:
    """Search the threshold grid on the TUNE rows. Feasible = (P>=target_p AND R>=min_r); among
    feasible pick max (recall, precision). If none feasible, precision-first fallback: max
    (precision, recall) — surfaces the best achievable precision and reports the recall gap."""
    grid = grid or DEFAULT_GRID
    results: list[dict] = []
    for d in grid["desc"]:
        for g in grid["desc_go"]:
            for s in grid["desc_disease"]:
                v = specificity_verdicts(rows, desc=d, desc_go=g, desc_disease=s)
                m = prf(v, labels)
                results.append({"desc": d, "desc_go": g, "desc_disease": s, **m})
    feasible = [r for r in results if r["precision"] >= target_p and r["recall"] >= min_r]
    if feasible:
        best = max(feasible, key=lambda r: (r["recall"], r["precision"]))
    else:
        best = max(results, key=lambda r: (r["precision"], r["recall"]))
    return best, results


def ic_agreement(rows: Iterable[dict]) -> dict:
    """Ontology-bias guard: for each grounded endpoint with a loaded hierarchy, does the
    descendant-threshold GRANULARITY verdict agree with the scale-free Seco-IC verdict
    (IC < IC_GENERIC_THRESHOLD)? Low agreement => the integer thresholds skew vs the"""
    agree = total = 0
    disagreements: list[dict] = []
    for r in rows:
        for side in ("src", "dst"):
            g = r.get(f"{side}_grounding")
            if not g:
                continue
            ic = gs.information_content(g)
            if ic is None:
                continue
            ic_generic = ic < gs.IC_GENERIC_THRESHOLD
            keep, reason = gs.classify(g)
            thr_generic = (not keep) and reason in gs.GRANULARITY_REASONS
            total += 1
            if ic_generic == thr_generic:
                agree += 1
            elif len(disagreements) < 8:
                disagreements.append({"curie": g, "ic": round(ic, 3),
                                      "ic_generic": ic_generic, "threshold_generic": thr_generic})
    return {"agreement": round(agree / total, 4) if total else None, "n": total,
            "disagreements": disagreements}


def anchor_disagreement(verdicts: Sequence[bool], anchor_labels: Sequence[bool]) -> float:
    """Fraction of anchored rows where the gate verdict disagrees with the trusted (operator) label.
    The loop HALTS when this exceeds 0.20 (operator 2026-06-29) — tuning against noisy labels is
    worse than reporting the noise."""
    if not anchor_labels:
        return 0.0
    disagree = sum(1 for v, a in zip(verdicts, anchor_labels) if v != a)
    return disagree / len(anchor_labels)

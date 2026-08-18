"""The generic Probe engine — universal, read-only I/O-quality invariants over a pool stream.

Every stage's live output (a jsonl stream of pair records) is checked against three universal
invariants that hold for ANY admissible edge, plus a staleness sentinel:

  - verbatim_substring: both endpoint surfaces are verbatim substrings of >=1 provenance sentence
    (the protected-novelty invariant — provenance must be real, not invented). NOTE this is a
    PROVENANCE check, not a correctness check: a homograph FP like arg/met still passes here (the
    span IS in the sentence) and is caught by the grounding/context gates instead.
  - both_grounded: both endpoints carry a non-null CURIE.
  - lane_admissible: (src_class, dst_class) is a directed lane in the spine ontology.

Per-stage semantic golds (NER recall, drop-precision, etc.) plug in on top via the stage's
probe_spec; this module is the always-applicable substrate. Read-only: emits a ProbeReport, never
writes a stream.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

from .schema import ProbeReport

# The admissible directed lanes (authoritative set: the schema contract; kept in sync there).
# Configurable via probe_stream(..., admissible=) so a lane addition doesn't require a code edit here.
ADMISSIBLE_LANES = frozenset({
    ("Microbe", "Metabolite"), ("Metabolite", "Metabolite"), ("Metabolite", "Microbe"),
    ("Metabolite", "Receptor"), ("Receptor", "Pathway"),
    ("Microbe", "Drug"), ("Drug", "Microbe"),
    ("Microbe", "Enzyme"), ("Enzyme", "Metabolite"),
    ("Metabolite", "Transporter"),
    ("Microbe", "Outcome"), ("Metabolite", "Outcome"), ("Pathway", "Outcome"),
})


def record_invariants(rec: dict, admissible=ADMISSIBLE_LANES) -> dict:
    sents = rec.get("sentences") or []
    joined = "\n".join(sents).lower()
    src = str(rec.get("src_name") or "").lower()
    dst = str(rec.get("dst_name") or "").lower()
    verbatim = bool(src) and bool(dst) and (src in joined) and (dst in joined)
    both_grounded = bool(rec.get("src_grounding")) and bool(rec.get("dst_grounding"))
    lane = (rec.get("src_class"), rec.get("dst_class")) in admissible
    return {
        "verbatim_substring": verbatim,
        "both_grounded": both_grounded,
        "lane_admissible": lane,
    }


def probe_stream(records: Iterable[dict], gate_id: str, *, admissible=ADMISSIBLE_LANES,
                 prev: Optional[float] = None) -> ProbeReport:
    recs = list(records)
    n = len(recs)
    if n == 0:
        return ProbeReport(gate_id, 0, {}, prev, None, False, False)
    counts = {"verbatim_substring": 0, "both_grounded": 0, "lane_admissible": 0}
    for r in recs:
        inv = record_invariants(r, admissible=admissible)
        for k in counts:
            counts[k] += 1 if inv[k] else 0
    metric = {f"{k}_rate": counts[k] / n for k in counts}
    now = metric["both_grounded_rate"]
    drift = prev is not None and now < prev - 1e-9
    return ProbeReport(gate_id, n, metric, prev, now, drift, False)


def gold_is_stale(gold_path, pool_path) -> bool:
    """True if the gold/canary is OLDER than the pool it's supposed to score (a staleness sentinel)."""
    gp, pp = Path(gold_path), Path(pool_path)
    if not gp.exists() or not pp.exists():
        return False
    return os.path.getmtime(gp) < os.path.getmtime(pp)


def wiring_pointer_report(sites: dict, canonical: str) -> dict:
    """The Stage-6 grounding-wiring drift detector (the audit's #4 finding).

    ``sites`` maps a consumer name -> the mirror version it points at. Any site that disagrees with
    ``canonical`` is drifted (e.g. mirror_v6 is built but consumers still read v4/v5). Read-only; the
    fix (unifying the pointers) is the deferred wiring lane, this only REPORTS the gap.
"""
    drifted = [(s, v) for s, v in sites.items() if v != canonical]
    return {
        "canonical": canonical,
        "consistent": not drifted,
        "drifted": drifted,
        "sites": dict(sites),
    }

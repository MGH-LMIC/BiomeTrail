#!/usr/bin/env python
"""
Apply the SAME clause-scoped provenance guard the extraction pairer now defaults to
(``spine_relation._clause_scoped_provenance`` + ``clause_spans``) to an ALREADY-extracted pairs
file, DROPPING cross-clause cartesian false pairs (the rhizobium-etli multi-citation tear) WITHOUT
re-extraction. $0, streamed (O(1) RAM), deterministic.

A pair is KEPT iff, in at least one of its provenance sentences, its src and dst surfaces fall in
the SAME clause (``clause_spans`` tiling). If every sentence places them across a clause boundary,
the pair is a cross-clause co-mention -> dropped. Recall-safe by construction: a surface whose
offset cannot be located (case/format) keeps the pair with the full sentence (never a silent drop)
-- identical to the extraction-time guard's own recall-safe fallback.

    python scripts/apply_clause_filter.py --in <pairs.jsonl> --out <clause_filtered.jsonl>
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from src.artifact_utils import iter_jsonl  # noqa: E402
from src.spine_relation import _clause_scoped_provenance, clause_spans  # noqa: E402


def _occurrences(sentence: str, surface: str):
    """Case-insensitive occurrences of ``surface`` in ``sentence`` as start/end span objects
    (the same .start/.end interface _clause_scoped_provenance reads)."""
    if not surface:
        return []
    s_lower = sentence.lower()
    surf = surface.lower()
    out = []
    i = s_lower.find(surf)
    while i != -1:
        out.append(SimpleNamespace(start=i, end=i + len(surf)))
        i = s_lower.find(surf, i + 1)
    return out


def pair_survives_clause(row: dict):
    """(kept: bool, surviving_clause_provenances: list[str]) for one pair row."""
    src = row.get("src_name") or ""
    dst = row.get("dst_name") or ""
    provs = []
    for sent in (row.get("sentences") or []):
        if not sent:
            continue
        bounds = clause_spans(sent)
        prov = _clause_scoped_provenance(
            sent, bounds, _occurrences(sent, src), _occurrences(sent, dst), max_pair_tokens=None)
        if prov is not None:
            provs.append(prov)
    return (bool(provs), provs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--in", dest="in_path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rewrite-provenance", action="store_true",
                    help="replace sentences with the minimal surviving clause(s) "
                         "(default OFF: keep original sentences, only drop cross-clause pairs).")
    ap.add_argument("--limit", type=int, default=0, help="dry-run: stop after N rows (0 = all).")
    a = ap.parse_args(argv)

    t0 = time.time()
    raw = kept = 0
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as fh:
        for row in iter_jsonl(a.in_path):
            raw += 1
            ok, provs = pair_survives_clause(row)
            if not ok:
                continue
            if a.rewrite_provenance and provs:
                seen = set()
                row["sentences"] = [p for p in provs if not (p in seen or seen.add(p))]
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            kept += 1
            if a.limit and raw >= a.limit:
                break

    funnel = {
        "mode": "clause_filter_retroactive_zero_cost",
        "raw_pairs": raw,
        "clause_kept": kept,
        "clause_dropped": raw - kept,
        "clause_drop_rate": round((raw - kept) / max(1, raw), 4),
        "seconds": round(time.time() - t0, 1),
        "out": a.out,
    }
    print(json.dumps(funnel, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

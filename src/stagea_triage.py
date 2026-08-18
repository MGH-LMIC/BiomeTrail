"""STAGE-A PART-2 — the Sonnet LLM triage tier for the CONTEXT-DEPENDENT residual.

The layered design (operator-chosen, after the GLiNER span-anchor was REFUTED by measurement):

  1. Build-time mirror hygiene ($0, converges, no model) — `src/mirror_hygiene.py`. Removes the DIRTY
     VOCABULARY at the source, which is where most 'ner-miss' errors actually came from. Measured: 1,006
     mirror rows blocked at ZERO gold-recall cost; verified in `ner_automaton_v17`.
  2. STAGE-A PART-2 (this module) — the residual errors that are genuinely CONTEXT-DEPENDENT: no
     substring rule, no threshold, and no vocabulary fix can settle them, because the same surface is a
     real entity in one sentence and noise in another. Those go to the SONNET SUBAGENT system we already
     built and VERIFIED on the domain gate (`scripts/domain_triage.js` recovered 76 real gut papers) —
     now generalized from PAPERS to PAIRS.

  (GLiNER is NOT used: as a span-anchor it cost -14.9 recall points on the human gold —
   an internal label set. This is the the project documentation filtering posture: "precision +
   contextual disambiguation are the LLM tier's job, never a substring/threshold rule.")

MECHANISM (identical shape to the domain triage):
    residual gate-drops -> JSONL -> `scripts/stagea_triage.js` (Sonnet Workflow) judges each dropped PAIR
    {real edge wrongly dropped | correct drop} -> deterministic merge -> keep-list JSON ->
    `finalize_spec_only` OVERRIDES the deterministic drop for a triaged-in pair.

Recall-first by construction: a wrongly-dropped edge is lost forever, so the LLM tier — not a rule —
makes the final call on the contextual residual. Absent keep-list => a strict no-op.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_KEEPLIST = _ROOT / "data" / "stagea_triage_keeplist.json"


def pair_key(pair: dict) -> str:
    """Stable, human-readable identity for one candidate pair: ``<pmid>|<src_name>|<dst_name>`` (lower-
    cased, whitespace-collapsed). This is what the Sonnet triage returns and what the override matches on,
    so the two can never drift."""
    def _n(x) -> str:
        return " ".join(str(x or "").strip().lower().split())
    return f"{_n(pair.get('pmid'))}|{_n(pair.get('src_name'))}|{_n(pair.get('dst_name'))}"


def load_stagea_keeplist(path=DEFAULT_KEEPLIST) -> frozenset:
    """Load the Stage-A Part-2 keep-list: the ``pair_key``s the Sonnet triage adjudicated as REAL edges
    among the deterministic drops. Accepts a bare JSON list or ``{"keep": [...]}``. Absent/malformed =>
    empty (the override simply never fires — a strict no-op)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    keys = data.get("keep", []) if isinstance(data, dict) else data
    return frozenset(str(k) for k in keys) if isinstance(keys, list) else frozenset()


def is_triaged_in(pair: dict, keeplist: Optional[frozenset]) -> bool:
    """True iff the Sonnet triage adjudicated this dropped pair a REAL edge (=> override the drop)."""
    return bool(keeplist) and pair_key(pair) in keeplist


__all__ = ["pair_key", "load_stagea_keeplist", "is_triaged_in", "DEFAULT_KEEPLIST"]

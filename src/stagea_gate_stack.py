"""Shared Stage-A deterministic gate-stack classification chain — the SINGLE SOURCE for the gate
predicate construction + elif-order that ``scripts/apply_stagea_gate_stack.py`` and
``scripts/capture_stagea_drops.py`` both import.

Why this exists (behavior-neutral extraction, 2026-07-14, v17 gate-stack loose-ends review):
``_spec_pass_predicate`` / ``pair_survives_clause`` / ``_class_gate_predicate`` and the elif-chain that
orders them (spec_pass -> clause -> class_ok -> survives) were duplicated by copy-paste between the two
callers above. ``tests/test_apply_stagea_gate_stack.py`` used to guard the duplication with source-text
tripwires across BOTH files; it now guards THIS module instead (see that file's docstring), plus an
import-not-reimplementation check on both callers so the dedup itself cannot silently regress.

This module changes NOTHING about the gates themselves — same predicates, same construction arguments
(``apply_spec_gate=True``, ``enable_rule_p=False``), same order. Only the code's LOCATION changed.
Proven behavior-neutral by an identical before/after per-gate count on a bounded 200,000-row slice
(``apply_stagea_gate_stack.py --limit 200000``) and a 200,000-row scratch pool
(``capture_stagea_drops.capture_pool``) — see the commit that introduced this module.

``_spec_reason`` (the specificity/ungrounded reason classifier) is deliberately NOT imported here: it is
defined in ``scripts/capture_stagea_drops.py`` and ``scripts/apply_stagea_gate_stack.py`` already imports
it FROM there. Importing it into this module too would make ``capture_stagea_drops.py`` import the
classification chain back from a module that itself imports from ``capture_stagea_drops.py`` — a
circular import. ``classify_pair`` takes it as an injected callable instead, which avoids that without
moving ``_spec_reason``'s ownership.
"""
from __future__ import annotations

import sqlite3
from typing import Callable, Optional, Tuple

from src.config import CANONICAL_MIRROR
from scripts.apply_clause_filter import pair_survives_clause
from scripts.run_stage_a_pairs import _class_gate_predicate, _spec_pass_predicate

GATE_ORDER = ("specificity", "ungrounded", "clause", "classgate")


# RE-GROUNDING — resolve a pool row's NULL groundings against the CANONICAL mirror.
def build_regrounder(mirror_path: str = CANONICAL_MIRROR) -> Callable[[dict], int]:
    """Return ``reground(p) -> n_filled``: fill a pool row's **NULL** groundings from the canonical
    mirror. Returns the number of endpoints filled (0 when nothing changed).

    Why this exists
    A pool row's ``src_grounding``/``dst_grounding`` were baked at EXTRACTION time against whatever
    mirror was canonical then. When the mirror is bumped, the pool does not move — so a vocabulary fix
    (mirror_v10 -> v11, 2026-07-14: +2,981 surfaces) would have **zero** effect on the gates without a
    full Stage-A re-extraction. Grounding is a *lookup*, not a fact about the extraction, so it is
    resolved against the CANONICAL mirror at gate time instead. That is what makes a vocabulary fix
    payable at $0 and in minutes rather than hours.

     NULL-FILL ONLY — and that is load-bearing, not caution.
    A non-null grounding is NOT reproducible by a naive ``(surface_lower, node_class) -> curie`` lookup:
    **Measured on a 400,000-row slice, 19,893 of 799,057 grounded endpoints (2.5%) DISAGREE with a direct
    mirror lookup**, because extraction also applies genus expansion (``apply_genus_expansion.py``), the
    dual-grounding resolver (``src/dual_grounding.py``), the ``context_grounding`` table and the
    conjugate-acid/base canonical fold. Re-resolving those would CORRUPT them. So an existing grounding
    is never touched.

    The converse was verified on the same slice: of 943 NULL endpoints, **0 could be grounded by
    mirror_v10** — i.e. a null really is a pure mirror miss, which is exactly what makes filling it from
    a SUPERSET mirror sound. (mirror_v11 = mirror_v10 + 2,981 rows, 0 removed.)

    Memoized: the pool has ~11M rows but far fewer distinct (surface, class) pairs, so the cache
    converges quickly and the sqlite index is hit only once per distinct surface.
"""
    con = sqlite3.connect(mirror_path)
    cur = con.cursor()
    cache: dict[tuple, Optional[str]] = {}

    def _ground(surface: str, node_class: str) -> Optional[str]:
        key = (surface, node_class)
        if key in cache:
            return cache[key]
        row = cur.execute(
            "SELECT curie FROM grounding WHERE surface_lower=? AND node_class=? LIMIT 1",
            (surface, node_class)).fetchone()
        cache[key] = row[0] if row else None
        return cache[key]

    def reground(p: dict) -> int:
        filled = 0
        for side in ("src", "dst"):
            gk = f"{side}_grounding"
            if p.get(gk):
                continue                     # NEVER re-resolve an existing grounding — see docstring
            name, cls = p.get(f"{side}_name"), p.get(f"{side}_class")
            if not name or not cls:
                continue
            cu = _ground(str(name).lower(), str(cls))
            if cu:
                p[gk] = cu
                filled += 1
        return filled

    return reground


def build_predicates() -> Tuple[Callable[[dict], bool], Callable[[dict], bool]]:
    """Construct ``(spec_pass, class_ok)`` with the PRODUCTION arguments both callers must share:
    ``apply_spec_gate=True`` (specificity + null-CURIE/"ungrounded" gate ON) and ``enable_rule_p=False``
    (class gate rules C/M/O/Q only).

    ``enable_rule_p=False`` is now the ONLY admissible value: **rule P was RETIRED 2026-07-14 — see
    data/gate_registry.json order 12.** Its predicate is invalid, not mis-tuned (it asks "is this ChEBI id
    newer than my .obo dump?"), and 47/47 of the CURIEs it fires on are real compounds. The parameter
    survives only so importers do not break."""
    spec_pass = _spec_pass_predicate(apply_spec_gate=True)
    class_ok = _class_gate_predicate(enable_rule_p=False)
    return spec_pass, class_ok


def classify_pair(
    p: dict,
    spec_pass: Callable[[dict], bool],
    class_ok: Callable[[dict], bool],
    spec_reason_fn: Callable[[dict], str],
) -> Tuple[str, Optional[str]]:
    """Run the gate elif-chain in registry order — specificity/ungrounded -> clause -> classgate ->
    survives — and return ``(gate, reason)``. ``reason`` is populated only for the specificity/ungrounded
    gate (via ``spec_reason_fn(p)``); clause/classgate carry no reason here — a caller that wants a
    caption for those attaches its own fixed string (``capture_stagea_drops.py``'s ``_record`` does)."""
    if not spec_pass(p):
        reason = spec_reason_fn(p)
        gate = "ungrounded" if reason == "ungrounded" else "specificity"
        return gate, reason
    if not pair_survives_clause(p)[0]:
        return "clause", None
    if not class_ok(p):
        return "classgate", None
    return "survives", None

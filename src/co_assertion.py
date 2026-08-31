"""Tier 0 co-assertion qualifier (Phase 2.6, 2026-06-29).

A multi-microbe sentence fans out into N binary 1:1 edges (the cartesian product in
``build_candidate_pairs``). That fan-out is CORRECT for distributive statements ("A, B, and C each
produce butyrate" = 3 true edges) but it loses the fact that the N edges share ONE sentence, so a
consumer counts them as N independent supports (corroboration inflation) and microbe co-occurrence
becomes unrecoverable.

``co_asserted_with`` records, per edge, which OTHER SAME-CLASS source members shared the same
PMID+sentence. It is pure AUDIT METADATA on already-gated binary edges -- it asserts NO new edge
(no joint action, no microbe-microbe edge), so it stays inside the guardrail (the Wikidata
statement-qualifier pattern). Derived POST-HOC from the edge set, so it never touches the extraction
core. This is the recoverable signal a downstream community-analytics pass (or a human labeling the
collective vs distributive class) reads -- the substrate-legal seed for the community work.
"""
from __future__ import annotations

from collections import defaultdict

from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag


# T9 (domino C-3): SHARED-TARGET KEY. The legacy co-assert key ``(pmid, sentence, src_class)`` ignores
# the dst, so N microbes co-mentioned in one sentence are recorded as co-asserted even when they act on
# DIFFERENT targets ("Roseburia produces butyrate and Bacteroides produces acetate" fabricates a
# Roseburia<->Bacteroides clique on unrelated products). Including the dst in the key encodes
# SHARED-TARGET co-action, not mere co-mention — the same shift the co-action showcase lane needs.
# DEFAULT-OFF (env ``EVIDENCE_GRAPH_CO_ASSERT_DST``); the deployed audit metadata is reproduced byte-for-byte.
def _include_dst_enabled(flag: bool | None) -> bool:
    """None -> the registry default for ``EVIDENCE_GRAPH_CO_ASSERT_DST`` (now ON), env-overridable.

    Resolved through ``resolve_flag``/``FLAG_DEFAULTS`` rather than a bare ``os.environ`` read: the
    flag was already registered in FLAG_DEFAULTS, but this module read the env directly, so the
    registry entry was DECORATIVE and free to drift from actual behavior. Routing through the
    resolver makes the registry authoritative — which is what the flag-registry test polices."""
    if flag is None:
        return resolve_flag("EVIDENCE_GRAPH_CO_ASSERT_DST", bool(FLAG_DEFAULTS["EVIDENCE_GRAPH_CO_ASSERT_DST"]))
    return bool(flag)


def build_co_assertion_index(edges, *, include_dst: bool | None = None) -> dict:
    """Map co-asserted source names by exact sentence. The key ALWAYS includes ``edge_type`` (BROKEN #5
    fix, 2026-07-16): ``(pmid, sentence, src_class, edge_type)`` — or ``(pmid, sentence, src_class,
    edge_type, dst)`` when ``include_dst`` is on (shared-target co-action).

    WHY edge_type is load-bearing: without it, two same-class members asserting OPPOSITE polarities in
    one sentence (``creatinine`` POSITIVELY_ASSOCIATED_WITH + ``hdl-c`` NEGATIVELY_ASSOCIATED_WITH on the
    same Outcome) formed a false co-assertion clique. Even ``include_dst`` cannot repair it — the dst is
    identical for both, so only ``edge_type`` separates a co-assertion (SAME kind of claim) from a
    co-mention of opposing claims.

    ``build_co_assertion_index`` and ``co_asserted_for_group`` MUST be called with the same
    ``include_dst`` value; both default to the same env flag so a single build run is self-consistent."""
    with_dst = _include_dst_enabled(include_dst)
    idx: dict = defaultdict(set)
    for e in edges:
        src = e.get("src")
        pmid = e.get("pmid")
        sent = e.get("sentence")
        if src and pmid is not None and sent:
            et = e.get("edge_type")
            key = (pmid, sent, e.get("src_class"), et, e.get("dst")) if with_dst \
                else (pmid, sent, e.get("src_class"), et)
            idx[key].add(src)
    return idx


def co_asserted_for_group(group: dict, src_class, idx: dict, *, edge_type=None,
                          include_dst: bool | None = None) -> list:
    """Same-class source members co-asserted with ``group``'s source across its supporting
    (pmid, sentence) pairs, excluding the source itself. Sorted for determinism. ``group`` carries
    ``src_name`` and a ``provenance`` list of ``{pmid, sentence}`` (the aggregated-edge shape).

    The lookup key ALWAYS includes the group's ``edge_type`` (BROKEN #5 fix), taken from the explicit
    ``edge_type`` argument when supplied, else ``group['edge_type']`` — so only members making the SAME
    kind of assertion co-assert (opposite-polarity edges no longer form a false clique). With
    ``include_dst`` on the key also carries ``dst_name`` (same-target co-action); must match the
    ``include_dst`` used to build ``idx``."""
    with_dst = _include_dst_enabled(include_dst)
    self_src = group.get("src_name")
    dst = group.get("dst_name")
    # SILENT-NO-OP GUARD. With the shared-target key on, a group without ``dst_name``
    # looks up (..., None), misses every entry, and returns [] — which a caller reads as "no
    # co-assertions" rather than "you called me wrong". Same failure shape as the grounding
    # validator that kept everything when its model id was wrong. Fail loud instead.
    if with_dst and dst is None:
        raise ValueError(
            "co_asserted_for_group: shared-target co-assertion is enabled but the group carries no "
            "'dst_name', so every lookup would miss and silently return []. Pass dst_name, or "
            "disable with include_dst=False."
        )
    et = edge_type if edge_type is not None else group.get("edge_type")
    members: set = set()
    for p in group.get("provenance", []) or []:
        key = (p.get("pmid"), p.get("sentence"), src_class, et, dst) if with_dst \
            else (p.get("pmid"), p.get("sentence"), src_class, et)
        members |= idx.get(key, set())
    members.discard(self_src)
    return sorted(members)

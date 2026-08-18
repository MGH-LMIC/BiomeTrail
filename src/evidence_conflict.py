"""Provenance-preserving conflict / belief layer (descriptive, never gates).

2026-06-24 direction review (item 5 — conflicting claims across papers). The dominant best practice
across mature biomedical KGs (INDRA, BEL nanopubs, hetionet) is to NEVER collapse conflicting claims
into one resolved truth value — keep every claim as a first-class evidence object and SURFACE the
disagreement. The Spine already splits POSITIVELY_/NEGATIVELY_ASSOCIATED_WITH into distinct signed
lanes and carries PMID + verbatim sentence per edge, so it only needs an additive descriptive layer:

  - ``belief_score``       : INDRA-style noisy-OR corroboration confidence from the distinct-PMID count.
  - ``find_contradictions``: when both signed lanes exist on the same (src, dst), expose the
                             contradiction + net support — never auto-resolve, never drop.

Descriptive ONLY — same posture as ``corroboration_tier``; nothing here filters an edge, and there
are no new LLM calls. Method choice (noisy-OR) follows INDRA's belief model. Behavior-neutral until
wired into the loader / app drill-down; ships with tests so it can be measured.

Disconfirmation (from the direction review): if <~3% of association edges have an opposing signed
lane after the next batch, the heavier conflict layer is over-engineered for V1 — ship belief_score
(always-correct) and defer the contradiction surfacing. Track the contradiction rate as the trigger.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from src.hyperparams_config import HP

# One conservative source-level "random error" rate for the noisy-OR. INDRA uses per-reader rates;
# we use a single prior until per-reader rates are justified. belief = 1 - rand^n_independent.
_DEFAULT_RAND = HP.EvidenceConflict.DEFAULT_RAND  # was 0.35

# The signed Outcome-lane edge types that can oppose each other on the same node pair.
POSITIVE_EDGE = "POSITIVELY_ASSOCIATED_WITH"
NEGATIVE_EDGE = "NEGATIVELY_ASSOCIATED_WITH"

# BROKEN #6 fix: contradictions are NOT only on the signed lane. Genuinely-opposite edge
# types on the SAME (src, dst) are a contradiction too — e.g. `lps ACTIVATES tlr4` in one paper and
# `lps INHIBITS tlr4` in another (the mechanistic conflict the signed-only detector reported as 0.0).
# Positive-system enumeration: NAME each opposing pair; anything not listed is NOT opposable (PRODUCES
# vs CONVERTED_TO etc. are not polarity conflicts).
OPPOSING_EDGE_TYPE_PAIRS: frozenset[frozenset[str]] = frozenset({
    frozenset({POSITIVE_EDGE, NEGATIVE_EDGE}),   # signed Outcome lane (the original scope)
    frozenset({"ACTIVATES", "INHIBITS"}),        # mechanistic: activation vs inhibition
    frozenset({"ACTIVATES", "ANTAGONIZES"}),     # receptor: agonist vs antagonist
    frozenset({"INHIBITS", "PROMOTES"}),         # taxon abundance: deplete vs enrich (Drug->Microbe)
})
# Every edge type that can participate in SOME contradiction (gets a ContradictionInfo entry, exactly
# as the signed lanes always did). A type outside this set is ignored (e.g. PRODUCES, CONVERTED_TO).
OPPOSABLE_EDGE_TYPES: frozenset[str] = frozenset().union(*OPPOSING_EDGE_TYPE_PAIRS)


def _opposing_types(edge_type: str) -> frozenset[str]:
    """The edge types that OPPOSE ``edge_type`` across all enumerated pairs (ACTIVATES opposes BOTH
    INHIBITS and ANTAGONIZES, so it can be contradicted by either)."""
    out: set[str] = set()
    for pair in OPPOSING_EDGE_TYPE_PAIRS:
        if edge_type in pair:
            out |= (pair - {edge_type})
    return frozenset(out)


def belief_score(n_pmids: int, *, rand: float = _DEFAULT_RAND) -> float:
    """INDRA-style noisy-OR corroboration confidence in [0, 1) from the number of DISTINCT supporting
    PMIDs: ``belief = 1 - rand ** n``. n<=0 -> 0.0; more independent evidence -> higher belief. A
    descriptive RANKING signal — not a truth value, not a gate. Strictly more informative than a raw
    corroboration tier because it is continuous (and can be fed ``net_support`` to be contradiction-aware)."""
    if n_pmids <= 0:
        return 0.0
    return round(1.0 - (rand ** n_pmids), 4)


# ── CONDITION-AWARE CONTRADICTION (2026-07-27, operator-approved) ────────────────────────────────
# The problem this solves — 생물학적 진실의 다원성. Two opposing edges on the same node pair are not
# automatically a conflict. Butyrate is protective in a healthy colonocyte and can be tumour-promoting
# in a Warburg-shifted CRC cell: BOTH are true, under different conditions. The D1b audit found
# exactly this — of three butyrate→CRC POSITIVELY_ASSOCIATED_WITH edges, one was a genuine
# CONDITIONAL truth that had been counted as a polarity error. A majority vote would have deleted a
# real mechanism, which is the specific harm this module has always existed to prevent.
#
# What makes this tractable now: pass-2 populates `SpineEdge.condition` as a VERBATIM SPAN of the
# cited sentence (enforced in validate_edge — a paraphrase RAISES). So a "conditional" verdict is not
# a model's opinion about why two papers disagree; it is two verifiable spans a reader can check
# against the source. Without the verbatim guarantee this classification would be unfalsifiable prose
# and would not belong in the graph.
#
# STILL DESCRIPTIVE. Nothing is dropped, resolved, or ranked away. CONDITIONAL vs UNRESOLVED is a
# LABEL on a contradiction that continues to exist in full. The goal is to make pluralism LEGIBLE,
# not to adjudicate it — a "CONDITIONAL" verdict is an invitation to read both sentences, not a
# resolution. Auto-resolution would reintroduce the majority-vote deletion this prevents.
CONDITIONAL = "CONDITIONAL"      # opposing sides carry DISJOINT conditions -> likely a real conditional mechanism
UNRESOLVED = "UNRESOLVED"        # the sides genuinely collide where we can see -> a real open conflict
NOT_CONTRADICTED = "NOT_CONTRADICTED"
# Third class added 2026-07-31, and it is a CORRECTION, not a refinement. UNRESOLVED previously
# absorbed the case where NEITHER side states a condition. That is not an open conflict — it is the
# Absence of the evidence the classification runs on, and reporting it as UNRESOLVED reports missing
# evidence as a finding. At corpus scale that case is common enough to dominate the UNRESOLVED count,
# so the census would have read "the graph is full of genuine open conflicts" when the truthful
# statement is "no condition was extracted on either side". Same family as the frame errors on record:
# a bucket that cannot distinguish "we looked and they collide" from "we never had anything to look at".
UNCLASSIFIABLE = "UNCLASSIFIABLE"  # NEITHER side states a condition -> absence of evidence, not evidence


def _norm_condition(text) -> str:
    """Normalize a condition span for comparison ONLY (never for storage — the stored span stays
    verbatim). Case and surrounding whitespace/punctuation are not semantic; 'In germ-free mice' and
    'in germ-free mice' are the same condition and must not read as disjoint."""
    return " ".join(str(text or "").lower().strip().strip(".,;:").split())


@dataclass(frozen=True)
class ContradictionInfo:
    contradicted: bool
    supporting_pmids: int       # this edge's distinct supporting PMIDs
    contradicting_pmids: int    # the opposing signed lane's distinct PMIDs
    net_support: int            # supporting - contradicting (may be negative)
    # --- condition-aware fields. Default to the pre-change behaviour so every existing
    # caller and stored record is unaffected: no conditions -> UNRESOLVED, exactly as before, when
    # contradicted; NOT_CONTRADICTED otherwise. ---
    verdict: str = NOT_CONTRADICTED
    conditions: tuple = ()              # verbatim condition spans on THIS edge type
    opposing_conditions: tuple = ()     # verbatim condition spans on the opposing type(s)


def _pair(edge: dict) -> tuple:
    return (edge["src_id"], edge["dst_id"])


def find_contradictions(edges: list[dict]) -> dict:
    """Map each contradiction-eligible edge to its ``ContradictionInfo`` — the INDRA Preassembler
    contradiction-finding move, generalized (BROKEN #6 fix) from the signed lane to ANY enumerated
    opposing pair in ``OPPOSING_EDGE_TYPE_PAIRS`` (the signed POS/NEG pair AND the mechanistic pairs
    Activates/inhibits, activates/antagonizes, inhibits/promotes). An edge whose opposing counterpart
    also exists on the SAME (src_id, dst_id) is flagged ``contradicted`` with the opposing distinct-PMID
    count and net support; an opposable edge with no present counterpart gets a non-contradicted entry.
    Edge types outside every opposing pair are ignored. NEVER drops or resolves — descriptive only.

    Each edge dict needs: ``src_id``, ``dst_id``, ``edge_type``, ``pmids`` (iterable of PMID strings).
    Returns ``{(src_id, edge_type, dst_id): ContradictionInfo}``.
"""
    # (src_id, dst_id) -> {edge_type -> set(distinct pmids)}. Rows of the same type on one pair union
    # their PMIDs; opposing types present on the same pair are what makes a contradiction.
    by_pair: dict = defaultdict(dict)
    # conditions are collected per (pair, edge_type) alongside the PMIDs. An edge may carry
    # `condition` (the pass-2 verbatim span) or nothing; absent is the common case and is not an
    # error — most sentences state no condition.
    conds: dict = defaultdict(lambda: defaultdict(dict))   # pair -> et -> {normalized: verbatim}
    for e in edges:
        et = e.get("edge_type")
        if et not in OPPOSABLE_EDGE_TYPES:
            continue
        pmids = by_pair[_pair(e)].setdefault(et, set())
        pmids.update(e.get("pmids", []))
        c = e.get("condition")
        if c and str(c).strip():
            # keep the FIRST verbatim spelling seen for a normalized key — the stored value must stay
            # a real span from a real sentence, never a normalized reconstruction.
            conds[_pair(e)][et].setdefault(_norm_condition(c), str(c))

    out: dict = {}
    for (src_id, dst_id), types in by_pair.items():
        for et, pmids in types.items():
            opposing = _opposing_types(et) & set(types)
            contra_pmids: set = set()
            for other in opposing:
                contra_pmids |= types[other]
            mine = len(pmids)
            opp = len(contra_pmids)

            mine_c = conds[(src_id, dst_id)].get(et, {})
            opp_c: dict = {}
            for other in opposing:
                opp_c.update(conds[(src_id, dst_id)].get(other, {}))

            # THE CLASSIFICATION. Both sides must state a condition AND the two sets must be
            # disjoint. Requiring BOTH sides is deliberate and conservative: one annotated side and
            # one bare side tells us nothing about whether the bare side holds under the same
            # condition, so it stays UNRESOLVED. Erring toward UNRESOLVED is the safe direction — it
            # leaves a conflict visible, whereas a premature CONDITIONAL label would quietly explain
            # away a real disagreement, which is the same harm as deleting it.
            #
            # The asymmetry is deliberate and is not a third-class candidate. Only TOTAL absence
            # (neither side annotated) is UNCLASSIFIABLE. ONE annotated side against ONE bare side
            # remains UNRESOLVED: there we hold partial information, and the pre-existing
            # conservative ruling — a bare side may or may not hold under the other's condition, so
            # leave the conflict visible — is preserved unchanged.
            if not opposing:
                verdict = NOT_CONTRADICTED
            elif not mine_c and not opp_c:
                verdict = UNCLASSIFIABLE
            elif mine_c and opp_c and not (set(mine_c) & set(opp_c)):
                verdict = CONDITIONAL
            else:
                verdict = UNRESOLVED

            out[(src_id, et, dst_id)] = ContradictionInfo(
                contradicted=bool(opposing),
                supporting_pmids=mine,
                contradicting_pmids=opp,
                net_support=mine - opp,
                verdict=verdict,
                conditions=tuple(sorted(mine_c.values())),
                opposing_conditions=tuple(sorted(opp_c.values())),
            )
    return out


def conditional_contradiction_rate(edges: list[dict]) -> dict:
    """How much of the contradiction load is CONDITIONAL rather than a genuine conflict?

    Reported as counts + rates with the denominator named, because the interesting number is the
    share OF CONTRADICTIONS, not of all edges — quoting it against all edges would understate it by
    the (large) fraction of uncontradicted edges. Returns zeros with the same shape on empty input
    so a caller never has to special-case it.

     THREE classes since 2026-07-31. ``unresolved`` is NO LONGER ``n - conditional`` — that
    subtraction silently folded UNCLASSIFIABLE (neither side states a condition) back into the
    open-conflict count, which is the exact reporting error the third class exists to prevent. Each
    class is counted directly and the three are asserted to sum to ``contradicted``.

    ``unresolved_one_sided`` is a BREAKDOWN, not a fourth class: it is the subset of UNRESOLVED where
    exactly one side is annotated. It is surfaced because it is the only remaining bucket whose
    classification is a judgement call rather than an observation, so a reader can see how much of
    UNRESOLVED rests on that ruling instead of on an observed collision."""
    info = find_contradictions(edges)
    contradicted = [v for v in info.values() if v.contradicted]
    n = len(contradicted)
    cond = sum(1 for v in contradicted if v.verdict == CONDITIONAL)
    unres = sum(1 for v in contradicted if v.verdict == UNRESOLVED)
    unclass = sum(1 for v in contradicted if v.verdict == UNCLASSIFIABLE)
    one_sided = sum(1 for v in contradicted
                    if v.verdict == UNRESOLVED and bool(v.conditions) != bool(v.opposing_conditions))
    assert cond + unres + unclass == n, "verdict classes must partition the contradicted set"
    return {"edges_scored": len(info), "contradicted": n, "conditional": cond,
            "unresolved": unres, "unclassifiable": unclass,
            "unresolved_one_sided": one_sided,
            "unresolved_observed_collision": unres - one_sided,
            "conditional_rate_of_contradictions": round(cond / n, 4) if n else 0.0,
            "unclassifiable_rate_of_contradictions": round(unclass / n, 4) if n else 0.0,
            "_denominator": "contradicted edges, NOT all edges"}


def contradiction_rate(edges: list[dict]) -> float:
    """Fraction of signed-association edges that have an opposing signed lane — the V1 trigger metric
    (direction review disconfirmation: ship the heavier surfacing only if this clears ~3%)."""
    info = find_contradictions(edges)
    if not info:
        return 0.0
    contradicted = sum(1 for v in info.values() if v.contradicted)
    return round(contradicted / len(info), 4)

"""Distributive vs collective microbe-group membership (Phase 2.5, 2026-06-29).

A multi-microbe sentence is DISTRIBUTIVE when each named microbe is independently attributed (an
abundance/correlation list -- "A, B, and C were increased"; the cartesian 1:1 fan-out is CORRECT
there) and COLLECTIVE when the group acts as a UNIT (co-culture / consortium / cross-feeding /
"jointly" / "interactions between"; the fan-out over-claims a member that cannot act alone).

Only collective claims need the substrate-legal n-ary representation (Tier 2 GroupAction / CROSS_FEEDS).
The MATERIALITY of the collective rate on the multi_microbe gold stratum gates whether Tier 1/2 are
worth building -- per the strategic review pre-committed disconfirmation: collective < 5% => Tier 0
only; >= 5% => Tier 1 abstention is justified. This classifier is the deterministic measurement seed
(mirrors the cue-gate discipline); a human/LLM gold can refine it. The collective markers are
recall-FIRST for the COLLECTIVE class (we would rather over-detect collective for a materiality
upper bound than miss it).
"""
from __future__ import annotations

import os
import re

from src.hyperparams_config import HP
from src.domain_relevance import off_domain_reason
from src.grounding_specificity import (
    is_garbage_entity_surface, is_generic_surface, is_nonspecific_outcome_surface)

# Markers that a multi-microbe sentence states a COLLECTIVE / joint action (group as a unit), from the
# community-priorart language patterns (co-culture / consortium / together / cross-feeding / synergy)
# plus explicit microbe-microbe interaction. Each is a regex fragment.
COLLECTIVE_MARKERS: tuple[str, ...] = (
    r"cocktail",
    r"consortium",
    r"consortia",
    r"co-?culture",
    r"co-?cultivat",
    r"jointly",
    r"in combination",
    r"in concert",
    r"cross-?feed",
    r"syntroph",
    r"synerg",
    r"interactions?\s+between",
    r"essential\s+for\s+removing",
    r"defined\s+community",
    r"syncom",
)

_COLLECTIVE_RE = re.compile(r"(?:" + "|".join(COLLECTIVE_MARKERS) + r")", re.IGNORECASE)


# T9 (domino C-3): COUNT GUARD. The recall-first marker regex fires 'collective' with no regard to how
# many microbes the sentence actually names, so a SINGLE-microbe sentence ("interactions between diet
# and Bacteroides") over-claims a group action a lone taxon cannot perform. A group action requires a
# GROUP: >=2 distinct grounded Microbe spans (the gold already carries ``n_microbes_in_sentence``).
# This is the count invariant, applied uniformly — categorically not a per-marker deny-list. Recall-safe
# by construction: the guard downgrades ONLY when the count is KNOWN to be < 2; an unknown count (None)
# never downgrades, so no real collective is lost for want of a count. DEFAULT-OFF (env
# ``EVIDENCE_GRAPH_COMMUNITY_COUNT_GUARD``) so the deployed recall-first measurement is reproducible byte-for-byte.
_MIN_MICROBES_FOR_COLLECTIVE = HP.Relation.MIN_MICROBES_FOR_COLLECTIVE  # was 2


def _count_guard_enabled(flag: bool | None) -> bool:
    """None -> env ``EVIDENCE_GRAPH_COMMUNITY_COUNT_GUARD`` (default off/legacy). Any of on/1/true/count enables."""
    if flag is None:
        raw = os.environ.get("EVIDENCE_GRAPH_COMMUNITY_COUNT_GUARD", "")
        return raw.strip().lower() in {"1", "on", "true", "yes", "count", "guard"}
    return bool(flag)


def classify_membership(
    sentence: str | None, *, n_microbes: int | None = None, count_guard: bool | None = None
) -> str:
    """Return "collective" if the sentence states the group acts as a UNIT (co-culture / consortium /
    cross-feeding / jointly / interactions-between), else "distributive". Deterministic. DISTRIBUTIVE
    is the recall-safe null hypothesis: most multi-microbe sentences are co-occurrence/abundance lists,
    not joint-action claims, and the binary cartesian fan-out is correct for those.

    ``count_guard`` (None -> env ``EVIDENCE_GRAPH_COMMUNITY_COUNT_GUARD``, default off) additionally requires
    ``n_microbes`` >= 2 before a marker match is allowed to be 'collective' — a group action needs a
    group. Recall-safe: a marker with an UNKNOWN count (``n_microbes`` None) is never downgraded."""
    if not sentence:
        return "distributive"
    if not _COLLECTIVE_RE.search(sentence):
        return "distributive"
    if (_count_guard_enabled(count_guard)
            and n_microbes is not None
            and n_microbes < _MIN_MICROBES_FOR_COLLECTIVE):
        return "distributive"  # a lone microbe cannot act as a group
    return "collective"


def substrate_legal_collective(
    sentence: str | None,
    *,
    src_surface: str | None = None,
    dst_surface: str | None = None,
    src_grounding: str | None = None,
    dst_grounding: str | None = None,
    title: str | None = None,
    n_microbes: int | None = None,
    count_guard: bool | None = None,
) -> bool:
    """Tighten the recall-first ``classify_membership`` into the PRECISION variant used for the
    materiality re-measure on GATED edges (gate-hardening 2026-06-29). A multi-microbe sentence is a
    SUBSTRATE-LEGAL collective claim only if ALL hold:
      (a) it carries a collective marker (``classify_membership`` == 'collective'),
      (b) it is IN-DOMAIN — no off_domain cue fires on the sentence (or paper title), and
      (c) NEITHER endpoint surface is non-entity garbage ('did'/'flora'), a curator-generic broad
          term, or a non-entity adjective/metric that grounded to an Outcome.

    Rationale: the raw recall-first marker over-fires on the spot-verified FPs — row 18 (dst='did',
    verb fragment) and row 22 (brewing off-domain, dst='flora'). Applying the same precision gates
    the served graph enforces makes the genuine collective rate honest (≈2/59 on the 4 audited rows:
    the clean consortium row 158 and the real cross-feeding-guild row 14). The backwards edge
    DIRECTION of row 14 is a separate Tier-2 ``CONSUMES`` concern, not a membership call.

    ``n_microbes``/``count_guard`` thread the T9 count guard through the precision variant: with the
    guard on, a single-microbe collective marker is not substrate-legal (a lone taxon is not a group).
    Default-off preserves the deployed re-measure exactly."""
    if classify_membership(sentence, n_microbes=n_microbes, count_guard=count_guard) != "collective":
        return False
    if off_domain_reason(sentence or "", title=title) is not None:
        return False
    for surface, grounding in ((src_surface, src_grounding), (dst_surface, dst_grounding)):
        if (is_garbage_entity_surface(surface)
                or is_generic_surface(surface)
                or is_nonspecific_outcome_surface(surface, grounding)):
            return False
    return True

"""MINERVA -> the evidence graph disease-node pre-join gate — the single deterministic ($0) authority on
whether a MINERVA disease node is admissible as a DIRECT the evidence graph Outcome edge endpoint.

Why this module exists (causal chain, not pattern-match)
MINERVA is a UMLS-CUI-grounded microbe<->disease association graph (66,444 signed edges, 35,884
measured the evidence graph<->MINERVA join and found it is:
  * ROBUST at the MICROBE node   -> 92.9% of edge-participating MINERVA microbes ground into our
    NCBITaxon mirror. Join here.
  * MARGINAL at the DISEASE node -> 81% top-100, 56% long-tail. The long tail is dragged by
    generic-UMBRELLA disease naming.

The root cause is upstream, in MINERVA's OWN NER: its `DISEASE_TUIS` admit-set
(`src/text_ner_minerva.py`) is a NEGATIVE-system-flavoured broad set — it accepts T033 (Finding),
T037 (Injury/Poisoning), T046 (Pathologic Function), T184 (Sign or Symptom) alongside true
diseases. So MINERVA types too-broad UMLS terms as "diseases": `Inflammation` (T046), `Dysbiosis`
(T033), `Weight Gain` (T033), plus top-of-hierarchy umbrellas `Neoplasms`, `Cardiovascular
Diseases`, `Gastrointestinal Diseases`. MINERVA has NO faithfulness gate (its self-check is
commented out — teardown). If we joined these straight through, an evidence graph
`(Metabolite)->...->(Outcome=Cardiovascular Diseases)` direct edge would assert a molecular
mechanism against an entire disease *category* — a precision failure the whole the evidence graph thesis
exists to prevent.

THE GATE (positive-system by design; project rule shape)
Two deterministic, ontology-free checks, combined by ``admit_minerva_disease``:

1. SEMANTIC-TYPE ADMIT-LIST (``admit_semantic_type``) — a POSITIVE system: enumerate the UMLS
   TUIs that ARE a disease/outcome, default-deny everything else. This is the deliberate tightening
   of MINERVA's broad `DISEASE_TUIS`. Findings/states (T033 Dysbiosis, T184), pathologic functions
   (T046 Inflammation/Fibrosis — the evidence graph keeps these as Pathway endpoints, not Outcomes), and bare
   qualitative adjectives (T080 `diabetic`) are rejected here because they are the wrong KIND of
   thing, not merely too broad.

2. GRANULARITY gate (``is_too_broad``) — a DERIVED broad-term denylist (never hand-typed): a term
   is too broad to be a direct edge endpoint when it subsumes too many narrower concepts
   (``descendant_count`` > threshold) OR sits within two hops of the ontology root
   (``min_depth_from_root`` <= 2, i.e. a top-of-tree MeSH/UMLS category). This catches the
   correctly-TYPED-but-umbrella diseases the semantic gate lets through (`Neoplasms` T191,
   `Bacterial Infections`/`Cardiovascular Diseases`/`Gastrointestinal Diseases` T047). The stats
   are supplied per-CUI by the caller (a MeSH/UMLS hierarchy walk); this module keeps the DECISION
   pure and testable and treats the hierarchy source as an injected input, since the live MINERVA
   Neo4j access has not landed yet.

Both gates fail OPEN (admit) on absent evidence — recall-safe by construction, matching
``grounding_specificity`` (denying on missing hierarchy stats would risk dropping a real specific
outcome whose subtree was simply not loaded).

Redirect, not discard
A term denied by the GRANULARITY gate is a real-but-broad disease umbrella that CAN be resolved to
a specific the evidence graph Outcome axis (Cardiovascular Diseases -> a concrete cardiometabolic outcome).
Such a verdict carries ``redirect_hint`` = ``REDIRECT_TO_OUTCOME_ALLOWLIST`` — a documented HOOK
into the evidence graph's 8-axis Outcome allowlist. The allowlist itself is intentionally NOT hardcoded here
(separation of concerns; the outcome-lane curation owns it). A term denied by the SEMANTIC-TYPE
gate is the wrong KIND (a finding / adjective / microbiome state) and is NOT resolvable to a
disease axis, so it carries no redirect.

Join at the microbe node
``microbe_join_key`` documents and normalises the ROBUST join surface (NCBITaxon, 92.9%). The
disease gate here is what makes the *disease* side safe to take from MINERVA once the microbe join
is made.

Tunable knobs (recorded per the project's config-as-data discipline; see RUN_CONTEXT):
  BROAD_DESCENDANT_THRESHOLD = 100   (UMLS/MeSH subtree size above which a disease is an umbrella)
  SHALLOW_DEPTH_MAX          = 2     (<= this many hops from the ontology root => top-level category)

Calibration (see `the project documentation` for the 11 umbrellas and
``tests/test_minerva_join.py`` for the recall-safety evidence): The evidence graph's own specific outcomes
(ulcerative colitis, type 2 diabetes, colorectal cancer, NAFLD, ...) subsume at most a few dozen
histological/anatomical subtypes and sit 4-6 hops deep, while the MINERVA umbrellas subsume
hundreds-to-thousands and sit 2-3 hops deep. 100 falls in the empty gap between those two
populations (largest specific outcome ~45 << 100 << smallest umbrella ~150), biased so that NO
measured the evidence graph outcome trips it — the granularity gate denies ZERO real specific outcomes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Union

from src.hyperparams_config import HP

# --- Semantic-type admit-list (positive system: enumerate the disease/outcome TUIs; default-deny) --
# Each admitted TUI is a genuine disease / neoplastic / structural-anomaly / mental-dysfunction KIND.
# Deliberately EXCLUDES the finding/state/qualitative TUIs MINERVA's broad DISEASE_TUIS lets through.
# Aliased to the single source of truth (src/hyperparams_config.py -> HP.MinervaJoin); value
# preserved verbatim (frozenset({T047 Disease/Syndrome, T191 Neoplastic Process, T019 Congenital
# Abnormality, T190 Anatomical Abnormality, T048 Mental/Behavioral Dysfunction}); parity-tested).
ADMIT_SEMANTIC_TYPES: frozenset[str] = HP.MinervaJoin.ADMIT_SEMANTIC_TYPES

# Documentation-only: the TUIs MINERVA admits as "disease" that this gate REJECTS, and why. Not used
# in logic (the positive admit-list is the sole authority) — kept so the rejection is auditable.
REJECTED_SEMANTIC_TYPES: dict[str, str] = {
    "T033": "Finding — a state/observation, not a disease (Dysbiosis, Weight Gain)",
    "T184": "Sign or Symptom — a manifestation, not a disease",
    "T046": "Pathologic Function — the evidence graph keeps these as Pathway endpoints (Inflammation, Fibrosis)",
    "T037": "Injury or Poisoning — out of the microbe->outcome scope",
    "T020": "Acquired Abnormality — not an admitted outcome KIND",
    "T049": "Cell or Molecular Dysfunction — subcellular, not a clinical outcome",
    "T080": "Qualitative Concept — a bare adjective ('diabetic'), MINERVA NER noise",
}

# --- Granularity thresholds (config-as-data; see module docstring for calibration) ----------------
BROAD_DESCENDANT_THRESHOLD = HP.MinervaJoin.BROAD_DESCENDANT_THRESHOLD  # was 100 (umbrella subtree size)
SHALLOW_DEPTH_MAX = HP.MinervaJoin.SHALLOW_DEPTH_MAX  # was 2 (<= this many hops from root => top-level)

# --- Redirect hook (the evidence graph 8-axis Outcome allowlist is intentionally NOT defined here) -------
REDIRECT_TO_OUTCOME_ALLOWLIST = "resolve against the evidence graph 8-axis outcome allowlist"

_NCBITAXON_PREFIX = "NCBITaxon"


@dataclass(frozen=True)
class MinervaDiseaseRow:
    """A MINERVA disease node as it arrives from the public CSV / (future) Neo4j export. The gate
    reads ``tui`` + the two hierarchy stats; ``cui`` / ``name`` are provenance carried through.

    ``descendant_count`` / ``min_depth_from_root`` are supplied by a MeSH/UMLS hierarchy walk over
    the term's CUI (the injected hook — the live MINERVA graph access has not landed). ``None`` on
    either means "hierarchy not resolved", and the granularity gate then fails open (recall-safe)."""
    cui: str
    name: str
    tui: str
    descendant_count: Optional[int] = None
    min_depth_from_root: Optional[int] = None


@dataclass(frozen=True)
class JoinVerdict:
    """Result of ``admit_minerva_disease``. ``admit`` False => do NOT create a direct the evidence graph Outcome
    edge to this MINERVA node. ``reason`` names the deciding gate. ``redirect_hint`` is set ONLY for a
    real-but-broad umbrella (granularity denial), pointing at the 8-axis Outcome allowlist hook."""
    admit: bool
    reason: str
    redirect_hint: Optional[str] = None


def admit_semantic_type(tui: Optional[str]) -> bool:
    """POSITIVE-system semantic-type gate: True iff ``tui`` is one of the enumerated disease/outcome
    UMLS TUIs (``ADMIT_SEMANTIC_TYPES``); every other type — including MINERVA's finding/state/
    qualitative TUIs (T033/T184/T046/T080) — is default-denied. ``None``/empty => False (default-deny:
    an un-typed node is not admissible as a disease)."""
    if not tui:
        return False
    return tui.strip().upper() in ADMIT_SEMANTIC_TYPES


def is_too_broad(
    cui_stats: Union[Mapping[str, Any], "MinervaDiseaseRow"],
    threshold: int = BROAD_DESCENDANT_THRESHOLD,
) -> bool:
    """DERIVED granularity gate: True iff the term is too broad to be a DIRECT edge endpoint — it
    subsumes more than ``threshold`` narrower concepts (``descendant_count`` > threshold) OR sits
    within ``SHALLOW_DEPTH_MAX`` hops of the ontology root (``min_depth_from_root`` <= 2, a top-level
    MeSH/UMLS category). The two stats come from a hierarchy walk over the CUI (injected by the
    caller). Fails OPEN (returns False) when a stat is missing — recall-safe: denying on absent
    hierarchy evidence would risk dropping a real specific outcome whose subtree was not loaded.

    Accepts a plain mapping (``{"descendant_count": .., "min_depth_from_root": ..}``) or a
    ``MinervaDiseaseRow`` — the granularity decision is a pure function of those two numbers."""
    descendant_count = _stat(cui_stats, "descendant_count")
    min_depth = _stat(cui_stats, "min_depth_from_root")
    if descendant_count is not None and descendant_count > threshold:
        return True
    if min_depth is not None and min_depth <= SHALLOW_DEPTH_MAX:
        return True
    return False


def admit_minerva_disease(
    row: Union[MinervaDiseaseRow, Mapping[str, Any]],
    threshold: int = BROAD_DESCENDANT_THRESHOLD,
) -> JoinVerdict:
    """Top-level pre-join verdict for a MINERVA disease node. Combines the two gates in order:

      1. Semantic-type ADMIT-list first — a wrong-KIND term (finding/state/adjective) is rejected
         outright with reason ``semantic_type:<TUI>`` and NO redirect (not resolvable to a disease
         axis; it is not a disease at all).
      2. Granularity gate second — a correctly-typed but umbrella term is rejected with reason
         ``too_broad`` and ``redirect_hint`` = ``REDIRECT_TO_OUTCOME_ALLOWLIST`` (a real-but-broad
         disease that SHOULD be resolved to a specific the evidence graph Outcome axis, not discarded).

    A term that passes BOTH gates is admitted (reason ``admitted``). Accepts the dataclass or a dict
    with keys {cui, name, tui, descendant_count, min_depth_from_root}."""
    tui = _field(row, "tui")
    if not admit_semantic_type(tui):
        code = (tui or "none").strip().upper()
        return JoinVerdict(admit=False, reason=f"semantic_type:{code}", redirect_hint=None)
    if is_too_broad(row, threshold=threshold):
        return JoinVerdict(
            admit=False,
            reason="too_broad",
            redirect_hint=REDIRECT_TO_OUTCOME_ALLOWLIST,
        )
    return JoinVerdict(admit=True, reason="admitted", redirect_hint=None)


def microbe_join_key(ncbitaxon_curie: Optional[str]) -> str:
    """Normalise an NCBITaxon CURIE to the canonical MICROBE join key.

    The microbe node is the ROBUST the evidence graph<->MINERVA join surface: the crosswalk PoC
    (`the project documentation`) measured 92.9% of edge-participating MINERVA microbes
    grounding into our NCBITaxon mirror, versus a marginal 56-81% at the disease node. So the
    integration aligns on NCBITaxon at the microbe and takes the disease from MINERVA (gated by
    ``admit_minerva_disease``). This helper canonicalises the key so ``NCBITaxon:821`` / ``ncbitaxon:821``
    / ``NCBITAXON:821`` all compare equal.

    Raises ``ValueError`` for a non-NCBITaxon CURIE — a join on a wrong-namespace key would be a
    silent correctness bug, so fail loud rather than return a mismatching key."""
    if not ncbitaxon_curie or not str(ncbitaxon_curie).strip():
        raise ValueError("microbe_join_key: empty NCBITaxon CURIE")
    raw = str(ncbitaxon_curie).strip()
    if ":" not in raw:
        raise ValueError(f"microbe_join_key: not a CURIE (expected 'NCBITaxon:<id>'): {raw!r}")
    prefix, _, local = raw.partition(":")
    if prefix.strip().upper() != _NCBITAXON_PREFIX.upper():
        raise ValueError(
            f"microbe_join_key: microbe joins are NCBITaxon-only (the robust 92.9% surface); "
            f"got prefix {prefix!r}"
        )
    local = local.strip()
    if not local:
        raise ValueError(f"microbe_join_key: missing taxon id in {raw!r}")
    return f"{_NCBITAXON_PREFIX}:{local}"


# --- internals ------------------------------------------------------------------------------------
def _field(row: Union[Mapping[str, Any], Any], name: str) -> Any:
    """Read ``name`` from a dict-like OR a dataclass/attr-object row."""
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _stat(src: Union[Mapping[str, Any], Any], name: str) -> Optional[int]:
    """Read an integer hierarchy stat from a mapping or a row; ``None`` if absent/uncoercible."""
    val = _field(src, name)
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


__all__ = [
    "ADMIT_SEMANTIC_TYPES",
    "REJECTED_SEMANTIC_TYPES",
    "BROAD_DESCENDANT_THRESHOLD",
    "SHALLOW_DEPTH_MAX",
    "REDIRECT_TO_OUTCOME_ALLOWLIST",
    "MinervaDiseaseRow",
    "JoinVerdict",
    "admit_semantic_type",
    "is_too_broad",
    "admit_minerva_disease",
    "microbe_join_key",
]

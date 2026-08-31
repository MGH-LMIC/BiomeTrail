"""Paper-level Domain_Context_Gate (#2, gate-hardening 2026-06-29).

A new Stage-2.5 gate that decides whether a PAPER is in the target domain (human / mammalian
host-microbiome / clinical / in-vivo / in-vitro mechanism) BEFORE sentence segmentation and NER, so
off-domain papers (engineered bioproduction, environmental, plant/soil, food/beverage, aquaculture)
are rejected before any full-text processing is paid for.

Why a SECOND gate when `src.domain_relevance` already exists: that gate is SENTENCE-level and fires
only once entity co-mention pairs are formed. It misses the paper whose individual sentences read
neutral but whose subject is off-domain — the canonical case is an aquaculture/shrimp microbiome
study (MeSH organism = Penaeidae/Aquaculture, no Humans/Gastrointestinal Microbiome), the "shrimp
bacteria" failure the lab's prior MINERVA expansion hit. This gate keys on the paper-level signal
(title + abstract cues, then MeSH organism headings).

Tiers (positive enumeration, precision-first — a false off-domain verdict drops a true paper):
  1. deterministic ($0): reuse `domain_relevance.off_domain_reason` over title + abstract.
  2. mesh (small cost, when MeSH is available): reject when organism/context headings are off-domain
     AND no human/mammalian-GI heading is present (the in-domain heading is decisive — it overrides).
  3. llm (opt-in, deferred): a binary "human/mammalian host-microbiome?" classifier on title+abstract;
     wired/tuned by the autonomous eval-loop (#4). Not active in committed scope (use_llm default False).

Reversibility (the project's audit-only discipline): ``enabled=False`` is a full no-op (tier
'disabled'); the caller logs every reject to a sidecar JSONL — a paper is never silently dropped.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

from src.domain_relevance import off_domain_reason
from src.hyperparams_config import HP, FLAG_DEFAULTS, resolve_flag

#
# The gate stays IMPORTABLE and TESTABLE (its predicate is still the honest answer to "is this paper
# off-domain?", and scripts/score_domain_gold.py + the audit harnesses depend on it). What is retired
# is its use as a PRODUCTION DROP. ``domain_gate_enabled()`` below is the single authority every
# production caller must consult; it is pinned False in
# ``src.hyperparams_config.RETIRED_FLAGS["EVIDENCE_GRAPH_DOMAIN_GATE"]``, so an ``export EVIDENCE_GRAPH_DOMAIN_GATE=1``
# in a shell is loud-inert instead of silently authoritative.
#
# THE MEASUREMENTS (all blind-audited 2026-07-26, proposer != verifier):
#   false-DROP  12.5% loose / 11.7% strict   n=120 uniform drops · 2 rubrics · Cohen's kappa 0.770
#                                            against a <=10% bar -> FAILS on both rubrics
#   false-KEEP  38.3% [30.1%, 47.3%]         n=120 uniform keeps · 3 blind judges
#
# Why off and not repair: the two error arms are not symmetric. A false KEEP survives into the pool and
# is then filtered by the specificity gate (100% drop-precision), the clause gate (108/110) and Stage-B
# RE — it costs money. A false DROP happens BEFORE sentence segmentation, so the paper never enters the
# pool, is never sampled, and can only be found by re-running the corpus. It is permanent and invisible.
# A gate whose recoverable arm is 38.3% and whose unrecoverable arm is 11.7-12.5% is on the wrong side
# of that asymmetry at any price the recovered pairs actually cost (~+$29-$50 A*-scoped; see the
# re-costing recorded in data/gate_registry.json order 2).
#
# THE EXISTING v23 pool was built with the gate on. Turning it off does not retro-add the 32,633
# papers — realizing them requires a re-extraction. Do not read this ruling as "the pool now contains
# them".
_DOMAIN_GATE_FLAG = "EVIDENCE_GRAPH_DOMAIN_GATE"


def domain_gate_enabled() -> bool:
    """THE production authority for whether the paper-level domain gate may drop a paper.

    Every production caller (scripts/run_stage_a_pairs.py, run_stage_a_forkpool.py, and the shells that
    feed them) must route through this instead of reading ``os.environ["EVIDENCE_GRAPH_DOMAIN_GATE"]`` directly
    — a bare env read is precisely the seam the ruling closes. Returns False under the 2026-07-26
    retirement pin; a shell export raises a RuntimeWarning and is ignored.

    Audit/measurement harnesses that WANT the predicate (score_domain_gold, capture_stagea_drops,
    corpus_eda) call ``paper_domain_verdict`` directly and are unaffected — they measure the gate, they
    do not gate the pipeline.
"""
    return resolve_flag(_DOMAIN_GATE_FLAG, bool(FLAG_DEFAULTS[_DOMAIN_GATE_FLAG]))

# MeSH organism / context headings that mark a paper off-domain for a human/mammalian host-microbiome
# graph. Lower-cased exact match. Curated precision-first (clearly non-host ecosystems only).
# Value centralised in src/hyperparams_config.py (HP.DomainGate); public name preserved.
OFF_DOMAIN_MESH: frozenset[str] = HP.DomainGate.OFF_DOMAIN_MESH
# Human / mammalian-GI headings that are DECISIVE for in-domain (override an ambiguous off-domain hit
# such as 'Fermentation', which is legitimate gut biology). Lower-cased exact match.
IN_DOMAIN_MESH: frozenset[str] = HP.DomainGate.IN_DOMAIN_MESH


@dataclass(frozen=True)
class DomainVerdict:
    """keep: load the paper. reason: the matched off-domain cue/heading (None when kept).
    tier: which tier decided ('deterministic' | 'mesh' | 'local' | 'disabled')."""
    keep: bool
    reason: Optional[str]
    tier: str


class DomainClassifier(Protocol):
    """    $0 scale engine; the cloud LLM is only scaffold for LABELS + the reference gold). Mirrors
    src.grounding_validator.BaseValidatorBackend / LocalGPUEncoderBackend: given a paper, return
    True = in-domain (keep), False = off-domain (drop), None = abstain (keep — precision-first). It is
    consulted ONLY on the residual the $0 deterministic+MeSH tiers already kept, so a cheap cue always
    wins first. Must reproduce an internal label set before it is trusted."""
    backend_name: str

    def classify(self, title: Optional[str], abstract: Optional[str],
                 mesh: Optional[Sequence[str]] = None) -> Optional[bool]:
        ...


def _mesh_off_domain_reason(mesh: Sequence[str]) -> Optional[str]:
    lower = {m.strip().lower() for m in mesh if m}
    if lower & IN_DOMAIN_MESH:
        return None                       # in-domain heading is decisive -> keep
    hit = sorted(lower & OFF_DOMAIN_MESH)
    return hit[0] if hit else None


def paper_domain_verdict(
    title: Optional[str] = None,
    abstract: Optional[str] = None,
    mesh: Optional[Sequence[str]] = None,
    *,
    classifier: Optional[DomainClassifier] = None,
    use_llm: bool = False,       # deprecated alias, kept for back-compat; pass ``classifier`` instead
    enabled: bool = True,
    pmid: Optional[str] = None,
    keeplist: Optional[frozenset] = None,
) -> DomainVerdict:
    """Paper-level in/off-domain verdict. Cheap-before-local, precision-first:
      1. deterministic ($0) title+abstract cues -> off = drop, tier 'deterministic'.
      2. MeSH organism (when provided) -> off = drop, tier 'mesh'.
         tiers kept: False = drop (tier 'local'), True/None = keep. A $0 cue therefore always wins first.
    ``enabled=False`` is a full no-op (reversibility).

    Sonnet-triage OVERRIDE: the re-audit found the deterministic gate over-drops real
    mammalian/gut papers via livestock/environmental cues (21 recall-unsafe). Those borderline drops are
    routed to a batch Sonnet triage (scripts/domain_triage.js) whose adjudicated-KEEP PMIDs form
    ``keeplist``. When a would-be DROP's ``pmid`` is in ``keeplist``, the drop is OVERRIDDEN to keep
    (tier 'triage_override') — the deterministic gate passes the case THROUGH to the LLM tier's judgment,
    never a silent recall loss. An in-domain paper is unaffected (it never reaches a drop verdict)."""
    if not enabled:
        return DomainVerdict(True, None, "disabled")

    text = " ".join(x for x in (title, abstract) if x)
    verdict: Optional[DomainVerdict] = None
    reason = off_domain_reason(text, title=title)
    if reason is not None:
        verdict = DomainVerdict(False, reason, "deterministic")
    elif mesh:
        m = _mesh_off_domain_reason(mesh)
        if m is not None:
            verdict = DomainVerdict(False, f"mesh:{m}", "mesh")

    # local tier: consult the pluggable encoder classifier on the residual only (the ~5-11% borderline
    # off-domain no $0 cue catches). Precision-first: drop ONLY on an explicit False; None/True keep.
    if verdict is None and classifier is not None:
        try:
            v = classifier.classify(title, abstract, list(mesh) if mesh else None)
        except Exception:
            v = None  # a backend failure must never silently drop a real paper
        if v is False:
            verdict = DomainVerdict(False, getattr(classifier, "backend_name", "local"), "local")

    if verdict is None:
        return DomainVerdict(True, None, "deterministic")
    # Sonnet-triage override: a borderline drop the batch triage adjudicated in-domain is KEPT.
    if keeplist and pmid is not None and str(pmid) in keeplist:
        return DomainVerdict(True, None, "triage_override")
    return verdict


def load_domain_keeplist(path) -> frozenset:
    """Load the Sonnet-triage domain keep-list (PMIDs the batch triage adjudicated in-domain among the
    deterministic drops). Accepts a bare JSON list of pmids or ``{"keep": [...]}``. Absent/malformed file
    => empty (no-op — the override simply never fires). Written by scripts/domain_triage.js."""
    import json
    from pathlib import Path
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    pmids = data.get("keep", []) if isinstance(data, dict) else data
    return frozenset(str(p) for p in pmids) if isinstance(pmids, list) else frozenset()

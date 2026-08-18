"""Typed contracts for the self-evolve loop + the canonical-immutability invariant.

The load-bearing safety rule lives in ``CandidateDelta.validate()``: a proposal's ``target_artifact``
must match a POSITIVE-SYSTEM allow-list of writable seams (a lexicon-delta json, a threshold/config
json, a self_evolve config, or a ``*_candidate.*`` output). Anything else — the canonical pool, an
in-place ``mirror_v*.sqlite``, the served graph, a production ``src/`` path — is denied by default.
That is invariant #5 (canonical-immutability) in the project documentation, enforced again as
defense-in-depth in ``apply.py``.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Optional

KINDS = frozenset({"lexicon", "regex", "threshold", "gate-logic"})
COSTS = frozenset({"$0", "paid-cheap", "paid-expensive", "prof-gated"})
REVERSIBILITIES = frozenset({"reversible", "irreversible"})

# POSITIVE SYSTEM: the ONLY writable target seams a proposal may name. Default-deny everything else.
_ALLOWED_TARGET_PATTERNS = (
    re.compile(r"(^|/)data/spine_lexicon/[^/]+\.json$"),   # lexicon-delta seam -> reconcile --apply
    re.compile(r"(^|/)data/semantic_gate[^/]*\.json$"),    # threshold / semantic-config seam
    re.compile(r"(^|/)data/self_evolve/[^/]+\.json$"),
    re.compile(r"_candidate\.(jsonl|json)$"),              # candidate output (never the canonical file)
)

# Defense-in-depth (used by apply.py): known sinks that must NEVER be written by the loop, even if a
# verdict is forged. This is a NEGATIVE guard layered under the positive allow-list above.
_KNOWN_FORBIDDEN_SINKS = (
    re.compile(r"pairs_v4_final_unspent\.jsonl$"),         # the canonical Stage-B input pool
    re.compile(r"(^|/)artifacts/grounding/mirror_v\d+\.sqlite$"),  # in-place mirror (reconcile writes a NEW one)
    re.compile(r"(^|/)src/(?!self_evolve/)"),              # production src (self_evolve itself excepted)
    re.compile(r"served|neo4j", re.I),                     # the served graph
)


def is_forbidden_sink(path: str) -> Optional[str]:
    """Return a reason string if ``path`` is a known-forbidden write sink, else None."""
    p = (path or "").strip()
    for pat in _KNOWN_FORBIDDEN_SINKS:
        if pat.search(p):
            return f"target '{p}' resolves to a canonical/production sink (immutability invariant)"
    return None


@dataclass
class CandidateDelta:
    """A single stage improvement proposed by the (agentic) Propose step."""
    stage_gate_id: str
    kind: str
    patch: dict
    rationale: str
    predicted_delta: str
    disconfirmation: str
    cost: str
    reversibility: str
    target_artifact: str

    def validate(self) -> list[str]:
        errs: list[str] = []
        if self.kind not in KINDS:
            errs.append(f"kind '{self.kind}' not in {sorted(KINDS)}")
        if self.cost not in COSTS:
            errs.append(f"cost '{self.cost}' not in {sorted(COSTS)}")
        if self.reversibility not in REVERSIBILITIES:
            errs.append(f"reversibility '{self.reversibility}' not in {sorted(REVERSIBILITIES)}")
        for req in ("stage_gate_id", "rationale", "predicted_delta", "disconfirmation"):
            if not str(getattr(self, req) or "").strip():
                errs.append(f"{req} is empty")
        tgt = (self.target_artifact or "").strip()
        if not any(pat.search(tgt) for pat in _ALLOWED_TARGET_PATTERNS):
            errs.append(
                f"target_artifact '{tgt}' is not an allowed writable seam "
                f"(must be data/spine_lexicon/*.json, data/semantic_gate*.json, "
                f"data/self_evolve/*.json, or a *_candidate.* file)")
        return errs

    @property
    def is_valid(self) -> bool:
        return not self.validate()

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CandidateDelta":
        fields = ("stage_gate_id", "kind", "patch", "rationale", "predicted_delta",
                  "disconfirmation", "cost", "reversibility", "target_artifact")
        return cls(**{k: d.get(k) for k in fields})


@dataclass
class ProbeReport:
    """The read-only I/O-quality snapshot a Probe emits for one stage/gate."""
    gate_id: str
    sampled_n: int
    metric: dict
    prev: Optional[float]
    now: Optional[float]
    drift_flag: bool
    staleness: bool

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class MeasuredDelta:
    """The result of measuring a CandidateDelta on a canary BEFORE apply."""
    candidate: CandidateDelta
    disconfirmation_metric: str
    disconfirmation_clean: bool
    consistency_green: bool
    notes: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


@dataclass
class ApproveVerdict:
    """The loss-averse Approve decision."""
    decision: str  # auto-approved | operator-approved | needs-operator | rejected
    reason: str
    requires_reasoning_surface: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

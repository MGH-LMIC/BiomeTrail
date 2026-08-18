"""The Apply-seam router + defense-in-depth immutability guard.

``plan_apply`` refuses to produce an apply plan unless (a) the verdict is an approval, (b) the
candidate is still schema-valid, and (c) the resolved target is not a known-forbidden sink. It never
executes the write itself — it returns the reversible command to run (e.g. reconcile --apply, which
writes a NEW versioned mirror). This keeps the write path auditable and the canonical pool immutable.
"""
from __future__ import annotations

from dataclasses import dataclass

from .schema import ApproveVerdict, MeasuredDelta, is_forbidden_sink

_APPROVED = {"auto-approved", "operator-approved"}


@dataclass
class ApplyPlan:
    command: str
    reversible: bool
    description: str


def plan_apply(measured: MeasuredDelta, verdict: ApproveVerdict) -> ApplyPlan:
    cand = measured.candidate

    if verdict.decision not in _APPROVED:
        raise PermissionError(f"apply refused: verdict is '{verdict.decision}', not an approval")

    # Defense-in-depth: even a forged approval cannot write the canonical pool / mirror / served / src.
    if not cand.is_valid:
        raise PermissionError(f"apply refused: candidate not schema-valid: {cand.validate()}")
    sink_reason = is_forbidden_sink(cand.target_artifact)
    if sink_reason:
        raise PermissionError(f"apply refused: {sink_reason}")

    if cand.kind == "lexicon":
        return ApplyPlan(
            command="python scripts/reconcile_lexicon_mirror.py --apply",
            reversible=True,
            description=(f"ingest the lexicon delta from {cand.target_artifact} into a NEW mirror_vN+1 "
                         "(INSERT OR IGNORE, versioned, src preserved), then rebuild the automaton."),
        )
    if cand.kind == "threshold":
        return ApplyPlan(
            command=f"# commit the new threshold config to {cand.target_artifact} then re-run scripts/eval_loop.py",
            reversible=True,
            description="threshold change committed as a new config; rollback = revert the config commit.",
        )
    # regex / gate-logic: materialize a NEW candidate stream; promotion to canonical is a separate human step.
    return ApplyPlan(
        command=f"# write {cand.target_artifact} (a *_candidate file); canonical promotion is a separate human step",
        reversible=True,
        description="logic change materialized to a candidate artifact; the canonical pool is untouched.",
    )

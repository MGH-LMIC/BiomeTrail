"""The loss-averse Approve gate (invariant #6, the project documentation).

Auto-approve ONLY a $0, reversible proposal whose disconfirmation is clean and whose consistency
checks are green. A dirty disconfirmation or a red consistency check is REJECTED outright (the
reversible+cheap runs unattended; irreversible/costly needs an explicit checkpoint.
"""
from __future__ import annotations

from .schema import ApproveVerdict, MeasuredDelta


def decide(measured: MeasuredDelta) -> ApproveVerdict:
    cand = measured.candidate

    # A proposal that fails its own disconfirmation, or regresses a consistency tripwire, is rejected
    # regardless of cost/reversibility — it demonstrably made things worse.
    if not measured.disconfirmation_clean:
        return ApproveVerdict("rejected",
                              f"disconfirmation fired ({measured.disconfirmation_metric})", False)
    if not measured.consistency_green:
        return ApproveVerdict("rejected", "a consistency tripwire regressed (flip/precision/strength)", False)

    # Defense-in-depth: a candidate that isn't schema-valid never reaches auto-apply.
    if not cand.is_valid:
        return ApproveVerdict("rejected", f"candidate invalid: {cand.validate()}", False)

    # Clean + green, but paid or irreversible -> operator checkpoint (with a Reasoning Surface).
    if cand.cost != "$0" or cand.reversibility != "reversible":
        return ApproveVerdict(
            "needs-operator",
            f"clean but cost={cand.cost}/reversibility={cand.reversibility} — requires operator approval",
            True)

    return ApproveVerdict("auto-approved", "$0, reversible, disconfirmation clean, consistency green", False)

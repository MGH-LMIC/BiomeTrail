"""The deterministic half of the agentic Propose step.

The intelligence of Propose is a Claude subagent (dispatched by the Workflow orchestrator). This
module is the deterministic scaffolding around it: build the propose-prompt from a ProbeReport + the
stage's latent-gap list, and validate/parse the agent's returned JSON into a schema-valid
CandidateDelta — rejecting anything that violates the Apply-seam constraint at the parse boundary, so
a malformed or unsafe proposal can never reach the Delta/Approve phases.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .probe import ProbeReport
from .schema import COSTS, KINDS, REVERSIBILITIES, CandidateDelta

_SEAM_RULE = (
    "Emit ONLY a JSON object with fields: stage_gate_id, kind (one of {kinds}), patch, rationale, "
    "predicted_delta, disconfirmation, cost (one of {costs}), reversibility (one of {rev}), "
    "target_artifact. target_artifact MUST be a writable seam — data/spine_lexicon/*.json, "
    "data/semantic_gate*.json, data/self_evolve/*.json, or a *_candidate.* file. It MUST NOT be the "
    "canonical pool, an in-place mirror_v*.sqlite, the served graph, or any production src/ path."
).format(kinds=sorted(KINDS), costs=sorted(COSTS), rev=sorted(REVERSIBILITIES))


def build_propose_prompt(report: ProbeReport, latent: list[str]) -> str:
    latent_block = "\n".join(f"  - {x}" for x in latent) or "  - (none reported)"
    return (
        f"You are the PROPOSE agent for pipeline gate '{report.gate_id}'.\n\n"
        f"Probe report (read-only I/O quality):\n{json.dumps(report.to_dict(), indent=1)}\n\n"
        f"Known latent/unmeasured gaps for this stage:\n{latent_block}\n\n"
        "Propose ONE concrete, measurable, reversible improvement. Include a sharp disconfirmation "
        "(the observable that would prove it made things worse).\n\n"
        f"{_SEAM_RULE}"
    )


def parse_candidate(payload) -> CandidateDelta:
    """Parse an agent's JSON (str or dict) into a schema-valid CandidateDelta, or raise ValueError."""
    if isinstance(payload, str):
        payload = json.loads(payload)
    cd = CandidateDelta.from_dict(payload)
    errs = cd.validate()
    if errs:
        raise ValueError(f"proposed candidate is not schema-valid: {errs}")
    return cd


def file_candidate(cd: CandidateDelta, ledger_dir) -> Path:
    """
    Content-addressed filename (no wall-clock, so a resume/replay is deterministic): the loop's
    audit trail is the set of proposals, one JSON per candidate.
"""
    if not cd.is_valid:
        raise ValueError(f"refusing to file an invalid candidate: {cd.validate()}")
    ledger = Path(ledger_dir)
    ledger.mkdir(parents=True, exist_ok=True)
    body = json.dumps(cd.to_dict(), indent=1, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha1(body.encode("utf-8")).hexdigest()[:10]
    path = ledger / f"{cd.stage_gate_id}__{digest}.json"
    path.write_text(body, encoding="utf-8")
    return path

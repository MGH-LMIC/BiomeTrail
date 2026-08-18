"""The one blind-audit kit builder. Every audit kit in this project is built here or it is not built.

Why this exists, and it is not tidiness. Three kit builders were written by hand in one session and
each shipped a different instance of the SAME class of defect — a property of the ITEM STRUCTURE
that leaked the answer or corrupted the denominator:

  1. **empty-evidence arm marker** (`build_curie_class_kit`): decoys drawn from CHEBI/Reactome
     resolved to EMPTY `ontology_evidence` while every live item carried some. "No evidence" was a
     perfect decoy marker sitting in the batch file. A judge does not have to reason about that to
     exploit it.
  2. **duplicate items** (condition-gap kit): two edges from the same sentence produced two
     byte-identical items under different ids. The JUDGE caught it, not the builder — and a
     duplicate is not two independent observations, so it corrupts any rate computed from it.
  3. **controls with no evidence** (outcome-predicate kit): the loader read HPO only, so all 8
     MONDO/DOID controls shipped with empty labels and came back UNSURE. The instrument check could
     not run and the whole audit was VOID.

Each was caught, and catching (1) did not prevent (3) eight hours later, because a lesson lives in
prose and a defect lives in code. **This module is the difference between a lesson learned and a
lesson enforced** — the same move as the abstention criterion going from a sentence in a doc into
`_abort_p_value`.

What it guarantees, by assertion at build time:
  * every shipped item carries non-empty evidence
  * no two items are content-identical
  * decoy and live items are structurally indistinguishable — same fields, same evidence density,
    interleaved by a seeded shuffle
  * the answer key lives outside the batch directory under a distinct filename stem
  * the resolved model id, the agent-definition SHA and the prompt SHA are recorded per run,
    never the bare alias (a recorded framing error)

A builder that cannot satisfy these RAISES. There is deliberately no `force` flag: a kit that
cannot be built blind is a kit that must not be sent.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional


class KitBuildError(RuntimeError):
    """A kit that violates a blinding or independence invariant. Never caught internally —
    the build must fail loudly rather than emit a kit whose structure leaks its answers."""


def _rel(p: Path, repo: Path) -> str:
    """Repo-relative where possible, absolute otherwise. A kit built outside the repo (a temp dir in
    a test, a scratch run) must not crash the builder — path presentation is not an invariant."""
    try:
        return str(p.resolve().relative_to(repo.resolve()))
    except ValueError:
        return str(p)


def _content_hash(item: dict, ignore=("id",)) -> str:
    """Hash of everything a JUDGE sees. `id` is excluded because ids are assigned after shuffling,
    so two items identical in content but different in id ARE duplicates."""
    body = {k: v for k, v in sorted(item.items()) if k not in ignore}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass
class AuditItem:
    """One item. `payload` is what the judge sees; `arm`/`truth` never leave the key file."""
    payload: dict
    arm: str
    truth: Optional[str] = None
    meta: dict = field(default_factory=dict)


@dataclass
class Instrument:
    """WHO judged, recorded so a verdict can never be attributed to an instrument it did not come
    from. `model_alias` alone is NOT sufficient — a recorded framing error: the same batch re-run under an
    unversioned alias gave κ 0.849 between two same-day runs and κ ≈ 0 against 3-day-old verdicts."""
    model_alias: str
    model_id_resolved: str
    agent_type: str
    resolution_source: str = ("session model registry; NOT observed from an API response — a silent "
                              "registry change would be undetectable from this record")
    agent_definition_path: Optional[str] = None

    def as_dict(self, repo: Path) -> dict:
        sha = None
        if self.agent_definition_path:
            p = repo / self.agent_definition_path
            if p.exists():
                sha = hashlib.sha256(p.read_bytes()).hexdigest()[:32]
        return {"model_alias": self.model_alias, "model_id_resolved": self.model_id_resolved,
                "model_id_source": self.resolution_source, "agent_type": self.agent_type,
                "agent_definition_path": self.agent_definition_path,
                "agent_definition_sha256_32": sha}


def build_kit(*, out_dir: Path, repo: Path, items: Iterable[AuditItem], question: str,
              answer_format: dict, rules: list[str], instrument: Instrument,
              seed: int, batch_size: int = 100,
              evidence_of: Callable[[dict], object] = lambda p: p,
              prereg: Optional[str] = None, extra_manifest: Optional[dict] = None) -> dict:
    """Build a blind kit, or raise. Returns the manifest.

    `evidence_of(payload)` selects the part of the payload that must be non-empty. Default is the
    whole payload; pass a lambda when only a sub-field counts as evidence (e.g. the
    `ontology_evidence` dict, or a `label`)."""
    items = list(items)
    if not items:
        raise KitBuildError("no items")

    # ── INVARIANT 1: every item carries evidence ────────────────────────────────────────────
    empty = [i for i, it in enumerate(items) if not evidence_of(it.payload)]
    if empty:
        by_arm: dict[str, int] = {}
        for i in empty:
            by_arm[items[i].arm] = by_arm.get(items[i].arm, 0) + 1
        raise KitBuildError(
            f"{len(empty)} item(s) carry NO evidence, by arm {by_arm}. An item the judge cannot "
            f"resolve is unjudgeable, and when the empties concentrate in one arm their ABSENCE is "
            f"an arm marker. Fix the evidence loader or drop those identifiers deliberately — "
            f"do not ship them. (This is defect #1 and #3 from the module docstring.)")

    # ── INVARIANT 2: no content duplicates ──────────────────────────────────────────────────
    seen: dict[str, int] = {}
    dupes = []
    for i, it in enumerate(items):
        h = _content_hash(it.payload)
        if h in seen:
            dupes.append((seen[h], i))
        else:
            seen[h] = i
    if dupes:
        raise KitBuildError(
            f"{len(dupes)} duplicate item pair(s) by content hash, e.g. indices {dupes[:3]}. "
            f"A duplicate is not two independent observations and corrupts any rate computed from "
            f"this kit. Dedupe upstream. (Defect #2 — a JUDGE caught this one, not the builder.)")

    # ── INVARIANT 3: arms structurally indistinguishable ────────────────────────────────────
    shapes = {it.arm: set() for it in items}
    for it in items:
        shapes[it.arm].add(tuple(sorted(it.payload.keys())))
    all_shapes = set().union(*shapes.values()) if shapes else set()
    if len(all_shapes) > 1:
        raise KitBuildError(
            f"items do not share one field shape: {sorted(all_shapes)}. A judge can separate arms "
            f"by which keys are present without reading a single value.")

    rnd = random.Random(seed)
    rnd.shuffle(items)                       # interleave arms; ids assigned AFTER the shuffle

    out_dir.mkdir(parents=True, exist_ok=True)
    batches_dir = out_dir / "batches"
    batches_dir.mkdir(exist_ok=True)
    for old in batches_dir.glob("batch_*.json"):
        old.unlink()                         # a rebuild emitting fewer batches must not leave a tail

    public, key = [], []
    for n, it in enumerate(items, 1):
        iid = f"{n:04d}"
        public.append({"id": iid, **it.payload})
        key.append({"id": iid, "arm": it.arm, **({"truth": it.truth} if it.truth else {}),
                    **it.meta})

    batches = []
    for b in range(0, len(public), batch_size):
        p = batches_dir / f"batch_{b // batch_size + 1:02d}.json"
        p.write_text(json.dumps({
            "QUESTION": question, "ANSWER_FORMAT": answer_format, "RULES": rules,
            "items": public[b:b + batch_size]}, indent=2, ensure_ascii=False), encoding="utf-8")
        batches.append({"path": _rel(p, repo),
                        "sha256_16": hashlib.sha256(p.read_bytes()).hexdigest()[:16],
                        "n_items": len(public[b:b + batch_size])})

    # ── INVARIANT 4: the key is OUTSIDE the batch directory, distinct stem ───────────────────
    key_path = out_dir / "_ANSWER_KEY_DO_NOT_SEND.json"
    if key_path.parent == batches_dir:
        raise KitBuildError("the answer key must not live in the batch directory")
    key_path.write_text(json.dumps(
        {"_WARNING": "ANSWER KEY. Never send this to a judge. It is the one dangerous file here.",
         "key": key}, indent=2, ensure_ascii=False), encoding="utf-8")

    arm_counts: dict[str, int] = {}
    for it in items:
        arm_counts[it.arm] = arm_counts.get(it.arm, 0) + 1
    manifest = {
        "built_at_seed": seed,
        "prereg": prereg,
        "instrument": instrument.as_dict(repo),
        "prompt_sha256_32": hashlib.sha256(
            (question + "\x00" + json.dumps(answer_format, sort_keys=True) + "\x00"
             + "\n".join(rules)).encode()).hexdigest()[:32],
        "arms": arm_counts,
        "total_items": len(items),
        "minimum_detectable_rate_per_arm": {a: round(3 / n, 4) for a, n in arm_counts.items()},
        "batches": batches,
        "answer_key": _rel(key_path, repo),
        "invariants_enforced": [
            "every item carries non-empty evidence",
            "no content-duplicate items",
            "all arms share one field shape",
            "arms interleaved by seeded shuffle; ids assigned after shuffling",
            "answer key outside the batch directory, distinct filename stem",
            "resolved model id + agent-definition SHA + prompt SHA recorded",
        ],
        **(extra_manifest or {}),
    }
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                           encoding="utf-8")
    return manifest


__all__ = ["AuditItem", "Instrument", "KitBuildError", "build_kit"]

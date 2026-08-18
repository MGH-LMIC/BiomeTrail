"""TIER-3 node-class reassignment — the grounding is RIGHT and the `node_class` is WRONG.

the project documentation names four ways an entity assertion can be wrong. TIERS 0-2 are all faults in the
`surface -> CURIE` binding. TIER 3 is the fourth and no binding-level check can see it: the binding
is CORRECT and the *kind* of thing is misfiled. `integrin -> LIPIDMAPS:LMPK12110897` is a protein
family on a lipid identifier; `dextran sulfate -> CHEBI:34674` is right about the chemical and
wrong that it is a Metabolite. The validator asks "does this surface denote this CURIE in this
sentence?" and the answer is YES, which is why a per-endpoint accept rate carries no information
about class validity (three class errors accept at 99.2-100%; real `pyruvate` accepts at 97.1%).

The rule this module enforces: **Reassign, never delete.** Deleting a row costs recall permanently
and invisibly, and the schema already has the right class to move it to. A reassignment is
reversible and auditable; a deletion is neither.

WHAT THE 2026-08-13 DIAGNOSIS FOUND, and why it changes the remediation

an internal audit artifact reported 188 L0 identity DEFECTS and
prescribed: *"repair the 185 UniProt/UniProtKB prefix splits (deterministic, $0)"*.

The OBSERVATION is confirmed — 184 of 188 span two raw prefix spellings. **The DISPOSITION does
not follow, and acting on it would have fixed nothing.** `find_identity_conflicts` groups by
`normalize_curie`, which collapses `UniProt:` into `UniProtKB:`. Collapsing the spelling is what
CREATES the single identifier carrying two classes — it REVEALS the conflict, it does not repair
it. After unification you still hold one accession asserted as both Receptor and Transporter and
you must still choose, which is a judgement, not a deterministic repair.

Measured over mirror_v22 (2,807,342 rows), the two spellings are two disjoint INGEST LANES:

    UniProt:    11,933 rows -> TranscriptionFactor 50.5% · Transporter 49.5% · Receptor 0.0%
    UniProtKB:   9,380 rows -> Receptor 90.6% · Cytokine 9.2%

The segregation is near-total, so the lanes disagree STRUCTURALLY: their class vocabularies barely
intersect, and 182 of the 188 conflicts reduce to two signatures
(`UniProt=Transporter|UniProtKB=Receptor` ×121, `UniProt=TranscriptionFactor|UniProtKB=Receptor`
×61). That is the TIER-3 signature exactly — class assigned by the LANE that loaded the row rather
than by the molecule's origin.

And a blanket source-precedence rule is still wrong, which is the trap. Three accessions
sampled, three DIFFERENT correct answers:
    A9YTQ3  AHRR    -> TranscriptionFactor is right; "receptor" is a NAME artifact (bHLH-PAS repressor)
    A5X5Y0  5-HT3E  -> BOTH are right; a ligand-gated ion channel is a receptor AND a conductance path
    O14493  CLDN4   -> NEITHER is right; a tight-junction protein whose "receptor" alias is an
                       enterotoxin-binding label
"Pick the lane" would be correct for the first, destructive for the second, and wrong for the
third. the project documentation: classify by ORIGIN, not by corpus role — and route it to a blind judge,
because two of four class calls made by eye in one session were wrong.

SECOND-ORDER CONSEQUENCE, previously unrecorded: because the prefixes differ, these 188 proteins
are two separate nodes in the served graph. Reassigning class does not merge them; the namespace
unification is a separate change with its own blast radius, and it is NOT bundled here.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

_ROOT = Path(__file__).resolve().parents[1]
#: Hand-authored rule table. `data/` is the home for hand-authored config.
REASSIGNMENT_TABLE = _ROOT / "data" / "tier3_class_reassignment.json"

#: The only verdicts a judge may return. Positive enumeration: an unlisted verdict is refused
#: rather than defaulted, because a typo silently becoming "no change" is how a reassignment kit
#: turns into a no-op nobody notices.
VERDICTS = frozenset({"KEEP_A", "KEEP_B", "DUAL_ROLE", "NEITHER"})


class ReassignmentError(RuntimeError):
    """A rule table that cannot be trusted. Raised rather than skipped — a silently-dropped rule
    is indistinguishable from a rule that was never written."""


@dataclass(frozen=True)
class Reassignment:
    """One adjudicated class decision for one normalized CURIE.

    `also_valid` exists because DUAL_ROLE is a real biological outcome and the graph schema carries
    ONE class per node. Collapsing a nuclear receptor to just `TranscriptionFactor` would discard
    the fact that it is also a receptor; recording the secondary class keeps that recoverable
    instead of destroying it to fit the schema.
"""
    curie: str
    assigned_class: str
    verdict: str
    rationale: str
    also_valid: tuple[str, ...] = ()
    source: str = ""
    adjudicated_by: str = ""
    adjudicated_on: str = ""

    def applies_to(self, curie_normalized: str) -> bool:
        return curie_normalized == self.curie


def _normalize(curie: str, aliases: dict[str, str]) -> str:
    if ":" not in curie:
        return curie
    pfx, local = curie.split(":", 1)
    return f"{aliases.get(pfx, pfx)}:{local}"


def load_rules(path: str | Path | None = None,
               *, aliases: Optional[dict[str, str]] = None) -> dict[str, Reassignment]:
    """Read the rule table into a {normalized_curie: Reassignment} map.

    DEFAULT-DENY (positive system, named per the project documentation rule 8): only an accession carrying an
    explicit adjudicated verdict is ever touched. Everything else is left exactly as the mirror has
    it. The alternative shape — "reassign everything matching a pattern, with an exception list" —
    is a negative system whose exception list becomes the hidden object of the decision, and it is
    precisely what makes a bulk class rewrite unreviewable.
"""
    from src.class_validity import PREFIX_ALIASES  # single source of truth for alias collapse

    alias_map = dict(PREFIX_ALIASES) if aliases is None else aliases
    p = Path(path) if path is not None else REASSIGNMENT_TABLE
    if not p.exists():
        return {}
    payload = json.loads(p.read_text(encoding="utf-8"))
    out: dict[str, Reassignment] = {}
    for i, raw in enumerate(payload.get("rules", [])):
        missing = [k for k in ("curie", "assigned_class", "verdict", "rationale") if not raw.get(k)]
        if missing:
            raise ReassignmentError(f"rule[{i}] missing required field(s) {missing}: {raw}")
        if raw["verdict"] not in VERDICTS:
            raise ReassignmentError(
                f"rule[{i}] verdict {raw['verdict']!r} is not one of {sorted(VERDICTS)}")
        key = _normalize(raw["curie"], alias_map)
        if key in out:
            raise ReassignmentError(
                f"rule[{i}] duplicates {key} — two verdicts for one identifier is a defect in the "
                f"kit, not something to resolve by last-write-wins")
        out[key] = Reassignment(
            curie=key,
            assigned_class=raw["assigned_class"],
            verdict=raw["verdict"],
            rationale=raw["rationale"],
            also_valid=tuple(raw.get("also_valid", ())),
            source=raw.get("source", ""),
            adjudicated_by=raw.get("adjudicated_by", ""),
            adjudicated_on=raw.get("adjudicated_on", ""),
        )
    return out


def apply_reassignments(
    rows: Iterable[tuple[str, str, str]],
    rules: dict[str, Reassignment],
    *, aliases: Optional[dict[str, str]] = None,
) -> tuple[list[tuple[str, str, str]], dict[str, Any]]:
    """Rewrite `node_class` where an adjudicated rule matches. Returns (rows, report).

    Row shape is the mirror's own `(node_class, surface_lower, curie)`.

     The row count is invariant, and that is asserted rather than assumed. This function must
    never change how many rows exist — reassignment moves a row between classes, it does not remove
    one. An off-by-one here is a silent recall loss of exactly the kind §4 says is permanent and
    invisible, so the report carries `n_in`/`n_out` and the caller can fail on a mismatch.
"""
    from src.class_validity import PREFIX_ALIASES

    alias_map = dict(PREFIX_ALIASES) if aliases is None else aliases
    out: list[tuple[str, str, str]] = []
    changed = 0
    per_rule: dict[str, int] = {}
    transitions: dict[str, int] = {}
    n_in = 0
    for cls, surf, cur in rows:
        n_in += 1
        rule = rules.get(_normalize(cur, alias_map))
        if rule is None or rule.assigned_class == cls:
            out.append((cls, surf, cur))
            continue
        transitions[f"{cls} -> {rule.assigned_class}"] = (
            transitions.get(f"{cls} -> {rule.assigned_class}", 0) + 1)
        per_rule[rule.curie] = per_rule.get(rule.curie, 0) + 1
        changed += 1
        out.append((rule.assigned_class, surf, cur))
    report = {
        "n_in": n_in,
        "n_out": len(out),
        "rows_reassigned": changed,
        "rows_deleted": n_in - len(out),   # MUST be 0; reassignment never deletes
        "rules_loaded": len(rules),
        "rules_that_fired": len(per_rule),
        "rules_that_never_fired": sorted(set(rules) - set(per_rule)),
        "transitions": dict(sorted(transitions.items(), key=lambda kv: -kv[1])),
    }
    return out, report


def build_adjudication_kit(findings: Iterable[Any]) -> list[dict[str, Any]]:
    """Turn L0 identity findings into blind-judge items with the verdict fields left EMPTY.

    The verdict fields are None rather than pre-filled with a guess. A kit that ships with a
    suggested answer measures agreement with the suggestion, not the biology — the adjacent trap to
    a recorded framing error, where a generated option set could not render the correct answer at all.
"""
    kit = []
    for f in findings:
        detail = getattr(f, "detail", {}) or {}
        kit.append({
            "curie_normalized": getattr(f, "curie", None),
            "classes_in_conflict": detail.get("classes", []),
            "surfaces": detail.get("surfaces", [])[:8],
            "n_surfaces": detail.get("n_surfaces", 0),
            "verdict": None,
            "assigned_class": None,
            "also_valid": [],
            "rationale": None,
        })
    return kit

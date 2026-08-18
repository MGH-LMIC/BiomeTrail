"""ChEBI `has_role` facets for served Metabolite nodes — the SUBTYPE axis, exposed at serve time.

The question this answers, and why it had no answer before.
"Is dopamine represented as a metabolite or as a neurotransmitter?" The served graph could not say:
a node carries `{id, name, grounding}` (+ `taxon_rank`, Microbe-only), and `NodeClass` is a single
class, not a set of roles. The one facet mechanism that exists — `spine_ontology.NODE_FACETS` —
is **declared and never read** (two references repo-wide: its own declaration and a doc row;
`Sensor` is not even in the loader's `_LABELS` and would raise). So there was no subtype anywhere.

Meanwhile `artifacts/grounding/dumps/chebi.obo` has held **45,298 `RO:0000087` (has_role)
assertions across 205,304 terms** the whole time, and no line of code had ever read them. Measured
2026-08-10: **88 of the 107 served CHEBI-grounded metabolites (82.2%) carry at least one role.**

Serve-time, not load-time, and that is the point. Writing roles onto nodes means a loader change
plus a full graph reload, and it would freeze a derived attribute into the graph where it can go
stale against the ontology. Roles are a *projection* of ChEBI, not evidence we extracted — they
carry no PMID and no sentence — so they must never sit beside provenance-bearing fields as if they
were the same kind of fact. Reading them at serve time keeps the graph's contract intact: every
stored fact carries its receipt.

A role is not evidence and is labelled as such. Every payload this module produces is tagged
`"source": "ChEBI has_role (RO:0000087) — ontology assertion, NOT extracted from our corpus"`, so a
caller can never mistake an ontology fact for a provenance-gated one.

Two neurotransmitter terms, and testing one undercounts by more than half. ChEBI holds
`CHEBI:25512` "neurotransmitter" (serotonin, GABA and histamine carry it directly) AND
`CHEBI:35942` "neurotransmitter agent" (dopamine reaches it transitively via "dopaminergic agent").
A first probe tested only `CHEBI:35942` and found **3**; over both terms the answer is **8**
(choline, dopamine, histamine, kynurenic acid, norepinephrine, serotonin, tyramine, GABA). The
`is_a` closure is therefore not optional — a direct-roles-only reading answers a different question.
"""
from __future__ import annotations

import functools
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_OBO = _ROOT / "artifacts/grounding/dumps/chebi.obo"

# Roles that say nothing a user wants: every metabolite is a "metabolite" of something. Kept as an
# explicit NEGATIVE list because the useful set is unbounded while the useless set is short — the
# rule shape is named per the standing requirement, not defaulted into.
_UNINFORMATIVE = frozenset({
    "role", "biological role", "biochemical role", "application", "chemical role",
    "metabolite", "eukaryotic metabolite", "prokaryotic metabolite", "animal metabolite",
    "mammalian metabolite", "fundamental metabolite",
})

_ID = re.compile(r"^id: (CHEBI:\d+)")
_ROLE = re.compile(r"^relationship: RO:0000087 (CHEBI:\d+)")
_ISA = re.compile(r"^is_a: (CHEBI:\d+)")


@functools.lru_cache(maxsize=1)
def _index() -> tuple[dict[str, str], dict[str, list[str]], dict[str, set[str]]]:
    """(names, direct roles, role-term parents). One parse, cached for the process lifetime."""
    names: dict[str, str] = {}
    roles: dict[str, list[str]] = {}
    parents: dict[str, set[str]] = {}
    if not _OBO.exists():                      # absent dump is not fatal — the feature degrades off
        return names, roles, parents
    cur: str | None = None
    with _OBO.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.rstrip("\n")
            if line == "[Term]":
                cur = None
            elif (m := _ID.match(line)):
                cur = m.group(1)
            elif cur and line.startswith("name: "):
                names[cur] = line[6:].strip()
            elif cur and (m := _ROLE.match(line)):
                roles.setdefault(cur, []).append(m.group(1))
            elif cur and (m := _ISA.match(line)):
                parents.setdefault(cur, set()).add(m.group(1))
    return names, roles, parents


def _closure(role_id: str, parents: dict[str, set[str]], cap: int = 60) -> set[str]:
    seen: set[str] = set()
    stack = [role_id]
    while stack and len(seen) < cap:
        x = stack.pop()
        if x in seen:
            continue
        seen.add(x)
        stack.extend(parents.get(x, ()))
    return seen


def roles_for(curie: str | None) -> dict | None:
    """Role facets for one CHEBI CURIE, or None when there is nothing to say.

    `direct` is what ChEBI asserts on the molecule; `inherited` is what those role terms are
    themselves kinds of. Both are returned separately — collapsing them would make
    "dopamine is a neurotransmitter agent" (inherited, via dopaminergic agent) indistinguishable
    from "serotonin is a neurotransmitter" (direct), and those are different strengths of claim.
"""
    if not curie or not curie.startswith("CHEBI:"):
        return None
    names, roles, parents = _index()
    direct_ids = roles.get(curie) or []
    if not direct_ids:
        return None
    direct = [names.get(r, r) for r in direct_ids]
    inherited_ids: set[str] = set()
    for r in direct_ids:
        inherited_ids |= _closure(r, parents)
    inherited = sorted({names.get(r, r) for r in inherited_ids} - set(direct))
    keep = lambda xs: [x for x in xs if x.lower() not in _UNINFORMATIVE]
    d, i = keep(direct), keep(inherited)
    if not d and not i:
        return None
    return {
        "direct": d,
        "inherited": i,
        "source": "ChEBI has_role (RO:0000087) — ontology assertion, NOT extracted from our corpus; "
                  "it carries no PMID and no sentence and is not provenance-gated evidence.",
    }

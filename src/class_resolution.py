"""Deterministic node-class resolution for a graph whose nodes carry more than one class.

Why this exists — measured 2026-08-04, and it reached users.

Set-semantics gives a node identity = accession and class = SET, so a node legitimately carries
several classes: `rankl` (UniProtKB:O14788) and `il-12b` (P29460) are BOTH `Cytokine` and
`Receptor`. Twenty query sites read `labels(n)[0]`.

**`labels(n)[0]` is NOT DETERMINISTIC.** Neo4j does not promise label order, so the same node can
render `Cytokine` in one response and `Receptor` in the next. On 2026-08-04 a census built that way
reported three triple types that do not exist — `Cytokine→Cytokine`, `Cytokine→Pathway`,
`Metabolite→Cytokine` — and they were escalated as possible contamination in a served graph. The
graph was clean: 69,678 of 69,678 edges are admissible under some label assignment, 0 under none.
The instrument was wrong, and it had been wrong in the API for as long as the dual-role nodes have
existed.

The general shape, which is the reusable part: **a query whose answer depends on an ordering the
database does not guarantee is not a query, it is a sample.** Our own schema fix (set-semantics,
which we wanted) outran our own read path (`[0]`, which nobody revisited). That is the same class as
the seven declared-not-wired instances — correct code, and the CALL was never updated.

What this does instead. Given both endpoints' full label sets and the edge type, resolve the pair
against `ALLOWED_EDGES`:

  * exactly one admissible combination  -> use it. This is the common case and it is EXACT, not a
    guess: the grammar itself disambiguates, because `Cytokine -INDUCES-> Cytokine` is not
    admissible while `Receptor -INDUCES-> Cytokine` is.
  * several admissible combinations     -> pick the lexicographically smallest FOR STABILITY and
    report `ambiguous=True`, so a caller that cares can see it rather than inherit a coin flip.
  * none admissible                     -> fall back to sorted order and report `ambiguous=True`.
    Do NOT raise: the serving path must not 500 on a data question, and 0 such edges exist today.

For a node with no edge context (an entity lookup), there is nothing to resolve against, so the
answer is the sorted label list's first element — arbitrary but STABLE, which is the property that
was missing.

`primary_class` CLOSES THE "ARBITRARY" HALF. The paragraph above was honest about
what it could not do: with no edge to resolve against, stability was the best available property and
the choice itself was still arbitrary. It no longer has to be. The 2026-08-13 TIER-3 adjudication
(4 independent blind Opus judges, 188/188 UniProt class conflicts) produced a PRIMARY class per
node, and 2026-08-18 stamped it onto the served graph as `primary_class`, with the judge-confirmed
second role in `also_valid_classes`. Where that property is present it is the ADJUDICATED answer and
outranks both rules here; `resolve_single(labels, primary=...)` takes it. Sorted-first remains the
fallback for a node the adjudication never covered.

It does NOT outrank `resolve_pair`. With an edge in hand the grammar is EXACT — `Cytokine
-INDUCES-> Cytokine` is inadmissible while `Receptor -INDUCES-> Cytokine` is — and an exact
derivation beats a per-node default. `primary_class` is the tie-break for the context-free case and
for a pair the grammar reports ambiguous, never a replacement for the grammar.
"""
from __future__ import annotations

from typing import Iterable, Sequence

_ALLOWED: set[tuple[str, str, str]] | None = None


def _allowed() -> set[tuple[str, str, str]]:
    global _ALLOWED
    if _ALLOWED is None:
        from src.spine_ontology import ALLOWED_EDGES
        _ALLOWED = {(s.value, e.value, d.value) for s, e, d in ALLOWED_EDGES}
    return _ALLOWED


def strip(labels: Iterable[str] | str | None) -> list[str]:
    """Normalise a label field to a sorted list of real node classes.

    Accepts a list (the new Cypher shape), a bare string (the old shape, so a half-migrated call
    site degrades to its previous behaviour instead of crashing), or None.
"""
    if labels is None:
        return []
    if isinstance(labels, str):
        return [labels] if labels and labels != "Entity" else []
    return sorted({l for l in labels if l and l != "Entity"})


def resolve_pair(
    src_labels: Sequence[str] | str | None,
    edge_type: str | None,
    dst_labels: Sequence[str] | str | None,
) -> tuple[str | None, str | None, bool]:
    """-> (src_class, dst_class, ambiguous). See the module docstring for the rules."""
    sl, dl = strip(src_labels), strip(dst_labels)
    if not sl or not dl:
        return (sl[0] if sl else None, dl[0] if dl else None, False)
    if len(sl) == 1 and len(dl) == 1:
        return sl[0], dl[0], False
    if edge_type:
        ok = [(a, b) for a in sl for b in dl if (a, edge_type, b) in _allowed()]
        if len(ok) == 1:
            return ok[0][0], ok[0][1], False
        if ok:
            a, b = sorted(ok)[0]
            return a, b, True
    return sl[0], dl[0], True


def resolve_single(labels: Sequence[str] | str | None,
                   primary: str | None = None) -> str | None:
    """Class for a node with no edge context.

    `primary` is the node's adjudicated `primary_class` when it has one. It wins over sorted-first
    — that is the whole point: sorted-first is stable but arbitrary, and an adjudicated verdict is
    neither. It is still checked against `labels`, because a primary the node does not actually
    carry would be a class this graph never asserted (the same refusal
    `scripts/repair_served_node_classes.py` makes: never INVENT a class).
"""
    ls = strip(labels)
    if primary and primary in ls:
        return primary
    return ls[0] if ls else None

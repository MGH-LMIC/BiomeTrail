"""Read-only Cypher traversals over the Metabolite-Receptor Spine in Neo4j.

Every function returns ``(cypher, params)``; values are passed as Cypher
parameters, never string-interpolated. ``assert_read_only`` rejects any write
clause and is enforced by ``tests/test_spine_graph_queries.py`` — a write clause
can never be introduced into the query layer silently. Node labels are the spine
``NodeClass`` values (Microbe/Metabolite/Receptor/Pathway); relationship types are
the ``EdgeType`` values.
"""
from __future__ import annotations

import re

_WRITE_CLAUSE = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|CALL\s*\{)\b", re.IGNORECASE
)

# The directed admissible spine relationships, by hop.
_PRODUCES = ":PRODUCES|CONVERTS"
_ACTIVATES = ":ACTIVATES|BINDS"
_TRIGGERS = ":TRIGGERS|MODULATES"
# The microbial enzyme lane (added 2026-06-30 with the Enzyme node type): a microbe
# ENCODES an enzyme that CATALYZES a metabolite — the conversion machinery.
_ENCODES = ":ENCODES"
_CATALYZES = ":CATALYZES"
# The outcome-association lane: signed (POS/NEG) where the evidence is directional, plain
# ASSOCIATED_WITH otherwise. Used by the microbe->outcome and outcome-mechanism traversals.
_OUTCOME_ASSOC = ":POSITIVELY_ASSOCIATED_WITH|NEGATIVELY_ASSOCIATED_WITH|ASSOCIATED_WITH"
# The producer hop feeding a metabolite whose OUTCOME association is the direct endpoint.
# Receptor->Pathway->Outcome CHAINING is deliberately EXCLUDED here: per the PATHWAY RULING
# the outcome is reached by a DIRECT association (Metabolite/Receptor->Outcome), never by
# routing THROUGH a pathway. Pathway stays a side mechanistic-context branch (four_hop_paths),
# not an outcome-routing hop. The direct Pathway->Outcome text edge itself is untouched.
_METABOLITE_PRODUCER_UP = ":PRODUCES|CONVERTS"


def assert_read_only(cypher: str) -> None:
    """Raise ``ValueError`` if a write clause appears in a query string."""
    if _WRITE_CLAUSE.search(cypher):
        raise ValueError(f"write clause in read-only query: {cypher!r}")


def four_hop_paths(limit: int = 50):
    """All connected Microbe -> Metabolite -> Receptor -> Pathway traversals."""
    cypher = (
        f"MATCH (mi:Microbe)-[{_PRODUCES}]->(m:Metabolite)"
        f"-[{_ACTIVATES}]->(r:Receptor)"
        f"-[{_TRIGGERS}]->(p:Pathway) "
        "RETURN mi.name AS microbe, m.name AS metabolite, r.name AS receptor, p.name AS pathway "
        "ORDER BY microbe, metabolite, receptor, pathway LIMIT $limit"
    )
    assert_read_only(cypher)
    return cypher, {"limit": int(limit)}


def densest_metabolite_hub(limit: int = 10):
    """Metabolites ranked by (distinct upstream microbes) x (distinct downstream
    receptors) — the hub the spine is densest around (expected: short-chain fatty acid)."""
    cypher = (
        f"MATCH (mi:Microbe)-[{_PRODUCES}]->(m:Metabolite) "
        "WITH m, count(DISTINCT mi) AS producers "
        f"MATCH (m)-[{_ACTIVATES}]->(r:Receptor) "
        "WITH m, producers, count(DISTINCT r) AS receptors "
        "RETURN m.name AS metabolite, producers, receptors, producers*receptors AS density "
        "ORDER BY density DESC, metabolite LIMIT $limit"
    )
    assert_read_only(cypher)
    return cypher, {"limit": int(limit)}


def four_hop_through_densest_hub(limit: int = 50):
    """The 4-hop traversals routed through the single densest hub metabolite (the
    one the most microbes produce) — the dense pathway cluster to visualize."""
    cypher = (
        f"MATCH (mi0:Microbe)-[{_PRODUCES}]->(m:Metabolite) "
        "WITH m, count(DISTINCT mi0) AS producers ORDER BY producers DESC LIMIT 1 "
        f"MATCH (mi:Microbe)-[{_PRODUCES}]->(m)-[{_ACTIVATES}]->(r:Receptor)-[{_TRIGGERS}]->(p:Pathway) "
        "RETURN m.name AS hub, mi.name AS microbe, r.name AS receptor, p.name AS pathway "
        "ORDER BY microbe, receptor, pathway LIMIT $limit"
    )
    assert_read_only(cypher)
    return cypher, {"limit": int(limit)}


def enzyme_conversion_paths(limit: int = 50):
    """The microbial conversion machinery: Microbe -[:ENCODES]-> Enzyme -[:CATALYZES]->
    Metabolite. Surfaces the enzyme lane added 2026-06-30 (e.g. Bacteroides ENCODES bile
    salt hydrolase which CATALYZES bile salts; E. coli ENCODES tryptophanase -> indole)."""
    cypher = (
        f"MATCH (mi:Microbe)-[{_ENCODES}]->(e:Enzyme)"
        f"-[{_CATALYZES}]->(m:Metabolite) "
        "RETURN mi.name AS microbe, e.name AS enzyme, m.name AS metabolite "
        "ORDER BY microbe, enzyme, metabolite LIMIT $limit"
    )
    assert_read_only(cypher)
    return cypher, {"limit": int(limit)}


def microbe_outcome_paths(limit: int = 50):
    """Direct Microbe -> Outcome associations — the organism-level multi-system outcome lane.
    Signed where the evidence is directional (POSITIVELY/NEGATIVELY_ASSOCIATED_WITH), else the
    plain ASSOCIATED_WITH text-evidence edge."""
    cypher = (
        f"MATCH (mi:Microbe)-[r{_OUTCOME_ASSOC}]->(o:Outcome) "
        "RETURN mi.name AS microbe, type(r) AS sign, o.name AS outcome "
        "ORDER BY microbe, outcome LIMIT $limit"
    )
    assert_read_only(cypher)
    return cypher, {"limit": int(limit)}


def outcome_mechanism_paths(limit: int = 50):
    """Outcome -> cited mechanism: a producer drives a metabolite whose DIRECT association
    is the outcome — i.e. Microbe-[:PRODUCES]->Metabolite (or Metabolite-[:CONVERTS]->
    Metabolite), then -[assoc]->Outcome. The middle node is pinned to :Metabolite, so the
    outcome is reached only by the DIRECT Metabolite->Outcome association — never by
    CHAINING Receptor->Pathway->Outcome (the dead outcome-routing hop; PATHWAY RULING).
    The direct Pathway->Outcome text edge itself stays queryable; it is simply not walked
    THROUGH here. Each edge is drill-down-able for PMID + verbatim sentence."""
    cypher = (
        f"MATCH (up)-[{_METABOLITE_PRODUCER_UP}]->(mid:Metabolite)-[r{_OUTCOME_ASSOC}]->(o:Outcome) "
        "RETURN up.name AS upstream, [l IN labels(up) WHERE l<>'Entity'] AS upstream_class, "
        "mid.name AS mechanism, [l IN labels(mid) WHERE l<>'Entity'] AS mechanism_class, o.name AS outcome "
        "ORDER BY outcome, mechanism LIMIT $limit"
    )
    assert_read_only(cypher)
    return cypher, {"limit": int(limit)}


def node_label_counts():
    # UNWIND, not a list-valued grouping key. Returning the label LIST groups
    # a dual-class node into its OWN bucket — `["Cytokine","Receptor"]` became a group of 2 that
    # then collapsed onto the key "Cytokine" downstream and CLOBBERED the real 118. UNWIND counts a
    # two-class node under BOTH classes, which is the convention `build_graph_census.py` already
    # states and reports as `nodes_multiclass`.
    # CONSEQUENCE, stated because it looks like an error: the per-class column does NOT sum to
    # the distinct node total. That is correct — 2 nodes are counted twice, by design.
    cypher = ("MATCH (n) UNWIND [l IN labels(n) WHERE l<>'Entity'] AS label "
              "RETURN label, count(*) AS n ORDER BY n DESC")
    assert_read_only(cypher)
    return cypher, {}


def edge_type_counts():
    cypher = "MATCH -[r]-> RETURN type(r) AS edge_type, count(*) AS n ORDER BY n DESC"
    assert_read_only(cypher)
    return cypher, {}



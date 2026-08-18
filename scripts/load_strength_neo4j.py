"""Set the Evidence Strength Score onto live Neo4j relationships (Chirumbolo critique #3, made
concrete on the graph). Non-destructive — recomputes strength per production edge and SETs
r.strength_score / r.strength_tier / r.hedged on the matching rels, so the app colours edges by
reliability (corroboration + study-design + sample, NOT impact factor) and surfaces hedge-uncertainty.

Aggregates the production edges by node `id` (grounding CURIE else surface) — the identity
neo4j_load_spine MERGEs on. Password: NEO4J_PASSWORD env, else the running container (never printed).
Usage: python scripts/load_strength_neo4j.py [edges.jsonl]
"""
from __future__ import annotations
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.study_quality import (
    evidence_strength_score, is_mechanistic_edge, score_edge, strength_tier)
from src.faithfulness_cues import hedge_reason
from src.config import MESH_CACHE, SPINE_EDGES_VERIFIED

MESH = ROOT / MESH_CACHE


def neo4j_password() -> str:
    pw = os.environ.get("NEO4J_PASSWORD")
    if pw:
        return pw
    try:
        out = subprocess.run(["docker", "inspect", "sanomap-neo4j"], capture_output=True, text=True).stdout
        auth = next((e.split("=", 1)[1] for e in json.loads(out)[0]["Config"]["Env"] if e.startswith("NEO4J_AUTH=")), "")
        return auth.split("/", 1)[1] if "/" in auth else ""
    except Exception:  # noqa: BLE001
        return ""


def main() -> int:
    edges_path = Path(sys.argv[1] if len(sys.argv) > 1 else SPINE_EDGES_VERIFIED)
    if not edges_path.exists():
        edges_path = ROOT / "artifacts" / "slice" / "spine_edges.jsonl"
    pmid_pub = {str(json.loads(l)["pmid"]): json.loads(l).get("pub_types", []) for l in MESH.open()} if MESH.exists() else {}

    agg: dict = defaultdict(lambda: {"pmids": set(), "sents": set()})
    for l in edges_path.open():
        e = json.loads(l)
        sid = (e.get("src_grounding") or e["src"])
        did = (e.get("dst_grounding") or e["dst"])
        g = agg[(sid, e["edge_type"], did)]
        if e.get("pmid"):
            g["pmids"].add(str(e["pmid"]))
        for s in (e.get("sentences") or [e.get("sentence", "")]):
            if s:
                g["sents"].add(s)

    payload = []
    for (sid, et, did), g in agg.items():
        pmids, sents = list(g["pmids"]), list(g["sents"])
        # The MeSH/PublicationType design rank was DROPPED from the score on 2026-07-13 (95.2%-degenerate
        # by data). The paper facts that replaced it (assay_tier T1..T5 / true_N) come from the (:Paper)
        # store, which this legacy one-off does not load — so it scores on CORROBORATION ALONE, honestly,
        # rather than passing a term it cannot source. Use scripts/neo4j_load_spine.py (which threads the
        # PaperStore) for a scored load; this script only refreshes strength props on an existing graph.
        sq = score_edge(pmids=pmids, sentences=sents)
        hedged = bool(sents) and all(hedge_reason(s) for s in sents)
        st = evidence_strength_score(pmid_support=sq["pmid_support"], hedged=hedged,
                                     mechanistic=is_mechanistic_edge(et), edge_type=et,
                                     sentence_support=sq["sentence_support"])
        payload.append({"sid": sid, "did": did, "et": et,
                        "score": st, "tier": strength_tier(st, pmid_support=sq["pmid_support"], hedged=hedged),
                        "hedged": hedged})

    pw = neo4j_password()
    if not pw:
        print("ERROR: no NEO4J_PASSWORD (env or container)", file=sys.stderr)
        return 2
    from neo4j import GraphDatabase
    driver = GraphDatabase.driver(os.environ.get("NEO4J_URI", "neo4j://localhost:7687"),
                                  auth=(os.environ.get("NEO4J_USER", "neo4j"), pw))
    cypher = ("UNWIND $rows AS row MATCH (s {id: row.sid})-[r]->(d {id: row.did}) WHERE type(r)=row.et "
              "SET r.strength_score=row.score, r.strength_tier=row.tier, r.hedged=row.hedged RETURN count(r) AS n")
    try:
        with driver.session() as s:
            n = s.run(cypher, rows=payload).single()["n"]
            tot = s.run("MATCH ()-[x]->() RETURN count(x) AS c").single()["c"]
            tg = s.run("MATCH -[x]-> WHERE x.strength_tier IS NOT NULL RETURN count(x) AS c").single()["c"]
            dist = {r["t"]: r["c"] for r in s.run("MATCH -[x]-> WHERE x.strength_tier IS NOT NULL RETURN x.strength_tier AS t, count(*) AS c")}
    finally:
        driver.close()
    print(f"edges aggregated: {len(payload)} | rel-matches set: {n} | graph now {tg}/{tot} rels carry strength_tier")
    print(f"  live strength_tier distribution: {dist}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

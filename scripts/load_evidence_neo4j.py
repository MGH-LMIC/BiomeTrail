"""Set DESCRIPTIVE model-system tags on live Neo4j relationships from tag_edges_evidence's
*.graph.jsonl.

`model_systems` is a descriptive filter facet (human/mouse/in-vitro/clinical-trial), NOT a
credibility score (that is the Evidence Strength Score, study_quality / scripts/score_strength_poc).

Keys each rel by node `id` (grounding CURIE when present, else surface) — the SAME identity
neo4j_load_spine.py MERGEs on — and SETs r.model_systems, so the app's /api/graph?model_systems=
filter works against the live graph. Read-from-file, write-to-Neo4j, idempotent.

Password: NEO4J_PASSWORD env first, else recovered from the running container's NEO4J_AUTH (never
printed). Usage: python scripts/load_evidence_neo4j.py [evidence.graph.jsonl]
"""
from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path


def neo4j_password() -> str:
    pw = os.environ.get("NEO4J_PASSWORD")
    if pw:
        return pw
    try:  # fall back to the running container's config (value used, never printed)
        out = subprocess.run(["docker", "inspect", "sanomap-neo4j"],
                             capture_output=True, text=True).stdout
        env = json.loads(out)[0]["Config"]["Env"]
        auth = next((e.split("=", 1)[1] for e in env if e.startswith("NEO4J_AUTH=")), "")
        return auth.split("/", 1)[1] if "/" in auth else ""
    except Exception:  # noqa: BLE001
        return ""


def main() -> int:
    graph_path = Path(sys.argv[1] if len(sys.argv) > 1 else "artifacts/slice/evidence.graph.jsonl")
    uri = os.environ.get("NEO4J_URI", "neo4j://localhost:7687")
    user = os.environ.get("NEO4J_USER", "neo4j")
    pw = neo4j_password()
    if not pw:
        print("ERROR: no NEO4J_PASSWORD (env or container)", file=sys.stderr)
        return 2
    rows = [json.loads(l) for l in graph_path.open() if l.strip()]
    payload = [{
        "src_id": r.get("src_grounding") or r["src"],
        "dst_id": r.get("dst_grounding") or r["dst"],
        "et": r["edge_type"],
        "ms": r["model_systems"],
    } for r in rows]

    from neo4j import GraphDatabase
    driver = GraphDatabase.driver(uri, auth=(user, pw))
    cypher = (
        "UNWIND $rows AS row "
        "MATCH (s {id: row.src_id})-[r]->(d {id: row.dst_id}) "
        "WHERE type(r) = row.et "
        "SET r.model_systems = row.ms "
        "RETURN count(r) AS n"
    )
    try:
        driver.verify_connectivity()
        with driver.session() as s:
            n = s.run(cypher, rows=payload).single()["n"]
            total = s.run("MATCH ()-[x]->() RETURN count(x) AS c").single()["c"]
            tagged = s.run("MATCH -[x]-> WHERE x.model_systems IS NOT NULL "
                           "RETURN count(x) AS c").single()["c"]
    finally:
        driver.close()
    print(f"graph rows: {len(rows)} | rel-matches set: {n} | graph now {tagged}/{total} "
          f"rels carry model_systems (descriptive; NOT a credibility score)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

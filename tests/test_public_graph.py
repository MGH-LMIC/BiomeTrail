"""Mechanical projection and immutable public serving, independent of source-rights classification."""
import gzip
import hashlib
import json
import sqlite3

import pytest


class ApprovedFixturePermissions:
    def prepare_receipts(self, receipts):
        pass

    def node_label(self, name, grounding):
        return ("GENE" if name == "restricted alias" else name), "Fixture independent source"

    def receipt(self, pmid, sentence, condition=None):
        allowed = pmid == "123"
        return {"pmid": pmid, "sentence": sentence if allowed else None,
                "condition": condition if allowed else None,
                "permission_status": "permitted_quote" if allowed else "citation_only",
                "permission_reason": "Fixture source permission", "license": "CC BY 4.0" if allowed else None,
                "license_url": "https://creativecommons.org/licenses/by/4.0/" if allowed else None,
                "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/", "title": "Source title",
                "authors": ["A. Author"], "year": 2025, "copyright": "The authors",
                "change_note": "Unaltered source excerpt" if allowed else None}


def source_rows():
    nodes = [
        {"id": "NCBITaxon:1", "labels": ["Entity", "Microbe"], "properties": {"name": "microbe", "grounding": "NCBITaxon:1"}},
        {"id": "CHEBI:1", "labels": ["Entity", "Metabolite"], "properties": {"name": "butyrate", "grounding": "CHEBI:1"}},
        {"id": "UniProtKB:1", "labels": ["Entity", "Receptor"], "properties": {"name": "restricted alias", "grounding": "UniProtKB:1"}},
    ]
    properties = {"model_systems": ["Mouse"], "strength_tier": "single", "support": 2,
                  "primary_support": 1, "provenance": "primary", "provenance_tier": "PRIMARY",
                  "hedged": False, "ev_pmids": ["123", "456"], "pmids": ["123", "456"],
                  "ev_sentences": ["Permitted source words.", "WITHHELD source words."],
                  "sentences": ["Permitted source words.", "WITHHELD source words."],
                  "ev_conditions": ["source words", "source words"],
                  "ev_sentence_sha1s": ["allowed-hash", "private-hash"],
                  "ev_substrates": ["words", "WITHHELD"], "secret": "NEVER PUBLIC"}
    edges = [
        {"source_id": "NCBITaxon:1", "target_id": "CHEBI:1", "edge_type": "PRODUCES", "properties": properties},
        {"source_id": "CHEBI:1", "target_id": "UniProtKB:1", "edge_type": "ACTIVATES", "properties": properties},
    ]
    return nodes, edges


def write_rows(path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")


@pytest.fixture
def graph_release(tmp_path):
    from scripts.build_public_graph import build_public_graph
    nodes, edges = source_rows()
    node_path, edge_path = tmp_path / "nodes.jsonl.gz", tmp_path / "edges.jsonl.gz"
    write_rows(node_path, nodes); write_rows(edge_path, edges)
    output = tmp_path / "release"
    manifest = build_public_graph(node_path, edge_path, ApprovedFixturePermissions(), output, version="fixture-v1")
    return output, manifest


def test_builder_keeps_real_graph_fields_and_gates_every_quote_path(graph_release):
    from app.public.store import PublicStore
    root, manifest = graph_release
    store = PublicStore(root / "snapshot.json", root / "data")
    full = store.overview()
    assert full["meta"]["nodes"] == 3 and full["meta"]["links"] == 2
    assert full["links"][0]["model_systems"] == ["Mouse"]
    assert full["links"][0]["strength_tier"] == "single"
    assert full["links"][0]["primary_support"] == 1
    assert full["links"][1]["target"] == "GENE"
    evidence = store.evidence("microbe", "butyrate")
    row = evidence["edges"][0]
    assert row["ev_pmids"] == ["123", "456"]
    assert row["ev_sentences"] == ["Permitted source words.", ""]
    assert row["ev_conditions"] == ["source words", None]
    assert row["ev_sentence_sha1s"] == ["allowed-hash", None]
    assert row["ev_substrates"] == ["words", None]
    assert row["public_receipts"][1]["permission_status"] == "citation_only"
    assert "WITHHELD" not in json.dumps(evidence) and "NEVER PUBLIC" not in json.dumps(evidence)
    assert manifest["permissions"]["permitted_quotes"] == 2
    assert manifest["permissions"]["citation_only"] == 2
    assert manifest["permissions"]["relabelled_nodes"] == 1
    assert "restricted alias" not in json.dumps(full)
    assert not (root / "data/full.json.gz").exists()


def test_store_supports_original_search_entity_ego_and_stats_shapes(graph_release):
    from app.public.store import PublicStore
    root, _ = graph_release
    store = PublicStore(root / "snapshot.json", root / "data")
    [hit] = store.search("butyr")["results"]
    assert {key: hit[key] for key in ("id", "name", "label")} == {"id": "CHEBI:1", "name": "butyrate", "label": "Metabolite"}
    assert store.entity(idx=hit["idx"])["cards"][0]["name"] == "butyrate" and store.name_of(hit["idx"]) == "butyrate"
    assert store.search("%' OR 1=1 --")["results"] == []
    card = store.entity(name="butyrate")["cards"][0]
    assert card["degree"] == {"edges": 2, "neighbours": 2}
    assert card["classes"] == ["Metabolite"]
    assert store.entity(curie="CHEBI:1")["found"] is True
    assert store.entity(name="not present")["found"] is False
    ego = store.ego("microbe", depth=1, min_support=1, per_node=30, cap=1000)
    assert {n["id"] for n in ego["nodes"]} == {"microbe", "butyrate"}
    assert ego["meta"]["seeds"] == ["microbe"] and ego["meta"]["depth"] == 1
    assert len(store.ego("microbe", depth=2, min_support=1, per_node=30, cap=1)["links"]) == 1
    assert store.ego("microbe", depth=2, min_support=1, per_node=30, cap=1)["meta"]["truncated"] is True
    assert store.stats()["edges"] == [{"edge_type": "ACTIVATES", "n": 1}, {"edge_type": "PRODUCES", "n": 1}]
    assert store.model_systems() == {"model_systems": ["Mouse"]}
    missing = store.ego("unknown", depth=1, min_support=1, per_node=30, cap=1000)
    assert missing["meta"]["mechanistic"] == 0 and missing["meta"]["association"] == 0


def test_store_uses_immutable_read_only_database_and_rejects_tampering(graph_release):
    from app.public.store import PublicStore
    root, manifest = graph_release
    store = PublicStore(root / "snapshot.json", root / "data")
    with store.connection() as connection:
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM nodes")
    assert store.evidence("private", "butyrate") is None
    with (root / "data/graph.sqlite").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError):
        PublicStore(root / "snapshot.json", root / "data")


def test_actual_graph_projection_is_not_limited_to_eighty_demo_nodes(tmp_path):
    from scripts.build_public_graph import build_public_graph
    nodes = [{"id": f"NCBITaxon:{i}", "labels": ["Microbe", "Entity"],
              "properties": {"name": f"microbe {i}", "grounding": f"NCBITaxon:{i}"}} for i in range(100)]
    _, template = source_rows()
    edges = [dict(template[0], source_id=f"NCBITaxon:{i}", target_id=f"NCBITaxon:{i+1}") for i in range(99)]
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    manifest = build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), tmp_path / "out")
    assert manifest["counts"] == {"nodes": 100, "links": 99}


def test_equal_names_keep_canonical_identity_and_every_relationship(tmp_path):
    from scripts.build_public_graph import build_public_graph
    nodes, edges = source_rows()
    nodes[2]["properties"]["name"] = "butyrate"
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    manifest = build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), tmp_path / "out")
    from app.public.store import PublicStore
    graph = PublicStore(tmp_path / "out/snapshot.json", tmp_path / "out/data").overview()
    assert len({node["id"] for node in graph["nodes"]}) == 3
    assert manifest["counts"]["links"] == 2
    assert all(link["source"] in {node["id"] for node in graph["nodes"]} for link in graph["links"])


def test_whole_pmid_index_cannot_escape_retained_receipt_limit(tmp_path):
    from scripts.build_public_graph import build_public_graph
    from app.public.store import PublicStore
    nodes, edges = source_rows()
    for edge in edges:
        edge["properties"] = {**edge["properties"], "pmids": [str(i) for i in range(10000)], "support": 10000}
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), tmp_path / "out")
    store = PublicStore(tmp_path / "out/snapshot.json", tmp_path / "out/data")
    result = store.evidence("microbe", "butyrate")["edges"][0]
    assert result["pmids"] == ["123", "456"] and result["support"] == 10000


def test_overview_is_fixed_and_bounded_while_all_real_entities_remain_searchable(tmp_path):
    from scripts.build_public_graph import build_public_graph
    from app.public.store import PublicStore
    nodes = [{"id": f"NCBITaxon:{i}", "labels": ["Microbe", "Entity"],
              "properties": {"name": f"actual entity {i}", "grounding": f"NCBITaxon:{i}"}} for i in range(1100)]
    _, template = source_rows()
    edges = [dict(template[0], source_id=f"NCBITaxon:{i}", target_id=f"NCBITaxon:{i+1}") for i in range(1099)]
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), tmp_path / "out")
    store = PublicStore(tmp_path / "out/snapshot.json", tmp_path / "out/data")
    view = store.overview()
    assert view["meta"]["total_nodes"] == 1100 and view["meta"]["total_links"] == 1099
    assert len(view["nodes"]) <= 1000 and len(view["links"]) <= 2000 and view["meta"]["truncated"] is True
    assert store.entity(name="actual entity 1099")["found"] is True
    assert len(store.search("actual entity")["results"]) == 25
    assert not (tmp_path / "out/data/full.json.gz").exists()


def test_oversized_provenance_tag_array_fails_before_publication(tmp_path):
    from scripts.build_public_graph import build_public_graph
    nodes, edges = source_rows()
    edges[0]["properties"]["run_manifest_ids"] = ["run"] * 65
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    with pytest.raises(ValueError, match="provenance array"):
        build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), tmp_path / "out")


def test_unused_internal_lane_quality_path_is_not_public(graph_release):
    from app.public.store import PublicStore
    root, _ = graph_release
    row = PublicStore(root / "snapshot.json", root / "data").evidence("microbe", "butyrate")["edges"][0]
    assert "lane_quality" not in row
    assert "lane_precision" in row


def decode_geometry(raw):
    """Independent reader of the BTRL v1 layout documented in scripts/public_display.py."""
    import struct
    magic, version, header, nodes, edges, node_stride, edge_stride, vocab_bytes = struct.unpack_from("<4sHHIIHHI", raw)
    assert (magic, version, header, node_stride, edge_stride) == (b"BTRL", 1, 32, 8, 20)
    node_rows = [struct.unpack_from("<BBBB", raw, header + 8 * i) for i in range(nodes)]
    start = header + 8 * nodes
    edge_rows = [struct.unpack_from("<IIBBBBHHH", raw, start + 20 * i) for i in range(edges)]
    vocab = json.loads(raw[start + 20 * edges:])
    assert len(raw) == start + 20 * edges + vocab_bytes
    return node_rows, edge_rows, vocab


def test_geometry_carries_topology_and_codes_but_no_identity(graph_release):
    import sqlite3
    root, manifest = graph_release
    raw = gzip.decompress((root / "data/geometry.bin.gz").read_bytes())
    assert len(raw) == manifest["files"]["data/geometry.bin.gz"]["uncompressed_bytes"]
    for identity in (b"microbe", b"butyrate", b"GENE", b"NCBITaxon", b"CHEBI", b"UniProtKB", b"Permitted", b"123"):
        assert identity not in raw  # "Microbe" is schema vocabulary; the lower-case entity name is not
    nodes, edges, vocab = decode_geometry(raw)
    db = sqlite3.connect(root / "data/graph.sqlite")
    name = dict(db.execute("SELECT i.idx, n.name FROM node_index i JOIN nodes n ON n.canonical=i.canonical"))
    cls = {row[0]: json.loads(row[1])["node_class"] for row in db.execute("SELECT name,node_json FROM nodes")}
    assert sorted(name) == list(range(3))
    assert [vocab["classes"][row[0]] for row in nodes] == [cls[name[i]] for i in range(3)]
    decoded = {(name[s], name[t], vocab["edge_types"][et], vocab["lanes"][lane], sup)
               for s, t, et, lane, strength, flags, sup, primary, mask in edges}
    rendered = {(e["source"], e["target"], e["edge_type"], e["lane"], e["support"])
                for e in (json.loads(r) for (r,) in db.execute("SELECT render_json FROM edges"))}
    assert decoded == rendered
    assert all(vocab["model_systems"][0] == "Mouse" and mask == 1 and flags & 1 for *_, flags, _s, _p, mask in edges)
    landmarks = json.loads(db.execute("SELECT value FROM metadata WHERE key='landmarks'").fetchone()[0])["landmarks"]
    assert {item["name"] for item in landmarks} == {"microbe", "butyrate", "GENE"}


def test_geometry_edge_order_is_not_the_published_edge_order(tmp_path):
    """Edge records in `edges.id` order would align with an earlier JSON map and leak every name."""
    import random, sqlite3
    from scripts.public_display import write_geometry
    db = sqlite3.connect(tmp_path / "g.sqlite")
    db.executescript("CREATE TABLE nodes (canonical TEXT, name TEXT, node_json TEXT);"
                     "CREATE TABLE edges (id INTEGER PRIMARY KEY, render_json TEXT); CREATE TABLE metadata (key TEXT, value TEXT);")
    names = [f"entity{i:03d}" for i in range(40)]
    for name in names:
        db.execute("INSERT INTO nodes VALUES(?,?,?)", (name, name, json.dumps({"name": name, "grounding": None, "node_class": "Microbe",
                                                                              "primary_class": None, "also_valid_classes": []})))
    for i in range(200):
        edge = {"source": names[i % 40], "target": names[(i * 7 + 1) % 40], "edge_type": "PRODUCES", "lane": "Microbe->Microbe",
                "tier": "mechanistic", "model_systems": [], "support": i + 1, "primary_support": None, "provenance": None,
                "provenance_tier": None, "hedged": False, "strength_tier": None}
        db.execute("INSERT INTO edges(render_json) VALUES(?)", (json.dumps(edge),))
    write_geometry(db, tmp_path / "g.bin.gz", sectors=lambda rows: ({}, [None] * len(rows)), rng=random.Random(7))
    _, edges, _ = decode_geometry(gzip.decompress((tmp_path / "g.bin.gz").read_bytes()))
    assert sorted(e[6] for e in edges) == list(range(1, 201))
    assert [e[6] for e in edges] != list(range(1, 201))


def receipts(*rows):
    """Aligned receipt arrays from (pmid, sentence, condition, substrate, vocab, sha1) rows."""
    keys = ("ev_pmids", "ev_sentences", "ev_conditions", "ev_substrates", "ev_vocab_versions", "ev_sentence_sha1s")
    return {key: [row[i] for row in rows] for i, key in enumerate(keys)}


def sha1(text):
    return hashlib.sha1(text.encode()).hexdigest()


def test_distinct_sentences_of_one_paper_are_all_kept():
    from scripts.build_public_graph import without_superseded
    props = receipts(("1", "In vitro, butyrate activated GPR43.", None, None, "mirror_v20+ner_automaton_v26", None),
                     ("1", "In mice, butyrate activated GPR43.", "In mice", None, "mirror_v20+ner_automaton_v26", None),
                     ("2", "In vitro, butyrate activated GPR43.", None, None, "mirror_v20+ner_automaton_v26", None))
    assert without_superseded(props) == (props, 0)


def test_a_repeated_extraction_keeps_the_receipt_with_experimental_metadata():
    from scripts.build_public_graph import without_superseded
    text = "Butyrate activated GPR43 in colonocytes."
    props = receipts(("1", text, None, None, "mirror_v22+ner_automaton_v28", sha1(text)),
                     ("2", "Another paper.", None, None, "mirror_v22+ner_automaton_v28", None),
                     ("1", "Butyrate activated GPR43  in colonocytes.", "in colonocytes", "", "mirror_v20+ner_automaton_v26", None))
    props["ev_prov_verdicts"] = ["CONFIRMED", None, "UNVERIFIABLE"]
    trimmed, dropped = without_superseded(props)
    assert dropped == 1 and trimmed["ev_pmids"] == ["2", "1"] and trimmed["ev_conditions"] == [None, "in colonocytes"]
    assert trimmed["ev_prov_verdicts"] == [None, "UNVERIFIABLE"] and len({len(v) for v in trimmed.values()}) == 1


@pytest.mark.parametrize("first,second,kept", [
    # equal metadata: the newer per-receipt vocabulary wins
    (("1", "S.", "c", None, "mirror_v20+ner_automaton_v26", None), ("1", "S.", "c", None, "mirror_v22+ner_automaton_v28", None), 1),
    # equal metadata and version: a sentence whose stored SHA-1 checks out wins
    (("1", "S.", "c", None, "v", "bad"), ("1", "S.", "c", None, "v", sha1("S.")), 1),
    # complete tie: the earliest receipt is kept
    (("1", "S.", "c", None, "v", None), ("1", "S.", "c", None, "v", None), 0),
])
def test_superseding_order_is_metadata_then_version_then_text_integrity(first, second, kept):
    from scripts.build_public_graph import superseded_receipts
    assert superseded_receipts(receipts(first, second)) == [kept]


def test_builder_drops_superseded_receipts_and_refuses_parallel_relationships(tmp_path):
    from scripts.build_public_graph import build_public_graph
    from app.public.store import PublicStore
    nodes, edges = source_rows()
    props = edges[0]["properties"]
    edges[0]["properties"] = {**props, "ev_pmids": ["123", "123", "456"],
                              "ev_sentences": ["Permitted source words.", "Permitted source words.", "WITHHELD source words."],
                              "ev_conditions": [None, "source words", "source words"],
                              "ev_sentence_sha1s": ["a", "b", "c"], "ev_substrates": [None, "words", None]}
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    stats = {}
    manifest = build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), tmp_path / "out", stats=stats)
    assert stats["superseded_receipts"] == 1
    assert manifest["permissions"]["permitted_quotes"] + manifest["permissions"]["citation_only"] == 4
    edge = PublicStore(tmp_path / "out/snapshot.json", tmp_path / "out/data").evidence("microbe", "butyrate")["edges"][0]
    assert edge["ev_pmids"] == ["123", "456"] and edge["ev_conditions"] == ["source words", None]
    write_rows(tmp_path / "edges2.gz", [edges[0], edges[0]])
    with pytest.raises(ValueError, match="Duplicate relationship"):
        build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges2.gz", ApprovedFixturePermissions(), tmp_path / "out2")


def test_superseding_keeps_uneven_arrays_aligned_by_position():
    from scripts.build_public_graph import without_superseded
    props = receipts(("1", "A.", None, None, "v", None), ("2", "B.", None, None, "v", None), ("1", "A.", "c", None, "v", None))
    props["ev_prov_verdicts"] = ["CONFIRMED", "NOT_FOUND"]          # shorter than the receipts
    props["citation_context"] = ["[12]"]                            # relationship-level, untouched
    trimmed, dropped = without_superseded(props)
    assert dropped == 1 and trimmed["ev_pmids"] == ["2", "1"]
    assert trimmed["ev_prov_verdicts"] == ["NOT_FOUND", None] and trimmed["citation_context"] == ["[12]"]

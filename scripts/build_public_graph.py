#!/usr/bin/env python3
"""Project an isolated Neo4j logical export through explicit field permissions.

This offline build has no Neo4j connection or credential discovery. Public serving
uses only the resulting immutable SQLite database and a bounded overview stored in that database.
"""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.class_resolution import resolve_pair, resolve_single

MECHANISTIC = {"PRODUCES", "CONVERTS", "BINDS", "ACTIVATES", "ANTAGONIZES", "TRIGGERS", "MODULATES",
               "INACTIVATES", "SUPPRESSES", "ENCODES", "CATALYZES", "INHIBITS", "INDUCES", "TRANSPORTED_BY"}
CLASSES = {"Microbe", "Metabolite", "Receptor", "Pathway", "Outcome", "Enzyme", "Cytokine", "Transporter"}
EVIDENCE_SCALARS = ("model_systems", "strength_tier", "study_quality_tier", "vocab_versions", "ev_vocab_versions",
                    "gate_stack_versions", "run_manifest_ids", "hedged", "provenance_tier", "corroboration_tier",
                    "prov_confirmed", "prov_total", "support", "primary_support", "lane_mis_binding_pct")
MAX_NODES, MAX_LINKS = 25000, 250000  # Measured source: 16,523 canonical entities / 162,155 relationships.
MAX_ROW = 512 * 1024
TAG_ARRAY_LIMITS = {"model_systems": 8, "vocab_versions": 8, "ev_vocab_versions": 25,
                    "gate_stack_versions": 8, "run_manifest_ids": 64}


RECEIPT_FIELDS = ("ev_pmids", "ev_sentences", "ev_conditions", "ev_condition_kinds", "ev_sentence_sha1s",
                  "ev_prov_verdicts", "ev_substrates", "ev_vocab_versions")
_PROVENANCE_RANK = {"CONFIRMED": 2, "UNVERIFIABLE": 1}


def _version_rank(value):
    """`mirror_v22+ner_automaton_v28` -> (22, 28); unknown versions rank lowest."""
    import re
    return tuple(int(n) for n in re.findall(r"_v(\d+)", value)) if isinstance(value, str) else ()


def superseded_receipts(props):
    """Indices of receipts kept after superseding repeated extractions of the same evidence.

    Within one relationship (source, target, relation), a receipt is identified by its PMID and its
    sentence (whitespace-insensitive). Distinct sentences from one paper are distinct evidence and
    are all kept. When the same evidence was emitted more than once (an earlier extraction without
    condition/substrate and a later enriched one), one receipt is kept, ranked by:
    1. filled experimental metadata (condition, condition kind, substrate);
    2. newer per-receipt vocabulary version (`ev_vocab_versions`; gate stack and run manifest are
       relationship-level, so they cannot rank receipts inside one relationship);
    3. text integrity: stored SHA-1 equals the sentence, then the provenance verdict.
    Ties keep the earliest receipt. Measured on the 2026-10-11 export: 0 of 400,647 receipts repeat
    this key, so the rule is a build guard rather than a data change.
"""
    import re
    pmids, sentences = props.get("ev_pmids") or [], props.get("ev_sentences") or []

    def at(key, index):
        values = props.get(key) or []
        return values[index] if index < len(values) else None

    def filled(value):
        return isinstance(value, str) and bool(value.strip())

    def rank(index):
        sentence = sentences[index] if isinstance(sentences[index], str) else ""
        intact = filled(sentence) and at("ev_sentence_sha1s", index) == hashlib.sha1(sentence.encode()).hexdigest()
        return (sum(filled(at(key, index)) for key in ("ev_conditions", "ev_condition_kinds", "ev_substrates")),
                _version_rank(at("ev_vocab_versions", index)),
                intact, _PROVENANCE_RANK.get(at("ev_prov_verdicts", index), 0), -index)

    best = {}
    for index, (pmid, sentence) in enumerate(zip(pmids, sentences)):
        key = (str(pmid), re.sub(r"\s+", "", sentence) if isinstance(sentence, str) else "")
        if key not in best or rank(index) > rank(best[key]):
            best[key] = index
    return sorted(best.values())


def without_superseded(props):
    """The relationship's properties with superseded receipts removed from every aligned array."""
    kept = superseded_receipts(props)
    total = len(props.get("ev_pmids") or [])
    if len(kept) == total:
        return props, 0
    # Per-receipt arrays are aligned by position; a short one is padded so a kept receipt can never
    # take a dropped receipt's value. `citation_context` is relationship-level and is left alone.
    trimmed = dict(props)
    for key in RECEIPT_FIELDS:
        values = props.get(key)
        if isinstance(values, list):
            trimmed[key] = [values[index] if index < len(values) else None for index in kept]
    return trimmed, total - len(kept)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def rows(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            if len(line) > 2 * 1024 * 1024:
                raise ValueError("Source record exceeds the reviewed build budget")
            yield json.loads(line)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def public_precision_index(source=None):
    """Keep scientific caveats and stable audit identity while withholding internal file paths."""
    import re
    source = Path(source) if source is not None else Path(__file__).resolve().parents[1] / "data/lane_precision.json"
    fields = ("display", "precision_pct", "ci95", "n", "instrument", "measured", "note", "corroboration", "dominant_defect")
    def public_text(value):
        if not isinstance(value, str): return value
        return re.sub(r"(?:artifacts|docs|scripts|app|src)/[^\s),;]+",
                      lambda match: "internal-reference-sha256:" + hashlib.sha256(match.group().encode()).hexdigest(), value)
    result = {}
    for key, spec in json.loads(source.read_text())["lanes"].items():
        safe = {"key":key, **{field:public_text(spec[field]) for field in fields if field in spec}}
        identifier = spec.get("source")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Precision audit identity is required")
        safe["source"] = "audit-reference-sha256:" + hashlib.sha256(identifier.encode()).hexdigest()
        for match in spec.get("matches", []): result[match] = safe
    return result


def build_public_graph(node_path, relationship_path, permissions, output, *, version="actual-graph-20261011-v1",
                       public_notice="Noncommercial research display. Source-specific licenses govern permitted excerpts; unavailable quotation rights retain citations without text.",
                       stats=None):
    output = Path(output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    data_dir = output / "data"
    data_dir.mkdir(mode=0o700)
    # Prepare each cited article once. No XML, corpus or permissions index enters the public release.
    requested = defaultdict(set)
    for edge in rows(relationship_path):
        props = edge["properties"]
        pmids, sentences = props.get("ev_pmids", []), props.get("ev_sentences", [])
        if len(pmids) != len(sentences) or len(pmids) > 25:
            raise ValueError("Source receipt arrays are not aligned or exceed their existing cap")
        for pmid, sentence in zip(pmids, sentences):
            requested[str(pmid)].add(sentence)
    permissions.prepare_receipts(dict(requested))
    del requested

    source_nodes, name_counts = {}, Counter()
    totals = {"permitted_quotes": 0, "citation_only": 0, "relabelled_nodes": 0, "excluded_nodes": 0, "notice": public_notice}
    for record in rows(node_path):
        props = record["properties"]
        canonical = record["id"]
        if canonical in source_nodes or len(source_nodes) >= MAX_NODES:
            raise ValueError("Invalid canonical node identity or reviewed node budget")
        label, _notice = permissions.node_label(props["name"], props.get("grounding"))
        if label is None:
            totals["excluded_nodes"] += 1
            continue
        if not isinstance(label, str) or not label or len(label) > 512 or any(ord(c) < 32 for c in label):
            raise ValueError("Invalid public node name")
        classes = sorted(set(record["labels"]) - {"Entity"})
        if not classes or not set(classes) <= CLASSES:
            raise ValueError("Unknown source node class")
        totals["relabelled_nodes"] += label != props["name"]
        source_nodes[canonical] = {"label": label, "properties": props, "classes": classes}
        name_counts[label] += 1
    # Preserve canonical identities even where the previous name-keyed API collapsed them.
    for canonical, record in source_nodes.items():
        record["name"] = record["label"] if name_counts[record["label"]] == 1 else f"{record['label']} [{canonical}]"
    if len({node["name"] for node in source_nodes.values()}) != len(source_nodes):
        raise ValueError("Public identity collision")

    database = data_dir / "graph.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript("""
        PRAGMA journal_mode=DELETE;
        CREATE TABLE nodes (canonical TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, search TEXT NOT NULL,
                            grounding TEXT, node_json TEXT NOT NULL, card_json TEXT NOT NULL);
        CREATE INDEX nodes_grounding ON nodes(grounding);
        CREATE TABLE edges (id INTEGER PRIMARY KEY, src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL,
                            support INTEGER NOT NULL, render_json TEXT NOT NULL, evidence BLOB NOT NULL,
                            evidence_bytes INTEGER NOT NULL);
        CREATE INDEX edges_src_support ON edges(src,support DESC);
        CREATE INDEX edges_dst_support ON edges(dst,support DESC);
        CREATE INDEX edges_pair ON edges(src,dst);
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    degrees, edge_counts, class_counts, model_systems = Counter(), Counter(), Counter(), set()
    link_count = mechanistic = 0
    probes = None
    precision = public_precision_index()
    stats = {} if stats is None else stats
    stats["superseded_receipts"], seen = 0, set()
    try:
        for record in rows(relationship_path):
            src, dst = source_nodes.get(record["source_id"]), source_nodes.get(record["target_id"])
            if src is None or dst is None:
                continue
            if link_count >= MAX_LINKS:
                raise ValueError("Reviewed relationship budget exceeded")
            props, kind = record["properties"], record["edge_type"]
            if (record["source_id"], record["target_id"], kind) in seen:
                # Receipts are superseded within a relationship; a second record would repeat them.
                raise ValueError("Duplicate relationship for one source, target and relation")
            seen.add((record["source_id"], record["target_id"], kind))
            props, dropped = without_superseded(props)
            stats["superseded_receipts"] += dropped
            for field, maximum in TAG_ARRAY_LIMITS.items():
                value = props.get(field)
                if value is not None and (not isinstance(value, list) or len(value) > maximum
                        or any(not isinstance(item, str) or len(item) > 512 for item in value)):
                    raise ValueError("Source provenance array exceeds its reviewed budget")
            if not isinstance(kind, str) or not kind.replace("_", "").isalpha() or len(kind) > 64:
                raise ValueError("Invalid source relation type")
            src_class, dst_class, _ambiguous = resolve_pair(src["classes"], kind, dst["classes"])
            is_mechanistic = kind in MECHANISTIC
            render = {"source": src["name"], "target": dst["name"], "edge_type": kind,
                      "tier": "mechanistic" if is_mechanistic else "association", "lane": f"{src_class}->{dst_class}",
                      "model_systems": props.get("model_systems") or [], "strength_tier": props.get("strength_tier"),
                      "support": props.get("support") or 1, "primary_support": props.get("primary_support"),
                      "provenance": props.get("provenance"), "hedged": bool(props.get("hedged")),
                      "provenance_tier": props.get("provenance_tier")}
            evidence = {"edge_type": kind, **{key: props.get(key) for key in EVIDENCE_SCALARS}}
            # Public inspection carries at most the existing 25 retained receipts;
            # the whole supporting-paper index is not a second export channel.
            evidence["pmids"] = list(dict.fromkeys(str(pmid) for pmid in (props.get("ev_pmids") or [])))
            for key in ("ev_pmids", "ev_sentences", "ev_conditions", "ev_condition_kinds", "ev_sentence_sha1s",
                        "ev_prov_verdicts", "ev_substrates", "citation_context", "public_receipts"):
                evidence[key] = []
            for index, (pmid, sentence) in enumerate(zip(props.get("ev_pmids", []), props.get("ev_sentences", []))):
                def at(key):
                    values = props.get(key) or []
                    return values[index] if index < len(values) else None
                receipt = dict(permissions.receipt(str(pmid), sentence, at("ev_conditions")))
                quote, condition = receipt.pop("sentence"), receipt.pop("condition")
                permitted = receipt["permission_status"] == "permitted_quote"
                if permitted and quote != sentence:
                    raise ValueError("Permission projection altered a source quote")
                if not permitted and (quote is not None or condition is not None):
                    raise ValueError("Withheld quotation leaked through the permission projection")
                totals["permitted_quotes" if permitted else "citation_only"] += 1
                evidence["ev_pmids"].append(str(pmid))
                evidence["ev_sentences"].append(quote if permitted else "")
                evidence["ev_conditions"].append(condition if permitted else None)
                for key in ("ev_condition_kinds", "ev_sentence_sha1s", "ev_prov_verdicts", "citation_context"):
                    evidence[key].append(at(key) if permitted else None)
                substrate = at("ev_substrates")
                evidence["ev_substrates"].append(substrate if permitted and isinstance(substrate, str) and substrate in quote else None)
                evidence["public_receipts"].append(receipt)
            evidence["sentences"] = list(dict.fromkeys(value for value in evidence["ev_sentences"] if value))
            evidence["lane_precision"] = precision.get(f"{src_class}-{kind}->{dst_class}")
            raw = encoded(evidence).encode()
            if len(raw) > MAX_ROW:
                raise ValueError("Evidence row exceeds the measured serving budget")
            connection.execute("INSERT INTO edges(src,dst,kind,support,render_json,evidence,evidence_bytes) VALUES(?,?,?,?,?,?,?)",
                               (src["name"], dst["name"], kind, int(render["support"]), encoded(render), zlib.compress(raw, 6), len(raw)))
            degrees[src["name"]] += 1; degrees[dst["name"]] += 1
            edge_counts[kind] += 1; model_systems.update(render["model_systems"])
            link_count += 1; mechanistic += is_mechanistic
            probes = probes or {"seed": src["name"], "source": src["name"], "target": dst["name"]}
        if not source_nodes or not link_count:
            raise ValueError("No permitted graph remains")
        for canonical, record in source_nodes.items():
            props, name = record["properties"], record["name"]
            cls = resolve_single(record["classes"], props.get("primary_class"))
            node = {"id": name, "name": record["label"], "grounding": props.get("grounding"), "node_class": cls,
                    "degree": degrees[name], "primary_class": props.get("primary_class"),
                    "also_valid_classes": props.get("also_valid_classes") or []}
            card = {"id": canonical, "name": name, "grounding": props.get("grounding"), "classes": record["classes"],
                    "taxon_rank": props.get("taxon_rank"), "role_facets": None}
            connection.execute("INSERT INTO nodes VALUES(?,?,?,?,?,?)",
                               (canonical, name, record["label"].casefold(), props.get("grounding"), encoded(node), encoded(card)))
            class_counts[cls] += 1
        meta = {"nodes": len(source_nodes), "links": link_count, "mechanistic": mechanistic,
                "association": link_count-mechanistic, "papers_excluded": True,
                "note": "Actual served graph projected from the verified recovery snapshot. Canonical identities are retained. Source-permitted quotations are available on relation inspection; other references retain citations without quotation text."}
        for key, value in {
            "full_meta": meta,
            "stats": {"nodes": [{"label": key, "n": value} for key, value in sorted(class_counts.items())],
                      "edges": [{"edge_type": key, "n": value} for key, value in sorted(edge_counts.items())]},
            "model_systems": {"model_systems": sorted(model_systems)},
            "evidence_levels": {"strength_tiers": ["hypothesis", "single", "low", "moderate", "high"],
                                "provenance_classes": ["primary", "secondary"]},
        }.items():
            connection.execute("INSERT INTO metadata VALUES(?,?)", (key, encoded(value)))
        connection.commit()
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Projected database failed integrity verification")
        # One fixed overview, with no cursor or alternate ranking parameter.
        selected = {}
        for cls in sorted(CLASSES):
            for row in connection.execute("SELECT name,node_json FROM nodes WHERE json_extract(node_json,'$.node_class')=? ORDER BY json_extract(node_json,'$.degree') DESC,name LIMIT 125", (cls,)):
                selected[row[0]] = json.loads(row[1])
        import heapq
        chosen_edges = []
        for edge_id, raw in connection.execute("SELECT id,render_json FROM edges ORDER BY id"):
            edge = json.loads(raw)
            if edge["source"] in selected and edge["target"] in selected:
                item = (int(edge.get("support") or 1), -edge_id, edge)
                if len(chosen_edges) < 2000:
                    heapq.heappush(chosen_edges, item)
                elif item[:2] > chosen_edges[0][:2]:
                    heapq.heapreplace(chosen_edges, item)
        overview_links = [item[2] for item in sorted(chosen_edges, key=lambda item: (-item[0], -item[1]))]
        visible_mechanistic = sum(edge["tier"] == "mechanistic" for edge in overview_links)
        overview = {"nodes": list(selected.values()), "links": overview_links,
                    "meta": {"nodes": len(selected), "links": len(overview_links),
                             "mechanistic": visible_mechanistic, "association": len(overview_links)-visible_mechanistic,
                             "papers_excluded": True, "total_nodes": len(source_nodes), "total_links": link_count,
                             "truncated": len(selected) < len(source_nodes) or len(overview_links) < link_count,
                             "bounds": {"nodes": 1000, "links": 2000},
                             "note": "Fixed bounded overview of highly connected entities from each class. Search and entity focus inspect the real graph; this overview does not contain every record."}}
        if len(encoded(overview).encode()) > 1024 * 1024:
            raise ValueError("Overview exceeds its reviewed 1 MiB response budget")
        connection.execute("INSERT INTO metadata VALUES(?,?)", ("overview", encoded(overview)))
        # Entity summaries are computed offline, avoiding high-degree adjacency work per request.
        by_public_name = {record["name"]: record for record in source_nodes.values()}
        for canonical, record in source_nodes.items():
            name = record["name"]
            card = json.loads(connection.execute("SELECT card_json FROM nodes WHERE canonical=?", (canonical,)).fetchone()[0])
            adjacent = connection.execute("SELECT src,dst,kind FROM edges WHERE src=? OR dst=?", (name, name)).fetchall()
            neighbours, lanes = Counter(), Counter()
            for source, target, kind in adjacent:
                other = target if source == name else source
                neighbours[other] += 1
                other_record = by_public_name[other]
                other_class = resolve_single(other_record["classes"], other_record["properties"].get("primary_class"))
                lanes[(kind, "out" if source == name else "in", other_class)] += 1
            card["degree"] = {"edges": len(adjacent), "neighbours": len(neighbours)}
            card["lanes"] = [{"edge_type": key[0], "direction": key[1], "other_class": key[2], "n": value}
                             for key, value in sorted(lanes.items(), key=lambda item: (-item[1], item[0]))[:12]]
            card["top_neighbours"] = [{"name": other, "grounding": by_public_name[other]["properties"].get("grounding"),
                                       "node_class": resolve_single(by_public_name[other]["classes"], by_public_name[other]["properties"].get("primary_class")), "n": count}
                                      for other, count in sorted(neighbours.items(), key=lambda item: (-item[1], item[0]))[:8]]
            connection.execute("UPDATE nodes SET card_json=? WHERE canonical=?", (encoded(card), canonical))
        connection.commit()
    finally:
        connection.close()
    if database.stat().st_size > 1024 * 1024 * 1024:
        raise ValueError("Projected data exceeds the reviewed storage budget")
    from scripts.public_display import write_geometry
    geometry_path = data_dir / "geometry.bin.gz"
    with sqlite3.connect(database) as geometry_connection:
        geometry = write_geometry(geometry_connection, geometry_path)
    manifest = {"version": version, "attribution": "BiomeTrail implementation by Junseong Lee",
                "counts": {"nodes": len(source_nodes), "links": link_count}, "probes": probes,
                "files": {"data/graph.sqlite": {"sha256": sha256(database), "bytes": database.stat().st_size},
                          "data/geometry.bin.gz": {"sha256": sha256(geometry_path), "bytes": geometry["bytes"],
                                                   "uncompressed_bytes": geometry["uncompressed_bytes"]}}, "permissions": totals}
    (output / "snapshot.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    for path in (database, geometry_path, output / "snapshot.json"):
        path.chmod(0o600)
    return manifest


def upgrade_release_data(source, output, *, version_suffix="geometry-v1"):
    """Re-project an already approved data directory into the identity-free geometry contract.

    Permissions, receipts, presets and named chains are unchanged: the approved database is copied
    and only gains ``node_index`` plus landmark metadata. The JSON display file is not carried over.
"""
    import shutil
    from scripts.public_display import write_geometry
    source, output = Path(source), Path(output)
    previous = json.loads((source / "snapshot.json").read_text())
    if sha256(source / "data/graph.sqlite") != previous["files"]["data/graph.sqlite"]["sha256"]:
        raise ValueError("Approved source database differs from its manifest")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / "data").mkdir(mode=0o700)
    database, geometry_path = output / "data/graph.sqlite", output / "data/geometry.bin.gz"
    shutil.copyfile(source / "data/graph.sqlite", database)
    database.chmod(0o600)
    connection = sqlite3.connect(database)
    try:
        geometry = write_geometry(connection, geometry_path)
        connection.execute("VACUUM")
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Projected database failed integrity verification")
    finally:
        connection.close()
    manifest = {**previous, "version": f"{previous['version']}-{version_suffix}",
                "files": {"data/graph.sqlite": {"sha256": sha256(database), "bytes": database.stat().st_size},
                          "data/geometry.bin.gz": {"sha256": sha256(geometry_path), "bytes": geometry["bytes"],
                                                   "uncompressed_bytes": geometry["uncompressed_bytes"]}}}
    (output / "snapshot.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    for path in (database, geometry_path, output / "snapshot.json"):
        path.chmod(0o600)
    return manifest


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "upgrade":
        parser = argparse.ArgumentParser(description=upgrade_release_data.__doc__)
        parser.add_argument("upgrade")
        parser.add_argument("--source", type=Path, required=True)
        parser.add_argument("--output", type=Path, required=True)
        args = parser.parse_args()
        manifest = upgrade_release_data(args.source, args.output)
        print(encoded({"output": str(args.output), "counts": manifest["counts"], "files": manifest["files"]}))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("nodes", "relationships", "jats", "crosswalk", "dumps", "output", "permission-audit"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--public-notice", required=True)
    args = parser.parse_args()
    from scripts.public_graph_permissions import PermissionIndex
    if args.permission_audit.resolve().is_relative_to(args.output.resolve()):
        parser.error("Private permission audit must be outside the public release")
    permissions = PermissionIndex(args.jats, args.crosswalk, args.dumps, noncommercial=True)
    stats = {}
    manifest = build_public_graph(args.nodes, args.relationships, permissions, args.output, public_notice=args.public_notice, stats=stats)
    with args.permission_audit.open("x", encoding="utf-8") as stream:
        json.dump(permissions.manifest(), stream, ensure_ascii=False)
        stream.write("\n")
    args.permission_audit.chmod(0o600)
    print(encoded({"output": str(args.output), "counts": manifest["counts"], "permissions": manifest["permissions"],
                   "build": stats, "files": manifest["files"]}))


if __name__ == "__main__":
    main()

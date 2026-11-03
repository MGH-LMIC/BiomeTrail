"""Immutable, credential-free SQLite projection of the actual approved graph."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
import zlib

MAX_DYNAMIC_BYTES = 1024 * 1024
MAX_EVIDENCE_ROW = 512 * 1024


def require(condition):
    if not condition:
        raise ValueError("Invalid public graph release")


def exact(value, keys):
    require(type(value) is dict and set(value) == set(keys))


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


class PublicStore:
    def __init__(self, manifest_path, data_dir):
        path = Path(manifest_path)
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 65536)
        raw = path.read_bytes()
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result)
                result[key] = value
            return result
        manifest = json.loads(raw, object_pairs_hook=unique)
        exact(manifest, ("version", "attribution", "counts", "probes", "files", "permissions"))
        require(isinstance(manifest["version"], str) and 0 < len(manifest["version"]) <= 120)
        require(manifest["attribution"] == "BiomeTrail implementation by Junseong Lee")
        exact(manifest["counts"], ("nodes", "links"))
        for key, maximum in (("nodes", 25000), ("links", 250000)):
            require(type(manifest["counts"][key]) is int and 0 < manifest["counts"][key] <= maximum)
        exact(manifest["probes"], ("seed", "source", "target"))
        require(all(type(value) is str and 0 < len(value) <= 512 for value in manifest["probes"].values()))
        exact(manifest["permissions"], ("permitted_quotes", "citation_only", "relabelled_nodes", "excluded_nodes", "notice"))
        for key, value in manifest["permissions"].items():
            require(type(value) is str and 0 < len(value) <= 16000 if key == "notice" else type(value) is int and value >= 0)
        exact(manifest["files"], ("data/graph.sqlite", "data/geometry.bin.gz"))
        directory = Path(data_dir)
        require(directory.is_dir() and not directory.is_symlink())
        for name, maximum in (("graph.sqlite", 1024 * 1024 * 1024), ("geometry.bin.gz", 16 * 1024 * 1024)):
            spec = manifest["files"]["data/" + name]
            exact(spec, ("sha256", "bytes", "uncompressed_bytes") if name.endswith("gz") else ("sha256", "bytes"))
            target = directory / name
            require(not target.is_symlink() and target.is_file())
            require(type(spec["bytes"]) is int and 0 < spec["bytes"] <= maximum and target.stat().st_size == spec["bytes"])
            require(type(spec["sha256"]) is str and digest(target) == spec["sha256"])
            if name.endswith("gz"):
                require(type(spec["uncompressed_bytes"]) is int and 0 < spec["uncompressed_bytes"] <= 64 * 1024 * 1024)
        self.manifest, self.snapshot_sha256 = manifest, hashlib.sha256(raw).hexdigest()
        self.database = directory / "graph.sqlite"
        # The identity-free map: topology, class, sector and edge codes. Names live only in SQLite.
        self.geometry_path = directory / "geometry.bin.gz"
        self.geometry_bytes = manifest["files"]["data/geometry.bin.gz"]["bytes"]
        self.uri = self.database.resolve().as_uri() + "?mode=ro&immutable=1"
        with self.connection() as connection:
            require(connection.execute("SELECT count(*) FROM nodes").fetchone()[0] == manifest["counts"]["nodes"])
            require(connection.execute("SELECT count(*) FROM edges").fetchone()[0] == manifest["counts"]["links"])
            require(tuple(connection.execute("SELECT count(*), min(idx), max(idx) FROM node_index").fetchone())
                    == (manifest["counts"]["nodes"], 0, manifest["counts"]["nodes"] - 1))
            self.metadata = {row[0]: json.loads(row[1]) for row in connection.execute("SELECT key,value FROM metadata")}
        required = {"full_meta", "stats", "model_systems", "evidence_levels", "overview", "landmarks"}
        require(required <= set(self.metadata) <= required | {"ask_options", "literature", "graph_profile", "traversals"})

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.uri, uri=True, timeout=0.25)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA cache_size=-8192")
        deadline = time.monotonic() + 0.5
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        try:
            yield connection
        finally:
            connection.close()

    def catalog(self):
        return {key: self.manifest[key] for key in ("version", "attribution", "counts", "permissions")}

    def stats(self):
        return self.metadata["stats"]

    def model_systems(self):
        return self.metadata["model_systems"]

    def evidence_levels(self):
        return self.metadata["evidence_levels"]

    def ask_options(self):
        return self.metadata.get("ask_options")

    def literature(self):
        return self.metadata.get("literature")

    def graph_profile(self):
        return self.metadata.get("graph_profile")

    def landmarks(self):
        return self.metadata["landmarks"]

    def traversals(self):
        return self.metadata.get("traversals")

    def traversal(self, name, *, limit=5000):
        require(type(limit) is int and 1 <= limit <= 5000)
        options = self.traversals()
        if options is None or name not in {item["id"] for item in options["traversals"]}:
            return None
        with self.connection() as connection:
            row = connection.execute("SELECT response FROM traversals WHERE name=?", (name,)).fetchone()
        if row is None: return None
        require(len(row[0].encode()) <= 2 * MAX_DYNAMIC_BYTES)
        result = json.loads(row[0])
        if limit < 5000: result["links"] = result["links"][:limit]
        present = {value for link in result["links"] for value in (link["source"], link["target"])}
        result["nodes"] = [node for node in result["nodes"] if node["id"] in present]
        degree = {name: 0 for name in present}
        for edge in result["links"]:
            degree[edge["source"]] += 1; degree[edge["target"]] += 1
        for node in result["nodes"]: node["degree"] = degree[node["id"]]
        bounds = result["public_bounds"]
        bounds["returned_items"] = len(result["links"])
        bounds["truncated"] = len(result["links"]) < bounds["available_items"]
        return result

    def preset(self, kind, params, *, limit=20):
        fields = {"binders": ("receptor",), "path": ("microbe", "outcome"), "conflicts": ("outcome",),
                  "produces": ("microbe",), "enzyme": ("microbe",), "conflict-outcomes": ()}
        require(kind in fields and type(limit) is int and 1 <= limit <= 20 and set(params) == set(fields[kind]))
        if "ask_options" not in self.metadata:
            return None
        subject = json.dumps([params[field] for field in fields[kind]], ensure_ascii=False, separators=(",", ":"))
        with self.connection() as connection:
            row = connection.execute("SELECT response FROM presets WHERE kind=? AND subject=?", (kind, subject)).fetchone()
        if row is None:
            return None
        require(len(row[0].encode()) <= MAX_DYNAMIC_BYTES)
        result = json.loads(row[0])
        key = "groups" if kind == "binders" else "bridges" if kind == "path" else "items"
        if kind == "binders":
            groups, remaining = [], limit
            for group in result["groups"]:
                if not remaining: break
                group["microbes"] = group["microbes"][:remaining]
                group["n_microbes"] = len(group["microbes"])
                remaining -= len(group["microbes"]); groups.append(group)
            result["groups"] = groups
            returned = sum(len(group["microbes"]) for group in groups)
            result["n_metabolites"] = len(groups)
            result["n_microbes"] = len({microbe["name"] for group in groups for microbe in group["microbes"]})
        else:
            result[key] = result[key][:limit]
            returned = len(result[key])
            result["n_bridges" if kind == "path" else "n"] = returned
            if kind == "produces": result["n_reaching_receptor"] = sum(bool(item["n_receptors"]) for item in result[key])
            if kind == "enzyme": result["n_catalysing"] = sum(bool(item["n_metabolites"]) for item in result[key])
            if kind == "conflicts":
                result["classification_counts"] = {label: sum(item["classification"] == label for item in result[key])
                    for label in ("CONDITIONAL", "UNRESOLVED", "UNCLASSIFIABLE")}
                result["condition_available"] = any(item["positive"]["conditions"] or item["negative"]["conditions"] for item in result[key])
            if kind == "conflict-outcomes": result["condition_available"] = any(item["with_conditions"] for item in result[key])
        result["public_bounds"]["returned_items"] = returned
        result["public_bounds"]["truncated"] = returned < result["public_bounds"]["available_items"]
        return result

    def search(self, query):
        require(type(query) is str and 2 <= len(query) <= 100)
        escaped = query.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self.connection() as connection:
            found = connection.execute("SELECT n.canonical,n.name,n.node_json,i.idx FROM nodes n JOIN node_index i ON i.canonical=n.canonical "
                                       "WHERE n.search LIKE ? ESCAPE '\\' ORDER BY n.name LIMIT 25", ("%" + escaped + "%",)).fetchall()
        return {"results": [{"id": row["canonical"], "idx": row["idx"], "name": row["name"],
                             "label": json.loads(row["node_json"])["node_class"]} for row in found]}

    def name_of(self, idx):
        """Resolve one opaque map index to its public name, or None."""
        require(type(idx) is int and 0 <= idx < self.manifest["counts"]["nodes"])
        with self.connection() as connection:
            row = connection.execute("SELECT n.name FROM node_index i JOIN nodes n ON n.canonical=i.canonical WHERE i.idx=?", (idx,)).fetchone()
        return None if row is None else row[0]

    def evidence(self, src, dst):
        with self.connection() as connection:
            rows = connection.execute("SELECT evidence,evidence_bytes FROM edges WHERE src=? AND dst=? ORDER BY id LIMIT 65", (src, dst)).fetchall()
            # The map is identity-free, so the evidence drawer learns each endpoint's registry id here.
            groundings = [(connection.execute("SELECT grounding FROM nodes WHERE name=?", (name,)).fetchone() or [None])[0]
                          for name in (src, dst)]
        if not rows:
            return None
        require(len(rows) <= 64 and sum(row["evidence_bytes"] for row in rows) <= MAX_DYNAMIC_BYTES - 4096)
        result = []
        for row in rows:
            require(0 < row["evidence_bytes"] <= MAX_EVIDENCE_ROW)
            decompressor = zlib.decompressobj()
            raw = decompressor.decompress(row["evidence"], MAX_EVIDENCE_ROW + 1)
            require(len(raw) == row["evidence_bytes"] and decompressor.eof and not decompressor.unused_data and not decompressor.unconsumed_tail)
            result.append(json.loads(raw))
        return {"src": src, "dst": dst, "src_grounding": groundings[0], "dst_grounding": groundings[1], "edges": result}

    def overview(self):
        return self.metadata["overview"]

    def entity(self, *, name=None, curie=None, idx=None):
        require(sum(value is not None for value in (name, curie, idx)) == 1 and name != "" and curie != "")
        query = ("SELECT n.card_json,i.idx FROM nodes n JOIN node_index i ON i.canonical=n.canonical WHERE "
                 + ("n.name=?" if name is not None else "n.grounding=?" if curie is not None else "i.idx=?") + " LIMIT 20")
        with self.connection() as connection:
            found = connection.execute(query, (name if name is not None else curie if curie is not None else idx,)).fetchall()
            cards = []
            for raw, index in found:
                card = json.loads(raw)
                card["idx"] = index
                # Neighbour chips open their own cards; carry the opaque index, never a bulk list.
                for neighbour in card["top_neighbours"]:
                    row = connection.execute("SELECT i.idx FROM nodes n JOIN node_index i ON i.canonical=n.canonical WHERE n.name=?",
                                             (neighbour["name"],)).fetchone()
                    neighbour["idx"] = None if row is None else row[0]
                cards.append(card)
        asked = name if name is not None else curie if curie is not None else str(idx)
        return {"found": bool(cards), "asked": asked, "cards": cards, "ambiguous": len(cards) > 1,
                "reason": None if cards else "no public entity carries that name or grounding"}

    def ego(self, seeds, *, depth=1, min_support=1, per_node=60, cap=1500):
        require(type(depth) is int and depth in (1, 2) and 1 <= min_support <= 100000 and 1 <= per_node <= 100 and 1 <= cap <= 1500)
        seeds = [seeds] if isinstance(seeds, str) else seeds
        require(type(seeds) is list and 1 <= len(seeds) <= 8)
        require(all(type(seed) is str and 0 < len(seed) <= 512 for seed in seeds) and len(set(seeds)) == len(seeds))
        edges, visited, node_names = {}, set(), set()
        resolved, unresolved = [], []
        truncated, examined = False, 0
        with self.connection() as connection:
            for seed in seeds:
                found = connection.execute("SELECT name FROM nodes WHERE name=?", (seed,)).fetchone()
                (resolved if found else unresolved).append(seed)
            frontier = list(resolved)
            node_names.update(resolved)
            for _hop in range(depth):
                following = set()
                for node in frontier:
                    if node in visited: continue
                    visited.add(node)
                    # Reserve the worst-case indexed row read before either direction is queried.
                    if examined + 2 * (per_node + 1) > 20000 or len(edges) >= cap:
                        truncated = True
                        break
                    outgoing = connection.execute("SELECT id,src,dst,support,render_json FROM edges WHERE src=? AND support>=? ORDER BY support DESC,id LIMIT ?",
                                                  (node, min_support, per_node + 1)).fetchall()
                    incoming = connection.execute("SELECT id,src,dst,support,render_json FROM edges WHERE dst=? AND support>=? ORDER BY support DESC,id LIMIT ?",
                                                  (node, min_support, per_node + 1)).fetchall()
                    examined += len(outgoing) + len(incoming)
                    candidates = {row["id"]: row for row in outgoing + incoming}
                    ranked = sorted(candidates.values(), key=lambda row: (-row["support"], row["id"]))
                    truncated |= len(ranked) > per_node
                    for row in ranked[:per_node]:
                        if row["id"] in edges: continue
                        if len(edges) >= cap:
                            truncated = True
                            break
                        extra = {row["src"], row["dst"]} - node_names
                        if len(node_names) + len(extra) > 3000:
                            truncated = True
                            continue
                        edges[row["id"]] = json.loads(row["render_json"])
                        for endpoint in (row["src"], row["dst"]):
                            if endpoint not in node_names:
                                node_names.add(endpoint); following.add(endpoint)
                frontier = sorted(following)
                if not frontier or len(edges) >= cap:
                    truncated |= bool(frontier) and _hop + 1 < depth
                    break
            nodes = [json.loads(connection.execute("SELECT node_json FROM nodes WHERE name=?", (name,)).fetchone()[0]) for name in sorted(node_names)]
        links = list(edges.values())
        degree = {node["id"]: 0 for node in nodes}
        for edge in links:
            degree[edge["source"]] += 1; degree[edge["target"]] += 1
        for node in nodes: node["degree"] = degree[node["id"]]
        mechanistic = sum(edge["tier"] == "mechanistic" for edge in links)
        return {"nodes": nodes, "links": links, "meta": {"nodes": len(nodes), "links": len(links),
                "mechanistic": mechanistic, "association": len(links)-mechanistic, "papers_excluded": True,
                "seeds": resolved, "unresolved": unresolved, "depth": depth, "truncated": bool(truncated),
                "bounds": {"min_support": min_support, "per_node": per_node, "cap": cap},
                "note": "Bounded neighbourhood of the actual permitted graph; citations are inspected per relation."}}

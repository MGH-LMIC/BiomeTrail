"""Offline projection of the public map into an identity-free binary geometry buffer.

The anonymous map needs topology, class, sector and the edge fields that drive colour and
filtering. It does not need entity identities, so names and CURIEs never enter this file. Each
node is addressed by an opaque ``node_idx`` drawn from a fresh random permutation per build;
``node_index`` in the release database maps it back for budgeted per-entity rehydration.

Wire format ``BTRL`` v1, little-endian, gzip-compressed on disk and on the wire:

* header (32 B): ``magic[4]="BTRL"``, ``u16 version``, ``u16 header_bytes``, ``u32 node_count``,
  ``u32 edge_count``, ``u16 node_stride``, ``u16 edge_stride``, ``u32 vocab_bytes``, 8 B zero.
* nodes (8 B each): ``u8 class``, ``u8 primary_class`` (255 = none), ``u8 also_valid_classes``
  bitmask, ``u8 sector`` (255 = none), 4 B zero.
* edges (20 B each): ``u32 source_idx``, ``u32 target_idx``, ``u8 edge_type``, ``u8 lane``,
  ``u8 strength_tier`` (255 = none), ``u8 flags`` (bit0 mechanistic, bit1 hedged, bits2-3
  provenance, bits4-5 provenance_tier), ``u16 support``, ``u16 primary_support`` (65535 = none),
  ``u16 model_systems`` bitmask, 2 B zero.
* vocabulary: UTF-8 JSON of the schema code tables (class, edge-type, lane, tier and sector
  names). It contains no entity name or identifier.
"""
import gzip
import json
from pathlib import Path
import random
import struct
import subprocess

# Bounded JSON views (named chains, ego) still carry these reviewed render fields; only the
# complete map moved to the identity-free buffer below.
NODE_FIELDS = {"id", "name", "grounding", "node_class", "degree", "primary_class", "also_valid_classes"}
LINK_FIELDS = {"source", "target", "edge_type", "tier", "lane", "model_systems", "strength_tier", "support",
               "primary_support", "provenance", "hedged", "provenance_tier"}
CLASSES = ("Microbe", "Metabolite", "Receptor", "Pathway", "Outcome", "Enzyme", "Cytokine", "Transporter")
PROVENANCE = (None, "primary", "cited_proxy", "secondary")
PROVENANCE_TIER = (None, "PRIMARY", "CITED_PROXY", "SECONDARY")
HEADER = struct.Struct("<4sHHIIHHI8x")
NODE = struct.Struct("<BBBB4x")
EDGE = struct.Struct("<IIBBBBHHH2x")
NONE8, NONE16 = 255, 65535
MAX_NODES, MAX_LINKS = 25000, 250000
MAX_WIRE_BYTES, MAX_DECODED_BYTES = 16 * 1024 * 1024, 64 * 1024 * 1024
LANDMARKS_PER_CLASS = 40
FRONTEND = Path(__file__).resolve().parents[1] / "app/frontend"


def browser_sectors(rows):
    """Evaluate the browser's own `getSectorForNode` over ``rows`` (name, grounding, class)."""
    payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()
    result = subprocess.run([str(FRONTEND / "node_modules/.bin/vite-node"), "tools/sector_codes.ts"],
                            cwd=FRONTEND, input=payload, capture_output=True, check=True, timeout=600)
    value = json.loads(result.stdout)
    if len(value["codes"]) != len(rows):
        raise ValueError("Sector evaluation returned a different node count")
    return value["sectors"], value["codes"]


def _code(table, value, what):
    if value not in table:
        raise ValueError(f"Unreviewed {what} value in the display projection")
    return table.index(value)


def write_geometry(connection, path, *, sectors=browser_sectors, rng=None, landmarks_per_class=LANDMARKS_PER_CLASS):
    """Write ``geometry.bin.gz`` and the ``node_index`` table; return the file descriptor dict.

    ``connection`` must be writable: the opaque index is persisted beside the entity rows so the
    server can rehydrate one entity at a time without a name ever crossing the bulk channel.
"""
    path = Path(path)
    nodes = [(canonical, name, json.loads(raw)) for canonical, name, raw in
             connection.execute("SELECT canonical,name,node_json FROM nodes ORDER BY canonical")]
    links = connection.execute("SELECT count(*) FROM edges").fetchone()[0]
    if not 0 < len(nodes) <= MAX_NODES or not 0 < links <= MAX_LINKS:
        raise ValueError("Geometry count budget exceeded")
    # A fresh permutation per build: index order carries neither alphabetical nor insertion rank,
    # so a list of candidate names cannot be aligned against it.
    rng = rng or random.SystemRandom()
    order = list(range(len(nodes)))
    rng.shuffle(order)
    idx_of = {nodes[position][1]: index for index, position in enumerate(order)}
    by_idx = [nodes[position] for position in order]

    sector_names, codes = sectors([{"name": node["name"], "grounding": node["grounding"],
                                    "node_class": node["node_class"]} for _, _, node in by_idx])
    node_bytes = bytearray()
    for (_, _, node), sector in zip(by_idx, codes):
        cls = node["node_class"]
        also = 0
        for other in node["also_valid_classes"] or []:
            also |= 1 << _code(CLASSES, other, "class")
        class_sectors = sector_names.get(cls, [])
        node_bytes += NODE.pack(_code(CLASSES, cls, "class"),
                                NONE8 if node["primary_class"] is None else _code(CLASSES, node["primary_class"], "class"),
                                also, NONE8 if sector is None else _code(class_sectors, sector, "sector"))

    edge_rows = [json.loads(raw) for (raw,) in connection.execute("SELECT render_json FROM edges ORDER BY id")]
    # Edge records are shuffled too. Written in `edges.id` order they would line up record-for-record
    # with any previously published JSON map, mapping every opaque index back to its name.
    rng.shuffle(edge_rows)
    edge_types = sorted({edge["edge_type"] for edge in edge_rows})
    lanes = sorted({edge["lane"] for edge in edge_rows})
    strength = sorted({edge["strength_tier"] for edge in edge_rows} - {None})
    model_systems = sorted({tag for edge in edge_rows for tag in edge["model_systems"]})
    if len(edge_types) >= NONE8 or len(lanes) >= NONE8 or len(strength) >= NONE8 or len(model_systems) > 16:
        raise ValueError("Geometry vocabulary exceeds its code width")
    edge_bytes = bytearray()
    mechanistic = 0
    for edge in edge_rows:
        if edge["tier"] not in ("mechanistic", "association") or len(edge["model_systems"]) > 8:
            raise ValueError("Invalid display category")
        support, primary = int(edge["support"]), edge["primary_support"]
        if not 0 < support < NONE16 or (primary is not None and not 0 <= int(primary) < NONE16):
            raise ValueError("Support exceeds its reviewed code width")
        mask = 0
        for tag in edge["model_systems"]:
            mask |= 1 << model_systems.index(tag)
        flags = ((edge["tier"] == "mechanistic") | (bool(edge["hedged"]) << 1)
                 | (_code(PROVENANCE, edge["provenance"], "provenance") << 2)
                 | (_code(PROVENANCE_TIER, edge["provenance_tier"], "provenance tier") << 4))
        mechanistic += edge["tier"] == "mechanistic"
        edge_bytes += EDGE.pack(idx_of[edge["source"]], idx_of[edge["target"]], edge_types.index(edge["edge_type"]),
                                lanes.index(edge["lane"]), NONE8 if edge["strength_tier"] is None else strength.index(edge["strength_tier"]),
                                flags, support, NONE16 if primary is None else int(primary), mask)

    vocab = json.dumps({"classes": list(CLASSES), "edge_types": edge_types, "lanes": lanes, "strength_tiers": strength,
                        "model_systems": model_systems, "provenance": list(PROVENANCE[1:]),
                        "provenance_tiers": list(PROVENANCE_TIER[1:]), "sectors": sector_names,
                        "mechanistic": mechanistic}, ensure_ascii=False, separators=(",", ":")).encode()
    raw = HEADER.pack(b"BTRL", 1, HEADER.size, len(nodes), len(edge_rows), NODE.size, EDGE.size, len(vocab)) \
        + bytes(node_bytes) + bytes(edge_bytes) + vocab
    if len(raw) > MAX_DECODED_BYTES:
        raise ValueError("Geometry exceeds 64 MiB")
    # Exhaustive identity scan: no public name, display label or grounding may occur in the buffer.
    for _, name, node in nodes:
        for identity in {name, node["name"], node["grounding"]}:
            if identity and len(identity) >= 4 and identity.encode() in raw:
                raise ValueError("Geometry buffer carries an entity identity")
    with path.open("xb") as target, gzip.GzipFile(filename="", mode="wb", fileobj=target, mtime=0, compresslevel=9) as stream:
        stream.write(raw)
    if path.stat().st_size > MAX_WIRE_BYTES:
        raise ValueError("Compressed geometry exceeds 16 MiB")

    # Landmarks: the few highest-degree entities per class whose names label the map (continent
    # captions, Breakdown rankings). Bounded per class; every other identity is fetched on demand.
    degree = {}
    for edge in edge_rows:
        for end in (edge["source"], edge["target"]):
            degree[end] = degree.get(end, 0) + 1
    landmarks = []
    for cls in CLASSES:
        members = sorted((node for node in by_idx if node[2]["node_class"] == cls), key=lambda node: (-degree.get(node[1], 0), node[1]))
        landmarks += [{"idx": idx_of[name], "name": name} for _, name, _ in members[:landmarks_per_class]]
    connection.execute("CREATE TABLE node_index (idx INTEGER PRIMARY KEY, canonical TEXT UNIQUE NOT NULL)")
    connection.executemany("INSERT INTO node_index VALUES(?,?)", ((index, canonical) for index, (canonical, _, _) in enumerate(by_idx)))
    connection.execute("INSERT INTO metadata VALUES('landmarks',?)",
                       (json.dumps({"landmarks": sorted(landmarks, key=lambda item: item["idx"])}, ensure_ascii=False, separators=(",", ":")),))
    connection.commit()
    return {"bytes": path.stat().st_size, "uncompressed_bytes": len(raw), "nodes": len(nodes), "links": len(edge_rows)}

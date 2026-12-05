"""Export or validate the eight-field byok-v14 structural graph (stdlib only)."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import tempfile
import zlib
from collections import Counter
from contextlib import closing
from pathlib import Path

GRAPH_SHA256 = "892172453506f9ac42302353c63b3c7680ceb1fc03c2469aaa88240426ae95b9"
FIELDS = ("subject_id", "subject_class", "relation_type", "object_id", "object_class",
          "pmid", "attribution_flag", "support_count")
CLASSES = {"Cytokine", "Enzyme", "Metabolite", "Microbe", "Outcome", "Pathway", "Receptor", "Transporter"}
CURIE = re.compile(r"(?:CHEBI:\d+|DOID:\d+|EC:[\d.n-]+|GO:\d+|HMDB:HMDB\d+|HP:\d+|MONDO:\d+|"
                   r"NCBITaxon:\d+|Reactome:R-[A-Z]{3}-\d+|UniProtKB:[A-Z0-9]+|WikiPathways:WP\d+)", re.ASCII)
PREDICATES = frozenset("""
    ACTIVATES ANTAGONIZES ASSOCIATED_WITH BINDS CATALYZES CONSUMES CONVERTED_TO CONVERTS CORRELATES_WITH
    CROSS_FEEDS ENCODES INACTIVATES INDUCES INHIBITS METABOLIZES MODULATES NEGATIVELY_ASSOCIATED_WITH
    POSITIVELY_ASSOCIATED_WITH PRODUCES PROMOTES REGULATES SUPPRESSES TRANSPORTED_BY TRIGGERS
""".split())
PMID = re.compile(r"[1-9][0-9]{0,8}", re.ASCII)
FLAGS = {"PRIMARY", "CITED_PROXY"}
ROWS = 162155
NODES = 16523


def sha256(path):
    with Path(path).open("rb") as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
        return digest.hexdigest()


def validate_record(row):
    if set(row) != set(FIELDS):
        raise ValueError("Unexpected topology fields")
    for end in ("subject", "object"):
        if not CURIE.fullmatch(row[end + "_id"]) or row[end + "_class"] not in CLASSES:
            raise ValueError("Invalid structural endpoint")
    if row["relation_type"] not in PREDICATES or row["attribution_flag"] not in FLAGS:
        raise ValueError("Invalid relationship or attribution flag")
    pmids = row["pmid"]
    if (not isinstance(pmids, list) or len(pmids) > 25 or any(not PMID.fullmatch(p) for p in pmids)
            or pmids != sorted(set(pmids), key=int)):
        raise ValueError("Invalid canonical PMID witness list")
    if type(row["support_count"]) is not int or row["support_count"] < 1:
        raise ValueError("Invalid support count")


def make_row(src, dst, kind, support, lane, flag, compressed):
    roles = lane.split("->")
    evidence = json.loads(zlib.decompress(compressed))
    pmids = evidence["pmids"]
    if (len(roles) != 2 or set(pmids) != set(evidence["ev_pmids"]) or len(pmids) != len(set(pmids))
            or evidence["support"] != support or evidence["edge_type"] != kind
            or evidence["provenance_tier"] != flag):
        raise ValueError("Source structural fields disagree")
    row = dict(zip(FIELDS, (src, roles[0], kind, dst, roles[1], sorted(pmids, key=int), flag, support)))
    validate_record(row)
    return row


def census(path):
    triples, nodes, all_pmids = set(), set(), set()
    flags, classes = Counter(), set()
    totals = Counter()
    content_hash = hashlib.sha256()
    with gzip.open(path, "rb") as stream:
        for line in stream:
            content_hash.update(line)
            row = json.loads(line)
            validate_record(row)
            a, b = row["subject_id"], row["object_id"]
            key = (a, row["relation_type"], b)
            if key in triples:
                raise ValueError("Duplicate relationship")
            triples.add(key)
            nodes.update((a, b))
            classes.update((row["subject_class"], row["object_class"]))
            flags[row["attribution_flag"]] += 1
            all_pmids.update(row["pmid"])
            totals["edge_pmid_witness_pairs"] += len(row["pmid"])
            totals["edges_without_retained_pmid"] += int(not row["pmid"])
            totals["sum_stored_support"] += row["support_count"]
    if len(triples) != ROWS or len(nodes) != NODES or classes != CLASSES:
        raise ValueError("Unexpected graph coverage")
    return {"relationships": len(triples), "nodes": len(nodes), "unique_witness_pmids": len(all_pmids),
            **dict(totals), "attribution_counts": dict(sorted(flags.items())), "bytes": path.stat().st_size,
            "sha256": sha256(path), "uncompressed_sha256": content_hash.hexdigest()}


def export(database, output):
    if sha256(database) != GRAPH_SHA256:
        raise ValueError("Input is not the frozen byok-v14 SQLite file")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        temp = Path(scratch) / "graph.gz"
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db, temp.open("wb") as raw:
            # Names are private join keys. Only the canonical CURIE leaves this query.
            names = dict(db.execute("SELECT name, canonical FROM nodes"))
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as stream:
                for src, dst, kind, support, lane, flag, evidence in db.execute("""
                    SELECT src, dst, kind, support, json_extract(render_json, '$.lane'),
                           json_extract(render_json, '$.provenance_tier'), evidence FROM edges ORDER BY id
                """):
                    row = make_row(names[src], names[dst], kind, support, lane, flag, evidence)
                    stream.write((json.dumps(row, separators=(",", ":")) + "\n").encode("ascii"))
        result = census(temp)
        temp.replace(output)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("--database", type=Path, help="Frozen SQLite input. Omit to validate the compressed export.")
    cli.add_argument("--expect-sha256", help="Require a matching compressed-file digest.")
    args = cli.parse_args()
    result = export(args.database, args.output) if args.database else census(args.output)
    if args.expect_sha256 and result["sha256"] != args.expect_sha256:
        cli.exit(1, "Compressed digest mismatch\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

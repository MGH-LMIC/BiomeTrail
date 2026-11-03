#!/usr/bin/env python3
"""In-process synthetic smoke; no listener, production dataset or model call."""
from pathlib import Path
import json
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

def main():
    from scripts import build_public_graph
    from test_public_app import release, enable, app_for, request
    original = build_public_graph.public_precision_index
    build_public_graph.public_precision_index = lambda source=None: {}
    try:
        with tempfile.TemporaryDirectory(prefix="biometrail-synthetic-") as tmp:
            config = release.__wrapped__(Path(tmp))
            enable(config)
            app = app_for(config)
            assert json.loads(request(app, "/healthz")[2])["enabled"]
            status, _, raw = request(app, "/api/entity/card", query=b"curie=NCBITaxon%3A1")
            card = json.loads(raw)
            assert status == 200 and card["found"] and card["cards"][0]["grounding"] == "NCBITaxon:1"
            status, _, raw = request(app, "/api/graph/ego", query=b"ids=microbe&depth=1")
            assert status == 200 and len(json.loads(raw)["links"]) == 1
            status, _, raw = request(app, "/api/evidence", query=b"src=microbe&dst=butyrate")
            edge = json.loads(raw)["edges"][0]
            assert status == 200 and edge["ev_sentences"] == ["Permitted source words.", ""]
            assert edge["public_receipts"][1]["permission_status"] == "citation_only"
            print("PASS: synthetic identity, neighborhood, permitted/citation-only evidence; no model call.")
    finally:
        build_public_graph.public_precision_index = original

if __name__ == "__main__":
    main()

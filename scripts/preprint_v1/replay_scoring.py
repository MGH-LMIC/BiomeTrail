"""Replay the exact source-bound judge validation on a separately held raw call ledger."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .phase3b_judge import parse_judgment
from .reproduce import ROOT, check, read


def replay(ledger, manifests):
    provenance = read(manifests / "phase3_diagnostic_qa.json")["provenance"]
    questions = {row["id"]: row for row in read(manifests / "question_pool.v1.json")["questions"]}
    digest = hashlib.sha256()
    verified = set()
    with ledger.open("rb") as stream:
        for line in stream:
            digest.update(line)
            event = json.loads(line)
            if event["stage"] != "judge" or event["status"] != "completed":
                continue
            key = event["question_id"], event["arm"]
            check(key not in verified, "Repeated judge answer")
            payload = json.loads(event["request"]["input"][1]["content"])
            observed = parse_judgment(event["raw_response"], questions[key[0]],
                                      {"evidence": payload["evidence"]}, payload["answer"])
            check(observed == event["parsed"], f"Scoring differs for {key}")
            verified.add(key)
    check(digest.hexdigest() == provenance["full_calls_sha256"], "Source ledger differs from frozen digest")
    check(len(verified) == 4 * len(questions), "Incomplete four-arm matrix")
    return len(verified)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path, help="Local original call ledger with independently licensed spans")
    parser.add_argument("--manifests", type=Path, default=ROOT / "manifests")
    args = parser.parse_args()
    print(f"Verified {replay(args.ledger, args.manifests)} single-pass judgments.")

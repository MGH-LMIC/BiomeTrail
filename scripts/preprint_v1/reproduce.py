"""Verify the released counts and regenerate the preprint tables and figures offline."""
from __future__ import annotations

import argparse
import csv
import json
from itertools import accumulate
from pathlib import Path

from .eval_external_overlap import _assert_comparison_counts
from .phase2_publication import _latex_table, _write_tables
from .phase3b_metrics import compute_metrics
from .phase3_tables import _figure, _tex_tables, manuscript_host_targets
from .table3 import wilson_95_pct


ROOT = Path(__file__).resolve().parents[2]
CODES = Path(__file__).parent / "scoring" / "phase3_verdict_codes.jsonl"


def read(path):
    return json.loads(path.read_bytes())


def check(condition, message):
    if not condition:
        raise ValueError(message)


def phase1_tables(data, destination):
    funnel = data["funnel"]
    release = funnel["release"]
    reconciliation = funnel["metabolite_identity_reconciliation"]
    batches = funnel["batches"]
    observed = [b["cumulative_assertion_metabolite_curies"] for b in batches]
    counts = [b["new_metabolite_curies_in_assertions_vs_previous_batches"] for b in batches]
    check(list(accumulate(counts)) == observed, "Metabolite tranche union does not reconcile")
    check(observed[-1] == release["distinct_primary_metabolite_curies"], "Release metabolite census mismatch")
    check(observed[-1] + reconciliation["candidate_curies_absent_from_release"]
          == reconciliation["distinct_curies_across_retained_candidate_files"], "Candidate scope mismatch")
    table3 = data["table_3"]
    humans = [table3["human_microbe_metabolite"], *table3["other_human_rows"]]
    rows = []
    for frame, entries in (("Human", humans), ("Model", table3["model_rows"])):
        for r in entries:
            lower, upper = wilson_95_pct(r["supported"], r["eligible"])
            check([lower, upper] == r["wilson_95_pct"], f"Wilson bounds differ for {r['label']}")
            rows.append((frame, r["label"], r["supported"], r["eligible"], lower, upper))
    with (destination / "phase1_fidelity.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("assessment", "frame", "supported", "eligible", "wilson_lower_pct", "wilson_upper_pct"))
        writer.writerows(rows)
    latex = [(kind, label, f"{s}/{n}", f"{lo:.1f}--{hi:.1f}") for kind, label, s, n, lo, hi in rows]
    (destination / "phase1_fidelity.tex").write_text(_latex_table(
        ["Assessment", "Frame", "Supported", "95% Wilson CI (%)"], latex, "llrr") + "\n", encoding="utf-8")
    dictionary = data["table_6"]
    october = dictionary["october_census"]["mirror"]
    proteins = october["uniprot"]
    check(proteins["UniProt_accessions"] + proteins["UniProtKB_accessions"] - proteins["in_both_prefixes"]
          == proteins["distinct_accessions"], "UniProt accession reconciliation failed")
    records = []
    for label, record in sorted(october["classes"].items()):
        records.append((label, record["stored_curies"], record["normalized_identifiers"], record["distinct_surfaces"]))
    records.append(("Global", october["stored_curies"], october["normalized_identifiers"], october["distinct_surfaces"]))
    (destination / "phase1_dictionary.tex").write_text(_latex_table(
        ["October census", "Stored IDs", "Normalized IDs", "Surfaces"],
        [(label, *(f"{n:,}" for n in nums)) for label, *nums in records], "lrrr") + "\n", encoding="utf-8")


def recalculate(manifests, codes=CODES):
    pool = read(manifests / "question_pool.v1.json")
    questions = {q["id"]: {k: q[k] for k in ("id", "regime", "subregime")} for q in pool["questions"]}
    check(len(questions) == len(pool["questions"]), "Repeated external question identifier")
    rows = []
    with codes.open(encoding="utf-8") as stream:
        for line in stream:
            cell = json.loads(line)
            claims = [
                {"scope": item["scope"], "attribution": item["attribution"],
                 "supported_host_targets": item["has_supported_target"],
                 "supported_metabolite_target_links": item["has_supported_metabolite_target_link"]}
                for item in cell["claims"]
            ]
            dimensions = {name: {"rating": value} for name, value in cell["ratings"].items()}
            rows.append({"question": questions[cell["question_id"]], "arm": cell["arm"],
                         "parsed": {"claims": claims, "dimensions": dimensions}})
    check({r["question"]["id"] for r in rows} == set(questions), "Judged pool is incomplete")
    published = read(manifests / "phase3_diagnostic_qa.json")["metrics"]
    config = published["bootstrap"]
    observed = compute_metrics(rows, seed=config["seed"], resamples=config["resamples"])
    check(observed == published, "Recomputed cluster estimates differ from the published metrics")
    return observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifests", type=Path, default=ROOT / "manifests")
    parser.add_argument("--output", type=Path, required=True, help="Directory to receive regenerated files.")
    opts = parser.parse_args()
    opts.output.mkdir(parents=True, exist_ok=True)
    phase1_tables(read(opts.manifests / "phase1_numbers.json"), opts.output)
    overlap = read(opts.manifests / "phase2_overlap.json")
    _assert_comparison_counts(overlap)
    _write_tables(overlap, opts.output)
    from .phase2_figure import draw as write_figure
    write_figure(overlap, opts.output / "phase2_comparison.pdf")
    metrics = recalculate(opts.manifests)
    _figure(opts.output / "phase3_diagnostic.pdf", metrics)
    _tex_tables(opts.output, metrics)
    source = (opts.output / "phase3_host_targets.tex").read_bytes()
    display, _ = manuscript_host_targets(source, metrics)
    (opts.output / "phase3_host_targets_display.tex").write_text(display, encoding="utf-8")
    (opts.output / "phase3_bootstrap.json").write_text(
        json.dumps(metrics, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Reproduced the published estimates for {metrics['question_count']} questions in {opts.output}.")


if __name__ == "__main__":
    main()

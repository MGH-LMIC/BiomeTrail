#!/usr/bin/env python3
"""Recount preprint Table 3 from retained labels and check the preserved draft.

Run with Python 3.10+ from the research checkout. Git and Poppler's pdftotext
provide the draft-source and PDF checks. The program writes JSON to stdout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
from collections import Counter
from pathlib import Path
from statistics import NormalDist


import os

ROOT = Path(os.environ.get('BIOMETRAIL_INPUT_ROOT', Path(__file__).resolve().parents[2])).resolve()
DRAFT_COMMIT = "4667b0412dfc1a1842b38900591f1c54fa7e8813"
# Keep the logical source name used in the frozen Phase 1 receipt.
DRAFT_PDF = "paper/preprint/build/main.pdf"
DRAFT_PDF_SHA256 = "9a74dffd64d728e3184cb8ecc0d7c09c7b312d090cf034f090689f59ea28eaa4"
ARCHIVED_DRAFT_PDF = "artifacts/archive/preprint_prior_worktree_202611/build/main.pdf"
PACKET_BUILDER = "57e1880aca711fb3f41b02fe21e218f25594aaf6:scripts/build_annotator_packets.py"
REGISTRY = "data/lane_precision.json"
AUDIT = "artifacts/audit"
HUMAN_ROOT = "human_label/niranjan_victoria_label"
PACKET_MANIFEST = f"{HUMAN_ROOT}/packets/PACKETS_MANIFEST.json"
Z = NormalDist().inv_cdf(0.975)

HUMAN_ROWS = (
    ("MicMet", "Microbe→Metabolite", "niranjan", "niranjankulkarni.jsonl"),
    ("MicEnz", "Microbe→Enzyme", "niranjan", "niranjankulkarni.jsonl-2"),
    ("MetEnz", "Metabolite→Enzyme", "niranjan", "niranjankulkarni.jsonl-3"),
    ("CytOut", "Cytokine→Outcome", "victoria", "bubby.jsonl"),
    ("MetOut", "Metabolite→Outcome", "victoria", "bubby2.jsonl"),
)

MODEL_ROWS = (
    ("MicOut", "Microbe→Outcome", "microbe_outcome"),
    ("CytOut", "Cytokine→Outcome", "cytokine_outcome"),
    ("PathOut", "Pathway→Outcome", "pathway_outcome"),
    ("EnzMet", "Enzyme→Metabolite", "enzyme_metabolite"),
    ("MetRec", "Metabolite→Receptor", "metabolite_receptor"),
    ("RecOut", "Receptor→Outcome", "receptor_outcome"),
    ("RecPath", "Receptor→Pathway", "receptor_pathway"),
    ("RecCyt", "Receptor↔Cytokine", "receptor_cytokine"),
    ("Residual", "Remaining small groups", "residual_microlanes"),
)

# These reports retain the defect counts but have no complete item-level labels.
AGGREGATE_DEFECT_FIELDS = {
    "cytokine_outcome": ("not_asserted", "wrong_entity", "wrong_sign", "unclear"),
    "pathway_outcome": ("not_asserted", "wrong_entity", "tautological"),
    "receptor_cytokine": ("not_asserted", "wrong_direction", "wrong_entity", "unclear"),
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def read_text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def read_json(path: str) -> dict:
    return json.loads(read_text(path))


def sha256(path: str) -> str:
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def command(*args: str) -> str:
    return subprocess.check_output(args, cwd=ROOT, encoding="utf-8")


def index(rows: list[dict], field: str, source: str) -> dict:
    indexed = {row[field]: row for row in rows}
    require(len(indexed) == len(rows), f"Repeated {field} in {source}")
    return indexed


def wilson_95_pct(supported: int, eligible: int) -> list[float]:
    require(0 <= supported <= eligible and eligible > 0, "Invalid Wilson counts")
    proportion = supported / eligible
    z_squared = Z * Z
    scale = 1 + z_squared / eligible
    center = (proportion + z_squared / (2 * eligible)) / scale
    margin = Z * math.sqrt(
        (proportion * (1 - proportion) + z_squared / (4 * eligible)) / eligible
    ) / scale
    return [round(100 * max(0.0, center - margin), 1), round(100 * min(1.0, center + margin), 1)]


def estimate(label: str, supported: int, eligible: int) -> dict:
    return {
        "label": label,
        "supported": supported,
        "eligible": eligible,
        "support_pct": round(100 * supported / eligible, 1),
        "wilson_95_pct": wilson_95_pct(supported, eligible),
    }


def verify_draft_count(draft_macros: dict, macro: str, row: dict) -> None:
    fraction = f"{row['supported']}/{row['eligible']}"
    require(draft_macros[macro] == fraction, f"{macro}: draft disagrees with source recount")


def tally_human(lane: str, label: str, assessor: str, filename: str, manifest: dict) -> dict:
    packet_stem = f"{HUMAN_ROOT}/packets/{assessor}_{lane}_sitting"
    sources = {
        "return": f"{HUMAN_ROOT}/received_labels/{assessor}/evidence_graph_expert_labels_{filename}",
        "packet": f"{packet_stem}.html",
        "key": f"{packet_stem}_KEY_DO_NOT_SEND.json",
        "manifest": PACKET_MANIFEST,
        "rollup": f"{AUDIT}/{assessor}_heldout_labels.json",
    }
    rows = [json.loads(line) for line in read_text(sources["return"]).splitlines() if line.strip()]
    returns = index(rows, "id", sources["return"])
    html = read_text(sources["packet"])
    rendered_items = re.search(r"^const ITEMS = (\[.*\]);$", html, re.MULTILINE)
    require(rendered_items is not None, f"{lane}: could not read packet items")
    packet = index(json.loads(rendered_items[1]), "id", sources["packet"])
    key_record = read_json(sources["key"])
    key = key_record["key"]
    manifest_row = manifest[f"{assessor}/{lane}"]
    require(returns.keys() == packet.keys() == key.keys(), f"{lane}: mismatched return, HTML or key IDs")
    require(
        manifest_row["items"] == len(returns)
        and manifest_row["lanes"] == key_record["drawn"] == {lane: len(returns)},
        f"{lane}: packet size changed",
    )
    for item_id, returned in returns.items():
        item = packet[item_id]
        packet_ref = "|".join((item["src"]["surface"], item["proposed_relation"], item["dst"]["surface"]))
        require(
            item_id.startswith(manifest_row["id_prefix"])
            and key[item_id]["lane"] == lane
            and key[item_id]["ref"] == packet_ref
            and key[item_id]["emitted_relation"] == item["proposed_relation"] == returned["proposed_relation"]
            and item["pmid"] == returned["pmid"]
            and all(
                item[side]["surface"] == returned[f"{side}_surface"]
                and item[side]["curie"] == returned[f"{side}_curie"]
                for side in ("src", "dst")
            ),
            f"{lane}: packet contents disagree at {item_id}",
        )

    clean = [row for row in rows if row["grounding_src"] == row["grounding_dst"] == "correct"]
    require(
        not any(row["relation_unjudgeable"] or row["relation_inexpressible"] for row in clean),
        f"{lane}: unexpected relation flag in grounding-clean rows",
    )
    counts = Counter(row["relation"] for row in clean)
    require(counts.keys() <= {"yes", "no", "unsure", None}, f"{lane}: unexpected relation verdict")
    rollup = read_json(sources["rollup"])
    eligible = counts["yes"] + counts["no"]
    if assessor == "niranjan":
        eligible += counts["unsure"]
        logged = rollup[lane]
        require(
            tuple(logged[field] for field in (
                "n", "grounding_both_correct", "relation_yes", "relation_no", "relation_unsure",
                "relation_unanswered_but_judgeable",
            )) == (len(rows), len(clean), counts["yes"], counts["no"], counts["unsure"], counts[None]),
            f"{lane}: returned labels disagree with N.K. rollup",
        )
    else:
        logged = rollup["lanes"][lane]
        relation = logged["relation_on_grounding_clean_subset"]
        require(
            logged["n_rows"] == len(rows)
            and logged["grounding"]["rows_BOTH_endpoints_correct"] == len(clean)
            and (relation["yes"], relation["no"], relation["denominator"])
            == (counts["yes"], counts["no"], eligible),
            f"{lane}: returned labels disagree with V.K. rollup",
        )

    return {
        **estimate(label, counts["yes"], eligible),
        "assessor": "N.K." if assessor == "niranjan" else "V.K.",
        "packet_n": len(rows),
        "packet_seed": key_record["seed"],
        "packet_unique_pmids": len({row["pmid"] for row in rows}),
        "packet_sentences_with_both_surfaces": sum(
            all(item[side]["surface"].lower() in item["sentence"].lower() for side in ("src", "dst"))
            for item in packet.values()
        ),
        "packet_relations": dict(Counter(row["proposed_relation"] for row in rows)),
        "matched_label_packet_key_ids": len(returns),
        "grounding_answered": sum(row["answered"] for row in rows),
        "grounding_both_correct": len(clean),
        "grounding_clean_relation_counts": {
            "yes": counts["yes"], "no": counts["no"], "unsure": counts["unsure"], "blank": counts[None],
        },
        "grounding_clean_blank_relation_ids": sorted(row["id"] for row in clean if row["relation"] is None),
        "sources": sources,
    }


def defect_count(value: int | str, eligible: int) -> int:
    if isinstance(value, int):
        return value
    match = re.match(r"(\d+)/(\d+)\b", value)
    require(match is not None and int(match[2]) == eligible, f"Invalid aggregate defect count: {value}")
    return int(match[1])


def tally_model(label: str, lane: str, registry: dict) -> dict:
    sources = {"kit": f"{AUDIT}/{lane}_kit.json", "verdicts": registry["source"], "registry": REGISTRY}
    kit_data = read_json(sources["kit"])
    kit = index(kit_data["items"], "item_id", sources["kit"])
    report = read_json(sources["verdicts"])
    eligible = len(kit)

    if lane in AGGREGATE_DEFECT_FIELDS:
        # Subtract independently reported defects from the independently counted kit rows.
        verdict_counts = {
            field.upper(): defect_count(report[field], eligible) for field in AGGREGATE_DEFECT_FIELDS[lane]
        }
        supported = eligible - sum(verdict_counts.values())
        verdict_counts["SUPPORTED"] = supported
        verification = "Unique kit IDs minus retained aggregate defect counts"
    else:
        verdicts = index(report["items"], "item_id", sources["verdicts"])
        require(verdicts.keys() == kit.keys(), f"{lane}: kit and verdict IDs disagree")
        for item_id, verdict in verdicts.items():
            require(
                all(verdict[field] == kit[item_id][field] for field in ("src", "src_id", "relation", "dst", "dst_id", "pmid")),
                f"{lane}: kit and verdict contents disagree at {item_id}",
            )
        verdict_counts = Counter(item["verdict"] for item in verdicts.values())
        logged_counts = Counter({verdict: entry["n"] for verdict, entry in report["verdict_breakdown"].items()})
        require(verdict_counts == logged_counts, f"{lane}: stored labels disagree with verdict breakdown")
        supported = verdict_counts["SUPPORTED"]
        verification = "Item-level verdict recount joined to unique kit IDs"

    row = estimate(label, supported, eligible)
    require((report["supported"], report["n"], registry["n"]) == (supported, eligible, eligible),
            f"{lane}: report or registry counts disagree")
    require(report["supported_pct"] == registry["precision_pct"] == row["support_pct"],
            f"{lane}: report or registry point estimate disagrees")
    relations = dict(Counter(item["relation"] for item in kit.values()))
    require(relations.keys() == {match.split("-")[1] for match in registry["matches"]},
            f"{lane}: kit predicate set disagrees with registry")

    is_census = report.get("is_census", False)
    if is_census:
        require(kit_data["_frame"]["n_total_in_population"] == eligible and registry["ci95"] is None,
                f"{lane}: census frame disagrees with kit or registry")
        row["wilson_interpretation"] = (
            "Binomial-model reference for a hypothetical broader population. "
            f"The observed proportion is exact for these {eligible} judged relationships."
        )
    else:
        require(report["wilson95"] == registry["ci95"] == row["wilson_95_pct"],
                f"{lane}: recomputed interval disagrees with historical rounded values")

    return {
        **row,
        "lane": lane,
        "is_census": is_census,
        "historical_frame": report["frame"],
        "kit_unique_pmids": len({item["pmid"] for item in kit.values()}),
        "typed_lanes": registry["matches"],
        "kit_relations": relations,
        "verdict_counts": dict(verdict_counts),
        "verification": verification,
        "sources": sources,
        **({"half_split": report["half_split"]} if "half_split" in report else {}),
    }


def historical_pdf(explicit: Path | None) -> Path:
    candidates = [explicit] if explicit else [ROOT / ARCHIVED_DRAFT_PDF, ROOT / DRAFT_PDF]
    for path in candidates:
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == DRAFT_PDF_SHA256:
            return path.resolve()
    raise ValueError(
        f"The Phase 1 draft PDF must have SHA-256 {DRAFT_PDF_SHA256}. "
        "Supply that copy with --draft-pdf PATH."
    )


def check_render(draft_table: str, human: list[dict], model: list[dict], pdf: Path) -> dict:
    model_cells = re.findall(r"& Model & \\BTModel(\w+)Support & (\S+)", draft_table)
    require(model_cells == [(tag, "---") for tag, _, _ in MODEL_ROWS], "Unexpected source model CI cells")
    pages = command("pdftotext", "-layout", str(pdf), "-").split("\f")
    matches = [(page, layout) for page, layout in enumerate(pages, 1) if "Table 3: Source fidelity" in layout]
    require(len(matches) == 1, "Expected to locate one Table 3 in the retained PDF")
    page, layout = matches[0]
    pdf_cells = re.findall(r"^(.+?)\s+(N\.K\.|V\.K\.|Model)\s+(\d+/\d+)\s+(\S+)\s*$", layout, re.MULTILINE)
    expected_cells = []
    for row in human + model:
        interval = "–".join(str(bound) for bound in row["wilson_95_pct"]) + "%" if "assessor" in row else "—"
        expected_cells.append((row["label"], row.get("assessor", "Model"), f"{row['supported']}/{row['eligible']}", interval))
    require(pdf_cells == expected_cells, "Retained PDF rows disagree with source recount")
    return {
        "retained_pdf": DRAFT_PDF,
        "page": page,
        "human_microbe_metabolite_cell": pdf_cells[0][2],
        "plan_reported_cell": "74/7",
        "plan_reported_truncation_reproduced": pdf_cells[0][2] == "74/7",
        "model_ci_cells_with_dash": sum(cell[3] == "—" for cell in pdf_cells),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draft-pdf", type=Path, help="Location of the SHA-256-pinned Phase 1 draft.")
    pdf = historical_pdf(parser.parse_args().draft_pdf)
    draft_path = "paper/preprint"
    draft_claims = command("git", "show", f"{DRAFT_COMMIT}:{draft_path}/claims.tex")
    draft_table = command("git", "show", f"{DRAFT_COMMIT}:{draft_path}/tables/fidelity.tex")
    claim_ledger = command("git", "show", f"{DRAFT_COMMIT}:{draft_path}/CLAIMS.md")
    draft_macros = dict(re.findall(r"\\newcommand\{\\(BT\w+)\}\{([^{}]+)\}", draft_claims))
    manifest = read_json(PACKET_MANIFEST)
    registry = read_json(REGISTRY)["lanes"]
    human = [tally_human(*spec, manifest) for spec in HUMAN_ROWS]
    model = [tally_model(label, lane, registry[lane]) for _, label, lane in MODEL_ROWS]
    for (tag, _, _, _), row in zip(HUMAN_ROWS, human):
        verify_draft_count(draft_macros, f"BTHuman{tag}Support", row)
        bounds = "--".join(str(bound) for bound in row["wilson_95_pct"])
        require(draft_macros[f"BTHuman{tag}CI"] == bounds + r"\%", f"{tag}: human draft interval disagrees")
    for (tag, _, _), row in zip(MODEL_ROWS, model):
        verify_draft_count(draft_macros, f"BTModel{tag}Support", row)

    paths = {path for row in human + model for path in row["sources"].values()}
    hashes = {path: sha256(path) for path in sorted(paths)}
    hashes[DRAFT_PDF] = DRAFT_PDF_SHA256
    ledger_hashes = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", claim_ledger))
    for path in (REGISTRY, f"{AUDIT}/niranjan_heldout_labels.json", f"{AUDIT}/victoria_heldout_labels.json"):
        require(hashes[path] == ledger_hashes[path], f"{path}: differs from the draft's source pin")

    result = {
        "human_microbe_metabolite": human[0],
        "other_human_rows": human[1:],
        "model_rows": model,
        "interval_method": {
            "method": "Two-sided Wilson score interval",
            "confidence_level": 0.95,
            "normal_quantile": Z,
            "units": "percent, rounded to one decimal place",
            "scope": "Sampling uncertainty under a binomial model conditional on the retained labels and eligibility. "
                     "Judge variation and dependence among items are outside the interval.",
        },
        "render_check": check_render(draft_table, human, model, pdf),
        "draft_sources": [f"{DRAFT_COMMIT}:{draft_path}/{name}" for name in ("claims.tex", "tables/fidelity.tex", "CLAIMS.md")],
        "human_lineage_code": {"packet_builder": PACKET_BUILDER, "victoria_scorer": "scripts/analyze_victoria_labels.py"},
        "source_sha256": hashes,
        "limitations": [
            "The N.K. export marks grounding completion as answered. Eligibility for the relation excludes blank responses and includes unsure as non-support.",
            "The V.K. scorer admits yes and no responses after grounding and excludes unsure. Each human packet has one coauthor assessor.",
            "The draft and lane registry report extra coherence screening for human Metabolite→Outcome. "
            "The retained packet and the August 4 builder show the shared requirement for an evidence sentence with both surfaces. "
            "A separate lane-specific screening log was not located.",
            "The N.K. historical summary producer was not located. The returned JSONL, HTML and key witness the recount directly.",
            "Historical August model frames use served edges and sentence-only judgments. They differ from the human dual-gate packets and the October release census.",
            "The Cytokine→Outcome, Pathway→Outcome and Receptor↔Cytokine model records preserve aggregate defects and unlabeled kits. "
            "Complete item-level model verdicts for these three rows were not located.",
            "Most model assessments used Claude Opus 4.8 according to the authors. Immutable model versions were retained inconsistently.",
            "The copy described as displaying 74/7 could not be identified among the retained draft PDFs.",
        ],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

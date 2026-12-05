"""Print the frozen acquisition terms, corpus counts, and prompt templates as JSON."""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
from datetime import date
from enum import Enum
from pathlib import Path
from types import SimpleNamespace


import os

ROOT = Path(os.environ.get('BIOMETRAIL_INPUT_ROOT', Path(__file__).resolve().parents[2])).resolve()
HARVEST = Path("artifacts/manifests/harvest_pubmed_20260717T030713Z.json")
FETCH = Path("artifacts/manifests/download_pmc_fulltext_20260717T101923Z.json")
RUN = Path("artifacts/run_manifests/astar_bake_20260813T052733Z.json")
TRANCHE = Path("artifacts/astar_bake_met_tranche1")
VERIFY = TRANCHE / "relverify/relverify_report.json"
BAKE_COMMIT = "24854bb74257cd90871f1f5ae3e17fec3e01cbeb"
QUERY_COMMIT = "29da1e33eedb81aceb6454acabd606e379041a74"
QUERY_SOURCE = f"{QUERY_COMMIT}:src/harvest_pubmed.py"
RELATION_SOURCE = f"{BAKE_COMMIT}:src/spine_relation.py"
VERIFICATION_SOURCE = f"{BAKE_COMMIT}:src/relation_verification.py"

# SHA-256 pins from the preprint's CLAIMS and reproducibility manifest at 4667b04.
PINS = {
    HARVEST.with_suffix(".pmids.txt"): "508a78f76c94ada665ed33c3b297ec5aab89a1d666262a1864878ffbb12a5b87",
    FETCH: "6f4e27478ff5c884408ac87e98b59f600d2f5ee8bb2f18f37e35c7a89543c978",
    RUN: "073ae0e046623dc98d53d40648ba771e339850b3b38000a638974f7939ba287b",
}

ORIGINAL_BLOCKS = {
    "GUT_BRAIN_BLOCK": "gut–brain axis",
    "IMMUNE_BLOCK": "immune signaling",
    "METABOLIC_AXIS_BLOCK": "metabolic signaling",
    "CARDIOVASCULAR_BLOCK": "cardiovascular signaling",
    "PHARMACOMICROBIOMICS_BLOCK": "pharmacomicrobiomics",
    "VITAMIN_HORMONE_REPRO_DRUGDIET_BLOCK": "vitamins, hormones, reproduction and drug–diet interactions",
    "MINERAL_MICRONUTRIENT_BLOCK": "minerals and micronutrients",
    "PUFA_LIPID_BLOCK": "polyunsaturated fatty acids and lipids",
}
EXTENSION_BLOCKS = {
    "ONCOLOGY_TOXICO_BLOCK": "oncology and toxicology",
    "GUT_KIDNEY_BLOCK": "gut–kidney axis and uremic toxins",
    "COLONIZATION_RESISTANCE_BLOCK": "colonization resistance and C. difficile",
}


def read_record(path: Path) -> bytes:
    data = (ROOT / path).read_bytes()
    if path in PINS and hashlib.sha256(data).hexdigest() != PINS[path]:
        raise ValueError(f"Frozen source checksum mismatch: {path}")
    return data


def load_definitions(ref: str, names: set[str], namespace: dict) -> None:
    """Evaluate selected pure definitions in the pinned source without importing pipeline modules."""
    source = subprocess.check_output(["git", "show", ref], cwd=ROOT, encoding="utf-8")
    definitions = {}
    for node in ast.parse(source).body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            definitions[node.name] = node
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                definitions[node.targets[0].id] = node
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            definitions[node.target.id] = node
    selected = sorted((definitions[name] for name in names), key=lambda node: node.lineno)
    module = ast.Module(body=selected, type_ignores=[])
    exec(compile(module, ref, "exec"), namespace)


def pubmed_query(harvest: dict) -> dict:
    params, term = harvest["params"], harvest["metrics"]["query"]
    namespace: dict = {}
    load_definitions(QUERY_SOURCE, {
        *ORIGINAL_BLOCKS, *EXTENSION_BLOCKS,
        "MICROBIOME_BLOCK", "MICROBIOME_TAXA_BLOCK", "MICROBIOME_BLOCK_TAXA_EXPANDED",
        "NON_PRIMARY_ARTICLE_EXCLUSION_BLOCK", "SPINE_FIVE_AXES_SIGNAL_BLOCK",
        "SPINE_V1_EXTENSION_SIGNAL_BLOCK", "MICROBE_SPINE_FIVE_AXES_PLUS_V1_QUERY",
        "build_query", "_date_to_ncbi", "_esearch_base_params",
    }, namespace)
    base_query = namespace["MICROBE_SPINE_FIVE_AXES_PLUS_V1_QUERY"]
    if base_query != params["base_query"] or namespace["build_query"](base_query, params["language"]) != term:
        raise ValueError("Pinned union code does not agree with the request term in the harvest manifest")
    request = namespace["_esearch_base_params"](
        query=term,
        start_date=date(params["from_year"], 1, 1),
        end_date=date(params["to_year"], 12, 31),
        api_key=None,
    )
    del request["term"]

    separate_runs = []
    for stamp, purpose in (
        ("20260619T143623Z", "Earlier all-years five-axes harvest"),
        ("20260717T020045Z", "Capped smoke run"),
        ("20260810T231047Z", "Later delta excluding the July PMID manifest"),
        ("20260813T190027Z", "Later exhaustive delta excluding the July PMID list"),
    ):
        path = HARVEST.with_name(f"harvest_pubmed_{stamp}.json")
        other = json.loads(read_record(path))
        separate_runs.append({
            "source": str(path),
            "purpose": purpose,
            "same_term": other["metrics"]["query"] == term,
            "records": other["metrics"]["papers_fetched"],
        })

    return {
        "profile": params["query_profile"],
        "term": term,
        "term_sha256": hashlib.sha256(term.encode("utf-8")).hexdigest(),
        "request_parameters": request,
        "harvest_retmax": params["retmax"],
        "excluded_prior_pmids": params["excluded_prior_pmids"],
        "original_profile": {
            "name": "spine_five_axes",
            "signal_blocks": list(ORIGINAL_BLOCKS.values()),
        },
        "extension_profile": {
            "name": "spine_v1_extensions",
            "signal_blocks": list(EXTENSION_BLOCKS.values()),
        },
        "scope": (
            "One Boolean union term: shared taxa-expanded microbiome anchor AND (original "
            "signals OR extension signals), with a shared article-exclusion block and English "
            "language clause. ESearch carries publication-date bounds as request parameters. "
            "The root bounds are recorded; July's individual retrieval windows and yields are unavailable."
        ),
        "separate_runs": separate_runs,
        "source": f"{HARVEST}#metrics.query",
        "source_timestamp": harvest["timestamp"],
        "source_sha256": hashlib.sha256(read_record(HARVEST)).hexdigest(),
        "corroborating_source": f"{QUERY_SOURCE}#MICROBE_SPINE_FIVE_AXES_PLUS_V1_QUERY",
    }


def corpus(harvest: dict) -> dict:
    sidecar = HARVEST.with_name(harvest["outputs"]["harvested_pmids"])
    pmids = read_record(sidecar).decode("ascii").splitlines()
    if any(not pmid.isdecimal() or pmid.startswith("0") for pmid in pmids):
        raise ValueError(f"Invalid PMID in {sidecar}")
    distinct = len(set(pmids))
    harvest_counts = harvest["metrics"]
    fetch = json.loads(read_record(FETCH))
    fetch_counts = fetch["metrics"]
    with_full_text = fetch_counts["reused_existing"] + fetch_counts["downloaded"]
    without_full_text = fetch_counts["missing_pmcid"] + fetch_counts["failed"]
    with_abstract = harvest_counts["with_abstract"]
    with_pmcid = harvest_counts["with_pmcid"]
    if not (
        fetch["params"]["papers"] == harvest["outputs"]["papers"]
        and distinct == len(pmids) == harvest_counts["papers_fetched"]
        == fetch_counts["total_papers"] == fetch_counts["papers_written"]
        == with_full_text + without_full_text
        and with_pmcid == fetch_counts["with_pmcid"] == with_full_text + fetch_counts["failed"]
        and 0 <= with_abstract <= distinct
    ):
        raise ValueError("July PMID census, harvest manifest and full-text manifest disagree")
    corpus_index = Path("artifacts") / Path(fetch["outputs"]["papers"]).name
    harvest_index = Path("artifacts") / Path(harvest["outputs"]["papers"]).name
    pool_log = Path("artifacts/stage_a/pool_v27_run.log")
    with (ROOT / pool_log).open(encoding="utf-8") as log:
        if f"corpus={corpus_index} " not in log.readline():
            raise ValueError("v27 Stage-A log does not name the pinned July v23 corpus index")

    return {
        "scope": "July v23 harvest used as the corpus index for v27 Stage A",
        "unique_pmids": distinct,
        "pmid_sidecar_rows": len(pmids),
        "duplicate_pmids": len(pmids) - distinct,
        "with_pmcid": with_pmcid,
        "with_full_text": with_full_text,
        "with_full_text_reused_existing": fetch_counts["reused_existing"],
        "with_full_text_newly_downloaded": fetch_counts["downloaded"],
        "without_full_text": without_full_text,
        "without_full_text_missing_pmcid": fetch_counts["missing_pmcid"],
        "without_full_text_pmcid_present": fetch_counts["failed"],
        "with_abstract": with_abstract,
        "without_abstract": distinct - with_abstract,
        "with_abstract_without_full_text": None,
        "with_abstract_without_full_text_bounds": [
            max(0, with_abstract + without_full_text - distinct),
            min(with_abstract, without_full_text),
        ],
        "semantics": (
            "Full text denotes a PMC body obtained by the July fetch, either reused from the "
            "parsed cache or newly downloaded and parsed. The fetch manifest's failed field "
            "counts PMCID-bearing records without an obtained body; it includes cases where "
            "the returned JATS had no open-access body. Abstract presence is an overlapping "
            "harvest margin. Stage A combined title and abstract, where present, with the "
            "table-free body when available and fell back to title plus abstract or title alone."
        ),
        "gap": (
            "The retained records preserve the marginals but contain no per-PMID "
            "abstract-by-full-text cross-tab. The original July JSONL indexes have been retired. "
            "The live parsed and JATS caches and later retrieval records cover different frames."
        ),
        "sources": {
            "pmid_sidecar": str(sidecar),
            "pmid_sidecar_sha256": PINS[sidecar],
            "harvest_manifest": str(HARVEST),
            "full_text_manifest": str(FETCH),
            "full_text_manifest_sha256": PINS[FETCH],
            "full_text_downloader": f"{QUERY_COMMIT}:src/download_pmc_fulltext.py#download_pmc_fulltext",
            "text_assembly": f"{QUERY_COMMIT}:src/paper_text_utils.py#paper_text",
            "stage_a_binding": f"{pool_log}:1",
            "index_retirement": "src/config.py#CORPUS_HARVEST_MANIFEST",
        },
        "index_files_present": {
            str(path): (ROOT / path).is_file() for path in (harvest_index, corpus_index)
        },
    }


def prompts() -> list[dict]:
    run = json.loads(read_record(RUN))
    report = json.loads(read_record(VERIFY))
    if run["git"] != {"sha": BAKE_COMMIT, "dirty": False, "branch": "main"}:
        raise ValueError("Construction run source pin changed")
    if (
        run["notes"]["phase"] != "stageb"
        or run["artifacts"]["out"]["name"] != TRANCHE.name
        or report["input"] != str(TRANCHE / "spine_edges_verified.jsonl")
    ):
        raise ValueError("Construction run and post-hoc verifier are from different tranches")

    # Evaluate only the pure formatting code. The PairConfig fields accessed by the builder
    # are attributes, so they can use SimpleNamespace without importing the extraction stack.
    namespace = {"Enum": Enum, "PairConfig": SimpleNamespace, "hashlib": hashlib}
    load_definitions(f"{BAKE_COMMIT}:src/spine_ontology.py",
                     {"NodeClass", "EdgeType", "CONDITION_KINDS"}, namespace)
    load_definitions(RELATION_SOURCE, {"PAIR_CONFIG", "build_prompt_type_cite"}, namespace)
    load_definitions(VERIFICATION_SOURCE, {
        "GATE_VERSION", "VERIFICATION_SYSTEM", "VERIFICATION_RULES",
        "build_verification_prompt", "prompt_sha",
    }, namespace)
    if (
        namespace["prompt_sha"]() != report["prompt_sha"]
        or namespace["GATE_VERSION"] != report["gate_version"]
    ):
        raise ValueError("The historical post-hoc prompt did not match the recorded scaffold hash")

    typed = TRANCHE / "relverify/spine_edges_typegated.jsonl"
    with (ROOT / typed).open(encoding="utf-8") as rows:
        for line in rows:
            row = json.loads(line)
            if (
                row["run_manifest_id"] == run["run_id"]
                and row["src_class"] == "Microbe" and row["dst_class"] == "Metabolite"
            ):
                break
        else:
            raise ValueError("No typed Microbe-to-Metabolite witness from the pinned run")
    for field in ("model_id", "prompt_sha", "gate_version", "samples"):
        if row["relation_verification"][field] != report[field]:
            raise ValueError(f"Tranche output does not corroborate the verifier's {field}")

    node_class = namespace["NodeClass"]
    system, user = namespace["build_prompt_type_cite"](
        SimpleNamespace(src_class=node_class.MICROBE, dst_class=node_class.METABOLITE,
                        src_name="{{subject}}", dst_name="{{object}}",
                        sentences=["{{source_sentence}}"]),
        lenient=True,
    )
    verify_system, verify_user = namespace["build_verification_prompt"](
        "{{claim}}", "{{source_sentence}}"
    )
    return [
        {
            "name": "Stage B pass 2, Microbe → Metabolite",
            "system": system,
            "user": user,
            "source": f"{RELATION_SOURCE}#build_prompt_type_cite",
            "call_site": f"{BAKE_COMMIT}:scripts/run_astar_bake.py#_two_pass_chunk",
            "run_manifest": str(RUN),
            "run_id": run["run_id"],
            "recorded_model_alias": run["notes"]["sb_model"],
            "settings": {"lenient": True, "temperature": 0.0, "max_new_tokens": 1024},
            "substitutions": {
                "{{subject}}": "Candidate's grounded microbe surface",
                "{{object}}": "Candidate's grounded metabolite surface",
                "{{source_sentence}}": "Candidate sentence from Stage A, numbered [1] by the builder",
            },
        },
        {
            "name": "Post-hoc relation verification",
            "system": verify_system,
            "user": verify_user,
            "source": f"{VERIFICATION_SOURCE}#build_verification_prompt",
            "claim_builder": f"{VERIFICATION_SOURCE}#claim_for_row",
            "report": str(VERIFY),
            "gate_version": report["gate_version"],
            "recorded_model_id": report["model_id"],
            "recorded_scaffold_sha256_prefix": report["prompt_sha"],
            "samples": report["samples"],
            "gate_decision_rule": report["decision_rule"],
            "tranche_witness": {
                "source": str(typed),
                "row_id": row["row_id"],
                "run_id": row["run_manifest_id"],
                "edge_type": row["edge_type"],
            },
            "substitutions": {
                "{{claim}}": "Pipeline-rendered directed claim. CONVERTS phrases the target "
                             "as the product. Signed Outcome edges are phrased as associations.",
                "{{source_sentence}}": "Sentence cited by the extracted assertion",
            },
            "scope": (
                "Downstream check of the tranche's extracted assertions. Both model calls "
                "use the gpt-oss-120b family. The release's type-specific retention policy "
                "used only selected verifier negatives. Historical provider request bodies "
                "and immutable model IDs are unavailable."
            ),
        },
    ]


def main() -> None:
    harvest = json.loads(read_record(HARVEST))
    result = {"pubmed_query": pubmed_query(harvest), "corpus": corpus(harvest), "prompts": prompts()}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

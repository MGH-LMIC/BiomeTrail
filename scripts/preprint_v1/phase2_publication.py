"""Render the Phase 2 report, publication tables, and comparison figure from one census."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory


GUT_FAMILIES = {
    "microbe_metabolite": "Microbe–metabolite",
    "metabolite_host_target": "Metabolite–host target",
}
SCOPES = {"full": "Full resource", "released_metabolites": "Release metabolite scope"}
HOSTS = {"overall": "All hosts", "human": "Human"}
PARTITIONS = {
    "full": "Full route",
    "two_hop_partial": "Two-edge prefix only",
    "direct_association_only": "Direct association only",
    "gap": "Exact-taxon molecular gap",
}
MINERVA_FRAMES = {
    "all_associations": "All source pairs",
    "mapped_taxon": "Matched taxon",
    "both_endpoints_mapped": "Both endpoints matched",
    "distinct_mapped_identity_pairs": "Distinct matched identities",
}
MINERVA_TAXON_FRAMES = {
    "all_source_taxa": "All source microbe IDs",
    "participating_source_taxa": "Participating source microbe IDs",
    "all_exact_ncbitaxon": "All distinct exact NCBI taxa",
    "participating_exact_ncbitaxon": "Participating distinct exact NCBI taxa",
}


def _n(value):
    return f"{value:,}"


def _ratio(numerator, denominator):
    return f"{_n(numerator)}/{_n(denominator)}"


def _rate(numerator, denominator):
    if not denominator:
        return f"{_ratio(numerator, denominator)} (undefined)"
    return f"{_ratio(numerator, denominator)} ({numerator / denominator:.2%})"


def _markdown_table(headers, rows):
    return "\n".join(
        ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
        + ["| " + " | ".join(map(str, row)) + " |" for row in rows]
    )


def _gut_rows(gut):
    for family, family_name in GUT_FAMILIES.items():
        for host, host_name in HOSTS.items():
            for scope, scope_name in SCOPES.items():
                yield family_name, host_name, scope_name, gut["relationships"][family][host][scope]


def _gut_entity_rows(gut):
    for host, host_name in HOSTS.items():
        for scope, scope_name in SCOPES.items():
            for key, label in (("taxon", "Microbe"), ("chemical", "Metabolite"), ("target", "Host target")):
                row = gut["entities"][host][scope][key]
                yield (
                    label, host_name, scope_name,
                    _rate(row["source_resolved_unique_entities"], row["source_unique_entities"]),
                    _n(row["source_unresolved_unique_entities"]),
                    _n(row["source_normalized_entities"]), _n(row["graph_comparable_entities"]),
                    _n(row["shared_entities"]),
                )


def _disease_and_taxon_rows(minerva):
    for section, frame, caption in (
        ("taxa", "all_source_microbes", "Microbes, entire catalog"),
        ("taxa", "participating_microbes", "Microbes, association participants"),
        ("diseases", "all_source_diseases", "Outcomes, entire catalog"),
        ("diseases", "participating_diseases", "Outcomes, association participants"),
    ):
        row = minerva[section][frame]
        yield (
            caption, _rate(row["exact_candidates"], row["denominator"]),
            _n(row["denominator"] - row["exact_candidates"]),
            _rate(row["release_matched"], row["denominator"]), _n(row["distinct_matched_release_concepts"]),
        )


def _minerva_pair_rows(minerva):
    for key, caption in MINERVA_FRAMES.items():
        row = minerva["associations"][key]
        yield (
            caption, _n(row["denominator"]), _rate(row["two_hop_prefix"], row["denominator"]),
            *(_n(row["partition"][category]) for category in PARTITIONS),
        )


def _minerva_taxon_rows(minerva):
    basis = minerva["taxa"]["against_own_associated_outcomes"]
    for key, caption in MINERVA_TAXON_FRAMES.items():
        row = basis[key]["all"]
        matched = basis[key]["release_mapped"]
        yield caption, row, matched


def render_report(results):
    gut, mime, minerva = (results[key] for key in ("gutmgene", "mimedb", "minerva"))
    release = results["byok_v14"]
    scope = gut["released_metabolite_scope"]
    relationship_rows = [
        (
            family, host, comparison, _rate(row["source_resolved_unique_pairs"], row["source_unique_pairs"]),
            _n(row["source_normalized_pairs"]), _n(row["graph_comparable_pairs"]),
            _rate(row["shared_pairs"], row["source_normalized_pairs"]), _n(row["source_only_pairs"]),
            _n(row["biometrail_only_pairs"]),
        )
        for family, host, comparison, row in _gut_rows(gut)
    ]
    all_mic = gut["relationships"]["microbe_metabolite"]["overall"]["full"]
    all_target = gut["relationships"]["metabolite_host_target"]["overall"]["full"]
    human = gut["host_gene_human_sensitivity"]["by_host"]["human"]["targets"]
    mouse = gut["host_gene_human_sensitivity"]["by_host"]["mouse"]
    mouse_reasons = mouse["target_unresolved_rows_by_reason"]
    mime_compounds = mime["entities"]["metabolite"]
    mime_ints = mime["embedded_metadata"]["microbe_relations"]
    mime_sensitivity = mime["coverage_diagnostics"]["metabolite"]["exact_name_only_sensitivity"]
    min_all = minerva["associations"]["all_associations"]
    min_diag = minerva["associations"]["diagnostics"]
    min_tax_on = minerva["taxa"]["participating_microbes"]
    min_tax_all = minerva["taxa"]["all_source_microbes"]
    min_disease = minerva["diseases"]["participating_diseases"]
    min_disease_all = minerva["diseases"]["all_source_diseases"]
    min_name_diagnostic = minerva["diseases"]["name_fallback_unqualified_xref_diagnostic"]["all_source_diseases"]
    min_frame = minerva["source_frame"]

    return "\n\n".join((
        "# Phase 2 external resource overlap",
        f"Local census verified November 27, 2026. The pinned byok-v14 release contains "
        f"{_n(release['nodes'])} nodes and {_n(release['relationships'])} directed relationships. Its "
        f"{_n(scope['graph_primary_metabolite_nodes'])} primary metabolite nodes yield "
        f"{_n(scope['graph_normalized_chemical_keys'])} comparison identities after the documented "
        "ChEBI conjugate folds and identifier reconciliation. [Structured metrics, schemas and input digests](phase2_overlap.json)",

        "## Identity crosswalk",
        "Reported atomic NCBI Taxonomy identifiers retain their rank and are checked for exact release membership. "
        "Name-only taxa use unambiguous whole-name matches in the local NCBI names and grounding mirror. "
        "Chemistry uses local ChEBI and HMDB references, documented conjugate folds and full InChIKeys. "
        "Two differing full keys tied to an HMDB accession are accepted only when they differ in protonation "
        "and both independently resolve to the same folded identity. Exact chemical names are eligible "
        "when the source supplies neither an identifier nor a structure key.",
        "Human targets resolve through approved HGNC Entrez identifiers, symbols and aliases, and the "
        "HGNC/UniProt accession links. Graph Enzyme nodes carry EC function identifiers. Their edges stay "
        "in the graph census and are outside the gene-pair denominator. MINERVA outcome alignment uses "
        "local MONDO, Disease Ontology and phenotype records, including qualified UMLS and MeSH evidence "
        "and unique exact concept names. The historical MINERVA prototype supplies aggregate context.",

        "## gutMGene v2.0",
        "The full comparison uses all rows in each export. The release-scope comparison admits rows "
        "whose resolved metabolite matches one of the released identities. The human view filters "
        "gutMGene study-host labels and uses the same BiomeTrail graph. Evidence rows and predicates "
        "are collapsed to distinct typed endpoint pairs for the set comparison.",
        _markdown_table(
            ("Comparison", "Study host", "Scope", "Pair signatures resolved", "Source pairs",
             "Comparable graph pairs", "Shared", "Source only", "BiomeTrail only"),
            relationship_rows,
        ),
        f"For the full graph, the {_n(all_mic['graph_projected_edge_rows'])} Microbe–Metabolite edge rows "
        f"give {_n(all_mic['graph_normalized_pairs'])} normalized pairs. The host-target lanes contain "
        f"{_n(all_target['graph_projected_edge_rows'])} edge rows and "
        f"{_n(all_target['graph_normalized_pairs'])} normalized pairs. The "
        f"{_n(all_target['graph_normalized_pairs'] - all_target['graph_comparable_pairs'])} pairs outside "
        "the gene-comparable projection are counted separately. BiomeTrail-only refers to pair absence "
        "from the mapped gutMGene export in that comparison frame. Incomplete source mappings and "
        "differences in predicate, study system, conditions, and evidence provenance limit novelty claims.",
        "The publisher's taxon ID is the comparison unit for gutMGene microbial rows. Strain labels "
        "record study context when the supplied NCBI identifier denotes a species.",
        "### Entity-level coverage",
        _markdown_table(
            ("Entity", "Study host", "Scope", "Source signatures resolved", "Unresolved",
             "Source keys", "Comparable graph keys", "Shared keys"),
            list(_gut_entity_rows(gut)),
        ),
        f"Human target identifiers resolved for {_rate(human['source_resolved_unique_entities'], human['source_unique_entities'])} "
        f"source gene signatures. The {_n(mouse['source_rows'])} mouse-labeled rows include "
        f"{_n(mouse_reasons.get('human_entrez_in_mouse_record', 0))} with a human Entrez ID and "
        f"{_n(mouse_reasons.get('no_species_specific_mouse_crosswalk', 0))} without a species-specific local crosswalk. "
        "The full all-host target denominator includes these rows. The JSON carries endpoint coverage, "
        "unresolved causes and the chemical rows whose release-scope eligibility could not be decided.",

        "## MiMeDB 2.0 bulk catalogs",
        _markdown_table(
            ("Entity", "Accessions resolved", "Unresolved", "Source accessions shared",
             "Deduplicated source identities shared", "Released nodes shared", "Released keys shared"),
            [
                (
                    name.title(), _rate(row["source_ids_resolved"], row["source_unique_ids"]),
                    _n(row["source_unique_ids"] - row["source_ids_resolved"]),
                    _rate(row["source_ids_in_graph"], row["source_unique_ids"]),
                    _ratio(row["source_identity_keys_in_graph"], row["source_unique_identity_keys"]),
                    _ratio(row["graph_nodes_in_source"], row["graph_nodes"]),
                    _ratio(row["graph_identity_keys_in_source"], row["graph_unique_identity_keys"]),
                ) for name, row in sorted(mime["entities"].items(), reverse=True)
            ],
        ),
        f"The compound mapping rate was {_rate(mime_compounds['source_ids_resolved'], mime_compounds['source_unique_ids'])}. "
        f"The accession-level audit counted {_n(mime_compounds['unmapped_reasons'].get('full_inchikey_absent_from_local_index', 0))} "
        "records without a local full-key witness after considering supplied HMDB accessions, "
        f"{_n(mime_compounds['unmapped_reasons'].get('ambiguous_full_inchikey', 0))} ambiguous structures and "
        f"{_n(mime_compounds['unmapped_reasons'].get('conflicting_chemical_identifiers', 0))} conflicting identifiers. "
        f"Among the unresolved structure-absent records, exact-name sensitivity yielded "
        f"{_n(mime_sensitivity['distinct_candidate_graph_identity_keys'])} unconfirmed graph keys. "
        "The primary result requires the identifier evidence described above.",
        f"The bulk compound file has {_n(mime_ints['positive_source_ids'])} records with a positive "
        f"integer microbe-relation count. These counts sum to {_n(mime_ints['sum_reported_counts'])}, with "
        f"{_n(mime_ints['source_ids_above_local_microbe_count'])} entries exceeding the size of the local microbe catalog. "
        "MiMeDB provides no joinable bulk relationship export for this comparison. The two CSVs provide "
        "entity metadata, including detected and quantified flags, with no structured specimen identities, "
        "measurement values, or units. Pair and biospecimen measures are null in the JSON.",

        "## MINERVA companion reach",
        f"The local v1 CSVs contain {_n(min_frame['distinct_association_pairs'])} distinct source "
        "microbe–disease pairs at the recorded source IDs. The strengths frame includes the supplied "
        "zero-strength rows. The microbe catalog lacks a taxon ID column, so the exact-name identity "
        "evidence and the normalized identity-pair sensitivity are reported explicitly.",
        _markdown_table(
            ("Entity frame", "Exact candidate", "Unresolved", "Source IDs in release", "Distinct shared keys"),
            list(_disease_and_taxon_rows(minerva)),
        ),
        f"The outcome overlap is {_rate(min_disease_all['release_matched'], min_disease_all['denominator'])} "
        f"for the catalog and {_rate(min_disease['release_matched'], min_disease['denominator'])} "
        "for association participants. Across participating outcomes, "
        f"{_n(min_disease['unresolved_by_reason'].get('no_exact_outcome_candidate', 0))} lack an exact "
        f"ontology or name witness, and {_n(min_disease['exact_candidate_absent_from_release'])} "
        "have an exact candidate outside the release. Ambiguous and non-equivalent alignments are tracked separately.",
        f"Among {_n(min_name_diagnostic['release_name_fallback_matches'])} exact-name outcome matches in "
        f"the release, {_n(min_name_diagnostic['with_disjoint_unqualified_xrefs'])} have a disjoint unqualified "
        f"CUI cross-reference and {_n(min_name_diagnostic['with_disjoint_unqualified_xrefs_also_in_release'])} "
        "point to another concept also in the release. The exact-name rule takes precedence over unqualified links.",
        "The molecular prefix is Microbe → Metabolite → Receptor, Enzyme, Transporter, Cytokine or "
        "Pathway. The primary full route continues one directed edge to the disease matched for that "
        "source pair. Adjacent lane roles must agree at shared nodes. The partition gives priority to "
        "full routes, then two-edge molecular prefixes, then direct Microbe→Outcome edges, then gaps. "
        "Routes traverse stored node IDs and quantify graph connectivity across evidence records. "
        "Chemical identity folding applies to the external overlap comparisons.",
        _markdown_table(
            ("Association frame", "Pairs", "Two-edge reach", "Full", "Partial", "Direct only", "Gap"),
            list(_minerva_pair_rows(minerva)),
        ),
        f"The release reaches a qualifying target for {_rate(min_tax_all['two_hop_prefix'], min_tax_all['denominator'])} "
        f"of source microbe IDs and {_rate(min_tax_on['two_hop_prefix'], min_tax_on['denominator'])} "
        "of association-participating microbe IDs. Full-route counts by taxon use only each taxon's own "
        "diseases in the MINERVA association frame.",
        _markdown_table(
            ("Taxon frame", "Full route to an associated disease", "Full among matched taxa", "Extra-hop sensitivity"),
            [
                (caption, _rate(row["partition"]["full"], row["denominator"]),
                 _rate(matched["partition"]["full"], matched["denominator"]),
                 _rate(row["full_with_one_extra_target_hop"], row["denominator"]))
                for caption, row, matched in _minerva_taxon_rows(minerva)
            ],
        ),
        f"The sensitivity permitting one additional role-consistent edge between host targets reaches the "
        f"matched disease in {_rate(min_all['full_with_one_extra_target_hop'], min_all['denominator'])} "
        f"of pairs. The primary gap comprises {_n(min_diag['gap_reasons']['taxon_unresolved'])} pairs with "
        f"unresolved taxa, {_n(min_diag['gap_reasons']['exact_taxon_absent_from_release'])} with exact taxa "
        f"outside the release and {_n(min_diag['gap_reasons']['release_taxon_without_two_hop_prefix'])} "
        "with matched taxa lacking a two-edge prefix. The JSON also records one-edge metabolite reach.",

        "## Reproduction and publication files",
        "The evaluation command uses the pinned "
        "local inputs and opens SQLite read-only. Pass --inspect to emit JSON for mapping review. "
        "The default command generates the report, CSVs, standalone LaTeX snippets and vector figure "
        "from the same results. [Evaluator](../../scripts/preprint_v1/eval_external_overlap.py) · "
        "[External overlap table](figures/phase2_external_overlap.tex) · "
        "[MINERVA companion table](figures/phase2_minerva_companion.tex) · "
        "[Comparison figure](figures/phase2_comparison.pdf)",
    )) + "\n"


def _write_csv(path, headers, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def _tex(value):
    return (
        str(value).replace("&", r"\&").replace("%", r"\%").replace("_", r"\_")
        .replace("–", "--").replace("→", r"$\to$").replace("↔", r"$\leftrightarrow$")
    )


def _latex_table(headers, rows, alignment):
    def line(values):
        return " & ".join(map(_tex, values)) + r" \\"

    return "\n".join((
        r"\noindent\begin{tabular}{@{}" + alignment + r"@{}}", r"\toprule", line(headers),
        r"\midrule", *(line(row) for row in rows), r"\bottomrule", r"\end{tabular}",
    ))


def _write_tables(results, figures):
    gut, mime, minerva = (results[key] for key in ("gutmgene", "mimedb", "minerva"))
    gut_rows = [
        (family, host, scope, row["source_unique_pairs"], row["source_resolved_unique_pairs"],
         row["source_normalized_pairs"], row["graph_comparable_pairs"], row["shared_pairs"],
         row["source_only_pairs"], row["biometrail_only_pairs"])
        for family, host, scope, row in _gut_rows(gut)
    ]
    mime_rows = [
        (kind.title(), row["source_unique_ids"], row["source_ids_resolved"], row["source_ids_in_graph"],
         row["graph_nodes"], row["graph_nodes_in_source"], row["graph_unique_identity_keys"],
         row["graph_identity_keys_in_source"])
        for kind, row in sorted(mime["entities"].items(), reverse=True)
    ]
    minerva_rows = [
        (caption, row["denominator"], row["two_hop_prefix"], *(row["partition"][key] for key in PARTITIONS))
        for frame, caption in MINERVA_FRAMES.items() for row in (minerva["associations"][frame],)
    ]
    minerva_headers = ("Frame", "Pairs", "Two-edge reach", "Full", "Partial", "Direct only", "Gap")
    taxon_headers = ("Taxon frame", "Taxa", "Full", "Matched", "Full matched", "Extra-hop full")
    taxon_rows = [
        (caption, row["denominator"], row["partition"]["full"], matched["denominator"],
         matched["partition"]["full"], row["full_with_one_extra_target_hop"])
        for caption, row, matched in _minerva_taxon_rows(minerva)
    ]
    _write_csv(figures / "phase2_gutmgene_pairs.csv",
               ("comparison", "host", "scope", "source_pair_signatures", "resolved_pair_signatures",
                "normalized_source_pairs", "comparable_graph_pairs", "shared_pairs", "source_only_pairs",
                "biometrail_only_pairs"), gut_rows)
    _write_csv(figures / "phase2_mimedb_entities.csv",
               ("entity", "source_accessions", "source_accessions_resolved", "source_accessions_shared",
                "graph_nodes", "graph_nodes_shared", "graph_keys", "graph_keys_shared"), mime_rows)
    _write_csv(figures / "phase2_minerva_companion.csv", minerva_headers, minerva_rows)
    _write_csv(figures / "phase2_minerva_taxa.csv", taxon_headers, taxon_rows)
    external = _latex_table(
        ("gutMGene comparison", "Host", "Scope", "Source", "Release", "Shared", "Release only"),
        [(family, host, "Scoped" if scope == SCOPES["released_metabolites"] else "Full",
          *map(_n, (normalized, graph, shared, release_only)))
         for family, host, scope, _, _, normalized, graph, shared, _, release_only in gut_rows],
        "lllrrrr",
    ) + "\n\n" + _latex_table(
        ("MiMeDB entity", "Resolved", "Source shared", "Nodes shared", "Keys shared"),
        [(entity, _ratio(resolved, source), _ratio(src_shared, source), _ratio(node_shared, graph_nodes),
          _ratio(key_shared, graph_keys))
         for entity, source, resolved, src_shared, graph_nodes, node_shared, graph_keys, key_shared in mime_rows],
        "lrrrr",
    )
    (figures / "phase2_external_overlap.tex").write_text(
        "% Requires booktabs. gutMGene counts use normalized endpoint pairs.\n"
        "% MiMeDB source cells use accessions. Graph cells use nodes and normalized keys.\n" + external + "\n",
        encoding="utf-8",
    )
    minerva_tex = _latex_table(
        minerva_headers, [(row[0], *map(_n, row[1:])) for row in minerva_rows], "lrrrrrr",
    ) + "\n\n" + _latex_table(
        taxon_headers, [
            (caption.replace("distinct exact ", "").replace("microbe IDs", "IDs"), *map(_n, counts))
            for caption, *counts in taxon_rows
        ], "lrrrrr",
    )
    (figures / "phase2_minerva_companion.tex").write_text(
        "% Requires booktabs. Full and partial are disjoint subsets of two-edge reach.\n" + minerva_tex + "\n",
        encoding="utf-8",
    )


def _write_figure(results, path):
    from .phase2_figure import draw
    draw(results, path)


def write_outputs(results, output_dir: Path):
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".phase2-", dir=output_dir) as directory:
        stage = Path(directory)
        figures = stage / "figures"
        figures.mkdir()
        (stage / "phase2_overlap.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8",
        )
        (stage / "phase2_overlap.md").write_text(render_report(results), encoding="utf-8")
        _write_tables(results, figures)
        _write_figure(results, figures / "phase2_comparison.pdf")
        files = [source for source in stage.rglob("*") if source.is_file()]
        for source in sorted(files):
            destination = output_dir / source.relative_to(stage)
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.replace(destination)

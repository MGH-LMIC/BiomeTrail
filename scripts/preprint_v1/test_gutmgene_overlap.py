"""Hand-checked coverage for the gutMGene comparison denominators."""

import csv
from types import SimpleNamespace

import pytest


def _crosswalk():
    from scripts.preprint_v1.external_crosswalk import Chemistry, Crosswalk, HumanGenes, Taxonomy

    genes = HumanGenes(
        {"2865": {"HGNC:4490"}, "6505": {"HGNC:10939"}},
        {"ffar3": {"HGNC:4490"}, "slc1a1": {"HGNC:10939"}},
        {},
        {},
    )
    return Crosswalk(Taxonomy({}, {}), Chemistry({}, {}, {}, {}), genes)


def _node(canonical, curie, primary, *extra_roles):
    return SimpleNamespace(
        canonical=canonical, name=canonical, curie=curie, primary=primary,
        roles=frozenset((primary, *extra_roles)),
    )


def _edge(src, dst, kind, lane):
    return SimpleNamespace(src=src, dst=dst, kind=kind, lane=lane)


def _write_table(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def _fixture(root):
    folder = root / "data/external/gutmgene"
    folder.mkdir(parents=True)
    chemical_headers = ["Metabolite", "Metabolite ChEBI", "Metabolite HMDB", "Metabolite PubChem CID"]
    common_headers = [*chemical_headers, "human/mouse", "Associative mode"]
    butyrate = ("Butyrate", "CHEBI:17968", "", "104775")
    acetate = ("Acetate", "CHEBI:30089", "", "175")
    _write_table(
        folder / "Gut Microbe-Microbial metabolite.csv",
        ["Gut Microbiota", "Gut Microbiota NCBI ID", *common_headers],
        [
            ("Taxon A", "111", *butyrate, "human", "causally"),
            ("Taxon A", "111", *butyrate, "human", "correlatively"),
            ("Taxon A", "111", *butyrate, "mouse", "causally"),
            ("Taxon alias A", "111", *butyrate, "mouse", "causally"),
            ("Taxon B", "222", *acetate, "human", "causally"),
            ("Taxon B", "222", "Unknown", "", "", "", "human", "causally"),
            ("External taxon", "999", "External chemical", "CHEBI:1234", "", "", "mouse", "causally"),
            ("Unknown taxon", "", *butyrate, "human", "causally"),
            ("Taxon A", "111", *acetate, "mouse", "causally"),
        ],
    )
    _write_table(
        folder / "Microbial metabolite-Host Gene.csv",
        ["Gene", "Gene ID", *common_headers, "Alteration"],
        [
            ("FFAR3", "2865", *butyrate, "human", "causally", "activation"),
            ("Ffar3", "209448", *butyrate, "mouse", "causally", "activation"),
            ("Ffar3", "2865", *butyrate, "mouse", "causally", "activation"),
            ("SLC1A1", "6505", *butyrate, "human", "causally", "activation"),
            ("SLC1A1", "6505", *acetate, "human", "causally", "inhibition"),
            ("Avpr1b", "", *butyrate, "mouse", "causally", "inhibition"),
        ],
    )
    nodes = [
        _node("a", "NCBITaxon:111", "Microbe"),
        _node("b", "NCBITaxon:222", "Microbe"),
        _node("unmapped", "", "Microbe"),
        _node("butyrate", "CHEBI:17968", "Metabolite"),
        _node("acetate", "CHEBI:30089", "Drug", "Metabolite"),
        _node("ffar3", "HGNC:4490", "Receptor"),
        _node("slc1a1", "HGNC:10939", "Transporter"),
        _node("enzyme_class", "EC:1.1.1.1", "Enzyme"),
        _node("complex", "HGNC:1234", "Complex", "Receptor"),
    ]
    return SimpleNamespace(nodes={node.canonical: node for node in nodes}, edges=[
        _edge("a", "butyrate", "PRODUCES", "Microbe->Metabolite"),
        _edge("a", "butyrate", "CONVERTS", "Microbe->Metabolite"),
        _edge("butyrate", "a", "SUPPRESSES", "Metabolite->Microbe"),
        _edge("b", "acetate", "PRODUCES", "Microbe->Metabolite"),
        _edge("b", "butyrate", "PRODUCES", ""),
        _edge("unmapped", "butyrate", "PRODUCES", "Microbe->Metabolite"),
        _edge("acetate", "a", "INHIBITS", "Drug->Microbe"),
        _edge("butyrate", "ffar3", "ACTIVATES", "Metabolite->Receptor"),
        _edge("ffar3", "butyrate", "EXAMPLE", "Receptor->Metabolite"),
        _edge("enzyme_class", "butyrate", "CONVERTS", "Enzyme->Metabolite"),
        _edge("butyrate", "slc1a1", "TRANSPORTED_BY", "Metabolite->Transporter"),
        _edge("acetate", "slc1a1", "TRANSPORTED_BY", "Metabolite->Transporter"),
        _edge("butyrate", "complex", "ACTIVATES", "Metabolite->Complex"),
    ])


def _report(root):
    from scripts.preprint_v1.gutmgene_overlap import evaluate

    return evaluate(_fixture(root), _crosswalk(), root)


def test_unordered_pair_overlap_deduplicates_evidence_predicates_and_aliases(tmp_path):
    full = _report(tmp_path)["relationships"]["microbe_metabolite"]["overall"]["full"]
    assert full["source_rows"] == 9
    assert full["source_unique_pairs"] == 7
    assert full["source_resolved_rows"] == 7
    assert full["source_resolved_unique_pairs"] == 5
    assert full["source_normalized_pairs"] == 4
    assert full["graph_projected_edge_rows"] == 6
    assert full["graph_projected_canonical_pairs"] == 4
    assert full["graph_comparable_pairs"] == 3
    assert full["shared_pairs"] == 2
    assert full["source_only_pairs"] == 2
    assert full["biometrail_only_pairs"] == 1
    assert full["graph_by_lane"]["Metabolite->Microbe"]["shared_pairs"] == 1


def test_pair_diagnosis_distinguishes_missing_endpoints_from_missing_pairs(tmp_path):
    full = _report(tmp_path)["relationships"]["microbe_metabolite"]["overall"]["full"]
    assert full["source_normalized_pairs_by_graph_membership"] == {
        "shared_pair": 2,
        "shared_endpoints_only": 1,
        "partner_absent": 0,
        "chemical_absent": 0,
        "both_endpoints_absent": 1,
    }


def test_released_metabolite_scope_tracks_unknown_eligibility(tmp_path):
    families = _report(tmp_path)["relationships"]
    restricted = families["microbe_metabolite"]["overall"]["released_metabolites"]
    assert restricted["source_scope"] == {
        "in_released_metabolites_rows": 5,
        "outside_released_metabolites_rows": 3,
        "unknown_released_metabolite_eligibility_rows": 1,
    }
    assert restricted["source_rows"] == 5
    assert restricted["source_unique_pairs"] == 3
    assert restricted["source_normalized_pairs"] == 1
    assert restricted["graph_projected_edge_rows"] == 5
    assert restricted["graph_comparable_pairs"] == 2
    assert restricted["shared_pairs"] == 1
    assert restricted["biometrail_only_pairs"] == 1
    assert restricted["biometrail_only_pairs_lower_bound"] == 0


def test_gene_sensitivity_preserves_host_identity_and_gene_comparability(tmp_path):
    report = _report(tmp_path)
    host_pairs = report["relationships"]["metabolite_host_target"]
    overall = host_pairs["overall"]["full"]
    human = host_pairs["human"]["full"]
    names = report["host_gene_human_sensitivity"]
    assert overall["source_rows"] == 6
    assert overall["source_normalized_pairs"] == 3
    assert overall["graph_projected_edge_rows"] == 5
    assert overall["graph_normalized_pairs"] == 4
    assert overall["graph_comparable_pairs"] == 3
    assert overall["graph_by_lane"]["Enzyme->Metabolite"]["graph_comparable_pairs"] == 0
    assert overall["shared_pairs"] == 3
    assert overall["source_only_pairs"] == 0
    assert human["source_rows"] == 3
    assert human["source_normalized_pairs"] == human["shared_pairs"] == 3
    assert human["graph_comparable_pairs"] == overall["graph_comparable_pairs"]
    assert names["by_host"]["mouse"]["target_unresolved_rows_by_reason"] == {
        "human_entrez_in_mouse_record": 1,
        "no_species_specific_mouse_crosswalk": 2,
    }


def test_valid_source_id_can_map_without_appearing_in_the_graph(tmp_path):
    entities = _report(tmp_path)["entities"]["overall"]["full"]
    taxon = entities["taxon"]
    assert taxon["source_unique_entities"] == 5
    assert taxon["source_resolved_unique_entities"] == 4
    assert taxon["source_normalized_entities"] == 3
    assert taxon["shared_entities"] == 2
    assert taxon["source_resolved_not_in_graph_unique_entities"] == 1
    assert taxon["source_unresolved_unique_entities"] == 1


def test_missing_required_source_column_fails_with_file_context(tmp_path):
    from scripts.preprint_v1.gutmgene_overlap import evaluate

    graph = _fixture(tmp_path)
    path = tmp_path / "data/external/gutmgene/Gut Microbe-Microbial metabolite.csv"
    _write_table(path, ["Gut Microbiota", "Metabolite"], [("Taxon A", "Butyrate")])
    with pytest.raises(ValueError, match=r"Gut Microbe-Microbial metabolite\.csv.*NCBI ID"):
        evaluate(graph, _crosswalk(), tmp_path)

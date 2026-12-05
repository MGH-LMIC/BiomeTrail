import csv
from pathlib import Path
from types import SimpleNamespace

import pytest


MICROBES = "mimedb_microbes_v2.csv"
METABOLITES = "mimedb_metabolites_v2.csv"
KEY_A = "AAAAAAAAAAAAAA-AAAAAAAAAA-A"
KEY_B = "AAAAAAAAAAAAAA-BBBBBBBBBB-B"
KEY_C = "CCCCCCCCCCCCCC-CCCCCCCCCC-C"


def write_csv(root, filename, header, rows):
    path = root / "data/external/mimedb" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(header.split())
        writer.writerows(rows)


def node(canonical, curie, primary):
    return SimpleNamespace(canonical=canonical, name=canonical, curie=curie,
                           primary=primary, roles=frozenset({primary}))


def match(key=None, method="unmapped", reason=None):
    return SimpleNamespace(key=key, method=method, reason=reason or ("unknown" if not key else None))


@pytest.fixture
def comparison(tmp_path):
    microbes = [
        ("MMDBm1", "Test species", "101", "Test species", "NULL", "Bacteria", "Host gut", "Production (export)", "NULL", "Specimen plus PMID: 789"),
        ("MMDBm2", "Test species synonym", "101", "Test species", "NULL", "Bacteria", "Host gut", "NULL", "NULL", "Somatic description"),
        ("MMDBm3", "Test species strain A", "102", "Test species", "A", "Bacteria", "NULL", "NULL", "NULL", "NULL"),
        ("MMDBm4", "Unidentified microbe", "NULL", "NULL", "NULL", "NULL", "NULL", "NULL", "NULL", "NULL"),
        ("MMDBm5", "Fixture organism without graph microbe role", "103", "NULL", "NULL", "Eukaryota", "NULL", "NULL", "NULL", "NULL"),
    ]
    write_csv(tmp_path, MICROBES,
              "microbe_id name ncbi_tax_id species strain superkingdom habitat activity data_source description",
              microbes + microbes[:1])
    metabolites = [
        ("MMDBc1", "Compound A", "HMDB00001", KEY_A, KEY_B, "9", "Primary", "Glycerophospholipids", "1", "1", "NULL", "NULL", "Study of plasma. PMID: 123", "Metabolite generated for RHEA reaction 321"),
        ("MMDBc2", "Compound A synonym", "HMDB00001", KEY_A, "NULL", "1", "Primary", "Glycerophospholipids", "1", "0", "NULL", "NULL", "PMID: 123", "NULL"),
        ("MMDBc3", "Compound A isomer", "HMDB00001", KEY_B, "NULL", "0", "NULL", "Late compounds", "0", "NULL", "NULL", "NULL", "NULL", "NULL"),
        ("MMDBc4", "Compound C", "NULL", KEY_C, "NULL", "NULL", "NULL", "NULL", "NULL", "NULL", "0", "NULL", "NULL", "NULL"),
        ("MMDBc5", "Unknown chemical", "NULL", "NULL", "NULL", "NULL", "Co-metabolite", "NULL", "NULL", "NULL", "NULL", "NULL", "Biospecimen in stool discussed", "NULL"),
    ]
    write_csv(tmp_path, METABOLITES,
              "mime_id name hmdb_id moldb_inchikey cmmc_inchikey microbe_relations metabolite_type classification detected quantified predicted expected description comment",
              metabolites + metabolites[:1])

    graph_nodes = [
        node("Test species", "NCBITaxon:101", "Microbe"),
        node("Test species alias", "NCBITaxon:101", "Microbe"),
        node("Other taxon", "NCBITaxon:104", "Microbe"),
        node("Fixture host", "NCBITaxon:103", "Outcome"),
        node("Compound A", "CHEBI:201", "Metabolite"),
        node("Other metabolite", "CHEBI:202", "Metabolite"),
    ]
    graph = SimpleNamespace(nodes={item.canonical: item for item in graph_nodes})

    def taxon(name, identifier):
        if identifier:
            return match(f"NCBITaxon:{identifier}", "provided_ncbitaxon")
        return match()

    def chemical(name, *, hmdb="", inchikey=""):
        if inchikey == KEY_A:
            return match("CHEBI:201", "inchikey_xref")
        if inchikey == KEY_B:
            return match("CHEBI:203", "inchikey_xref")
        if inchikey == KEY_C:
            return match(reason="full_inchikey_absent_from_local_index")
        if hmdb:
            return match("CHEBI:201", "hmdb_chebi_xref")
        if name == "Compound C":
            return match("CHEBI:202", "mirror_exact_surface")
        return match()

    crosswalk = SimpleNamespace(
        taxon=taxon,
        chemical=chemical,
        graph_key=lambda item, _: item.curie,
        chemistry=SimpleNamespace(hmdb_structures={"HMDB:HMDB0000001": KEY_A}),
    )
    return graph, crosswalk, tmp_path


def test_entity_overlap_uses_distinct_source_accessions_and_exact_identity_keys(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    overlap = evaluate(*comparison)["entities"]
    microbes = overlap["microbe"]
    assert microbes["source_rows"] == 6
    assert microbes["source_unique_ids"] == 5
    assert microbes["source_unique_identity_keys"] == 4
    assert microbes["source_ids_resolved"] == 4
    assert microbes["source_identity_keys_resolved"] == 3
    assert microbes["source_ids_in_graph"] == 2
    assert microbes["source_identity_keys_in_graph"] == 1
    assert microbes["graph_nodes"] == 3
    assert microbes["graph_nodes_in_source"] == 2
    assert microbes["graph_unique_identity_keys"] == 2
    assert microbes["graph_identity_keys_in_source"] == 1
    assert microbes["mapping_methods_in_graph"] == {"provided_ncbitaxon": 2}

    metabolites = overlap["metabolite"]
    assert metabolites["source_rows"] == 6
    assert metabolites["source_unique_ids"] == 5
    assert metabolites["source_unique_identity_keys"] == 4
    assert metabolites["source_ids_resolved"] == 3
    assert metabolites["source_identity_keys_resolved"] == 2
    assert metabolites["source_ids_in_graph"] == 2
    assert metabolites["source_identity_keys_in_graph"] == 1
    assert metabolites["graph_identity_keys_in_source"] == 1
    assert metabolites["mapping_methods_in_graph"] == {"inchikey_xref": 2}


def test_conflicting_matches_for_one_source_identity_are_excluded(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    graph, crosswalk, root = comparison
    original = crosswalk.chemical

    def conflicting_chemical(name, *, hmdb="", inchikey=""):
        if name == "Compound A synonym":
            return match("CHEBI:202", "mirror_exact_surface")
        return original(name, hmdb=hmdb, inchikey=inchikey)

    crosswalk.chemical = conflicting_chemical
    metabolites = evaluate(graph, crosswalk, root)["entities"]["metabolite"]
    assert metabolites["source_ids_in_graph"] == 0
    assert metabolites["source_identity_keys_in_graph"] == 0
    assert metabolites["graph_identity_keys_in_source"] == 0
    assert metabolites["unmapped_reasons"]["source_identity_conflict"] == 2


def test_count_and_specimen_metadata_preserve_nulls_and_do_not_create_pairs(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    result = evaluate(*comparison)
    metadata = result["embedded_metadata"]
    assert metadata["microbe_relations"] == {
        "source_column": "microbe_relations",
        "numeric_source_ids": 3,
        "zero_source_ids": 1,
        "positive_source_ids": 2,
        "null_source_ids": 2,
        "sum_reported_counts": 10,
        "max_reported_count": 9,
        "source_ids_above_local_microbe_count": 1,
        "pair_provenance": None,
    }
    assert metadata["metabolite_flags"]["quantified"] == {
        "true_source_ids": 1, "false_source_ids": 1, "null_source_ids": 3,
    }
    assert metadata["text_field_cues"]["metabolite.description"]["pmid"]["source_ids"] == 2
    assert metadata["text_field_cues"]["metabolite.description"]["pmid"]["distinct_tokens"] == 1
    assert metadata["text_field_cues"]["metabolite.description"]["biospecimen_word"]["source_ids"] == 1
    assert result["biospecimen"]["structured_columns"] == []
    assert result["biospecimen"]["metabolite_biospecimen_pairs"] is None
    assert result["biospecimen"]["quantitative_measurement_records"] is None
    assert result["biospecimen"]["provenance"] is None
    for relationship in result["relationships"].values():
        assert relationship["source_pairs"] is None
        assert relationship["overlap_pairs"] is None
        assert relationship["graph_only_pairs"] is None
        assert relationship["provenance"] is None


def test_diagnostics_partition_source_ids_without_conflating_structure_forms(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    result = evaluate(*comparison)
    diagnostics = result["coverage_diagnostics"]
    chemicals = diagnostics["metabolite"]
    assert chemicals["hmdb_accessions_with_multiple_full_inchikeys"] == 1
    assert chemicals["cmmc_main_inchikey_disagreements"] == 1
    classes = chemicals["by_classification"]
    assert classes["Glycerophospholipids"] == {"source_ids": 2, "resolved": 2, "in_graph": 2}
    assert classes["Late compounds"] == {"source_ids": 1, "resolved": 1, "in_graph": 0}
    assert sum(group["source_ids"] for group in classes.values()) == 5
    assert diagnostics["microbe"]["by_explicit_strain"]["present"]["in_graph"] == 0
    file = result["input_files"]["metabolite"]
    assert str(Path(file["path"])) == "data/external/mimedb/" + METABOLITES
    assert file["null_rows_by_column"]["quantified"] == 3
    assert file["csv_rows"] == 6
    assert len(file["sha256"]) == 64


def test_uncorroborated_exact_name_probe_does_not_change_overlap(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    result = evaluate(*comparison)
    diagnostics = result["coverage_diagnostics"]["metabolite"]
    witnesses = diagnostics["by_full_inchikey_index_witness"]
    assert witnesses["unique_local_structure_key"] == {"source_ids": 3, "resolved": 3, "in_graph": 2}
    assert witnesses["full_inchikey_absent_from_local_index"] == {"source_ids": 1, "resolved": 0, "in_graph": 0}
    assert diagnostics["hmdb_vs_full_inchikey"]["agree"] == 2
    assert diagnostics["hmdb_vs_full_inchikey"]["disagree"] == 1
    sensitivity = diagnostics["exact_name_only_sensitivity"]
    assert sensitivity["eligible_source_ids"] == 1
    assert sensitivity["source_ids_with_graph_candidate"] == 1
    assert sensitivity["distinct_candidate_graph_identity_keys"] == 1
    assert not sensitivity["included_in_overlap"]
    assert result["entities"]["metabolite"]["overlapping_graph_identity_keys"] == ["CHEBI:201"]


def test_accession_full_key_agreement_is_distinct_from_canonical_mapping(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    result = evaluate(*comparison)
    diagnostics = result["coverage_diagnostics"]["metabolite"]
    agreement = diagnostics["by_local_hmdb_full_inchikey_agreement"]
    assert agreement["exact_full_key"] == {"source_ids": 2, "resolved": 2, "in_graph": 2}
    assert agreement["same_connectivity_different_full_key"] == {"source_ids": 1, "resolved": 1, "in_graph": 0}
    assert agreement["no_valid_hmdb_source_accession"] == {"source_ids": 2, "resolved": 0, "in_graph": 0}


def test_inconsistent_rows_for_one_source_accession_raise(comparison):
    from scripts.preprint_v1.mimedb_overlap import evaluate

    graph, crosswalk, root = comparison
    write_csv(root, MICROBES, "microbe_id name ncbi_tax_id", [
        ("MMDBm1", "Test species", "101"), ("MMDBm1", "Other species", "104"),
    ])
    with pytest.raises(ValueError, match="conflicting duplicate accession MMDBm1"):
        evaluate(graph, crosswalk, root)

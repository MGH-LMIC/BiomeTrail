"""Identity fixtures with no dependency on the frozen release files."""

import gzip
import json

from scripts.preprint_v1.external_crosswalk import (
    Chemistry,
    Crosswalk,
    HumanGenes,
    Node,
    Taxonomy,
    normalize_chebi,
    normalize_hmdb,
    normalize_taxid,
    normalize_uniprot,
)


def test_identifier_normalization_is_idempotent_and_atomic():
    for normalize, raw, expected in (
        (normalize_taxid, "taxid:000123", "NCBITaxon:123"),
        (normalize_chebi, "chebi:0017968", "CHEBI:17968"),
        (normalize_hmdb, "HMDB00001", "HMDB:HMDB0000001"),
        (normalize_uniprot, "UniProt:p05231-2", "UniProtKB:P05231-2"),
    ):
        assert normalize(raw) == normalize(expected) == expected
    assert normalize_taxid("0") is None
    assert normalize_taxid("15;16") is None
    assert normalize_chebi("CHEBI:4|CHEBI:5") is None
    assert normalize_hmdb("CHEBI:5") is None


def test_taxon_exact_alias_preserves_rank_and_ambiguity():
    taxonomy = Taxonomy(
        {"example": {"NCBITaxon:10": "scientific name"},
         "example species": {"NCBITaxon:11": "scientific name"},
         "shared": {"NCBITaxon:11": "synonym", "NCBITaxon:12": "synonym"}},
        {"shared": "NCBITaxon:11"},
    )
    assert taxonomy.resolve("Example (organism)").key == "NCBITaxon:10"
    assert taxonomy.resolve("Example species strain W").key is None
    assert taxonomy.resolve("shared").key is None
    assert taxonomy.resolve("Example species", "12").key == "NCBITaxon:12"
    assert taxonomy.resolve("Example species", "11 / 12").key is None


def test_use_full_inchikey_and_fold_documented_conjugates():
    acid, base = "CHEBI:30772", "CHEBI:17968"
    hmdb = "HMDB:HMDB0000001"
    stereo1, stereo2 = "ABCDEFGHIJKLMN-ABCDEFGHIJ-A", "ABCDEFGHIJKLMN-BCDEFGHIJK-A"
    chemistry = Chemistry(
        {acid: base}, {hmdb: base},
        {stereo1: {base}, stereo2: {"CHEBI:9"}},
        {"butyrate": {base}},
    )
    assert chemistry.resolve("", acid).key == chemistry.resolve("", "", hmdb).key == base
    assert chemistry.resolve("", inchikey=stereo1).key == base
    assert chemistry.resolve("", inchikey=stereo2).key == "CHEBI:9"
    assert chemistry.resolve("", inchikey=stereo1[:14]).key is None
    assert chemistry.resolve("butyrate", "CHEBI:9", hmdb).reason == "conflicting_chemical_identifiers"
    assert chemistry.resolve("butyrate", "CHEBI:9", inchikey=stereo1).key is None


def test_human_targets_use_gene_ids_and_preserve_species_boundary():
    human = "HGNC:4501"
    genes = HumanGenes({"2867": {human}}, {"ffar2": {human}}, {"gpr43": {human}},
                       {"UniProtKB:O15552": {human}})
    crosswalk = Crosswalk(Taxonomy({}, {}), Chemistry({}, {}, {}, {}), genes)
    assert crosswalk.gene("GPR43", "2867", "human").key == human
    assert crosswalk.gene("FFAR2", "", "human").key == human
    assert crosswalk.gene("Ffar2", "2867", "mouse").reason == "human_entrez_in_mouse_record"
    assert crosswalk.gene("Ffar2", "233079", "mouse").key is None
    assert crosswalk.gene("Ffar2", "", "mouse").key is None
    receptor = Node("r", "ffar2", "UniProt:O15552", "Receptor", frozenset({"Receptor"}))
    enzyme = Node("e", "enzyme", "EC:1.1.1.1", "Enzyme", frozenset({"Enzyme"}))
    assert crosswalk.graph_key(receptor, "target") == human
    assert crosswalk.graph_key(enzyme, "target") == "EC:1.1.1.1"


def test_chebi_full_structure_connects_hmdb_identity_without_name_rescue(tmp_path):
    same = "ABCDEFGHIJKLMN-ABCDEFGHIJ-A"
    different = "ABCDEFGHIJKLMN-BCDEFGHIJK-A"
    hmdb_path = tmp_path / "hmdb.jsonl.gz"
    chebi_path = tmp_path / "chebi.obo"
    with gzip.open(hmdb_path, "wt") as stream:
        stream.write(json.dumps({"hmdb": "HMDB0000001", "chebi": None, "name": "Witness", "inchikey": same}) + "\n")
    chebi_path.write_text(
        f'[Term]\nid: CHEBI:16\nname: Witness\nproperty_value: chemrof:inchi_key_string "{same}" xsd:string\n'
        f'[Term]\nid: CHEBI:21\nname: Other\nproperty_value: chemrof:inchi_key_string "{different}" xsd:string\n'
        f'[Term]\nid: CHEBI:99\nname: Historic\nproperty_value: chemrof:inchi_key_string "{same}" xsd:string\n'
        'is_obsolete: true\n'
    )
    crosswalk = Chemistry.load(hmdb_path, {}, {"witness"}, {}, chebi_path)
    assert crosswalk.key("HMDB:HMDB0000001") == "CHEBI:16"
    assert crosswalk.resolve("Other", inchikey=different).key == "CHEBI:21"
    assert crosswalk.resolve("Witness", inchikey="ZZZZZZZZZZZZZZ-ABCDEFGHIJ-A").key is None


def test_hmdb_accession_cannot_override_conflicting_supplied_full_structure():
    hmdb, chebi = "HMDB:HMDB0000001", "CHEBI:16"
    accession_structure = "ABCDEFGHIJKLMN-ABCDEFGHIJ-A"
    folded_protonation = "ABCDEFGHIJKLMN-ABCDEFGHIJ-N"
    different_connectivity = "ZZZZZZZZZZZZZZ-ABCDEFGHIJ-A"
    molecule = Chemistry({}, {hmdb: chebi}, {accession_structure: {chebi}, folded_protonation: {chebi}},
                         {}, {hmdb: accession_structure})
    assert molecule.resolve("", hmdb=hmdb, inchikey=accession_structure).key == chebi
    assert molecule.resolve("", hmdb=hmdb, inchikey=folded_protonation).key == chebi
    assert molecule.resolve("", hmdb=hmdb, inchikey=different_connectivity).reason == "conflicting_chemical_identifiers"

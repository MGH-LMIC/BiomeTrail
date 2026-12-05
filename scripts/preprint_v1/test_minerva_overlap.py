"""Regression checks for the local MINERVA comparator."""

from types import SimpleNamespace

import pytest


def test_crosswalk_respects_ontology_scope_and_ambiguity(tmp_path):
    from scripts.preprint_v1.minerva_overlap import OutcomeCrosswalk, SourceEntity, _name_fallback_xref_counts

    dumps = tmp_path / "dumps"
    dumps.mkdir()
    (dumps / "mondo.obo").write_text(
        """
[Term]
id: MONDO:1
name: disease alpha
synonym: "alpha exact" EXACT []
synonym: "alpha related" RELATED []
xref: UMLS:C0000001 {source="MONDO:equivalentTo"}
xref: UMLS:C0000009 {source="MONDO:relatedTo"}
property_value: skos:exactMatch DOID:1
property_value: skos:exactMatch MESH:D000001

[Term]
id: MONDO:2
name: disease beta
property_value: skos:exactMatch UMLS:C0000002
property_value: skos:exactMatch UMLS:C0000003
xref: UMLS:C0000004

[Term]
id: MONDO:3
name: another disease
property_value: skos:exactMatch UMLS:C0000003
synonym: "disease beta" EXACT []

[Term]
id: MONDO:4
name: broad group
subset: metaclass
property_value: skos:exactMatch UMLS:C0000005

[Term]
id: MONDO:5
name: obsolete disease
is_obsolete: true
property_value: skos:exactMatch UMLS:C0000006
""",
        encoding="utf-8",
    )
    (dumps / "doid.obo").write_text(
        """
[Term]
id: DOID:1
name: disease alpha
xref: MESH:D000001
property_value: exactMatch "UMLS_CUI:C0000007" xsd:string

[Term]
id: DOID:6
name: disease gamma
alt_id: DOID:9
xref: UMLS_CUI:C0000008
property_value: broadMatch "UMLS_CUI:C0000008" xsd:string

[Term]
id: DOID:7
name: disease delta
alt_id: DOID:9
""",
        encoding="utf-8",
    )
    (dumps / "hp.obo").write_text(
        """
[Term]
id: HP:1
name: phenotype alpha
xref: UMLS:C0000010
""",
        encoding="utf-8",
    )
    crosswalk = OutcomeCrosswalk(dumps)

    assert crosswalk.resolve("C0000001", "").key == "MONDO:1"
    assert crosswalk.resolve("C0000007", "").key == "MONDO:1"
    assert crosswalk.resolve("MeSH:D000001", "").key == "MONDO:1"
    assert crosswalk.resolve("C0000002", "").key == "MONDO:2"
    assert crosswalk.resolve("C0000003", "another disease").reason == "ambiguous_identifier"
    assert crosswalk.resolve("", "disease beta").reason == "ambiguous_exact_name"
    assert crosswalk.resolve("", "  ALPHA EXact ").method == "outcome_exact_name"
    assert crosswalk.resolve("", "alpha related").key is None
    assert crosswalk.resolve("C0000004", "").reason == "unqualified_xref"
    assert crosswalk.resolve("C0000005", "broad group").reason == "broad_outcome"
    assert crosswalk.resolve("C0000006", "obsolete disease").key is None
    assert crosswalk.resolve("C0000008", "disease gamma").reason == "non_equivalent_xref"
    assert crosswalk.resolve("C0000009", "disease alpha").reason == "non_equivalent_xref"
    assert crosswalk.resolve("C0000010", "").reason == "unqualified_xref"
    assert crosswalk.resolve("C0000010", "phenotype alpha").key == "HP:1"
    assert crosswalk.resolve("DOID:6", "").key == "DOID:6"
    assert crosswalk.resolve("DOID:9", "disease gamma").reason == "ambiguous_identifier"

    diseases = {
        "disjoint": SourceEntity("C0000004", "alpha exact", ""),
        "agreeing": SourceEntity("C0000010", "phenotype alpha", ""),
        "exact_id": SourceEntity("C0000001", "alpha exact", ""),
    }
    matches = {key: crosswalk.resolve(row.cui, row.name) for key, row in diseases.items()}
    assert matches["disjoint"].key == "MONDO:1"
    release = {"MONDO:1", "MONDO:2", "HP:1"}
    assert _name_fallback_xref_counts(diseases, diseases, matches, crosswalk, release) == {
        "release_name_fallback_matches": 2,
        "with_disjoint_unqualified_xrefs": 1,
        "with_disjoint_unqualified_xrefs_also_in_release": 1,
    }
    counts = _name_fallback_xref_counts(diseases, diseases, matches, crosswalk, release - {"MONDO:2"})
    assert counts["with_disjoint_unqualified_xrefs"] == 1
    assert counts["with_disjoint_unqualified_xrefs_also_in_release"] == 0


def test_duplicate_source_pairs_fail_loudly(tmp_path):
    from scripts.preprint_v1.minerva_overlap import read_minerva

    (tmp_path / "microbes.csv").write_text("id,cui,name,official_name\n1,C0000001,Taxon,Taxon\n", encoding="utf-8")
    (tmp_path / "diseases.csv").write_text("id,cui,name,official_name\n2,C0000002,Disease,Disease\n", encoding="utf-8")
    (tmp_path / "strengths.csv").write_text(
        "id,id_microbe,id_disease,strength_raw,strength_IF\n1,1,2,0,0\n2,1,2,1,0.6\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate MINERVA association pair"):
        read_minerva(tmp_path)


def test_directed_routes_count_roles_and_keep_full_partial_direct_and_gap_disjoint():
    from scripts.preprint_v1.minerva_overlap import DirectedRoutes, score_associations

    nodes = {
        key: SimpleNamespace(primary=primary, roles=frozenset({primary, *other_roles}))
        for key, primary, other_roles in (
            ("a", "Microbe", ()),
            ("b", "Microbe", ()),
            ("c", "Microbe", ()),
            ("d", "Microbe", ()),
            ("m", "Metabolite", ()),
            ("n", "Metabolite", ()),
            ("r", "Enzyme", ("Receptor",)),
            ("t", "Transporter", ()),
            ("p", "Pathway", ("Cytokine",)),
            ("x", "Outcome", ()),
            ("y", "Outcome", ()),
            ("z", "Outcome", ()),
            ("w", "Outcome", ()),
        )
    }
    edges = [
        SimpleNamespace(src=src, dst=dst, lane=lane, kind=kind)
        for src, dst, lane, kind in (
            ("a", "m", "Microbe->Metabolite", "PRODUCES"),
            ("c", "n", "Microbe->Metabolite", "PRODUCES"),
            ("m", "r", "Metabolite->Receptor", "ACTIVATES"),
            ("r", "n", "Enzyme->Metabolite", "CATALYZES"),
            ("d", "t", "Microbe->Transporter", "ENCODES"),
            ("t", "n", "Transporter->Metabolite", "SYNTHESIZES"),
            ("r", "x", "Receptor->Outcome", "ASSOCIATED_WITH"),
            ("r", "z", "Enzyme->Outcome", "ASSOCIATED_WITH"),
            ("r", "p", "Receptor->Pathway", "TRIGGERS"),
            ("p", "y", "Pathway->Outcome", "ASSOCIATED_WITH"),
            ("p", "w", "Cytokine->Outcome", "ASSOCIATED_WITH"),
            ("a", "y", "Microbe->Outcome", "ASSOCIATED_WITH"),
            ("b", "x", "Microbe->Outcome", "ASSOCIATED_WITH"),
            ("y", "b", "Outcome->Microbe", "ASSOCIATED_WITH"),
        )
    ]
    graph = SimpleNamespace(nodes=nodes, edges=edges)
    routes = DirectedRoutes(graph)
    pairs = {(a, b) for a, b in (
        ("a", "x"), ("a", "y"), ("a", "unresolved"),
        ("b", "x"), ("b", "y"), ("c", "y"), ("d", "x"),
        ("absent", "x"), ("unresolved", "x"),
    )}
    taxon_keys = {a: a for a in ("a", "b", "c", "d", "absent")}
    outcome_keys = {o: o for o in ("x", "y")}
    taxon_nodes = {a: {a} for a in ("a", "b", "c", "d")}
    outcome_nodes = {o: {o} for o in ("x", "y")}
    report = score_associations(pairs, taxon_keys, outcome_keys, taxon_nodes, outcome_nodes, routes)

    assert report["all_associations"]["denominator"] == 9
    assert report["all_associations"]["partition"] == {
        "full": 1, "two_hop_partial": 2, "direct_association_only": 1, "gap": 5,
    }
    assert report["both_endpoints_mapped"]["denominator"] == 6
    assert report["mapped_taxon"]["denominator"] == 7
    assert report["diagnostics"]["gap_reasons"] == {
        "taxon_unresolved": 1, "exact_taxon_absent_from_release": 1, "release_taxon_without_two_hop_prefix": 3,
    }
    assert report["all_associations"]["outgoing_metabolite"] == 4
    assert report["all_associations"]["direct_association_independent_of_partition"] == 2
    assert report["all_associations"]["full_with_one_extra_target_hop"] == 2
    assert report["diagnostics"]["additional_full_with_extra_hop_by_intermediate_role"]["Pathway"] == 1
    assert routes.route("a").target_roles == {"Receptor"}
    assert routes.route("a").outcomes == {"x"}
    assert routes.route("a").outcomes_with_extra_hop == {"x", "y"}


def test_taxon_full_requires_its_own_associated_outcome_and_preserves_source_identities():
    from scripts.preprint_v1.external_crosswalk import Edge, Graph, Node
    from scripts.preprint_v1.minerva_overlap import DirectedRoutes, score_associations

    nodes = {
        key: Node(key, key, None, role, frozenset({role}))
        for key, role in {
            "a": "Microbe", "b": "Microbe", "m": "Metabolite",
            "r": "Receptor", "p": "Pathway", "x": "Outcome", "y": "Outcome",
        }.items()
    }
    edges = (
        Edge("a", "m", "PRODUCES", "Microbe->Metabolite"),
        Edge("b", "m", "PRODUCES", "Microbe->Metabolite"),
        Edge("m", "r", "ACTIVATES", "Metabolite->Receptor"),
        Edge("r", "x", "ASSOCIATED_WITH", "Receptor->Outcome"),
        Edge("r", "p", "TRIGGERS", "Receptor->Pathway"),
        Edge("p", "y", "ASSOCIATED_WITH", "Pathway->Outcome"),
    )
    report = score_associations(
        {("A", "X"), ("AliasA", "Y"), ("B", "Y"), ("AliasB", "Y")},
        {"A": "a", "AliasA": "a", "B": "b", "AliasB": "b", "no_pairs": "b"},
        {"X": "x", "Y": "y"},
        {"a": {"a"}, "b": {"b"}},
        {"x": {"x"}, "y": {"y"}},
        DirectedRoutes(Graph(nodes, edges)),
        all_source_taxa={"A", "AliasA", "B", "AliasB", "no_pairs"},
    )

    assert report["diagnostics"]["source_pairs_repeated_after_identity_projection"] == 1
    assert report["all_associations"]["denominator"] == 4
    assert report["distinct_mapped_identity_pairs"]["denominator"] == 3
    taxa = report["taxa_against_own_associated_outcomes"]
    all_source = taxa["all_source_taxa"]["all"]
    assert all_source["denominator"] == 5
    assert all_source["partition"] == {
        "full": 1, "two_hop_partial": 3, "direct_association_only": 0, "gap": 0, "no_source_associations": 1,
    }
    assert all_source["full_with_one_extra_target_hop"] == 4
    assert taxa["participating_source_taxa"]["all"]["denominator"] == 4
    assert taxa["participating_exact_ncbitaxon"]["all"]["denominator"] == 2
    assert taxa["participating_exact_ncbitaxon"]["all"]["partition"]["full"] == 1
    assert taxa["participating_exact_ncbitaxon"]["all"]["full_with_one_extra_target_hop"] == 2

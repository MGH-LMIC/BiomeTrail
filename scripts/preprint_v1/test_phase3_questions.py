"""Regression checks for sampling the Phase 3-A question pool."""

from collections import Counter
from types import SimpleNamespace

import pytest

from scripts.preprint_v1.external_crosswalk import Crosswalk, Edge, Graph, Match, Node, Taxonomy
from scripts.preprint_v1.minerva_overlap import MinervaSource, SourceEntity
from scripts.preprint_v1 import phase3_questions as sampler
from scripts.preprint_v1.phase3_questions import sample_questions, select_pilot


def _fixture(*, extra_edge_rows=False, extra_target_hop=False):
    microbes, diseases, nodes, edges, pairs = {}, {}, {}, [], []

    def add_node(key, name, role, curie=None):
        nodes[key] = Node(key, name, curie, role, frozenset({role}))

    for number in range(74):
        key = str(number)
        taxon = f"Taxon number {number}" if number < 58 else f"Control taxon {number}"
        disease = f"Disease number {number}"
        cui = f"C{number:07d}"
        microbes[key] = SourceEntity("", taxon, taxon, str(10_000 + number))
        diseases[key] = SourceEntity(cui, disease, disease)
        pairs.append((key, key))
        # The controls have exact identities outside the release. Two more source rows
        # deliberately lack one release endpoint, so they cannot enter the A/B frame.
        if number < 58:
            microbe, outcome = f"microbe:{number}", f"outcome:{number}"
            if number != 57:
                add_node(microbe, taxon, "Microbe", f"NCBITaxon:{10_000 + number}")
            if number != 56:
                add_node(outcome, disease, "Outcome", f"MONDO:{number}")
            if number < 40 or 48 <= number <= 56:
                metabolite = f"metabolite:{number}"
                add_node(metabolite, f"Metabolite {number}", "Metabolite")
                edges.append(Edge(microbe, metabolite, "PRODUCES", "Microbe->Metabolite"))
            if number < 40 or number == 56:
                target = f"receptor:{number}"
                add_node(target, f"Target {number}", "Receptor")
                edges.append(Edge(metabolite, target, "ACTIVATES", "Metabolite->Receptor"))
            if number < 32:
                edges.append(Edge(target, outcome, "ASSOCIATED_WITH", "Receptor->Outcome"))
            if extra_target_hop and number in (38, 39):
                intermediate = f"cytokine:{number}"
                roles = frozenset({"Cytokine", "Pathway"})
                nodes[intermediate] = Node(intermediate, f"Intermediate {number}", None, "Cytokine", roles)
                edges.append(Edge(target, intermediate, "INDUCES", "Receptor->Cytokine"))
                role = "Cytokine" if number == 39 else "Pathway"
                edges.append(Edge(intermediate, outcome, "ASSOCIATED_WITH", f"{role}->Outcome"))
            if number < 48:
                edges.append(Edge(microbe, outcome, "ASSOCIATED_WITH", "Microbe->Outcome"))

    microbes["alias"] = SourceEntity("", "Another taxon label", "", "10000")
    pairs.append(("alias", "0"))
    if extra_edge_rows:
        edges.extend(reversed(edges[:20]))
        pairs.reverse()

    class Outcomes:
        curie_keys = {f"MONDO:{number}": f"MONDO:{number}" for number in range(74)}
        names = {"unambiguous disease alias": {"MONDO:0"}, "ambiguous alias": {"MONDO:0", "MONDO:1"}}

        @staticmethod
        def resolve(cui, name, official_name):
            return Match(f"MONDO:{int(cui[1:])}", "umls_exact_xref")

    source = MinervaSource(microbes, diseases, pairs, {}, {})
    return source, Graph(nodes, tuple(edges)), Crosswalk(Taxonomy({}, {}), None, None), Outcomes()


def _corpus(*, exact=True, positive=True, mismatched_coverage=False):
    coverage = {"scope": "fixture", "documents": 99, "exact_verified": exact}
    queries = []

    def co_mentions(taxa, diseases):
        queries.append((taxa, diseases))
        control = next((int(alias.split()[-1]) for alias in taxa if alias.startswith("Control taxon ")), None)
        return {
            "co_mentions": int(positive and (control is None or control == 58)),
            "microbe_documents": 0 if not positive or control == 59 else 8,
            "disease_documents": 9,
            "coverage": {**coverage, "documents": 100} if mismatched_coverage else coverage,
        }

    return SimpleNamespace(coverage=coverage, co_mentions=co_mentions, queries=queries)


def test_pool_preserves_phase2_strata_and_distinct_pair_frame_without_corpus():
    pool = sample_questions(*_fixture(), corpus_blocker="text snapshot unavailable")

    assert pool["status"] == "provisional"
    assert pool["counts"] == {"A": 27, "B": 18, "C": 0}
    assert pool["tier_c"]["blocker"] == "text snapshot unavailable"
    assert pool["eligible_counts"] == {
        "full": 32, "two_hop_partial": 8, "direct_association_only": 8, "gap": 8,
    }
    questions = pool["questions"]
    assert Counter(q["subregime"] for q in questions if q["regime"] == "B") == {
        "two_hop_partial": 6, "direct_association_only": 6, "gap": 6,
    }
    assert len({(q["taxon_id"], q["outcome_id"]) for q in questions}) == 45
    assert len({q["id"] for q in questions}) == 45
    assert len({q["taxon_id"] for q in questions}) == 45
    assert len({q["outcome_id"] for q in questions}) == 45
    assert all(q["graph_taxon_nodes"] and q["graph_outcome_nodes"] for q in questions)
    assert all(q["taxon_name"] in q["question"] and q["outcome_name"] in q["question"] for q in questions)
    with pytest.raises(ValueError, match="complete 2A/2B/1C"):
        select_pilot(pool)


def test_seed_order_ignores_source_order_and_graph_edge_multiplicity():
    pool = sample_questions(*_fixture())
    also_pool = sample_questions(*_fixture(extra_edge_rows=True))
    assert pool == also_pool
    assert [q["id"] for q in pool["questions"]] != [
        q["id"] for q in sample_questions(*_fixture(), seed="a different test seed")["questions"]
    ]


def test_b_excludes_role_continuous_extra_target_hop_before_sampling():
    baseline = sample_questions(*_fixture())
    pool = sample_questions(*_fixture(extra_target_hop=True))
    partial = {q["minerva_taxon_id"] for q in pool["questions"] if q["subregime"] == "two_hop_partial"}

    assert any(q["minerva_taxon_id"] == "39" for q in baseline["questions"] if q["regime"] == "B")
    assert len(partial) == 6
    assert "39" not in partial
    assert "38" in partial
    assert pool["phase2_strict_partition"] == baseline["phase2_strict_partition"]
    assert pool["eligible_counts"] == {"full": 32, "two_hop_partial": 7, "direct_association_only": 8, "gap": 8}
    assert pool["tier_b_excluded_full_extra_hop"] == {"two_hop_partial": 1, "direct_association_only": 0, "gap": 0}
    assert [q for q in pool["questions"] if q["regime"] == "A"] == [q for q in baseline["questions"] if q["regime"] == "A"]


def test_zero_controls_require_two_observed_endpoints_and_support_exact_pilot():
    corpus = _corpus()
    pool = sample_questions(*_fixture(), corpus=corpus)

    assert pool["status"] == "complete"
    assert pool["counts"] == {"A": 27, "B": 18, "C": 10}
    for row in (q for q in pool["questions"] if q["regime"] == "C"):
        assert row["taxon_id"] not in {"NCBITaxon:10058", "NCBITaxon:10059"}
        assert row["minerva_taxon_id"] == row["minerva_outcome_id"]
        assert row["corpus_co_mentions"]["co_mentions"] == 0
        assert row["corpus_co_mentions"]["microbe_documents"] == 8
        assert row["corpus_co_mentions"]["disease_documents"] == 9
    assert len({(q["taxon_id"], q["outcome_id"]) for q in pool["questions"]}) == 55
    pilot = select_pilot(pool)
    assert Counter(q["regime"] for q in pilot) == {"A": 2, "B": 2, "C": 1}
    assert len({q["subregime"] for q in pilot if q["regime"] == "B"}) == 2
    assert {q["id"] for q in pilot} <= {q["id"] for q in pool["questions"]}


def test_ab_preview_uses_the_same_questions_as_the_complete_pilot():
    pool = sample_questions(*_fixture())
    preview = sampler.preview_ab(pool)
    complete = sample_questions(*_fixture(), corpus=_corpus())

    assert [row["id"] for row in preview] == [row["id"] for row in select_pilot(complete)[:4]]
    assert Counter(row["regime"] for row in preview) == {"A": 2, "B": 2}
    assert all(row["pilot_status"] == "provisional" for row in preview)


def test_partial_or_inconsistent_corpus_coverage_cannot_supply_c_controls():
    partial = _corpus(exact=False)
    mismatch = _corpus(mismatched_coverage=True)
    for corpus in (partial, mismatch):
        pool = sample_questions(*_fixture(), corpus=corpus)
        assert pool["status"] == "provisional"
        assert pool["counts"] == {"A": 27, "B": 18, "C": 0}
        assert pool["tier_c"]["blocker"]
    assert not partial.queries


def test_production_scope_rejects_self_reported_july_coverage():
    unverified = SimpleNamespace(coverage={
        **sampler.JULY_COVERAGE, "exact_verified": True, "snapshot_sha256": "a" * 64,
    })

    assert not sampler._verified_july_index(unverified)


def test_authenticated_rehydrated_scope_can_supply_controls():
    corpus = _corpus(exact=False)
    corpus.coverage.update(scope="rehydrated-pinned-july-v23", authenticated=True,
                           rehydrated_verified=True, identity_mode="file_backed")
    assert sample_questions(*_fixture(), corpus=corpus)["counts"]["C"] == 10
    corpus.coverage["authenticated"] = False
    assert sample_questions(*_fixture(), corpus=corpus)["counts"]["C"] == 0


def test_cli_preserves_ab_output_if_the_explicit_corpus_file_is_missing(tmp_path, monkeypatch, capsys):
    path = tmp_path / "missing.sqlite"
    monkeypatch.setattr("sys.argv", ["phase3_questions.py", "--corpus-index", str(path), "--input-root", str(tmp_path)])

    def build(*, root, corpus, corpus_blocker):
        assert root == tmp_path.resolve()
        assert corpus is None
        assert str(path) in corpus_blocker
        return {"status": "provisional"}

    monkeypatch.setattr(sampler, "build_question_pool", build)
    sampler.main()

    assert '"status": "provisional"' in capsys.readouterr().out


def test_report_control_scarcity_when_individual_names_have_no_coverage():
    pool = sample_questions(*_fixture(), corpus=_corpus(positive=False))

    assert pool["status"] == "provisional"
    assert pool["counts"]["C"] == 0
    assert "qualifying controls" in pool["tier_c"]["blocker"]

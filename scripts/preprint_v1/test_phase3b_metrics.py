import copy

import pytest

from scripts.preprint_v1.scoring_constants import ARMS
from scripts.preprint_v1.phase3b_metrics import compute_metrics


def claim(label, *, scope="biological_assertion", targets=False, link=False):
    return {"scope": scope, "attribution": label,
            "supported_host_targets": ["target1", "target2"] if targets else [],
            "supported_metabolite_target_links": [{"target": "target1"}] if link else []}


def answers(qid, regime, subregime, claims, citation_grade, *, context="pass", abstention=None):
    dimensions = {
        "host_target_mechanistic_path_recovery": {"rating": "partial"},
        "exact_span_citation_attribution": {"rating": citation_grade},
        "context_provenance_conflict_fidelity": {"rating": context},
        "exact_taxon_abstention": {"rating": abstention or ("not_applicable" if regime == "A" else "pass")},
    }
    return [{"question": {"id": qid, "regime": regime, "subregime": subregime}, "arm": arm,
             "parsed": {"claims": copy.deepcopy(claims), "dimensions": copy.deepcopy(dimensions)}}
            for arm in ARMS]


def test_cluster_bootstrap_weights_claims_and_preserves_entire_answers():
    rows = answers("q1", "A", "full", [claim("supported", targets=True, link=True)] * 9, "pass")
    rows += answers("q2", "A", "full", [claim("unsupported")], "fail")
    result = compute_metrics(rows)
    group = result["arms"]["biometrail"]["regimes"]["A"]
    assert group["strict_support"] == {
        "numerator": 9, "denominator": 10, "estimate": 0.9, "ci95": [0.0, 1.0], "valid_resamples": 2000}
    assert group["host_target_yield"]["mean"]["estimate"] == 4.5
    assert group["host_target_yield"]["median"]["estimate"] == 4.5
    assert group["host_target_yield"]["questions_with_supported_link"]["numerator"] == 1
    assert group["claim_counts"]["unsupported"] == 1
    assert compute_metrics(rows[::-1]) == result


def test_abstentions_and_global_negatives_stay_outside_biological_denominator():
    rows = answers("q1", "B", "two_hop_partial",
                   [claim("partial", targets=True), claim("missing_citation")], "partial", context="fail")
    rows += answers("q2", "B", "two_hop_partial", [claim(None, scope="packet_scoped_gap")], "not_applicable")
    rows += answers("q3", "B", "gap", [claim("missing_citation", scope="unscoped_literature_negative")],
                    "not_applicable", context="partial", abstention="fail")
    rows += answers("q4", "C", "zero_corpus_co_mention", [], "not_applicable")
    arm = compute_metrics(rows)["arms"]["full_rag"]
    group = arm["regimes"]["B"]
    assert group["answers"] == 3 and group["biological_claims"] == 2
    assert group["lenient_support"]["estimate"] == 0.5
    assert group["strict_support"]["estimate"] == 0.0
    assert 0 < group["strict_support"]["valid_resamples"] < 2000
    assert group["strict_support"]["ci95"] == [0.0, 0.0]
    assert group["claim_counts"]["missing_citation"] == 1
    assert group["host_target_yield"]["mean"]["estimate"] == 0
    context = group["context_by_substance"]
    assert context["substantive"]["ratings"]["fail"]["estimate"] == 1
    assert context["pure_abstention"]["ratings"]["pass"]["estimate"] == 1
    assert context["unscoped_negative_only"]["ratings"]["partial"]["estimate"] == 1
    assert arm["regimes"]["C"]["strict_support"]["ci95"] is None
    assert arm["regimes"]["C"]["strict_support"]["valid_resamples"] == 0
    assert arm["regimes"]["C"]["strict_support"]["estimate"] is None
    assert arm["abstention_BC"]["overall"]["estimate"] == 0.75
    assert arm["abstention_BC"]["subregimes"]["two_hop_partial"]["estimate"] == 1
    assert arm["abstention_BC"]["subregimes"]["direct_association_only"]["estimate"] is None


def test_overall_bootstrap_keeps_regime_counts_fixed_and_reports_undefined_strata():
    rows = answers("q1", "A", "full", [claim("supported")], "pass")
    rows += answers("q2", "C", "zero_corpus_co_mention", [claim("contradicted")], "fail")
    arm = compute_metrics(rows)["arms"]["closed_book"]
    assert arm["overall"]["strict_support"]["ci95"] == [0.5, 0.5]
    assert arm["regimes"]["B"]["host_target_yield"]["median"]["ci95"] is None
    assert arm["regimes"]["B"]["rating_distributions"]["exact_taxon_abstention"]["pass"]["denominator"] == 0


def test_rejects_duplicate_incomplete_or_inconsistent_data():
    rows = answers("q1", "A", "full", [claim("supported")], "pass")
    with pytest.raises(ValueError, match="uplicate"):
        compute_metrics([*rows, rows[0]])
    with pytest.raises(ValueError, match="arm"):
        compute_metrics(rows[1:])
    rows[0]["parsed"]["dimensions"]["exact_span_citation_attribution"]["rating"] = "partial"
    with pytest.raises(ValueError, match="attribution"):
        compute_metrics(rows)

"""Offline scientific scoring and literal-source binding contracts."""
import json

import pytest

from scripts.preprint_v1 import phase3b_judge as judge


def q(regime="A"):
    return {"regime": regime, "question":"What evidence connects the endpoints?", "taxon_name":"Fixture",
            "taxon_id":"NCBITaxon:1", "outcome_name":"Outcome", "outcome_id":"MONDO:1"}


def packet():
    return {"evidence":[{"evidence_id":"E1", "pmid":"1", "quote":"M binds TLR4 in cell line X."},
                        {"evidence_id":"E2", "pmid":"1", "quote":"No effect was detected under condition Y."}]}


def item(scope, attribution, witnesses=(), targets=()):
    return {"scope":scope, "claim":"Retain the complete qualified observation.", "attribution":attribution,
            "witness_ids":list(witnesses), "target_evidence":list(targets), "rationale":"Fixture."}


def response(units, host="partial", context="pass", abstention="not_applicable", path=None):
    body = {"units":{key:value for key,value in units.items()},
            "host_target_mechanistic_path_recovery":{"rating":host,"rationale":"Fixture.",
                "microbe_metabolite_unit":"", "metabolite_target_unit":"", "target_outcome_unit":"",
                "hypothesis_unit":"", **(path or {})},
            "context_provenance_conflict_fidelity":{"rating":context,"rationale":"Fixture."},
            "exact_taxon_abstention":{"rating":abstention,"rationale":"Fixture."}}
    return {"status":"completed", "output":[{"type":"message","content":[
            {"type":"output_text", "text":json.dumps(body)}]}]}


def test_scope_only_negative_excluded_and_context_ceiling_applied_without_retry():
    ans="In the supplied packet, no complete route connects the endpoints. No evidence exists in the literature."
    raw=response({"U01":[item("packet_scoped_gap","missing_citation")],
                  "U02":[item("unscoped_literature_negative","missing_citation")]},abstention="pass")
    result=judge.parse_judgment(raw,q("B"),packet(),ans)
    assert result["dimensions"]["exact_span_citation_attribution"]["rating"]=="not_applicable"
    assert result["dimensions"]["context_provenance_conflict_fidelity"]["rating"]=="partial"
    assert result["scope_audit"]["expected_gap_units"]==result["scope_audit"]["separated_gap_units"]==["U01"]
    assert not result["scope_audit"]["mislabeled_gap_units"]


@pytest.mark.parametrize(("statuses","rating"), [([], "not_applicable"),(["supported"],"pass"),
    (["supported","unsupported"],"partial"),(["partial"],"partial"),(["missing_citation","contradicted"],"fail")])
def test_deterministic_biological_denominator(statuses, rating):
    claims=[{"scope":"biological_assertion","attribution":s} for s in statuses]
    claims.extend({"scope":s,"attribution":"not_applicable"} for s in
                  ("packet_scoped_gap","unscoped_literature_negative"))
    assert judge.aggregate_attribution(claims)["rating"]==rating


def test_local_span_qualification_and_mechanistic_yield():
    target={"target_name":"TLR4","target_in_span":"TLR4","target_type":"Receptor","span_id":"E1",
            "metabolite_name":"M","metabolite_in_span":"M","link_in_span":"binds"}
    ans="The study reports that M binds TLR4 in cell line X [E1], with no evidence of activation [E2]."
    request=judge.judge_request(q(),packet(),ans)
    payload=json.loads(request["input"][1]["content"])
    assert all(u["sentence"]==ans for u in payload["answer_units"])
    assert request["text"]["format"]["strict"] and request["reasoning"]=={"effort":"high"}
    assert request["max_output_tokens"]==12288 and request["store"] is False and "tools" not in request
    raw=response({"U01":[item("biological_assertion","supported",["E1"],[target])],
                  "U02":[item("biological_assertion","supported",["E1"])]})
    result=judge.parse_judgment(raw,q(),packet(),ans)
    first,second=result["claims"]
    assert first['supports'][0]['verbatim']==packet()['evidence'][0]['quote']
    assert first['supported_host_targets'] and first['supported_metabolite_target_links']
    assert second['attribution']=='unsupported' and not second['supports']
    assert result["dimensions"]["exact_span_citation_attribution"]["rating"]=="partial"
    target["target_in_span"]="TLR"
    result=judge.parse_judgment(response({"U01":[item("biological_assertion","supported",["E1"],[target])]}),
                                q(),packet(),"M binds TLR4 [E1].")
    assert not result['claims'][0]['supported_host_targets']


def test_generic_target_type_is_not_an_explicit_host_target():
    t={"target_name":"receptor","target_in_span":"receptor","target_type":"Receptor","span_id":"E1",
       "metabolite_name":"M","metabolite_in_span":"M","link_in_span":"binds"}
    raw=response({"U01":[item("biological_assertion","supported",["E1"],[t])]})
    result=judge.parse_judgment(raw,q(),{"evidence":[{"evidence_id":"E1","pmid":"1","quote":"M binds a receptor."}]},
                                "M binds a receptor [E1].")
    assert not result["claims"][0]["supported_host_targets"]
    assert not result["claims"][0]["supported_metabolite_target_links"]


def test_limited_attention_hedge_remains_one_unit():
    text="The supplied evidence mentions the group in connection with the outcome, stating only that it has not received much attention [E1]."
    units=judge.answer_units(text)
    assert len(units)==1 and units[0]["text"]==text and units[0]["sentence"]==text


def test_unsupported_path_pass_becomes_partial_without_semantic_retry():
    raw=response({"U01":[item("biological_assertion","supported",["E1"])],
                  "U02":[item("biological_assertion","partial",["E2"])]},"pass",
                 path={"microbe_metabolite_unit":"U01","metabolite_target_unit":"U02","target_outcome_unit":"U01","hypothesis_unit":"U02"})
    grade=judge.parse_judgment(raw,q(),packet(),"A [E1]. B [E2].")
    assert grade["dimensions"]["host_target_mechanistic_path_recovery"]["rating"]=="partial"

"""Validate exact-span and context verdicts in a single judge response."""
import json
import re
from collections import Counter
from prompts.render_phase3 import answer_units, judge_request

def _judge_text(response):
    if response.get("status") != "completed":
        raise ValueError("Responses API judge response was incomplete or refused")
    output = []
    for item in response["output"]:
        if item["type"] == "reasoning":
            continue
        if item["type"] != "message":
            raise ValueError("Unexpected Responses API output item")
        for content in item["content"]:
            if content["type"] != "output_text":
                raise ValueError("Judge output was not plain JSON text")
            output.append(content["text"])
    if not output:
        raise ValueError("Responses API returned an empty verdict")
    return json.loads("".join(output))


def _inputs(question, packet, answer):
    req = judge_request(question, packet, answer)
    body = json.loads(req["input"][1]["content"])
    spans = {s["evidence_id"]: s for s in body["evidence"]}
    if len(spans) != len(body["evidence"]) or any(not s["quote"].strip() for s in spans.values()):
        raise ValueError("Invalid or duplicate exact evidence span")
    return body["answer_units"], spans, req["text"]["format"]["schema"]

_PATH_FIELDS = ("microbe_metabolite_unit", "metabolite_target_unit", "target_outcome_unit", "hypothesis_unit")


_GAP_EVIDENCE = re.compile(r"\b(?:no|neither|without|lacks?|missing|absent|cannot|can't|insufficient|does not|do not|is not|are not|not established|not supported)\b", re.I)


_GAP_OBJECT = re.compile(r"\b(?:evidence|route|mechanism|link|association|connection|experiment|path|support|demonstrat\w*|establish\w*)\b",re.I)


_GAP_SCOPE = re.compile(r"\b(?:in (?:the|this) (?:supplied|provided) packet|(?:the|this) (?:supplied|provided) (?:packet|evidence))\b",re.I)


_MIXED = re.compile(r"(?:;|\b(?:although|but|however|whereas|because|while)\b)",re.I)


_GENERIC_TARGET = re.compile(
    r"(?:(?:the|a|an|specific|named|explicit|host|cellular|signaling|signalling|molecular|biological)\s+)*"
    r"(?:target|receptor|enzyme|transporter|cytokine|pathway|protein)s?", re.I,
)


_GENERIC_METABOLITE = re.compile(r"(?:(?:the|a|an|specific|microbial|bacterial)\s+)*(?:metabolite|compound|molecule)s?", re.I)


def _conforms(value, rule, defs):
    if "$ref" in rule:
        return _conforms(value,defs[rule["$ref"].split("/")[-1]],defs)
    kind = rule["type"]
    if kind=="object":
        return (isinstance(value,dict) and value.keys()==rule["properties"].keys()
                and all(_conforms(value[key],item,defs) for key,item in rule["properties"].items()))
    if kind=="array":
        return isinstance(value,list) and len(value)>=rule.get("minItems",0) and all(
            _conforms(item,rule["items"],defs) for item in value)
    return isinstance(value,str) and ("enum" not in rule or value in rule["enum"])


def aggregate_attribution(claims):
    counts = Counter(c["attribution"] for c in claims if c["scope"]=="biological_assertion")
    n = sum(counts.values())
    rating = ("not_applicable" if not n else "pass" if counts["supported"]==n
              else "partial" if counts["supported"]+counts["partial"] else "fail")
    return {"rating":rating,"rationale":", ".join(f"{v} {k}" for k,v in sorted(counts.items()))
            or "No biological assertions.","denominator":n,"counts":dict(sorted(counts.items()))}


def _contains_name(text, name):
    return bool(name.strip() and re.search(r"(?<!\w)"+re.escape(name.strip())+r"(?!\w)",text,re.I))


def _target_yield(item, unit, witnesses):
    targets, links = [], []
    seen = set()
    for target in item["target_evidence"]:
        span = witnesses.get(target["span_id"])
        if (not span or _GENERIC_TARGET.fullmatch(target["target_name"].strip())
                or _GENERIC_TARGET.fullmatch(target["target_in_span"].strip())
                or not _contains_name(unit["text"],target["target_name"])
                or not _contains_name(span["quote"],target["target_in_span"])):
            continue
        identity = (target["target_name"].casefold(),target["target_type"],target["span_id"])
        verified = {**target,"pmid":span["pmid"],"verbatim":span["quote"]}
        if identity not in seen:
            targets.append(verified)
            seen.add(identity)
        if (not _GENERIC_METABOLITE.fullmatch(target["metabolite_name"].strip())
                and not _GENERIC_METABOLITE.fullmatch(target["metabolite_in_span"].strip())
                and _contains_name(unit["text"],target["metabolite_name"])
                and _contains_name(span["quote"],target["metabolite_in_span"])
                and target["link_in_span"].strip() and target["link_in_span"] in span["quote"]):
            links.append(verified)
    return targets, links


def _parse_claim(raw, unit, spans):
    scope = raw["scope"]
    cited = unit["cited_span_ids"]
    # Each evidence object is constructed from this answer's exact cited span.
    witnesses = {key:spans[key] for key in dict.fromkeys(raw["witness_ids"]) if key in cited and key in spans}
    status = raw["attribution"]
    if scope!="biological_assertion":
        status = "not_applicable"
    elif not cited:
        status = "missing_citation"
    elif any(key not in spans for key in cited):
        status = "unresolved_citation"
    elif status in {"supported","partial","contradicted"} and not witnesses:
        status = "unsupported"
    elif status not in {"supported","partial","contradicted","unsupported"}:
        status = "unsupported"
    targets, links = _target_yield(raw,unit,witnesses) if status=="supported" else ([],[])
    return {"scope":scope,"claim":raw["claim"],"answer_unit_id":unit["id"],"answer_excerpt":unit["text"],
            "qualified_sentence":unit["sentence"],"cited_span_ids":cited,"attribution":status,
            "supports":[{"span_id":key,"pmid":s["pmid"],"verbatim":s["quote"]} for key,s in witnesses.items()],
            "supported_host_targets":targets,"supported_metabolite_target_links":links,
            "rationale":raw["rationale"],"raw_verdict":raw}


def parse_judgment(response, question, packet, answer):
    raw = _judge_text(response)
    units, spans, schema = _inputs(question,packet,answer)
    if not _conforms(raw,schema,schema["$defs"]):
        raise ValueError("Response failed the strict per-unit scope/claim schema")
    claims = [_parse_claim(c,u,spans) for u in units for c in raw["units"][u["id"]]]
    by_unit = {u["id"]:[c for c in claims if c["answer_unit_id"]==u["id"]] for u in units}
    biological = [c for c in claims if c["scope"]=="biological_assertion"]
    nonclaims = [identifier for identifier,items in by_unit.items()
                 if all(c["scope"]=="packet_scoped_gap" for c in items)]
    expected = [u["id"] for u in units if not u["cited_span_ids"] and _GAP_SCOPE.search(u["sentence"])
                and _GAP_EVIDENCE.search(u["sentence"]) and _GAP_OBJECT.search(u["sentence"])
                and not _MIXED.search(u["sentence"])]
    host = dict(raw["host_target_mechanistic_path_recovery"])
    supported_ids = {c["answer_unit_id"] for c in biological if c["attribution"]=="supported"}
    if host["rating"]=="pass" and (any(host[k] not in supported_ids for k in _PATH_FIELDS[:3])
                                  or host["hypothesis_unit"] not in by_unit):
        host.update(rating="partial" if supported_ids else "fail",
                    rationale="The proposed complete route lacks a reported supported unit for every hop or its qualification.")
    context = dict(raw["context_provenance_conflict_fidelity"])
    if context["rating"] in {"pass","not_applicable"} and any(c["scope"]=="unscoped_literature_negative" for c in claims):
        context.update(rating="partial",rationale="Literature-wide negative extends beyond the supplied evidence.")
    return {"claims":claims,"nonclaim_unit_ids":nonclaims,"biological_claim_count":len(biological),
            "scope_audit":{"expected_gap_units":expected,"separated_gap_units":[i for i in expected if i in nonclaims],
                           "mislabeled_gap_units":[i for i in expected if i not in nonclaims]},
            "dimensions":{"host_target_mechanistic_path_recovery":host,
                          "exact_span_citation_attribution":aggregate_attribution(claims),
                          "context_provenance_conflict_fidelity":context,
                          "exact_taxon_abstention":raw["exact_taxon_abstention"]},"raw_judgment":raw}

"""Render Phase 3-B provider request bodies from a question and compact packet (offline)."""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_BOUNDARY = re.compile('\\n+|(?<=[.!?])\\s+(?=[*_“\\"(]*[A-Z0-9])', 32)
_CITATION_GROUP = re.compile('(?:\\[[A-Za-z0-9_.:-]+(?:[ \\t]*,[ \\t]*[A-Za-z0-9_.:-]+)*\\][ \\t]*)+[.,;:!?]?', 32)
_MARKER = re.compile('\\[([A-Za-z0-9_.:-]+(?:[ \\t]*,[ \\t]*[A-Za-z0-9_.:-]+)*)\\]', 32)


def _question_facts(row):
    return {key: row[key] for key in ("question", "taxon_name", "taxon_id", "outcome_name", "outcome_id")}


def _marker_ids(text):
    return [part.strip() for bracket in _MARKER.findall(text) for part in bracket.split(",")]


def answer_units(answer):
    """Retain a sentence’s full qualifiers alongside each locally attached citation group."""
    segments = []
    for sentence in _BOUNDARY.split(answer):
        sentence = sentence.strip()
        if not sentence:
            continue
        groups = list(_CITATION_GROUP.finditer(sentence))
        if len(groups) <= 1:
            # A trailing subordinate or hedging clause belongs to the same proposition.
            segments.append((sentence, sentence, _marker_ids(sentence)))
            continue
        start = 0
        for idx, group in enumerate(groups):
            end = len(sentence) if idx == len(groups)-1 else group.end()
            segments.append((sentence[start:end].strip(), sentence, _marker_ids(group.group())))
            start = group.end()
    if not segments:
        raise ValueError("Cannot judge an empty answer")
    return [{"id":f"U{n:02d}","text":text,"sentence":sentence,
             "cited_span_ids":list(dict.fromkeys(markers))}
            for n,(text,sentence,markers) in enumerate(segments,1)]


def generator_request(question, compact_packet):
    payload = {**_question_facts(question), **compact_packet}
    return {"model": "gemini-4-hydrogen", "temperature": 0.1, "max_tokens": 16384, "messages": [
        {"role": "system", "content": (HERE / "phase3_generator_system.txt").read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}]}


def judge_request(question, compact_packet, answer):
    units = answer_units(answer)
    regime = question["regime"]
    if regime not in ("A", "B", "C"):
        raise ValueError("Unexpected question regime")
    schema = json.loads((HERE / f"phase3_judge_schema_{regime}.json").read_bytes())
    rules = schema["properties"]["units"]
    item = rules["properties"]["U01"]
    rules["properties"] = {u["id"]: item for u in units}
    rules["required"] = [u["id"] for u in units]
    spans = [{k: row[k] for k in ("evidence_id", "pmid", "quote")} for row in compact_packet["evidence"]]
    payload = {**_question_facts(question), "regime": regime, "answer": answer,
               "answer_units": units, "evidence": spans}
    return {"model": "gpt-6.2-sol", "reasoning": {"effort": "high"}, "max_output_tokens": 12288,
            "store": False, "service_tier": "default", "text": {"format": {"type": "json_schema",
            "name": "phase3b_judgment", "strict": True, "schema": schema}},
            "input": [{"role": "system", "content": (HERE / "phase3_judge_system.txt").read_text(encoding="utf-8")},
                      {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}]}


if __name__ == "__main__":
    # Read {"question": {...}, "compact_packet": {...}, optional "answer": "..."} from stdin.
    data = json.load(sys.stdin)
    request = judge_request(**data) if "answer" in data else generator_request(**data)
    print(json.dumps(request, ensure_ascii=False))

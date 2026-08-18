"""POST-HOC relation verification — the third proposer≠verifier seam.

What this closes. Grounding is verified (NER proposes `surface -> CURIE`, `grounding_validator`
re-asks whether that surface denotes that CURIE in that sentence). The RELATION was not: pass-1 asks
*whether* a relation is asserted, pass-2 assigns the *type* under a prompt that ASSERTS the premise
("the following … ARE related"), deletes the none-option, and fails closed to the first real type.
Nothing ever stated the finished triple back and asked whether the sentence supports it.
Measured cost of that gap: **21.5% [16.4%, 27.7%]** of accepted rows unsupported by their own cited
sentence.

mid-run produces a **two-population store**: rows extracted before the switch were never asked the
question, rows after were. That is exactly the `v23-stack:labelfix` split the project already had to
document and carry (408,721 KEEP verdicts earned under a starved prompt, retained). A post-hoc pass
applies **one question, one prompt, one model** uniformly to every edge in the file, so the store
stays single-population and the gate's own verdict is comparable across every row.

Why the same model is fine here. Cross-family independence is an AUDIT requirement — it stops a
judge from confirming its own labels. This is a **production gate**, and the thing that makes it
independent of pass-1/pass-2 is not the weights, it is that it asks a **different question**: those
passes were never asked to reject a stated triple, and this one does nothing else. The project's own
evidence that the *question* is what moves the answer: re-wording one claim flipped **15 of 20**
verdicts with the model held constant (κ = −0.531).

The claim string is the pipeline's own — never re-derived here. `claim_for_row` delegates to
``spine_relation._entailment_claim_text`` / ``_entailment_claim_type``. This is load-bearing and it
is the CONVERTS lesson made structural: `CONVERTS` puts the PRODUCT in ``dst``, so the naive
"x converts y" reads Y as the substrate and measures a different proposition. `_CLAIM_PHRASING`
already encodes the fix. Re-deriving the wording here would silently re-open the bug that
`_CLAIM_PHRASING` exists to close.

Consequence of delegating, stated not hidden: `_entailment_claim_type` collapses signed Outcome
edges (POSITIVELY/NEGATIVELY_ASSOCIATED_WITH) to unsigned `ASSOCIATED_WITH`, a measured
recall-protective decision (unsigned lifted Microbe→Outcome recall 0.55→0.73). **So this gate cannot
catch a polarity inversion on a signed Outcome edge — it verifies that the association is stated,
not that its sign is.** Polarity on the mechanistic lanes (`TRIGGERS`, `MODULATES`, `ACTIVATES`) IS
in scope, which is where the measured polarity failures actually were.

POSTURE: FAIL-OPEN. Drop only on an explicit, unanimous NO. Anything unreadable, any transport
failure, any UNCLEAR → KEEP. Same asymmetry as the 2-vote grounding rule and for the same measured
reason: a false KEEP is filtered downstream at a fraction of a cent, a false DROP is permanent and
invisible.

AUDITABILITY — the point of the exercise. No emitted row records which gates it passed, so no edge
can be audited for what checked it. Every row this gate touches carries a `relation_verification`
block: the verdict, **the claim exactly as it was put to the model**, the resolved model id, the
prompt SHA, the vote breakdown and the gate version. That makes this the only gate in the pipeline
whose decision is re-checkable from the edge alone.
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional

from src.spine_ontology import EdgeType, NodeClass
from src.spine_relation import (
    CandidatePair,
    _CLAIM_PHRASING,
    _entailment_claim_text,
    _entailment_claim_type,
)

GATE_VERSION = "relverify-1"

SUPPORTED = "SUPPORTED"
NOT_SUPPORTED = "NOT_SUPPORTED"
UNCLEAR = "UNCLEAR"

# ── ABSTENTION SPLIT ─────────────────────────────────────────────────────────────
# Why these are two values and not one. Until today `parse_verification` returned UNCLEAR for
# BOTH "the model deliberately answered UNCLEAR" and "the response carried no readable verdict".
# The cache stored only that one value, so when abstention spiked from 0.185% to 100% across a
# 50,764-answer window there was no way to tell an instrument outage from the model exercising the
# third option the prompt offers it. Two wrong causes were published from that ambiguity
# ("transport outage", "no parseable verdict") before raw text was captured and showed the model
# was simply answering the 7-character string "UNCLEAR".
#
# Same conflation family as charging grounding failures as relation failures (the 88.2% defect) and
# as reading an equal-allocation sample mean as a graph-wide rate. A label that spans two states
# cannot answer a question about either.
#
# Both still fail open — the recall guarantee is unchanged, and `decide()` treats them identically.
# What differs is retry policy, the abstention guard, reporting, and what a future reader can tell
# from the cache.
MODEL_ABSTAINED = "MODEL_ABSTAINED"   # the model answered UNCLEAR — a decided, sanctioned answer
UNREADABLE = "UNREADABLE"             # empty, or no verdict token present — an instrument event
ABSTENTIONS = frozenset({UNCLEAR, MODEL_ABSTAINED, UNREADABLE})

# The system prompt is the one that produced the 21.5% measurement, kept VERBATIM. It is not the
# best prompt I could write; it is the prompt whose discriminative power was demonstrated by a
# falsification control (30 direction-flipped decoys rejected 30/30, 20 entity-swap decoys 20/20,
# against 78.5% on live rows, non-overlapping CIs). Rewording it would discard that evidence.
VERIFICATION_SYSTEM = (
    "You are a careful fact-checker for biomedical relation extraction. You are given one sentence "
    "from a paper and a CLAIM about it. Decide whether the sentence supports the claim AS STATED, "
    "including direction."
)

# over from `spine_relation._ENTAILMENT_DISCRIMINATORS`. They are re-voiced for a three-way answer
# (that prompt is binary ENTAILED/NOT_ENTAILED and refutation-framed "when in doubt, NOT_ENTAILED",
# which is the opposite posture to this gate's fail-open rule). A re-voicing IS a prompt change:
# `verify_relations_posthoc.py calibrate` exists to measure it against the 200 already-judged items
# rather than assume it transfers.
VERIFICATION_RULES = (
    " Judge ONLY against the sentence. Do NOT use outside biomedical knowledge to fill a gap: if the "
    "claim is true in the world but the sentence does not state it, answer NO. "
    "A relation expressed through standard passive or nominalized phrasing IS stated "
    "('production of X', 'X-producing', 'X-derived', 'LPS from H. pylori', 'the receptor of X', "
    "'in an X-dependent manner') — answer YES for those, do not be pedantic about voice. "
    "Otherwise answer NO if ANY of these fails: "
    "(1) SUBJECT/AGENT — the named subject must be the entity that performs the relation; NO if a "
    "different entity (the host, another organism, a cross-feeding partner) performs it, or the "
    "subject is only acted upon. "
    "(2) SUBSTRATE vs PRODUCT — NO if the molecule is something the subject is grown on, cultured "
    "on, fed, hydrolyses, degrades or oxidises, rather than something it makes. "
    "(3) DIRECTION — NO if the sentence states the reverse relation, or 'X is mediated by Y' when "
    "the claim is 'X acts on Y'. "
    "(4) NAMED TARGET — for binding/activation, NO unless THIS exact target is the one named; watch "
    "'A and B... X and Y, respectively' list mappings. "
    "(5) NO INDIRECT CHAIN — NO if the subject acts only via an intermediate. "
    "(6) NEGATION — NO if the sentence negates or denies the relation. "
    "Answer UNCLEAR only when you genuinely cannot decide: the sentence is truncated or malformed, "
    "an entity name is ambiguous here, or the claim sits exactly on the line. "
    "Answer with one word: YES, NO, or UNCLEAR."
)


def build_verification_prompt(claim: str, sentence: str) -> tuple[str, str]:
    """The (system, user) pair put to the model. Deterministic in (claim, sentence)."""
    user = (
        f"Sentence: {sentence}\n\n"
        f"Claim: {claim}.\n\n"
        "Does the sentence support this claim as stated, including direction? YES/NO/UNCLEAR."
        + VERIFICATION_RULES
    )
    return VERIFICATION_SYSTEM, user


def prompt_sha() -> str:
    """SHA-256 of the exact prompt scaffold. Stamped on every row so a verdict can never be
    attributed to a prompt it was not produced by (a recorded framing error)."""
    body = VERIFICATION_SYSTEM + "\x00" + VERIFICATION_RULES
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _as_node_class(v) -> Optional[NodeClass]:
    if isinstance(v, NodeClass):
        return v
    try:
        return NodeClass(v)
    except Exception:
        return None


def _as_edge_type(v) -> Optional[EdgeType]:
    if isinstance(v, EdgeType):
        return v
    try:
        return EdgeType(v)
    except Exception:
        return None


def claim_for_row(row: dict) -> Optional[str]:
    """The claim string for one emitted edge row, built by the PIPELINE'S OWN phrasing functions.

    Returns None when the row cannot be phrased (unknown class pair or an edge type absent from that
    pair's menu) — the caller must treat that as KEEP-unverifiable, never as a drop. Falling back to
    a hand-rolled string here is exactly the re-derivation this module refuses to do."""
    src_class = _as_node_class(row.get("src_class") or row.get("src_label"))
    dst_class = _as_node_class(row.get("dst_class") or row.get("dst_label"))
    edge_type = _as_edge_type(row.get("edge_type"))
    src_name = row.get("src") or row.get("src_name")
    dst_name = row.get("dst") or row.get("dst_name")
    sentence = row.get("sentence") or ""
    if not (src_class and dst_class and edge_type and src_name and dst_name):
        return None
    pair = CandidatePair(
        pmid=str(row.get("pmid") or ""), sentence=sentence,
        src_class=src_class, src_name=src_name,
        dst_class=dst_class, dst_name=dst_name,
        src_grounding=row.get("src_grounding"), dst_grounding=row.get("dst_grounding"),
    )
    try:
        return _entailment_claim_text(pair, _entailment_claim_type(edge_type))
    except (KeyError, StopIteration):
        # class pair not in PAIR_CONFIG, or this edge type is not on that pair's menu.
        return None


def question_key(claim: str, sentence: str) -> str:
    """Cache key. The question is deterministic in (claim, sentence), so two rows asking the same
    question are one paid call. Measured dedup is reported by the driver — do not assume it is 1.0."""
    return hashlib.sha1(f"{claim}\x00{sentence}".encode("utf-8")).hexdigest()


def parse_verification(text: str) -> str:
    """FAIL-OPEN parse. Only a clear NO is NOT_SUPPORTED; everything else that is not a clear YES is
    UNCLEAR, which the decision rule keeps.

    Deliberately the mirror image of ``spine_relation.parse_entailment``, which fails CLOSED
    (unreadable -> reject). That posture is right for a precision gate chosen on a measurement; it is
    wrong here, where an unreadable reply is a transport artifact and dropping on it would silently
    delete real edges — the permanent, invisible error."""
    t = (text or "").strip().lower()
    if not t:
        return UNREADABLE          # empty reply — instrument event, never an answer
    # strip a reasoning model's think block if one leaked through
    if "</think>" in t:
        t = t.rsplit("</think>", 1)[1].strip()
    if not t:
        return UNREADABLE          # reasoning block with nothing after it — also an instrument event

    # READ THE **LAST** Verdict token, not the first. gpt-oss-120b reasons out loud before
    # answering ("We need to see if sentence supports claim: ... NO"), so a first-token parse reads
    # the preamble and returns UNCLEAR for every single call. Combined with this gate's fail-open
    # posture that produced a 0/200 calibration — a total instrument outage that reported as the
    # gate supporting everything. Measured 2026-07-31; see `verify_relations_posthoc.py --tokens`.
    tokens = re.findall(r"\b(yes|no|unclear|supported|not_supported|not supported)\b", t)
    if not tokens:
        # No verdict token anywhere in a non-empty reply — an INSTRUMENT event, not an answer.
        return UNREADABLE
    last = tokens[-1]
    if last in {"no", "not_supported", "not supported"}:
        return NOT_SUPPORTED
    if last in {"yes", "supported"}:
        return SUPPORTED
    # last == "unclear": the model USED the third option the prompt offers it. A decided answer.
    return MODEL_ABSTAINED


def decide(votes: list[str]) -> str:
    """Drop ONLY on a unanimous, explicit NO. One YES or one UNCLEAR keeps the edge.

    With a single sample this is 'drop iff that sample says NO'. With three it is the same
    unanimity rule the shipped `verify_entailment` uses, in the recall-protective direction."""
    if not votes:
        return UNCLEAR
    if all(v == NOT_SUPPORTED for v in votes):
        return NOT_SUPPORTED
    if all(v == SUPPORTED for v in votes):
        return SUPPORTED
    return UNCLEAR


def verification_block(*, verdict: str, claim: str, votes: list[str], model_id: str) -> dict:
    """The per-edge audit record. This is the thing no other gate in the pipeline emits."""
    return {
        "gate_version": GATE_VERSION,
        "verdict": verdict,
        "claim": claim,                      # exactly what was put to the model, not reconstructed
        "model_id": model_id,                # resolved id, never an alias (frame #22)
        "prompt_sha": prompt_sha(),
        "samples": len(votes),
        # Abstentions are reported SPLIT. `UNCLEAR` is retained as the total so existing readers
        # keep working, but MODEL_ABSTAINED (the model used its third option) and UNREADABLE (no
        # verdict in the reply) are separately recoverable — the distinction two wrong root-cause
        # claims were published for want of, 2026-08-01.
        "votes": {"SUPPORTED": votes.count(SUPPORTED),
                  "NOT_SUPPORTED": votes.count(NOT_SUPPORTED),
                  "MODEL_ABSTAINED": votes.count(MODEL_ABSTAINED),
                  "UNREADABLE": votes.count(UNREADABLE),
                  "UNCLEAR": sum(1 for v in votes if v in ABSTENTIONS)},
        "kept": verdict != NOT_SUPPORTED,
    }


__all__ = [
    "GATE_VERSION", "SUPPORTED", "NOT_SUPPORTED", "UNCLEAR",
    "MODEL_ABSTAINED", "UNREADABLE", "ABSTENTIONS",
    "VERIFICATION_SYSTEM", "VERIFICATION_RULES",
    "build_verification_prompt", "prompt_sha", "claim_for_row", "question_key",
    "parse_verification", "decide", "verification_block", "_CLAIM_PHRASING",
]

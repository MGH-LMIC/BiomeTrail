"""Stage-A contextual grounding validator — the precision pre-filter that sits at the END of
Stage-A, BEFORE the (expensive) Stage-B relation-extraction pipeline.

WHY (measured): a double-blind audit found ~43% of gate-passing (surface->CURIE) groundings are
into (a) surface-quality garbage a dictionary cannot avoid ("action"->a chemical) and (b) context
homographs no surface rule can fix ("TMA"=trimethylamine vs thrombotic microangiopathy). BOTH need
the sentence context. A cents-scale Gemini probe
flipped 20/20 mis-groundings at 0/20 real-entity loss -> this module productionises that check.

SCOPE: validates whether a SURFACE denotes its grounded ENTITY in context. It does NOT judge the
src->dst relation (Stage-B owns that) — so a correctly-grounded entity in a spurious relation is KEPT.

ARCHITECTURE (mirrors src.model_backends.BaseRelationBackend / build_backend):
  * BaseValidatorBackend        — abstract; validate(units) -> {key: bool}.
  * GeminiPreFilterBackend      — WIRED: reuses src.spine_relation.OllamaSpineBackend (OpenAI-compat
                                  Gemini endpoint + CostMeter + reasoning_effort). Phase-1 backend.
  * LocalGPUEncoderBackend      — STUB: the Phase-2 local path (SapBERT / KRISSBERT / BioLinkBERT on
                                  the lab TITAN X nodes). Interface fixed; model choice pending the
  * GroundingValidator          — triage + orchestrate + emit a cleaned pairs jsonl.

(a standalone pre-RE stage vs folding validation into the Stage-B call). This module is the seam.
"""
from __future__ import annotations
import csv
import hashlib
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from src.config import CANONICAL_MIRROR  # single-source version control (src/config.py)
from src.hyperparams_config import HP
from typing import Callable, Iterable, Optional, Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from src.cost_meter import CostMeter

_DUMPS = Path(__file__).resolve().parents[1] / "artifacts/grounding/dumps"

# Validation unit + the canonical prompt (shared with scripts/grounding_validator_probe.py).
@dataclass(frozen=True)
class GroundingUnit:
    """One (surface, CURIE, class, sentence) grounding to validate. Keyed for dedup so identical
    groundings across many pairs cost ONE backend call."""
    surface: str
    curie: str
    node_class: str
    sentence: str
    curie_label: str = ""
    #: Optional dependency-parse context ("the span is a compound modifier of 'therapy'").
    #: Default "" keeps the prompt byte-identical to the pre-2026-08-06 path.
    #: NOT part of `key`: the parse is a deterministic function of (surface, sentence), so two
    #: units with the same key always carry the same syntax and dedup is unaffected.
    syntax: str = ""

    @property
    def key(self) -> tuple:
        return (self.surface.strip().lower(), self.curie, self.sentence.strip())


VALIDATOR_SYSTEM = (
    "You are a biomedical entity-grounding VALIDATOR. You are given a text span, the ontology entity "
    "it was auto-linked to (with its human-readable label), and the sentence it came from. Decide ONLY "
    "whether the span, AS USED IN THIS SENTENCE, actually denotes that specific entity. Say NO if the "
    "span is a generic English word, a fragment of a larger term, a different-sense homograph/"
    "abbreviation, or the wrong entity CLASS (e.g. an anatomy/symptom/protein string linked to a "
    "small-molecule metabolite). Say YES if the span really is a mention of that entity here — EVEN IF "
    "the sentence states no relationship (relationships are judged elsewhere; you judge the grounding "
    "ONLY). RECALL-PROTECTIVE POLICY (important): only answer NO when you are CONFIDENT the grounding is "
    "wrong; when the label matches the surface, or you are UNSURE, answer YES (keep it) — a downstream "
    "stage will catch residual errors, but a wrongly-dropped real entity is lost forever. Answer exactly "
    "one word: YES or NO."
)


# A last-gate prompt tuned for a SMALLER LOCAL model (qwen2.5:7b). Empirically the 7b
# under the shared VALIDATOR_SYSTEM crashed recall (R0.833/leak0.190): it refused lexically-different
# SYNONYMS of the same entity (endotoxin->'LPS with O-antigen', wound->'injury') and drifted into
# presence/relation judgment (atp inside 'ATPases'). This variant (a) frames it explicitly as the FINAL
# check on a small residual the deterministic gate already cleaned, (b) makes SYNONYM / broader-narrower
# acceptance explicit with worked examples, (c) forbids relation/role/POS judgment, (d) hard-anchors the
# genuine homograph DROPs (CNS->hydrocarbon, ORF->skin-disease) so it stays precise. Isolated to the
# local path so the validated Gemini production eval is untouched.
VALIDATOR_SYSTEM_LOCAL = (
    "You are the FINAL check in a biomedical entity-grounding pipeline. A fast deterministic gate has "
    "ALREADY removed the obvious class errors, so you see only a small ambiguous residual. You are given "
    "a text span, the ontology entity it was auto-linked to (with a human-readable label), and the "
    "sentence it came from. Your ONLY job is to catch a span that clearly refers to a DIFFERENT thing "
    "than the linked entity: a wrong-sense acronym (e.g. 'CNS' meaning central nervous system linked to "
    "a hydrocarbon; 'ORF' meaning open reading frame linked to a skin disease), a generic English word "
    "grabbed as a chemical, or a fragment of a larger term.\n"
    "CRITICAL — ACCEPT SYNONYMS. The label is often a more technical, more specific, or differently-"
    "worded name for exactly the thing the span means. If the span is a common name, abbreviation, "
    "synonym, or a broader/narrower term for the SAME underlying entity, that is a MATCH -> YES. All of "
    "these are YES: 'glucose'<->'D-glucopyranose', 'endotoxin'<->'lipopolysaccharide (LPS)', "
    "'wound'<->'injury', 'vitamin B5'<->'pantothenate', 'ATP'<->'adenosine triphosphate', "
    "'influenza'<->'influenza (the disease/infection)'.\n"
    "Judge ONLY identity of reference. Do NOT judge whether the entity takes part in any relationship, "
    "whether the sentence states a finding, the span's grammatical role or part of speech, or whether "
    "the entity is the main topic. A correctly-named entity mentioned only in passing is still YES.\n"
    "RECALL-PROTECTIVE: answer NO only when you are CONFIDENT the span denotes a different entity or is "
    "not a real entity mention here. When the label plausibly names the same thing as the span, or you "
    "are unsure, answer YES — a later stage catches residual errors, but a wrongly-dropped real entity "
    "is lost forever. Answer exactly one word: YES or NO."
)


def validator_prompt_sha(system_prompt: str = "") -> str:
    """SHA-256 prefix of the exact prompt scaffold this validator sends.

    An abstention rate is a property of (prompt, model), not of the pipeline. Stamping the prompt
    lets the bake refuse a baseline measured on a different one instead of silently carrying it
    forward — the same reason `relation_verification.prompt_sha` exists, and the counterpart to
    a recorded framing error (an instrument named by an alias is not a pinned instrument)."""
    body = (system_prompt or VALIDATOR_SYSTEM) + "\x00" + build_validator_user(
        GroundingUnit(surface="<S>", curie="<C>", node_class="<K>", sentence="<T>",
                      curie_label="<L>"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def build_validator_user(u: GroundingUnit) -> str:
    label = f' = "{u.curie_label}"' if u.curie_label else ""
    # Parse context, when supplied, is rendered as a NEUTRAL FACT and never as an instruction.
    # A line like "this span is a modifier, so answer NO" would encode the author's own rule through
    # the prompt — and a dependency-parse rule was already Measured and REFUTED as a gate
    # (fires on 28/42 expert-CORRECT bindings; an internal audit artifact).
    # The whole point of handing the parse to the model is that the model weighs it semantically;
    # telling it what to conclude would just reproduce the refuted gate at higher cost.
    syn = f'Syntax: {u.syntax}\n' if u.syntax else ""
    return (f'Span: "{u.surface}"\n'
            f'Auto-linked entity: {u.curie}{label}  (class: {u.node_class})\n'
            f'Sentence: "{u.sentence}"\n'
            f'{syn}\n'
            f'Does "{u.surface}", as used in this sentence, actually denote {u.curie}{label}? Answer YES or NO.')


# RAG — registered-ontology-name retrieval (productionised 2026-07-07 from a throwaway benchmark; now
# driven by `benchmark_grounding_validator.py --use-rag`). Injecting a CURIE's registered names lets a
# small LOCAL model check NAME-MEMBERSHIP + sentence-sense instead of relying on internal biomedical
# knowledge, closing the synonym-bridging gap (endotoxin<->LPS). Measured on blind_121 (qwen2.5:7b):
# RAG-balanced P0.795 / R1.000 / leak0 vs no-RAG P0.857 / R0.909 — RAG trades precision for perfect
# recall (never drops a real entity; the registered-name-wrong-sense residual is Stage-B RE's job).
# Opt-in via use_rag=True; default OFF so the Gemini path is byte-identical.
_SYN_CACHE: dict[str, list] = {}
_CHEBI_NAMES: Optional[dict] = None
_OBO_SYN: dict[str, dict] = {}
_HTMLTAG = re.compile(r"<[^>]+>")


def _load_chebi_names() -> dict:
    idx: dict[int, list] = {}
    p = _DUMPS / "chebi_names.tsv"
    if not p.exists():
        return idx
    with open(p) as f:
        r = csv.reader(f, delimiter="\t"); next(r, None)
        for row in r:
            try:
                cid = int(row[1])
            except (ValueError, IndexError):
                continue
            if len(row) > 2 and row[2]:
                idx.setdefault(cid, []).append(_HTMLTAG.sub("", row[2]).strip())
    return idx


def _load_obo_syn(ns: str) -> dict:
    idx: dict[str, list] = {}
    fn = {"MONDO": "mondo.obo", "HP": "hp.obo", "DOID": "doid.obo", "GO": "go-basic.obo"}.get(ns)
    p = _DUMPS / fn if fn else None
    if not p or not p.exists():
        return idx
    cur = None
    with open(p, encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if line.startswith("id: "):
                cur = line[4:]
            elif line.startswith("[Term]"):
                cur = None
            elif cur and cur.startswith(ns + ":"):
                if line.startswith("name: "):
                    idx.setdefault(cur, []).insert(0, line[6:])
                elif line.startswith("synonym: "):
                    m = re.search(r'"([^"]+)"', line)
                    if m:
                        idx.setdefault(cur, []).append(m.group(1))
    return idx


def curie_synonyms(curie: str, k: int = HP.Grounding.VALIDATOR_SYNONYM_K) -> list:
    """Registered ontology names for a CURIE from the local dumps (chebi_names.tsv / *.obo synonyms).
    Lazy + cached; returns [] when dumps are absent (RAG then degrades to the plain prompt). Deduped
    case-insensitively, primary name first, capped at k."""
    global _CHEBI_NAMES
    if not curie:
        return []
    if curie in _SYN_CACHE:
        return _SYN_CACHE[curie]
    ns = curie.split(":")[0]
    lst: list = []
    if ns == "CHEBI":
        if _CHEBI_NAMES is None:
            _CHEBI_NAMES = _load_chebi_names()
        try:
            lst = _CHEBI_NAMES.get(int(curie.split(":")[1]), [])
        except (ValueError, IndexError):
            lst = []
    elif ns in ("MONDO", "HP", "DOID", "GO"):
        if ns not in _OBO_SYN:
            _OBO_SYN[ns] = _load_obo_syn(ns)
        lst = _OBO_SYN[ns].get(curie, [])
    out: list = []
    for x in lst:
        x = (x or "").strip()
        if x and x.lower() not in {s.lower() for s in out}:
            out.append(x)
    out = out[:k]
    _SYN_CACHE[curie] = out
    return out


def build_rag_validator_user(u: GroundingUnit, synonyms: Optional[Callable[[str], list]] = None) -> str:
    """RAG-augmented user prompt: injects the CURIE's registered ontology names, then asks a
    SENSE-aware YES/NO (a shared abbreviation used in a different sense is still NO — this is the
    'balanced' framing that beat the naive 'name-match=YES' one). ``synonyms`` is injectable for
    hermetic tests; defaults to curie_synonyms."""
    get = synonyms or curie_synonyms
    ss = get(u.curie)
    reg = "; ".join(ss) if ss else "(none on file)"
    label = f' = "{u.curie_label}"' if u.curie_label else ""
    return (f'Span: "{u.surface}"\n'
            f'Auto-linked entity: {u.curie}{label}  (class: {u.node_class})\n'
            f'Registered ontology names for {u.curie}: {reg}\n'
            f'Sentence: "{u.sentence}"\n\n'
            f'The registered names tell you what {u.curie} actually is. Answer YES only if "{u.surface}", '
            f'AS USED IN THIS SENTENCE, refers to that same entity. Answer NO if the sentence uses '
            f'"{u.surface}" in a DIFFERENT sense than {u.curie} — even if "{u.surface}" also happens to be '
            f'one of the registered names (abbreviations are often shared across unrelated entities). Also '
            f'answer NO if "{u.surface}" is clearly none of the registered names and denotes something '
            f'else. Answer YES or NO.')


# ABSTENTION SPLIT — ported from src/relation_verification.py, because the defect it
# closed there is present here VERBATIM and this validator is the one about to be baked at scale.
#
# Why this is two values and not one. `parse_yes_no` returned `None` for BOTH "the model produced
# a reply that declines to answer" and "the reply carried no readable verdict". Under the 2-vote rule
# an all-None unit resolves to KEEP, and `run_astar_bake.phase_validate` caches `bool(verdict)` — so
# a degraded window is written into an APPEND-ONLY resume cache as ordinary KEEPs and is afterwards
# indistinguishable from real ones. That is exactly the shape that made the relation gate's
# 50,764-answer window unrecoverable: same collapse, same fail-open, same cache-is-the-resume-source.
#
# The transport arm is ALREADY split out (`ValidatorTransportError`, 2026-07-28). What was missing is
# the third state INSIDE "judged": the call landed, the model replied, and the reply is not a verdict.
#
# The split changes no verdict polarity except in one narrow, measured direction, and that
# exception is stated rather than hidden. `_ABSTAIN_MARKERS` is consulted ONLY after the yes/no
# regex has failed, so any reply carrying a verdict token is classified exactly as before. What
# moves is a reply with NO verdict token that begins with 'y'/'n' and reads as a refusal — measured
# on synthetic input 2026-08-01: "Not enough information" is today returned as False = DROP by the
# `startswith("n")` fallback. A refusal laundered into a DROP is the permanent-and-invisible error
# this project's whole filtering posture is built to avoid, so it becomes an
# abstention, which fails open to KEEP.
V_YES = "YES"
V_NO = "NO"
V_MODEL_ABSTAINED = "MODEL_ABSTAINED"   # the model replied and declined to give a verdict
V_UNREADABLE = "UNREADABLE"             # empty, or a reply with neither verdict nor refusal — an
                                        # instrument event, not an answer
VALIDATOR_ABSTENTIONS = frozenset({V_MODEL_ABSTAINED, V_UNREADABLE})

# Unlike the relation gate, this prompt offers no third option. `VALIDATOR_SYSTEM` ends "Answer
# exactly one word: YES or NO" — there is no sanctioned UNCLEAR. So a MODEL_ABSTAINED here is the
# model going OFF-MENU, which is a different event from the relation gate's UNCLEAR (a sanctioned
# answer) and must not be read against that gate's 0.185% baseline. Re-derive on this prompt.
_ABSTAIN_MARKERS = re.compile(
    r"\b(unclear|uncertain|unsure|ambiguous|indeterminate"
    r"|cannot (?:determine|tell|decide|say|answer)"
    r"|can't (?:determine|tell|decide|say|answer)"
    r"|unable to (?:determine|tell|decide|say|answer)"
    r"|not (?:enough|sufficient) (?:information|context|evidence)"
    r"|insufficient (?:information|context|evidence))\b")

_VERDICT_TOKEN = re.compile(r"\b(yes|no)\b")

# Bounded so a long healthy run cannot grow it; an abort only ever needs a handful of examples.
_ABSTENTION_SAMPLE_CAP = 25


def classify_yes_no(text: str, *, last_token: bool = False) -> str:
    """Classify one validator reply into V_YES / V_NO / V_MODEL_ABSTAINED / V_UNREADABLE.

    ``last_token=False`` (the default) reproduces the shipped `parse_yes_no` reading BYTE-FOR-BYTE
    on every input that carries a verdict token, so turning the split on changes no cached verdict.

    ``last_token=True`` reads the LAST verdict token and strips a leaked ``</think>`` block first —
    the correction `relation_verification.parse_verification` already carries for this same model,
    where a first-token parse read gpt-oss-120b's out-loud reasoning instead of its answer.
     It is not the default and must not be made one on this reasoning. Measured on synthetic input
    only: first-token returns DROP for 'We need to decide. no, wait — it does denote
    trimethylamine. YES' and for '<think>hmm no clue</think> YES'. Whether live replies at
    max_new_tokens=256 actually take that shape is UNMEASURED, and flipping a parse rule on a
    plausible mechanism is how a bundled change becomes unattributable.
    `scripts/measure_validator_abstention.py` reports the two readings' disagreement on captured raw
    text; the flag flips on that number, not on this docstring."""
    t = (text or "").strip().lower()
    if not t:
        return V_UNREADABLE
    if last_token and "</think>" in t:
        t = t.rsplit("</think>", 1)[1].strip()
        if not t:
            return V_UNREADABLE
    toks = _VERDICT_TOKEN.findall(t)
    if toks:
        tok = toks[-1] if last_token else toks[0]
        return V_YES if tok == "yes" else V_NO
    # No verdict token anywhere. An explicit refusal is an ANSWER-SHAPED non-answer; anything else
    # is an instrument event. Both fail open, but they have different fixes and different owners.
    if _ABSTAIN_MARKERS.search(t):
        return V_MODEL_ABSTAINED
    if t.startswith("y"):
        return V_YES
    if t.startswith("n"):
        return V_NO
    return V_UNREADABLE


def verdict_to_keep(verdict: str) -> Optional[bool]:
    """The Optional[bool] every existing caller reads. Both abstentions -> None -> KEEP."""
    if verdict == V_YES:
        return True
    if verdict == V_NO:
        return False
    return None


def parse_yes_no(text: str) -> Optional[bool]:
    """True=valid(keep), False=invalid(drop), None=abstention (caller decides fail-open/closed).

    Retained as the public contract — several callers and tests read it. It is now a projection of
    `classify_yes_no`, which is where the MODEL_ABSTAINED / UNREADABLE distinction lives. A caller
    degraded window — must call `classify_yes_no`; this function cannot tell them, by design."""
    return verdict_to_keep(classify_yes_no(text))


# ABORT-THRESHOLD DERIVATION. Lives in src/, not in the measurement script, because the BAKE DRIVER
# re-derives at its ACTUAL chunk size on every invocation — a measurement one-off must be deletable
# without touching a production path.
#
# Why it is re-derived per run rather than read from the baseline. An abstention THRESHOLD is not
# a property of the backend, it is a property of (backend rate, chunk size). The baseline artifact
# is measured once and stores a threshold computed for the DEFAULT chunk (350 units x 2 votes = 700
# calls). Applying that same 3.5% to a smaller chunk is silently wrong, and the arithmetic is not
# subtle — at the measured 1.1161% baseline, holding 3.5% fixed:
#
#     chunk x votes    calls    P(false abort per chunk)    expected false aborts / full run
#        350 x 2         700           6.3e-07                        0.001
#        100 x 2         200           2.0e-03                       15.7
#         50 x 1          50           1.1e-01                    1,682
#
# A `--chunk 50` run would abort on ordinary noise essentially every chunk and could never complete
# — which is precisely the failure the relation gate's first guard had, arriving through a different
# door. So the driver derives from the Measured RATE at the REAL chunk size, and the stored
# threshold is only a default for readers.
# The criteria are asymmetric on purpose, and the asymmetry runs the OTHER WAY from a normal
# hypothesis test. A false abort costs one clean restart — the chunk is refused, nothing is written,
# So false-abort is a loose CONSTRAINT and detection power is the OBJECTIVE, not the reverse.
# 1e-4 per chunk is ~1.6 expected false aborts across an entire 782,525-unit run at the smallest
# chunk size anyone would use, and ~0.22 at the default. That is cheap; blindness is not.
ABSTAIN_FALSE_ABORT_MAX = 1e-4
ABSTAIN_DETECT_POWER = 0.90      # target power against...
ABSTAIN_DEGRADED_RATE = 0.05     # ...5% non-answers = the gate is materially compromised
# The floor below which the guard is not worth calling a guard. Small chunks CANNOT resolve a 5%
# rate against a ~1% baseline — that is binomial resolution, not a tuning failure — but they can
# still catch a gross outage, and a guard with reduced sensitivity beats no guard at all PROVIDED
# it says so out loud instead of implying the sensitivity it lacks (a recorded framing error).
ABSTAIN_GROSS_RATE = 0.10
ABSTAIN_GROSS_POWER = 0.75
ABSTAIN_FLOOR = 0.03             # never tighter than the relation gate's, whatever arithmetic says
ABSTAIN_CEILING = 0.20           # above this the run is worthless anyway; a higher gate is theatre


def binom_tail_ge(k: int, n: int, p: float) -> float:
    """P(X >= k) for X~Bin(n,p). Exact sum in log space — the tail probabilities here run to 1e-100
    and a normal approximation is meaningless at that end."""
    import math
    if n <= 0:
        return 0.0
    if p <= 0:
        return 0.0 if k > 0 else 1.0
    if k <= 0:
        return 1.0
    tail = 0.0
    logp, log1mp = math.log(p), math.log1p(-p)
    for i in range(k, n + 1):
        lg = (math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
              + i * logp + (n - i) * log1mp)
        tail += math.exp(lg)
    return min(1.0, tail)


def derive_abort_threshold(baseline_rate: float, *, chunk_calls: int) -> dict:
    """Smallest threshold with P(false abort) <= MAX and power >= POWER, at THIS chunk size.

    A POWER rule, not a multiple of the baseline. The multiple-of-baseline rule this replaced
    (`10 x Wilson-upper`) returned 17.18% on the measured 1.1161% baseline — false-abort 3e-101 and
    **zero** power against a 10% abstention rate. Its flaw is structural: scaling by the baseline
    makes the guard BLINDER the noisier the instrument is, which is backwards.

    Picks the SMALLEST threshold whose false-abort probability clears the constraint, then REPORTS
    the power that choice actually buys rather than assuming it. `sensitivity` is:

      "full"     — power >= DETECT_POWER against a 5% degradation. The intended regime.
      "reduced"  — misses 5% but catches a 10% outage with >= GROSS_POWER. Usable, and the caller
                   MUST say so; a guard that implies sensitivity it lacks is worse than an absent
                   one because it is trusted.
      "useless"  — cannot even catch a gross outage. The caller must refuse: at this chunk size the
                   guard is decoration, and that is a finding about the chunk size, not a number to
                   round.

    Returns `abort_rate=None` only when no threshold in [floor, ceiling] clears the false-abort
    constraint at all."""
    grid = [i / 1000 for i in range(int(ABSTAIN_FLOOR * 1000), int(ABSTAIN_CEILING * 1000) + 1)]
    import math as _math
    table, chosen = [], None
    for t in grid:
        k = _math.ceil(t * chunk_calls)
        fa = binom_tail_ge(k, chunk_calls, max(baseline_rate, 1e-9))
        row = {"threshold": t, "false_abort_p": fa,
               "power_at_degraded": binom_tail_ge(k, chunk_calls, ABSTAIN_DEGRADED_RATE),
               "power_at_gross": binom_tail_ge(k, chunk_calls, ABSTAIN_GROSS_RATE)}
        if t in (0.03, 0.04, 0.05, 0.06, 0.08, 0.10, 0.15, 0.20):
            table.append(row)
        if chosen is None and fa <= ABSTAIN_FALSE_ABORT_MAX:
            chosen = row
    if chosen is None:
        sensitivity = "useless"
    elif chosen["power_at_degraded"] >= ABSTAIN_DETECT_POWER:
        sensitivity = "full"
    elif chosen["power_at_gross"] >= ABSTAIN_GROSS_POWER:
        sensitivity = "reduced"
    else:
        sensitivity = "useless"
    return {
        "abort_rate": round(chosen["threshold"], 4) if chosen else None,
        "sensitivity": sensitivity,
        "criteria": {"false_abort_max_per_chunk": ABSTAIN_FALSE_ABORT_MAX,
                     "detect_power": ABSTAIN_DETECT_POWER,
                     "degraded_rate": ABSTAIN_DEGRADED_RATE,
                     "gross_rate": ABSTAIN_GROSS_RATE, "gross_power": ABSTAIN_GROSS_POWER,
                     "floor": ABSTAIN_FLOOR, "ceiling": ABSTAIN_CEILING,
                     "chunk_calls": chunk_calls},
        "chosen": chosen,
        "power_table": table,
        "UNSATISFIABLE": sensitivity == "useless",
    }


def abstention_shape(raw: str) -> str:
    """Coarse shape of a non-verdict reply, for the abort dump.

     This is the diagnostic the validator did not have. `_one_raw` discarded the raw text and kept
    only the parsed verdict, so an empty reply, a reasoning block with no answer, a refusal and a
    malformed body — four causes with four different fixes — were one cached `True`."""
    t = raw if isinstance(raw, str) else repr(raw)
    if t == "":
        return "EMPTY_STRING"
    if not t.strip():
        return "WHITESPACE_ONLY"
    if "</think>" in t.lower():
        return "THINK_BLOCK_NO_ANSWER"
    if _ABSTAIN_MARKERS.search(t.lower()):
        return "EXPLICIT_REFUSAL"
    return "NONEMPTY_NO_VERDICT"


# Backends
@dataclass(frozen=True)
class BatchResult:
    """What `validate_resilient` returns: whole verdicts, the units that have none, and — since
    2026-08-01 — what the LANDED calls actually looked like.

    `verdicts` and `failed` are DISJOINT and together cover the input. A key in `failed` was not
    judged — it is not a KEEP, not a DROP, and must not reach any cache.

    The abstention counters are over CALLS, not units, and they count only calls that LANDED. That
    is the denominator a guard needs: `failed` already carries the didn't-land arm, and mixing the
    two would let a transport outage mask an abstention spike or the reverse. `abstention_samples`
    carries the raw text of a bounded handful so an abort can say WHAT the failure looked like."""
    verdicts: dict
    failed: set
    error: Optional[BaseException] = None
    calls_landed: int = 0
    model_abstained: int = 0
    unreadable: int = 0
    abstention_samples: tuple = ()

    @property
    def n_failed(self) -> int:
        return len(self.failed)

    @property
    def abstained(self) -> int:
        return self.model_abstained + self.unreadable

    @property
    def abstain_rate(self) -> float:
        """Abstaining landed calls / landed calls. 0.0 when nothing landed — a batch with no landed
        call has no abstention rate, and reporting one would be an instrument reading of an empty
        instrument (frame protocol: `clean` and `too sparse to measure` are different findings)."""
        return self.abstained / self.calls_landed if self.calls_landed else 0.0


class ValidatorTransportError(RuntimeError):
    """A validator call NEVER LANDED — this is the absence of a verdict, not a verdict.

    Deliberately NOT a subclass of ValueError / IndexError / KeyError: several call sites catch
    those around `parse_yes_no`, and inheriting from them would re-swallow the failure into the
    fail-open path this type exists to close."""


class BaseValidatorBackend(Protocol):
    backend_name: str

    def validate(self, units: list[GroundingUnit]) -> dict[tuple, bool]:
        """Return {unit.key: is_valid_grounding}. Missing key => treated fail-open by the caller."""
        ...


def _thread_safe_meter():
    """A CostMeter whose record() is lock-guarded so concurrent validate() calls count accurately
    (CostMeter's `+=` accumulation is not atomic under threads)."""
    from src.cost_meter import CostMeter

    class _Locked(CostMeter):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._lock = threading.Lock()

        def record(self, model_id, usage):
            with self._lock:
                super().record(model_id, usage)

    return _Locked()


# --- ACTIVE validator instrument (Gemini RETIRED 2026-07-19) ---------------------------------
# The evidence graph does NOT use Gemini. The validator/verifier runs on the AWS Bedrock gateway
# (`gpt-oss-120b`), reached with BEDROCK_BASE_URL / BEDROCK_API_KEY from .env — the same
# convention as scripts/run_validator_bedrock_eval.py and scripts/run_stage_a_pairs.py.
# MUST be the GATEWAY id (provider-prefixed), not the short name. Measured 2026-07-19: the short
# "gpt-oss-120b" is REJECTED by the Bedrock gateway, every request fails, and `fail_open=True` then
# keeps EVERY grounding — a SILENT NO-OP that reports `endpoints_validated > 0` with `api_calls == 0`
# and passes known wrong-senses (dss->UniProtKB:P51843) straight through. With the prefixed id the
# same probe makes 4 calls and correctly DROPS it. `finalize_with_validation` now hard-fails on the
# triaged-but-zero-calls signature so this can never silently recur.
DEFAULT_VALIDATOR_MODEL = "openai.gpt-oss-120b"  # Bedrock-gateway id (cf. GATEWAY_ID map in run_validator_bedrock_eval.py)


def _default_validator_base_url() -> str:
    """Bedrock gateway URL from the environment. Deliberately NO hard-coded fallback: an unset
    BEDROCK_BASE_URL yields "" (a call fails) rather than silently reaching a vendor endpoint.
    The Gemini default that used to live here was retired 2026-07-19."""
    return os.environ.get("BEDROCK_BASE_URL", "").strip()


@dataclass
class GeminiPreFilterBackend:
    """Phase-1 validator backend. The 'Gemini' in the class name is HISTORICAL — this is a plain
    OpenAI-compat client and its defaults now resolve to the Bedrock gateway (Gemini RETIRED
    2026-07-19; see DEFAULT_VALIDATOR_MODEL above). The name is kept because the test suite and
    several scripts import it by that symbol; prefer ``build_validator_backend`` in new code.

    Reuses the production OpenAI-compat client + CostMeter. Concurrent (``max_workers`` threads)
    with a lock-guarded meter so wall-time is bounded at scale."""
    api_key: str
    model_id: str = DEFAULT_VALIDATOR_MODEL
    api_base_url: str = field(default_factory=_default_validator_base_url)
    # RETIRED 2026-07-19: `reasoning_effort` is a GEMINI-ONLY OpenAI-compat extension. The Bedrock
    # gateway rejects it (HTTP 400 -> fail_open keeps everything = a SILENT no-op), so the default is
    # None now that the default backend is Bedrock. HP.Grounding.VALIDATOR_REASONING_EFFORT ("medium",
    # set 2026-07-04d for Gemini borderline homographs) is retained for callers that pass it explicitly.
    reasoning_effort: Optional[str] = None
    max_workers: int = HP.Grounding.VALIDATOR_MAX_WORKERS
    votes: int = HP.Grounding.VALIDATOR_VOTES                     # 2026-07-04f: drop ONLY on unanimous NO across `votes` calls
    # RETIRED 2026-07-19: was "gemini_prefilter". The label lands in cost/audit output, so a
    # Gemini tag on a Bedrock call was itself a silent-Gemini artifact. Neutral name now;
    # build_validator_backend overrides it with "bedrock_prefilter".
    backend_name: str = "openai_compat_prefilter"
    fail_open: bool = True  # an API/parse failure KEEPS the pair (never silently lose a real entity)
    system_prompt: str = VALIDATOR_SYSTEM  # default = the shared prompt; local_llm_validator overrides
                                           # with VALIDATOR_SYSTEM_LOCAL. Keeps the Gemini path identical.
    max_new_tokens: int = HP.Grounding.VALIDATOR_MAX_NEW_TOKENS   # Gemini keeps 256 (headroom for hidden reasoning). Local reasoning-style
                                # models (qwen 14b) ramble to the cap = ~90s/call on Maxwell; but the
                                # verdict is emitted FIRST ('NO\n\nThe span...'), so local_llm_validator
                                # caps this at 16 -> ~6x faster with identical parse_yes_no output.
    use_rag: bool = False       # OFF = plain build_validator_user (Gemini path byte-identical). ON =
                                # build_rag_validator_user (inject registered ontology names). Opt-in.
    # Sampling — default temperature 0.0 keeps the validated Gemini/qwen2.5 GREEDY path byte-identical.
    # For a local THINKING model (qwen3) set temperature>0 + top_p/top_k per Qwen consensus
    # (0.6/0.95/20) AND raise max_new_tokens so </think> completes and the YES/NO lands in `content`.
    temperature: float = 0.0
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    # ── abstention handling ──────────────────────────────────────────────────────
    # Defaults come from HP so the knobs are visible in one place — the lesson of the silent
    # 3-sample vote (see the HP.Grounding block). `parse_last_token` defaults FALSE: it is a parse
    # CHANGE and ships only on a measured disagreement number, not on the mechanism argument.
    abstention_retries: int = HP.Grounding.VALIDATOR_ABSTENTION_RETRIES
    abstention_retry_backoff_s: float = HP.Grounding.VALIDATOR_ABSTENTION_RETRY_BACKOFF_S
    parse_last_token: bool = False

    def __post_init__(self):
        from src.spine_relation import OllamaSpineBackend
        self._meter = _thread_safe_meter()
        # MULTI-ENDPOINT: api_base_url may be a COMMA-SEPARATED list of replica URLs
        # (e.g. the 4 GPU-pinned Ollama replicas on the TITAN X node). One client per URL, round-robined
        # per call so requests fan across GPUs. A single URL -> a 1-element list -> behaviour unchanged.
        urls = [u.strip() for u in str(self.api_base_url).split(",") if u.strip()] or [self.api_base_url]
        self._bes = [OllamaSpineBackend(
            model_id=self.model_id, api_base_url=u, api_key=self.api_key,
            timeout_seconds=HP.Fetch.OLLAMA_TIMEOUT_SECONDS, max_retries=HP.Fetch.OLLAMA_MAX_RETRIES, meter=self._meter,
            reasoning_effort=self.reasoning_effort,
            top_p=self.top_p, top_k=self.top_k, min_p=self.min_p) for u in urls]
        self._rr = 0
        self._rr_lock = threading.Lock()

    def _one_raw(self, u: GroundingUnit):
        """One call -> True(keep)/False(drop)/None(the model answered, unparseably).

         This function used to return `None` for both arms, and that laundered failure into keep.
        `None` is a KEEP under every vote rule below (recall-protective, and correct for a delivered
        ambiguous answer). Returning it for a call that NEVER LANDED means a would-be DROP is cached
        as "validated" while no model ever saw the unit.

        run manifests): **7,906 of 108,000 calls never landed** across 118 cached chunks — aggregate
        landed-call ratio **0.9268**, worst chunk **0.481** — and every one was cached as a KEEP. The
        driver's call-count guard (`run_astar_bake._validate_checked`) catches this for the bake and
        for nothing else: `GroundingValidator.filter_pairs` reads `verdicts.get(key, True)`, so the
        production pre-RE path fails open the same way.

        So the two arms get two sentinels. Transport failure RAISES; only `parse_yes_no` returning
        None returns None. The caller can no longer confuse "not judged" with "judged, unclear".
        Pinned by `tests/test_grounding_validator_transport.py`, whose other half asserts the RECALL
        FENCE is untouched — an ambiguous answer must still be None and still KEEP, or this fix
        would have bought precision with a recall regression."""
        return verdict_to_keep(self._one_classified(u)[0])

    def _one_classified(self, u: GroundingUnit) -> tuple[str, str]:
        """One judged unit-vote -> (verdict, raw text of the FINAL attempt). Raises on transport.

        RETRY-ON-ABSTENTION, ported from `verify_relations_posthoc.ask`. THE DIVISION
        OF LABOUR, because these are two different jobs and both are needed:
          RETRY prevents STALLING  — a transient bad moment no longer abstains on a good question.
          GUARD  prevents POISONING — if the retry ALSO abstains at scale, that is a real outage and
                                      the driver refuses the chunk rather than caching it.
        With only the guard, ordinary noise trips the threshold and nothing completes; with only the
        retry, a genuine outage is silently cached. The relation gate needed both and so does this.

         Retry fires only on an abstention. A clear YES or NO is never re-asked — re-sampling a
        decided verdict is resampling until we like the answer, which is a different and much worse
        thing than re-asking a non-answer.

         This does change verdicts, and the change is bounded by exactly the quantity §0(d)
        measures: only units that abstained can move, so the abstention rate IS the blast radius. A
        re-asked abstention that comes back NO becomes a DROP where today it is a KEEP. That is the
        recall-costing direction, which is why the retry count is a registered knob and why the
        baseline is a prerequisite for the bake rather than a follow-on."""
        user = build_rag_validator_user(u) if self.use_rag else build_validator_user(u)
        with self._rr_lock:
            be = self._bes[self._rr % len(self._bes)]
            self._rr += 1

        def _call() -> str:
            try:
                return be.sample(system=self.system_prompt, user=user,
                                 temperature=self.temperature, max_new_tokens=self.max_new_tokens)
            except Exception as exc:                   # transport: nothing was judged
                raise ValidatorTransportError(
                    f"validator call did not land ({type(exc).__name__}: {exc}) — "
                    f"NOT a verdict. Surface={u.surface!r} curie={u.curie!r}") from exc

        raw = _call()
        v = classify_yes_no(raw, last_token=self.parse_last_token)
        for _ in range(max(0, self.abstention_retries)):
            if v not in VALIDATOR_ABSTENTIONS:
                break
            if self.abstention_retry_backoff_s:
                time.sleep(self.abstention_retry_backoff_s)
            raw = _call()
            v = classify_yes_no(raw, last_token=self.parse_last_token)
        return v, raw

    def validate_resilient(self, units: list[GroundingUnit]) -> BatchResult:
        """Judge every unit; return the verdicts that are WHOLE plus the keys that are not.

         The unit of atomicity is the unit, not the batch. `validate` raising on the first
        failed call is correct for correctness and terrible for throughput: measured on the live
        bake, a **7.32% call**-failure rate (7,906/108,000) landed on **56.8% of chunks** (67/118),
        because one bad call in 1,000 discards all 500 units. All-or-nothing at batch granularity
        turns a small call-failure rate into a large work-failure rate, and a run that re-sends
        already-judged units under a sustained rate limit can thrash instead of progressing.

        So a unit whose votes ALL landed is returned and may be cached immediately. A unit with even
        one failed vote is returned in `failed` and is cached by NOBODY — the caller leaves it out,
        and `phase_validate` re-derives `todo` from the cache each invocation, so it is retried for
        free with no separate retry queue.

        The non-negotiable property, and the reason a failed unit is EXCLUDED rather than resolved
        on its surviving votes: under the 2-vote rule a `(NO, <failed>)` pair resolves to KEEP, which
        is precisely the laundering this whole change exists to remove. A partial unit is not a
        cheaper verdict, it is not a verdict."""
        if not units:
            return BatchResult({}, set())
        v = max(1, self.votes)
        tasks = [(u, i) for u in units for i in range(v)]   # `votes` independent calls per grounding
        workers = max(1, min(self.max_workers, len(tasks)))
        from collections import defaultdict
        raw = defaultdict(list)
        failed: set = set()
        first_error: Optional[BaseException] = None
        landed = n_model = n_unread = 0
        samples: list = []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [(t[0], ex.submit(self._one_classified, t[0])) for t in tasks]
            # submit(), not map(): map re-raises on iteration and would abandon the results of every
            # call that DID land — the exact work this method exists to keep.
            for unit, fut in futs:
                try:
                    verdict, raw_text = fut.result()
                except ValidatorTransportError as exc:
                    failed.add(unit.key)
                    first_error = first_error or exc
                    continue
                # Count per landed call, in the same pass that records the verdict. Counting from a
                # module-global would be wrong under this ThreadPoolExecutor and would break the
                # moment two batches overlap; the future's own return value cannot race.
                landed += 1
                if verdict == V_MODEL_ABSTAINED:
                    n_model += 1
                elif verdict == V_UNREADABLE:
                    n_unread += 1
                if verdict in VALIDATOR_ABSTENTIONS and len(samples) < _ABSTENTION_SAMPLE_CAP:
                    t = raw_text if isinstance(raw_text, str) else repr(raw_text)
                    samples.append({
                        "verdict": verdict, "shape": abstention_shape(t),
                        "raw_len": len(t), "raw_repr": repr(t[:400]),
                        "surface": unit.surface, "curie": unit.curie,
                        "sentence": unit.sentence[:160],
                    })
                raw[unit.key].append(verdict_to_keep(verdict))
        out: dict[tuple, bool] = {}
        for u in units:
            if u.key in failed:
                continue                      # NOT JUDGED. Never cached, on any vote rule.
            rs = raw[u.key]
            if v >= 2:
                # RECALL-PROTECTIVE 2-vote: drop ONLY if EVERY call is an explicit NO; any YES/None keeps.
                nos = sum(1 for r in rs if r is False)
                out[u.key] = not (nos == len(rs) and nos > 0)
            else:
                r = rs[0] if rs else None
                out[u.key] = self.fail_open if r is None else r
        return BatchResult(out, failed, first_error, calls_landed=landed,
                           model_abstained=n_model, unreadable=n_unread,
                           abstention_samples=tuple(samples))

    def validate(self, units: list[GroundingUnit]) -> dict[tuple, bool]:
        """Judge every unit. RAISES `ValidatorTransportError` if ANY call failed to land.

        Strict by default, and deliberately kept that way: a returned dict is indistinguishable from
        a fully-judged one, and callers like `GroundingValidator.filter_pairs` read
        `verdicts.get(key, True)` — a silently partial batch there is a silent fail-open on the
        production pre-RE path. Callers that can genuinely handle a partial result opt IN by calling
        `validate_resilient` and honouring its `failed` set; the bake driver is the only one today.

        `fail_open` still governs the DELIVERED-but-unparseable case, which is unchanged."""
        r = self.validate_resilient(units)
        if r.failed:
            raise ValidatorTransportError(
                f"{len(r.failed)} of {len(units)} units had a vote that did not land "
                f"(first: {r.error})") from r.error
        return r.verdicts

    def cost_summary(self) -> dict:
        return self._meter.summary()


def local_llm_validator(model_id: str = "qwen2.5:3b",
                        api_base_url: str = "http://127.0.0.1:11434/v1", *,
                        votes: int = 1, max_workers: int = 4, reasoning_effort: Optional[str] = None,
                        system_prompt: str = VALIDATOR_SYSTEM_LOCAL, max_new_tokens: int = 16,
                        use_rag: bool = False, temperature: float = 0.0,
                        top_p: Optional[float] = None, top_k: Optional[int] = None,
                        min_p: Optional[float] = None,
                        **kw):
    # reasoning_effort MUST default None: Ollama's OpenAI-compat /v1 rejects that field with HTTP 400
    # (it is a Gemini-only extension). Sending it silently fails every call -> fail_open keeps
    # everything (P=base-rate). Only pass it for a backend that supports it.
    """A grounding validator backed by a LOCAL Ollama model via its OpenAI-compatible API — $0 and
    cross-vendor-INDEPENDENT of the Gemini extractor (the whole point: replace the paid Gemini
    validator at scale with a local judge that shares no vendor/training lineage with the proposer).

    Reuses GeminiPreFilterBackend verbatim (it is an OpenAI-compat client — the 'Gemini' name is just
    its first use): same VALIDATOR_SYSTEM prompt, votes/fail-open/parse_yes_no. ``api_key`` is a dummy
    string Ollama ignores. Point ``api_base_url`` at the node directly, or at a localhost SSH tunnel."""
    return GeminiPreFilterBackend(api_key="ollama", model_id=model_id, api_base_url=api_base_url,
                                  votes=votes, max_workers=max_workers,
                                  reasoning_effort=reasoning_effort, backend_name="local_llm",
                                  system_prompt=system_prompt, max_new_tokens=max_new_tokens,
                                  use_rag=use_rag, temperature=temperature,
                                  top_p=top_p, top_k=top_k, min_p=min_p, **kw)


def build_validator_backend(*, api_key: str, api_base_url: str, model: str = DEFAULT_VALIDATOR_MODEL,
                            max_workers: int = HP.Grounding.VALIDATOR_MAX_WORKERS,
                            votes: int = HP.Grounding.VALIDATOR_VOTES, **kw) -> "GeminiPreFilterBackend":
    """Build the grounding-validator backend on a BEDROCK model (Gemini retired 2026-07-18). Reuses the
    OpenAI-compat GeminiPreFilterBackend verbatim (same VALIDATOR_SYSTEM prompt / votes / fail-open) but
    points it at the Bedrock gateway with an INJECTABLE model. The validator has NO proposer!=verifier
    constraint — its 'proposer' is the deterministic automaton, not an LLM — so any accessible Bedrock
    model works. `reasoning_effort` defaults None: it is a Gemini-only extension the OpenAI-compat gateway
    rejects (HTTP 400 -> fail_open keeps everything = silent no-op); pass it explicitly only if supported."""
    return GeminiPreFilterBackend(api_key=api_key, model_id=model, api_base_url=api_base_url,
                                  votes=votes, max_workers=max_workers, reasoning_effort=None,
                                  backend_name="bedrock_prefilter", **kw)


@dataclass
class LocalGPUEncoderBackend:
    """Phase-2 backend STUB: a context-aware biomedical entity linker / validator running LOCALLY on
    the lab TITAN X nodes (Maxwell, CC 5.2, 12 GB ×4 ×2 boxes). Intended flow: embed the mention-in-
    context, compare against the grounded CURIE's canonical-name/definition embedding (bi-encoder,
    e.g. SapBERT) or run a contextual linker (KRISSBERT) / cross-encoder re-ranker; KEEP if the
    context-conditioned similarity to the grounded sense beats the best competing sense by a margin.

    Model choice is deliberately not hard-coded — it is the subject of the hardware-model research
    synonym bi-encoder, ~110M), KRISSBERT (contextual self-supervised EL), BioLinkBERT/PubMedBERT.
    Constraint: no bf16 / no FlashAttention-2 / bitsandbytes-4bit unavailable (CC 5.2) => BERT-scale
    encoders only; a 7B SLM is infeasible per-GPU (shard-only, slow)."""
    model_id: str = "cambridgeltl/SapBERT-from-PubMedBERT-fulltext"  # calibrate/benchmark before trusting
    device: str = "cpu"          # "cuda:0" on the TITAN X node; cpu default keeps construction portable
    threshold: float = HP.Grounding.VALIDATOR_ENCODER_THRESHOLD       # keep iff context-conditioned score >= threshold; calibrate on blind_121
    strategy: str = "context_biencoder"  # biencoder | context_biencoder | cross_encoder (benchmark picks)
    backend_name: str = "local_gpu_encoder"
    fail_open: bool = True        # recall-protective: a scorer error KEEPS the entity (never lose a real one)
    scorer: Optional[Callable[[str, str, str], float]] = None  # injectable (surface, sentence, label)->score

    def __post_init__(self):
        # Lazily build the model-backed scorer only when one isn't injected — tests/benchmarks inject a
        # fake scorer, so no torch/model load happens there. The heavy imports live in gpu_encoder_scorer.
        if self.scorer is None:
            from src.gpu_encoder_scorer import build_scorer
            self.scorer = build_scorer(strategy=self.strategy, model_id=self.model_id, device=self.device)

    def validate(self, units: list[GroundingUnit]) -> dict[tuple, bool]:
        """{unit.key: keep}. Keep iff the context-conditioned score >= threshold; fail-open on any scorer
        error (recall-protective — a wrongly-dropped real entity is lost forever)."""
        out: dict[tuple, bool] = {}
        for u in units:
            try:
                score = self.scorer(u.surface, u.sentence, u.curie_label or u.curie)
                out[u.key] = bool(score >= self.threshold)
            except Exception:
                out[u.key] = self.fail_open
        return out


# Triage — WHO gets validated (cost optimisation). Recall-safe by construction: the validator
# KEEPS real entities (probe: 0/20 dropped), so over-including a real short entity costs a call, not
# recall; UNDER-including an FP lets it through. Therefore err toward validating (positive-system:
# skip ONLY the high-confidence-correct surfaces; validate the rest).
_DICT_WORDS: Optional[frozenset] = None
_GENUS: Optional[frozenset] = None
_DISEASE_PREFIXES = ("MONDO:", "DOID:", "HP:")


def _is_disease_curie(curie: str | None) -> bool:
    """True iff the CURIE is a disease/phenotype code (MONDO/DOID/HP) — the only groundings the
    modifier / organism / disease-routing rules touch (an Outcome mis-link)."""
    return bool(curie) and curie.startswith(_DISEASE_PREFIXES)


def _common_english(surface: str) -> bool:
    global _DICT_WORDS
    if _DICT_WORDS is None:
        p = "/usr/share/dict/words"
        try:
            _DICT_WORDS = frozenset(l.strip().lower() for l in open(p)) if os.path.exists(p) else frozenset()
        except OSError:
            _DICT_WORDS = frozenset()
    s = surface.strip().lower()
    return s.isalpha() and s in _DICT_WORDS


def set_genus_index(genus: Optional[Iterable[str]]) -> None:
    """Test / injection hook for the NCBITaxon GENUS name set (lowercased) used by needs_validation's
    disease-grounded organism routing. Pass a set to inject; pass None to reset to lazy-load-from-artifact
    (artifacts/grounding/ncbitaxon_genus.json; absent => empty => the organism-routing rule is a no-op)."""
    global _GENUS
    _GENUS = None if genus is None else frozenset(g.strip().lower() for g in genus)


def _genus_index() -> frozenset:
    global _GENUS
    if _GENUS is None:
        import json as _json
        try:
            _GENUS = frozenset(_json.loads((_DUMPS.parent / "ncbitaxon_genus.json").read_text()))
        except (OSError, ValueError):
            _GENUS = frozenset()
    return _GENUS


def needs_validation(surface: str, curie: str | None, node_class: str | None,
                     aggressive: bool = False) -> bool:
    """True => route to the contextual validator. GENERALIZABLE (no per-word list). Ambiguity risk
    concentrates in SHORT / single-token / common-English surfaces (both measured FP classes); long
    multi-token scientific names virtually never collide. The gray area (per operator): the length /
    token thresholds are heuristic — calibrate them against the gold + a held-out FP set, and prefer
    over-validating (cheap) to under-validating (an FP leak).

    PROTOTYPE: ``aggressive=True`` routes EVERY grounded endpoint. The two low-collision
    skips below (long specific names + mid-length single tokens) are exactly the classes that hold the
    triage-skipped gold-DROPs, capping drop-recall at ~79% regardless of model — widening lifts that
    ceiling at a precision/leak + cost trade-off (measured on the 449 GT before any pool default change)."""
    if not surface or not curie:
        return False
    if aggressive:
        return True   # triage-widen: route everything grounded (breaks the ~79% skip ceiling)
    s = surface.strip()
    tokens = s.split()
    # NEW (2026-07-04g): disease-grounded, context-AMBIGUOUS surfaces the deterministic gates cannot
    # safely resolve are ROUTED to the recall-safe LLM (0/20 real-drop) rather than skipped — BEFORE the
    # length-skip below, which otherwise waves through long organism/relational mis-links.
    if _is_disease_curie(curie):
        toks = s.lower().split()
        # (a) an organism binomial whose genus is a real NCBITaxon genus grounded to a disease code:
        #     an eponymous disease may share the name (e.g. "Klebsiella pneumonia"), so ONLY the sentence
        #     disambiguates organism-vs-disease -> validate, don't drop.
        if len(toks) >= 2 and toks[0] in _genus_index():
            return True
        # (b) a two-word all-common-English phrase grounded as a disease (relational/homograph mis-link,
        #     e.g. "drug resistance" -> a bacterial-gene phrase, not the host phenotype) -> validate.
        if len(toks) == 2 and all(_common_english(t) for t in toks):
            return True
    # skip: long multi-token specific name (e.g. "clostridium perfringens", "indole-3-acetic acid")
    if len(tokens) >= 2 and len(s) >= HP.Grounding.VALIDATOR_LONG_SURFACE_MIN_CHARS:
        return False
    # validate: short acronym/abbreviation (homograph risk) — the TMA/FAD/CaM/MBL class
    alpha = "".join(c for c in s.lower() if c.isalpha())
    if len(alpha) <= HP.Grounding.VALIDATOR_SHORT_ACRONYM_MAX_ALPHA:
        return True
    # validate: a single common English word (generic-word collision) — the action/transit class
    if len(tokens) == 1 and _common_english(s):
        return True
    # default for a single mid-length technical token (e.g. "erythromycin"): skip — low collision risk.
    return False


# Orchestrator
@dataclass
class ValidationStats:
    pairs_in: int = 0
    pairs_kept: int = 0
    pairs_dropped: int = 0
    pairs_triaged: int = 0         # pairs with >=1 endpoint routed to the validator (triage rate)
    endpoints_triaged: int = 0     # groundings routed to the validator
    endpoints_validated: int = 0   # distinct backend calls (post-dedup)
    endpoints_invalid: int = 0
    dropped_examples: list = field(default_factory=list)
    dropped_pairs: list = field(default_factory=list)  # HOLD: FULL dropped pairs (+_gate/_mechanism/_surface/_curie) — never discard a wrong-sense grounding


class GroundingValidator:
    """End-of-Stage-A precision pre-filter. filter_pairs() drops any pair with a mis-grounded endpoint;
    everything the triage deems obviously-correct passes through untouched (no backend call)."""

    def __init__(self, backend: BaseValidatorBackend, *, describe_curie=None, class_gate=None):
        self.backend = backend
        self.describe_curie = describe_curie or (lambda c: "")
        # $0 deterministic class-consistency pre-gate (recall-safe); runs BEFORE the paid LLM.
        self.class_gate = class_gate if class_gate is not None else build_class_gate()

    def _units_for_pair(self, pair: dict) -> list[GroundingUnit]:
        sent = (pair.get("sentences") or [pair.get("sentence", "")])[0]
        units = []
        for pfx in ("src", "dst"):
            surf, cur, cls = pair.get(f"{pfx}_name"), pair.get(f"{pfx}_grounding"), pair.get(f"{pfx}_class")
            if surf and cur and needs_validation(surf, cur, cls):
                units.append(GroundingUnit(surface=surf, curie=cur, node_class=str(cls),
                                           sentence=sent, curie_label=self.describe_curie(cur) or ""))
        return units

    def _class_bad(self, pair: dict):
        """$0 deterministic class-consistency: return (surface, curie) of the first class-inconsistent
        endpoint, else None. Runs before the paid LLM (a class error needs no model call)."""
        for pfx in ("src", "dst"):
            surf, cur, cls = pair.get(f"{pfx}_name"), pair.get(f"{pfx}_grounding"), pair.get(f"{pfx}_class")
            if surf and cur and self.class_gate(surf, cur, str(cls)):
                return surf, cur
        return None

    def filter_pairs(self, pairs: Iterable[dict]) -> tuple[list[dict], ValidationStats]:
        pairs = list(pairs)
        stats = ValidationStats(pairs_in=len(pairs))
        # 1) $0 deterministic class gate first — drop class errors without a paid call.
        class_bad = [self._class_bad(p) for p in pairs]
        # 2) collect distinct grounding units needing LLM validation (dedup; skip class-dropped pairs)
        per_pair_units = [self._units_for_pair(p) if cb is None else [] for p, cb in zip(pairs, class_bad)]
        distinct: dict[tuple, GroundingUnit] = {}
        for us in per_pair_units:
            for u in us:
                distinct.setdefault(u.key, u)
        stats.pairs_triaged = sum(1 for us in per_pair_units if us)
        stats.endpoints_triaged = sum(len(us) for us in per_pair_units)
        stats.endpoints_validated = len(distinct)
        # 3) one backend pass over the distinct units
        # STATED GAP, not an oversight. `validate` is strict about calls that did not LAND
        # (it raises), but it discards the ABSTENTION counters `validate_resilient` now returns —
        # so this production pre-RE path has no equivalent of the bake driver's abstention guard.
        # The A* bake was scoped first because it is the path about to spend ~$650 into an
        # append-only resume cache; this one re-derives its work each run and caches nothing, so a
        # degraded window costs a re-run rather than a permanent poisoned verdict. Wiring a guard
        # here is a real follow-on, and it is named here rather than left to be rediscovered.
        verdicts = self.backend.validate(list(distinct.values())) if distinct else {}
        stats.endpoints_invalid = sum(1 for v in verdicts.values() if v is False)
        # 4) keep a pair iff it passed the class gate AND every triaged endpoint validated True
        kept = []
        for p, us, cb in zip(pairs, per_pair_units, class_bad):
            bad_llm = next((u for u in us if verdicts.get(u.key, True) is False), None)
            if cb is None and bad_llm is None:
                kept.append(p)
            else:
                stats.pairs_dropped += 1
                if cb:
                    surf, cur, how = cb[0], cb[1], "class_gate"
                elif bad_llm is not None:
                    surf, cur, how = bad_llm.surface, bad_llm.curie, "llm"
                else:
                    surf = cur = how = ""
                # HOLD (never discard a wrong-sense grounding): keep the FULL pair + its drop reason so it
                # is recoverable — a later batch re-ground, no pipeline re-run. No INLINE re-ground here:
                # the automaton keeps one CURIE per class, so no alternative exists at this point.
                stats.dropped_pairs.append({**p, "_gate": "validator", "_mechanism": how,
                                            "_surface": surf, "_curie": cur})
                if surf and len(stats.dropped_examples) < HP.Grounding.VALIDATOR_DROPPED_EXAMPLES_CAP:
                    stats.dropped_examples.append({"surface": surf, "curie": cur, "how": how,
                                                   "sentence": (p.get("sentences") or [""])[0][:140]})
        stats.pairs_kept = len(kept)
        return kept, stats


def _load_organism_binomials() -> frozenset:
    """Lazy-load the NCBITaxon binomial (>=2-token) scientific-name set for the organism-as-disease rule.
    Prefers the gzipped artifact (one lowercased name per line); absent -> empty (rule no-ops)."""
    import gzip
    for name, opener in (("ncbitaxon_binomial.txt.gz", gzip.open), ("ncbitaxon_binomial.txt", open)):
        p = _DUMPS.parent / name
        if p.exists():
            try:
                with opener(p, "rt", encoding="utf-8", errors="ignore") as f:
                    return frozenset(l.strip() for l in f if l.strip())
            except OSError:
                return frozenset()
    return frozenset()


_METABOLITE_PREFIXES = ("CHEBI:", "HMDB:", "LIPIDMAPS:")


def _macromolecule_surface(s: str) -> bool:
    """True if the surface names a macromolecule (a protein/enzyme), never a small-molecule metabolite.
    'protein'/'proteins' as a suffix (selenoprotein, lipoprotein) or ' enzyme'/' enzymes' as a trailing
    WORD (space-preceded, so 'coenzyme' — a real metabolite — is NOT matched)."""
    return (s.endswith(("protein", "proteins"))
            or s.endswith((" enzyme", " enzymes")))


def _load_chemical_surfaces(legit_pairs) -> frozenset:
    """The set of legitimate CHEMICAL surfaces = every ChEBI synonym surface UNION every ChEBI primary
    name. A surface in here denotes a real chemical, so Rule C must NOT treat it as a disease word even
    when it also collides into the MONDO/DOID disease-surface set (2026-07-08 recall-safe hygiene:
    'azole'/'digoxin'/'lactate' leak into disease_surface_terms via poisoning/toxicity disease synonyms).
    Absent dumps -> just the synonym surfaces already loaded (partial, still recall-safe)."""
    import json as _json
    chem = {s for (_c, s) in (legit_pairs or ())}
    try:
        names = _json.loads((_DUMPS.parent / "chebi_id2name.json").read_text())
        chem.update(v.strip().lower() for v in names.values() if isinstance(v, str) and v.strip())
    except (OSError, ValueError):
        pass
    return frozenset(chem)


def build_class_gate(*, disease_terms: Optional[frozenset] = None, legit_synonyms: Optional[frozenset] = None,
                     modifier_terms: Optional[frozenset] = None,
                     organism_binomials: Optional[frozenset] = None,
                     chemical_surfaces: Optional[frozenset] = None,
                     describe_curie: Optional[Callable[[str], str]] = None,
                     enable_rule_p: bool = True) -> Callable[[str, str, str], bool]:
    """Return class_inconsistent(surface, curie, node_class) -> True if the grounding is a cross-ontology
    CLASS ERROR a $0 rule catches RECALL-SAFELY. Three composed rules (each injectable for tests; None =>
    lazy-load from artifacts/grounding/, missing file => that rule no-ops):

      C) DISEASE-WORD -> CHEBI (2026-07-04f): a mondo/doid/hp disease surface grounded to a ChEBI
         metabolite that is NOT a legitimate ChEBI synonym of that CURIE -> dirty mis-grounding
         (diarrhoea->fumaric acid). Recall-safe by the synonym check (alcohol IS a ChEBI synonym of
         ethanol -> kept). Needs disease_surface_terms.json + chebi_legit_synonyms.tsv.
         2026-07-08 HYGIENE: the disease set is first CLEANED of any surface that is itself a ChEBI
         name/synonym (``chemical_surfaces``) — a real chemical mis-filed in the disease set via a
         poisoning/toxicity disease synonym ('azole','digoxin','lactate') must not be Rule-C dropped.
         Recall-safe by construction: subtracting from the drop-trigger set can only make C fire LESS.

      M) MODIFIER -> DISEASE-CODE (2026-07-04g): a bare clinical/frequency MODIFIER surface (HP:0012823
         'Clinical modifier' UNION HP:0040279 'Frequency' subtree: refractory/excluded/improved-by/
         frequent...) grounded to a MONDO/DOID/HP code. Recall-safe BY CONSTRUCTION: the builder
         SUBTRACTS any modifier surface that is also a real disease/phenotype name, so a real disease can
         never be in modifier_terms. Needs hp_modifier_terms.json.

      O) ORGANISM-BINOMIAL -> DISEASE-CODE (2026-07-04g): a bare organism binomial ('escherichia coli')
         grounded to a MONDO/DOID/HP disease code -> the organism, not the disease. Recall-safe: fires
         ONLY on disease-code groundings (an organism grounded to its real NCBITaxon is untouched), and
         the builder subtracts eponymous disease names (those are routed to the LLM by needs_validation
         instead). Needs ncbitaxon_binomial.txt.gz.

      Q) MACROMOLECULE -> METABOLITE (2026-07-04g): a surface ending in protein/proteins or a trailing
         ' enzyme'/' enzymes' word ('selenoprotein' -> 'Protein L-selenocysteine') grounded to a
         CHEBI/HMDB/LIPIDMAPS metabolite -> a macromolecule, not a small molecule. Recall-safe: no
         small-molecule metabolite surface ends this way ('coenzyme' is NOT matched — no space). No file.

      P) EMPTY-LABEL CHEBI — **RETIRED 2026-07-14, see data/gate_registry.json order 12.** NEVER
         applied to any pool; `enable_rule_p=False` everywhere. The code below is left IN PLACE (dead but
         importable) so no importer breaks — do not "re-enable" it.
         The original rationale (below) was WRONG in its premise, and the correction matters:
           * ORIGINAL: "a ChEBI CURIE that resolves to NO name in any ontology dump is not a usable
             metabolite grounding (septicemia/longum -> unnamed CHEBIs)."
           * Measured: the describer reads chebi.obo while the CURIEs come from the mirror, so the rule's
             firing set is exactly {mirror ChEBI CURIEs} MINUS {.obo-nameable} = 399 CURIEs (0.3%), median
             ChEBI id 562,298 vs the labeler's 132,344. It asks **"is this ChEBI id NEWER than my dump?"**,
             not "is this grounding usable" — and newer ids skew to recently-curated REAL compounds.
             **47/47 of the CURIEs it fires on are real named compounds** (urolithin A/B, enterodiol,
             9-HODE, vildagliptin, temsirolimus...). Even the two worked examples above are real:
             **CHEBI:350682 IS 3,5-diiodothyronine, not "septicemia"; CHEBI:1049710 IS sulfalene, not
             "longum".** What is dirty is the mirror's SURFACE->CURIE MAPPING, which is
             src/mirror_hygiene.py's concern (registered as gate_registry order 21, evidence-only).

    ``enable_rule_p`` (default True keeps the historical behavior byte-identical) gates ONLY rule P.
    Set it False to run the $0 rules C/M/O/Q WITHOUT rule P — the unbundled configuration used to
    apply the free class gate to an already-extracted pool at scale, where rule P's dependence on
    labeler-dump completeness (the SCALE CAVEAT above) makes it the one rule not safe to trust
    blind. With ``enable_rule_p=False`` the describer is never even loaded (no cost, no risk).
"""
    disease = disease_terms
    legit = legit_synonyms
    modifiers = modifier_terms
    organisms = organism_binomials
    chem = chemical_surfaces
    describer = describe_curie
    _disease_injected = disease_terms is not None
    state = {"loaded": False}

    def _load():
        nonlocal disease, legit, modifiers, organisms, chem, describer
        import json as _json
        if disease is None:
            try:
                disease = frozenset(_json.loads((_DUMPS.parent / "disease_surface_terms.json").read_text()))
            except (OSError, ValueError):
                disease = frozenset()
        if legit is None:
            pairs = set()
            p = _DUMPS.parent / "chebi_legit_synonyms.tsv"
            if p.exists():
                for line in p.read_text().splitlines():
                    if "\t" in line:
                        c, s = line.split("\t", 1); pairs.add((c, s))
            legit = frozenset(pairs)
        # recall-safe disease-set hygiene: a surface that is a legit ChEBI name/synonym is
        # a CHEMICAL, not a disease -> subtract it so Rule C never drops it (azole/digoxin/lactate). Only
        # auto-derived on the production lazy path; an explicitly injected disease set is left untouched.
        if chem is None and not _disease_injected:
            chem = _load_chemical_surfaces(legit)
        if chem and disease:
            disease = disease - chem
        if modifiers is None:
            try:
                modifiers = frozenset(_json.loads((_DUMPS.parent / "hp_modifier_terms.json").read_text()))
            except (OSError, ValueError):
                modifiers = frozenset()
        if organisms is None:
            organisms = _load_organism_binomials()
        if describer is None and enable_rule_p:    # for Rule P (empty-label) — lazy, cached labeler
            describer = build_curie_labeler()
        state["loaded"] = True

    def class_inconsistent(surface: str, curie: str | None, node_class: str | None) -> bool:
        if not state["loaded"]:
            _load()
        if not surface or not curie:
            return False
        s = surface.strip().lower()
        # ---- metabolite-namespace rules (CHEBI / HMDB / LIPIDMAPS) ----
        if curie.startswith(_METABOLITE_PREFIXES):
            if _macromolecule_surface(s):          # Rule Q — protein/enzyme surface -> metabolite
                return True
            if curie.startswith("CHEBI:"):
                if s in (disease or frozenset()):  # Rule C — disease-word -> non-synonym ChEBI
                    lset = legit or frozenset()
                    return (curie, s) not in lset and (curie, s.rstrip("s")) not in lset
                if enable_rule_p and describer is not None and not (describer(curie) or "").strip():  # Rule P — empty label
                    return True
            return False
        # ---- disease-code rules (Outcome mis-links) ----
        if not _is_disease_curie(curie):
            return False
        if s in (modifiers or frozenset()):        # Rule M — clinical/frequency modifier
            return True
        if s in (organisms or frozenset()):        # Rule O — organism binomial
            return True
        return False

    return class_inconsistent


def build_curie_labeler(mirror_db: str = CANONICAL_MIRROR) -> Callable[[str], str]:
    """Return describe(curie)->short human label, resolved LAZILY + CACHED from the authoritative dump
    for EACH namespace. A missing label makes the validator over-drop real microbes/receptors it cannot
    otherwise confirm (measured 2026-07-04d: the recall-leak root cause), so ALL spine namespaces are
    covered:
      CHEBI            -> chebi_names.tsv (primary NAME / shortest)
      HP/DOID/GO/MONDO -> the obo `name:` field
      NCBITaxon        -> names.dmp scientific-name (the NCBI taxonomy dump)
      UniProtKB        -> uniprot_human_receptors.tsv Entry->Gene Names, else the mirror
      HMDB/LIPIDMAPS/* -> the grounding mirror (curie -> its longest known surface) = a universal
                          fallback covering any namespace without a dedicated dump.
    Unknown / unresolved -> '' (the prompt still carries the CURIE + node class)."""
    _DUMPS_ = _DUMPS
    cache: dict[str, str] = {}
    obo_index: dict[str, dict[str, str]] = {}
    tsv_index: Optional[dict[int, str]] = None
    chebi_obo: Optional[dict[str, str]] = None
    taxon_index: Optional[dict[str, str]] = None
    uniprot_index: Optional[dict[str, str]] = None
    _mirror_conn = {}  # lazy sqlite connection holder

    def _load_chebi_obo() -> dict[str, str]:
        # pristine CHEBI id->name from chebi.obo (precomputed by build_chebi_id2name / inline); the tsv
        # yields junk short synonyms (cysteine->'Hcys', lactic acid->'E270') so this is preferred.
        import json as _json
        p = _DUMPS_ / ".." / "chebi_id2name.json"
        try:
            return _json.loads(Path(p).read_text())
        except (OSError, ValueError):
            return {}

    def _load_taxon() -> dict[str, str]:
        idx: dict[str, str] = {}
        p = _DUMPS_ / "names.dmp"
        if not p.exists():
            return idx
        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.split("\t|\t")
                if len(parts) >= 4 and "scientific name" in parts[3]:
                    idx[parts[0].strip()] = parts[1].strip()
        return idx

    def _load_uniprot() -> dict[str, str]:
        idx: dict[str, str] = {}
        p = _DUMPS_ / "uniprot_human_receptors.tsv"
        if not p.exists():
            return idx
        with open(p) as f:
            next(f, None)
            for line in f:
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 2 and cols[0]:
                    idx[cols[0].strip()] = (cols[1].split() or [""])[0]  # first gene name
        return idx

    def _mirror_label(curie: str) -> str:
        try:
            import sqlite3
            if "c" not in _mirror_conn:
                p = _DUMPS_.parent / Path(mirror_db).name
                _mirror_conn["c"] = sqlite3.connect(str(p)) if p.exists() else None
            conn = _mirror_conn["c"]
            if conn is None:
                return ""
            # longest known surface for this curie = the most complete name (a fallback, may be noisy)
            row = conn.execute(
                "SELECT surface_lower FROM grounding WHERE curie=? ORDER BY length(surface_lower) DESC LIMIT 1",
                (curie,)).fetchone()
            return row[0] if row else ""
        except Exception:
            return ""

    def _load_tsv() -> dict[int, str]:
        # cid -> best name by preference: NAME-typed > English/blank-language > a REAL name
        # (>=4 chars w/ letters, not a short code like "C"/"AX"/"E270") > shorter. Avoids the old
        # "shortest wins" pathology that surfaced single-letter / foreign-language / code synonyms.
        best: dict[int, tuple] = {}  # cid -> (score_key, name)
        p = _DUMPS / "chebi_names.tsv"
        if not p.exists():
            return {}
        with open(p) as f:
            r = csv.reader(f, delimiter="\t"); next(r, None)
            for row in r:
                try:
                    cid = int(row[1])
                except (ValueError, IndexError):
                    continue
                name = row[2]
                if not name:
                    continue
                typ = (row[3] or "").upper()
                lang = (row[6] if len(row) > 6 else "").strip().lower()
                real = len(name) >= 4 and any(c.isalpha() for c in name)
                key = (0 if typ == "NAME" else 1, 0 if lang in ("en", "") else 1,
                       0 if real else 1, len(name))
                cur = best.get(cid)
                if cur is None or key < cur[0]:
                    best[cid] = (key, name)
        return {cid: nm for cid, (_, nm) in best.items()}

    def _load_obo(ns: str) -> dict[str, str]:
        fn = {"HP": "hp.obo", "DOID": "doid.obo", "GO": "go-basic.obo", "MONDO": "mondo.obo"}.get(ns)
        out: dict[str, str] = {}
        p = _DUMPS / fn if fn else None
        if not p or not p.exists():
            return out
        cur = None
        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line.startswith("id: "):
                    cur = line[4:].strip()
                elif line.startswith("name: ") and cur and cur.startswith(ns + ":"):
                    out[cur] = line[6:].strip()
        return out

    def describe(curie: str) -> str:
        if not curie:
            return ""
        if curie in cache:
            return cache[curie]
        nonlocal tsv_index, chebi_obo, taxon_index, uniprot_index
        label = ""
        ns = curie.split(":")[0]
        if curie.startswith("CHEBI:"):
            if chebi_obo is None:
                chebi_obo = _load_chebi_obo()
            label = chebi_obo.get(curie, "")
            if not label:                      # fallback: the names tsv
                if tsv_index is None:
                    tsv_index = _load_tsv()
                try:
                    label = tsv_index.get(int(curie.split(":")[1]), "")
                except ValueError:
                    label = ""
        elif ns in ("HP", "DOID", "GO", "MONDO"):
            if ns not in obo_index:
                obo_index[ns] = _load_obo(ns)
            label = obo_index[ns].get(curie, "")
        elif ns == "NCBITaxon":
            if taxon_index is None:
                taxon_index = _load_taxon()
            label = taxon_index.get(curie.split(":", 1)[1].strip(), "")
        elif ns == "UniProtKB":
            if uniprot_index is None:
                uniprot_index = _load_uniprot()
            label = uniprot_index.get(curie.split(":", 1)[1].strip(), "") or _mirror_label(curie)
        else:  # HMDB / LIPIDMAPS / EC / WikiPathways / any other -> universal mirror fallback
            label = _mirror_label(curie)
        cache[curie] = label
        return label

    return describe


__all__ = [
    "GroundingUnit", "VALIDATOR_SYSTEM", "VALIDATOR_SYSTEM_LOCAL", "build_validator_user",
    "curie_synonyms", "build_rag_validator_user", "parse_yes_no",
    "classify_yes_no", "verdict_to_keep", "abstention_shape",
    "binom_tail_ge", "derive_abort_threshold", "validator_prompt_sha",
    "ABSTAIN_DEGRADED_RATE", "ABSTAIN_DETECT_POWER", "ABSTAIN_FALSE_ABORT_MAX",
    "V_YES", "V_NO", "V_MODEL_ABSTAINED", "V_UNREADABLE", "VALIDATOR_ABSTENTIONS",
    "BatchResult", "ValidatorTransportError",
    "BaseValidatorBackend", "GeminiPreFilterBackend", "LocalGPUEncoderBackend", "local_llm_validator",
    "needs_validation", "set_genus_index", "GroundingValidator", "ValidationStats",
    "build_curie_labeler", "build_class_gate",
]

"""Abbreviation-definition pre-pass — the deterministic stage BEFORE the LLM grounding validator.

This is the field-standard cascade stage that the evidence graph was missing: PubTator/GNormPlus run it via
Ab3P, scispaCy via AbbreviationDetector. It is our own "recall-safe deterministic gate -> LLM tier"
posture applied to acronyms. Given a paper's text and a grounded ``(surface, node_class, curie)``
endpoint, it resolves the surface's IN-TEXT definition (Schwartz & Hearst 2003, via the MIT
``abbreviations`` package) and returns one verdict:

  DROP    -- a definition EXISTS and its type CLEARLY CONTRADICTS the grounded class
             ('OCT' := 'optimal cutting temperature', a method, grounded as a Receptor)  => a $0
             deterministic wrong-grounding removal, before any LLM call.
  CONFIRM -- the definition MATCHES the grounded class ('FFAR2' := 'free fatty acid receptor 2' for
             a Receptor grounding) => a $0 positive confirmation; the LLM validator can be skipped.
  PASS    -- no in-text definition, or an ambiguous one => the LLM validator's residual job.

The recall fence (why this cannot over-drop, and the reason DROP is conservative):
  * A bare acronym with NO in-text definition is ALWAYS ``PASS`` -- never dropped here. That residual
    (62-79% of these lanes) is exactly what the LLM validator exists for.
  * A definition that MATCHES or is UNCLEAR is never a ``DROP``.
  * ``DROP`` fires only on a definition whose type is unambiguously a different biological category,
    and Schwartz-Hearst extraction is itself ~96% precision, so a false definition is rare.

It does NOT resolve alias-alias pairs ('GPR43'='FFAR2') -- those are an ontology synonym problem, not
an abbreviation definition, and Schwartz-Hearst correctly declines them.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

from abbreviations.schwartz_hearst import extract_abbreviation_definition_pairs

from src.hyperparams_config import HP

# --- long-form type vocabulary (the head-noun signal that fixes the entity CATEGORY) --------------
# Order matters: RECEPTOR is checked first (a "free fatty acid receptor" is a receptor even though it
# names a fatty acid), then METHOD (a reagent/measure is never a biological entity), then CYTOKINE,
# then CHEMICAL. A long form matching none is AMBIGUOUS -> PASS to the validator.
_RECEPTOR = re.compile(
    r"\b(receptor|kinase|channel|transporter|integrin|toll[- ]?like|"
    r"cluster of differentiation|g[- ]?protein[- ]?coupled|adrenoceptor|adrenergic)\b", re.I)
_METHOD = re.compile(
    r"\b(solution|temperature|compound|medium|media|buffer|reagent|stain|staining|dye|assay|kit|"
    r"microscopy|spectroscopy|chromatography|electrophoresis|blot|extract|index|score|scale|ratio|"
    r"questionnaire|inventory|criteria|classification|grade|apparatus|instrument|software|protocol)\b", re.I)
_CYTOKINE = re.compile(
    r"\b(interleukin|chemokine|interferon|growth factor|necrosis factor|colony[- ]?stimulating|"
    r"lymphotoxin|cytokine)\b", re.I)
_CHEMICAL = re.compile(
    r"\b(sulfate|sulphate|sodium|chloride|oxide|phosphate|hydroxide|nitrate|acetate|citrate|"
    r"acid\b|ethanol|methanol|saline|sucrose|glucose|dextran)\b", re.I)

_DISEASE = re.compile(
    r"\b(disease|disorder|syndrome|cancer|carcinoma|neoplasm|neoplasia|tumou?r|malignancy|"
    r"deficiency|insufficiency|infection|dysplasia|colitis|enteritis|"
    r"[a-z]{4,}itis|[a-z]{4,}osis|[a-z]{4,}emia|[a-z]{4,}opathy)\b", re.I)

# Outcome added 2026-07-25: without it ``expected is None`` returned PASS for every Outcome endpoint,
# so a disease-vs-disease contradiction (``nec`` = necrotizing enterocolitis, grounded to
# neuroendocrine carcinoma) could never fire — the lever was disabled on the one lane built to need it.
_EXPECTED_TYPE = {"Receptor": "receptor", "Cytokine": "cytokine", "Metabolite": "chemical",
                  "Drug": "chemical", "Transporter": "receptor", "Outcome": "disease"}
# Classes where a TYPE match is informative enough to CONFIRM (and skip the LLM). Outcome is absent by
# design — see the comment at the end of resolve_endpoint. Type MISmatch still DROPs on every class.
_TYPE_MATCH_CONFIRMS = frozenset({"Receptor", "Cytokine", "Metabolite", "Drug", "Transporter"})

Verdict = str  # "DROP" | "CONFIRM" | "PASS"
Agreement = str  # "MATCH" | "MISMATCH" | "UNCLEAR"

# --- long-form vs ONTOLOGY-LABEL comparison ------------------------------------------------------
# The type vocabulary above answers "is this long form a receptor/method/chemical". It cannot answer
# "is `necrotizing enterocolitis` the same disease as `neuroendocrine carcinoma`" — both are diseases,
# and disease-vs-disease is the entire outcome-lane failure class. That needs a LABEL comparison.
#
# Why not token overlap (the 2026-07-25 regression): a shared-token matcher CONFIRMED `fgr` =
# "feed/growth ratio" against HP:0001511 "intrauterine growth retardation" because both contain
# "growth" — a silent false CONFIRM, which KEEPS a wrong grounding. Head nouns carry the concept;
# modifiers do not. So the head must agree before a shared modifier is allowed to mean anything.
#
# Asymmetric on purpose. A false MATCH keeps a wrong grounding; a false MISMATCH drops a real entity
# ("a wrongly-dropped real entity is lost forever" — the project documentation). Anything short of confident is
# UNCLEAR, which the caller turns into PASS -> the LLM tier.
_HEAD_EQUIV: tuple[frozenset, ...] = (
    frozenset({"cancer", "carcinoma", "neoplasm", "neoplasia", "tumor", "tumour", "malignancy",
               "adenocarcinoma", "sarcoma"}),
    frozenset({"disease", "disorder", "syndrome", "condition", "illness"}),
    frozenset({"deficiency", "insufficiency"}),
)
# heads too generic to carry a concept on their own — an equivalent generic head still needs a shared
# specific modifier before it may MATCH ("chronic liver disease" is not "celiac disease").
_GENERIC_HEAD = frozenset(
    {"cancer", "carcinoma", "neoplasm", "neoplasia", "tumor", "tumour", "malignancy", "disease",
     "disorder", "syndrome", "condition", "illness", "defect", "dysfunction", "injury", "failure",
     "infection", "deficiency", "insufficiency", "abnormality", "lesion"})
_LABEL_STOP = frozenset({"of", "the", "and", "a", "an", "to", "in", "with", "or", "for", "type",
                         "association", "susceptibility", "somatic", "childhood", "nos", "not",
                         "otherwise", "specified"})


def _norm_tokens(phrase: str) -> list[str]:
    """Lowercase, split on non-alphanumerics, and lightly singularise (applied to BOTH sides, so a
    crude stemmer stays consistent: 'diabetes'/'diabetes' both become 'diabete')."""
    out = []
    for w in re.split(r"[^a-z0-9]+", (phrase or "").lower()):
        if not w:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "is", "us", "as", "os")):
            w = w[:-1]
        out.append(w)
    return out


def _head(phrase: str) -> str:
    """The head noun of a biomedical noun phrase.

    Ontology labels are written two ways and both must reduce to the same head: post-modified
    ('carcinoma OF the large intestine' -> carcinoma) and comma-qualified ('chronic kidney disease,
    stage 5' -> disease). English NPs are otherwise head-final, so the last token wins.
"""
    p = (phrase or "").lower().split(",")[0]
    p = re.split(r"\bof\b", p)[0]
    toks = _norm_tokens(p)
    return toks[-1] if toks else ""


def _is_symbolic(s: str) -> bool:
    """True when a string is a SYMBOL rather than a descriptive phrase — a gene/protein symbol
    ('NR1H4', 'FFAR2', 'AHR', 'CD79A') or a bare acronym.

    This guard is load-bearing. UniProt-backed Receptor labels ARE gene symbols, so comparing the
    paper's descriptive long form ('farnesoid X receptor') against the label ('NR1H4') finds no shared
    token and would score MISMATCH -> DROP. Measured on the 530-row RE set before the guard existed,
    that mechanism dropped canonical gold-TRUE edges including gpr43->FFAR2 and ahr->AHR. A lexical
    matcher cannot compare a phrase to a symbol, so it must abstain rather than guess.
"""
    toks = [t for t in re.split(r"[^A-Za-z0-9]+", s or "") if t]
    return not toks or all(re.fullmatch(r"[A-Z0-9]+", t) for t in toks)


def _heads_equivalent(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    return any(a in cls and b in cls for cls in _HEAD_EQUIV)


def label_agreement(long_form: str, curie_labels) -> Agreement:
    """Does ``long_form`` denote the same concept as any of the ontology's labels for the CURIE?

    MATCH    -- heads agree AND the agreement is carried by something specific (a shared non-generic
                modifier, or a head that is itself specific: 'steatohepatitis', 'cholangitis').
    MISMATCH -- heads disagree AND the two phrases share NO content word at all. Both conditions are
                required, so a lexically-divergent-but-correct label ('colorectal cancer' vs
                'carcinoma of the large intestine') can never be dropped here.
    UNCLEAR  -- everything else, including a missing label. The caller must PASS these on.
"""
    labels = [x for x in (curie_labels or []) if x and x.strip()]
    # symbolic labels (gene symbols, bare acronyms) carry no comparable tokens — drop them from the
    # vote entirely rather than let them mismatch everything. A CURIE whose labels are ALL symbols is
    # simply not decidable here, and abstaining is the only recall-safe answer.
    labels = [x for x in labels if not _is_symbolic(x)]
    if not long_form or not long_form.strip() or not labels or _is_symbolic(long_form):
        return "UNCLEAR"
    a_tokens = {t for t in _norm_tokens(long_form) if t not in _LABEL_STOP and len(t) > 2}
    a_head = _head(long_form)
    verdicts = set()
    for lab in labels:
        b_tokens = {t for t in _norm_tokens(lab) if t not in _LABEL_STOP and len(t) > 2}
        b_head = _head(lab)
        equiv = _heads_equivalent(a_head, b_head)
        shared = a_tokens & b_tokens
        if equiv and ((shared - _GENERIC_HEAD) or a_head not in _GENERIC_HEAD):
            verdicts.add("MATCH")
        elif not equiv and not shared:
            verdicts.add("MISMATCH")
        else:
            verdicts.add("UNCLEAR")
    # recall-safe aggregation: ANY label matching wins; MISMATCH only when EVERY label mismatches.
    if "MATCH" in verdicts:
        return "MATCH"
    if verdicts == {"MISMATCH"}:
        return "MISMATCH"
    return "UNCLEAR"


def long_form_type(long_form: str) -> str:
    """Category implied by a definition's head vocabulary: 'receptor'|'method'|'cytokine'|'disease'
    |'chemical'|'ambiguous'. RECEPTOR wins over CHEMICAL so 'free fatty acid receptor' types as a
    receptor; METHOD outranks DISEASE so a 'colitis activity index' stays a method, not a disease."""
    if not long_form:
        return "ambiguous"
    if _RECEPTOR.search(long_form):
        return "receptor"
    if _METHOD.search(long_form):
        return "method"
    if _CYTOKINE.search(long_form):
        return "cytokine"
    if _DISEASE.search(long_form):
        return "disease"
    if _CHEMICAL.search(long_form):
        return "chemical"
    return "ambiguous"


def extract_definitions(text: str) -> dict[str, str]:
    """{SHORT: long form} for every abbreviation DEFINED in ``text`` (Schwartz-Hearst). Empty when
    the text only USES acronyms without defining them. Never raises on malformed input."""
    if not text or "(" not in text:
        return {}
    try:
        return dict(extract_abbreviation_definition_pairs(doc_text=text))
    except Exception:  # noqa: BLE001 - the library can raise on pathological input; treat as "no defs"
        return {}


def _definition_for(surface: str, text: str) -> Optional[str]:
    """The in-text long form for ``surface`` (case-insensitive), or None. Uses paper-level text when
    given it, so a definition in the Methods resolves a bare use in the Results."""
    defs = extract_definitions(text)
    s = surface.strip().lower()
    for short, long in defs.items():
        if short.strip().lower() == s:
            return long
    return None


def resolve_endpoint(surface: str, node_class: Optional[str], curie: Optional[str],
                     text: str, curie_labels=None) -> Verdict:
    """DROP / CONFIRM / PASS for one grounded endpoint, given the paper (or sentence) ``text``.

    The recall fence lives here: ``PASS`` whenever no definition is found or the evidence is anything
    short of confident; ``DROP`` only on a definition that clearly denotes something else.

    ``curie_labels`` (the CURIE's ontology label + exact synonyms) unlocks the disease-vs-disease
    comparison the type vocabulary cannot make. Omit it and behaviour is exactly as before.
"""
    long = _definition_for(surface, text)
    if long is None:
        return "PASS"                                  # FENCE: bare acronym -> validator, never a drop
    # A positive LABEL match outranks every keyword heuristic below it: it is direct evidence that the
    # in-paper phrase and the CURIE name the same thing, whereas the type vocabulary is a proxy. This
    # ordering is load-bearing — `_METHOD` matches the word "medium", so "medium chain fatty acids"
    # typed as a method and DROPPED a gold-TRUE mcfas->CHEBI:59554 edge whose label matched exactly.
    agree = label_agreement(long, curie_labels)
    if agree == "MATCH":
        # ASYMMETRIC (measured 2026-07-25 on the 37-binding labelled set): MISMATCH precision 10/10
        # with 0/21 false fires, but MATCH precision only 16/17 — the miss is `rsv`, a binding whose
        # corpus sense is genuinely split (respiratory syncytial virus vs resveratrol). A CONFIRM
        # SKIPS the LLM, so a wrong one is silent; a MISMATCH is a visible drop. So CONFIRM is
        # withheld on Outcome, the lane with no per-paper MATCH measurement: it PASSes to review.
        return "CONFIRM" if node_class in _TYPE_MATCH_CONFIRMS else "PASS"
    t = long_form_type(long)
    if t == "method":
        return "DROP"                                  # a method/measure is never a biological entity
    if agree == "MISMATCH" and node_class in HP.Grounding.ABBREV_LABEL_DROP_LANES:
        return "DROP"
    if t == "ambiguous":
        return "PASS"                                  # defined but uncategorised -> validator
    expected = _EXPECTED_TYPE.get(node_class or "")
    if expected is None:
        return "PASS"                                  # class we don't type-check -> validator
    if t != expected:
        return "DROP"                                  # a different entity TYPE is still decisive
    # Type MATCH confirms only where the type is informative about identity. On the Outcome lane it is
    # NOT: the correct answer and every wrong answer are both diseases, so "the long form is a disease"
    # says nothing about WHICH disease — confirming there would silently keep `nec`=necrotizing
    # enterocolitis on a neuroendocrine-carcinoma CURIE, the same silent-keep as the token-overlap bug.
    return "CONFIRM" if node_class in _TYPE_MATCH_CONFIRMS else "PASS"


def resolve_paper_endpoints(text: str, endpoints) -> list[Verdict]:
    """ONE-SENSE-PER-DISCOURSE: resolve MANY endpoints of the SAME paper against ONE definition set.

    Schwartz-Hearst runs once per paper, and a definition found anywhere in it (typically the Methods)
    settles every occurrence of that acronym in the paper — including the bare uses in Results that a
    sentence-scoped pass can never resolve. ``endpoints`` is an iterable of
    ``(surface, node_class, curie, curie_labels)``.
"""
    defs = dict(paper_definitions(text))
    out: list[Verdict] = []
    for surface, node_class, curie, labels in endpoints:
        long = defs.get((surface or "").strip().lower())
        if long is None:
            out.append("PASS")
            continue
        # reuse the single-endpoint decision on a one-sentence stand-in carrying just this definition,
        # so the verdict logic lives in exactly one place
        out.append(resolve_endpoint(surface, node_class, curie,
                                    text=f"{long} ({surface})", curie_labels=labels))
    return out


@lru_cache(maxsize=200_000)
def paper_definitions(text: str) -> tuple:
    """Cached {SHORT_lower: long} for one paper's full text, as a sorted tuple of pairs. The pool
    pre-pass resolves every row of a paper against ONE document-level definition set, so this is
    computed once per distinct paper text rather than once per pool row."""
    return tuple(sorted((k.lower(), v) for k, v in extract_definitions(text).items()))


# EXTRACTION-TIME PREFILTER (wired 2026-08-04). Mirrors `citation_attribution.divert_attributed_spans`
# in shape and in posture, and is invoked from the SAME chokepoint
# (`spine_relation.group_pairs_by_distinct`) so all three extraction entry points inherit one gate
# rather than three copies.
#
# Why this exists. Everything above was written 2026-07-25, tested, lane-scoped — and never
# already detects: PMID 28883894 defines "localized aggressive periodontitis (LAP)" twice, and the
# pipeline served `lap` -> MONDO:0007877 "laryngeal adductor paralysis".
#
# `curie_labels` is load-bearing, not optional. `resolve_endpoint` returns PASS on that exact
# endpoint when labels are omitted and DROP when they are supplied: the disease-vs-disease
# comparison is the only signal that separates two diseases, since `long_form_type` calls both
# "disease". Wiring the call WITHOUT the labeler ships an inert gate — the failure mode this
# module was itself an instance of.
def abbrev_prefilter_enabled(flag: Optional[bool] = None) -> bool:
    """``None`` -> the registered ``EVIDENCE_GRAPH_ABBREV_PREFILTER`` default, resolved at CALL time.

    Goes through ``resolve_flag`` rather than ``os.environ`` because
    ``tests/test_flag_resolver_wiring.py`` hard-fails on a registered flag read directly from the
    environment — a pin that bypasses the resolver is inert."""
    if flag is not None:
        return bool(flag)
    from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag  # noqa: PLC0415 (call-time)
    return resolve_flag("EVIDENCE_GRAPH_ABBREV_PREFILTER", FLAG_DEFAULTS["EVIDENCE_GRAPH_ABBREV_PREFILTER"])


def _mirror_labeler():
    """Lazy ``CURIE -> label`` from the canonical mirror. Imported inside the call because
    `grounding_validator` pulls in the backend stack, and this module is imported by build-time
    tooling that must stay cheap. Returns ``None`` if the mirror is unavailable — and a missing
    label KEEPS the span (see the fence in `divert_abbrev_mismatch_spans`)."""
    try:
        from src.grounding_validator import build_curie_labeler  # noqa: PLC0415
        return build_curie_labeler()
    except Exception:
        return None


def divert_abbrev_mismatch_spans(
    sentences: list, per_sentence_spans: list, *, enabled: "bool | None" = None, labeler=None,
) -> tuple:
    """Drop spans whose surface the PAPER ITSELF defines as something other than the grounded CURIE.

    ``per_sentence_spans[i]`` holds the spans for ``sentences[i]`` — the shape every extraction
    builder already passes to ``group_pairs_by_distinct``. Returns ``(filtered_spans, dropped)``.

    ONE-SENSE-PER-DISCOURSE: Schwartz-Hearst runs ONCE over the joined document, so a definition
    stated in the Methods settles the bare uses in the Results that a sentence-scoped pass can never
    reach. `paper_definitions` is lru_cached on the text, so re-running a paper is free.

     The recall fence, and every arm of it keeps the span:
      * no definitions found in the paper            -> untouched, byte-for-byte
      * this surface has no in-paper definition      -> KEEP  (bare acronym is the validator's job)
      * the CURIE has no mirror label                -> KEEP  (never drop on missing evidence)
      * `resolve_endpoint` says CONFIRM or PASS      -> KEEP
    Only an explicit DROP removes a span, and `ABBREV_LABEL_DROP_LANES` already restricts the
    disease-vs-disease arm to the Outcome lane.

    ``dropped`` is a list of audit records — §3 Principle 1: a filtered item is experimental data and
    is captured with its gate and reason, never silently discarded. A drop that is not written down
    is exactly the permanent-and-invisible loss the negative-space protocol exists to prevent."""
    if not abbrev_prefilter_enabled(enabled):
        return list(per_sentence_spans), []

    doc = " ".join(s for s in sentences if s)
    defs = dict(paper_definitions(doc)) if doc else {}
    if not defs:
        return list(per_sentence_spans), []

    label = labeler if labeler is not None else _mirror_labeler()
    if label is None:
        return list(per_sentence_spans), []          # no labels -> inert, never a blind drop

    filtered: list = []
    dropped: list = []
    for idx, spans in enumerate(per_sentence_spans):
        keep = []
        for sp in spans:
            surface = (getattr(sp, "canonical", None) or getattr(sp, "text", "") or "").lower()
            curie = getattr(sp, "grounding", None)
            node_class = getattr(sp, "node_class", None)
            cls = getattr(node_class, "value", node_class)
            long = defs.get(surface)
            if long is None or not curie:
                keep.append(sp)
                continue
            labels = label(curie)
            if not labels:
                keep.append(sp)
                continue
            verdict = resolve_endpoint(surface, cls, curie,
                                       text=f"{long} ({surface})", curie_labels=[labels])
            if verdict == "DROP":
                dropped.append({"index": idx, "surface": surface, "curie": curie,
                                "node_class": cls, "mirror_label": labels,
                                "paper_defines_it_as": long, "gate": "abbrev_label_mismatch",
                                "sentence": (sentences[idx] if idx < len(sentences) else "")[:300]})
                continue
            keep.append(sp)
        filtered.append(keep)
    return filtered, dropped


# DROP SINK. §3 Principle 1: every item a deterministic filter cuts is captured with its gate and
# reason. The sink lives with the PRODUCER, not the caller, because the one recorded violation of
# that principle in this project was a caller assigning a divert list to `_diverted` and discarding
# it — a producer-owned sink cannot be lost by a caller that forgets to drain it.
_ABBREV_DROPS: list = []
_ABBREV_DROP_CAP = 200_000          # a budget, not a guess: bounds memory on a full-corpus run


def record_abbrev_drops(pmid: str, drops: list) -> None:
    """Append this paper's drop records to the process-level sink (bounded)."""
    if len(_ABBREV_DROPS) >= _ABBREV_DROP_CAP:
        return
    for d in drops:
        _ABBREV_DROPS.append({"pmid": pmid, **d})


def drain_abbrev_drops() -> list:
    """Return every captured drop and CLEAR the sink. Callers persist these to `artifacts/`;
    an empty list after a full extraction run means the gate never fired, which is the wiring
    test — a gate that drops nothing and a gate that is not called look identical otherwise."""
    out = list(_ABBREV_DROPS)
    _ABBREV_DROPS.clear()
    return out

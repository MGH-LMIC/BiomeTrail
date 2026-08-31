"""ADJACENT-HEAD-NOUN GUARD — the token straight after a span can falsify its binding.

Why deterministic and not the LLM tier
The obvious move for these errors is the contextual grounding validator, which already exists and
whose own system prompt names them (*"a fragment of a larger term ... or the wrong entity CLASS"*).
It was Measured against the external expert's 182 endpoints before this module was written
(an internal audit artifact, gpt-oss-safeguard-120b, 2 votes):

    recall-safety  130/130 = 100.0% [97.1%, 100.0%]   -- perfect, keeps every correct binding
    catch rate       9/41  =  22.0% [12.0%,  36.7%]
    on the 31 surviving v28 errors: CAUGHT 2, MISSED 28

It misses every UMBRELLA, SPAN_DEFECT, GENE_NOT_PROTEIN and CIRCULAR case. That confirms the project documentation
§11 ("entity grounding does NOT work on the open model") on n=182 with an external-expert reference
rather than the n=6 the rule was originally written from — and the Bedrock gateway carries no
Anthropic model, so there is no capable backend to switch to. Hence: deterministic, and ONLY where
the evidence is context-FREE-certain.

THE MECHANISM (measured, not assumed)
`src/dict_ner.py` resolves spans leftmost-LONGEST, so it always takes the longest surface THE MIRROR
HOLDS. When the corpus writes a more specific phrase the mirror lacks, the matcher correctly grabs
the shorter known one — and the binding can then assert something the sentence does not:

    "intestinal barrier DYSFUNCTION"  -> matched `intestinal barrier` -> GO:0030277
                                        "maintenance of gastrointestinal epithelium"  = THE INVERSE
    "TLR4 GENE expression"            -> matched `TLR4` -> UniProtKB:O00206 = the PROTEIN, not the gene

Phase-0 census over all 612,606 served rows (an internal audit artifact)
confirmed the mechanism: of the inverting-extension hits, the EXTENDED phrase was in the mirror
**0 times**. It is a vocabulary gap, never a matcher bug.

The recall fence — every arm is scoped by NODE CLASS, and that scoping is the whole safety argument
  ARM 1 INVERTING, **Pathway/Complex only.** A process term negated by the next word asserts its
        own inverse. Deliberately NOT applied to Receptor/Metabolite/Microbe/Outcome: "TLR4
        dysfunction" still denotes TLR4 — the protein is real and only its state is abnormal.
        Restricting by class is what keeps this recall-safe.
  ARM 2 GENIC, **Receptor/Cytokine/Transporter/Enzyme only**, and only when the gene word is the
        IMMEDIATELY NEXT token. "TLR4 gene" is the gene; "TLR4 signalling requires the gene X" is
        not caught, by design — a cue elsewhere in the sentence is not evidence about THIS span.
        The evidence graph models no Gene class (HGNC=0 rows in the mirror), so a genic mention is out of
        scope; saying so is more honest than minting a protein node for it.
  ARM 3 RETYPE-TO-PATHWAY, **DEFAULT OFF.** "TLR2 signaling" should arguably be a Pathway span, and
        wrong. An unsure is not a verdict, and the project documentation routes context-dependent calls to the
        LLM tier rather than a deterministic drop. Shipped off, wired, measurable.

§3 Principle 1: every drop is captured with its gate and reason and pushed to a module-level sink
the caller cannot forget to drain — the historical defect was a caller assigning the diverted list
to `_diverted` and discarding it.
"""
from __future__ import annotations

import functools
import re
from typing import Optional

# --- ARM 1: head nouns that NEGATE/IMPAIR the span. From the expert returns, not invented:
# GO:0030277 x7 ("intestinal barrier dysfunction"), "mucus production REDUCTION",
# "IMPAIRED insulin secretion", "SLOW peristalsis".
INVERTING_HEADS = frozenset({
    "dysfunction", "dysfunctions", "damage", "impairment", "disruption", "failure", "loss",
    "reduction", "deficiency", "defect", "defects", "breakdown", "abnormality", "abnormalities",
    "insufficiency", "deterioration", "depletion", "degradation", "leakage", "disorder",
    "dysregulation", "imbalance", "injury", "compromise", "collapse", "impairments",
})
INVERTING_CLASSES = frozenset({"Pathway", "Complex"})

# --- ARM 2: the span is the GENE, not its product.
GENIC_HEADS = frozenset({
    "gene", "genes", "locus", "loci", "mrna", "transcript", "transcripts", "promoter",
    "polymorphism", "polymorphisms", "genotype", "genotypes", "allele", "alleles", "cdna",
})
GENIC_CLASSES = frozenset({"Receptor", "Cytokine", "Transporter", "Enzyme", "TranscriptionFactor"})

# --- ARM 3 (default OFF): the span names a pathway, not the receptor.
RETYPE_HEADS = frozenset({"signaling", "signalling", "pathway", "pathways", "cascade", "axis"})
RETYPE_CLASSES = frozenset({"Receptor"})

# --- ARM 4: the PRECEDING token negates the span. Same logic as ARM 1, other side.
# Added 2026-08-06 after a Stage-B run showed 22 of 25 SERVED residual errors are Pathway|Outcome
# and many are left-side inversions the right-side arm cannot see:
#   "IMPAIRED insulin secretion" (E108) · "a DECLINE IN glucose metabolism" (E080)
#   "INSULIN-RESISTANT glucose metabolism" (E120) · "REDUCED gut barrier function" (E194)
# Restricted to adjectives/participles that NEGATE. A merely SPECIFYING left modifier ("muscle
# energy metabolism", "hippocampal neurogenesis") is a span defect too, but it is NOT
# context-free-certain — "human energy metabolism" specifies without falsifying — and the Phase-0
# census put any-left-modifier at 27.70%, far too broad to drop on. Negation is the narrow case.
INVERTING_LEFT = frozenset({
    "impaired", "reduced", "decreased", "defective", "disrupted", "abnormal", "diminished",
    "attenuated", "compromised", "deficient", "damaged", "dysfunctional", "dysregulated",
    "insufficient", "poor", "impairing", "lower", "loss", "decline", "deterioration",
    "suppressed", "blunted", "insulin-resistant", "leaky", "disturbed", "aberrant", "slow", "sluggish",
})
INVERTING_LEFT_CLASSES = frozenset({"Pathway", "Complex"})

# --- ARM 5: a TISSUE / CELL-TYPE qualifier immediately precedes the span, so the sentence names a
# tissue-specific process and the bare span is a span defect. the project documentation already rules this:
# "a more specific name present in the sentence is a span defect, WRONG either side."
#
# Why a curated list and not "any left modifier". One accepted item refutes the general form:
# E014 `Deregulated serine metabolism` is marked CORRECT by the expert, and `Deregulated` is an
# immediately-preceding alphabetic non-stopword. A blanket arm deletes it. The separable property
# is that these qualifiers name a tissue, cell type or ORGAN — they make the process specific —
# whereas `Deregulated` describes its STATE. Enumerated, not inferred.
ANATOMICAL_LEFT = frozenset({
    "goblet", "hippocampal", "muscle", "intestinal", "colonic", "hepatic", "renal", "cardiac",
    "neuronal", "epithelial", "mucosal", "adipose", "skeletal", "pulmonary", "gastric", "cortical",
    "synaptic", "microglial", "endothelial", "vascular", "pancreatic", "splenic", "thymic",
    "bacterial", "microbial", "mitochondrial", "hypothalamic", "striatal", "cerebral", "bone",
})
# The head noun of a multi-word qualifier ("goblet CELL regeneration") — checked one token further
# left when the adjacent token is one of these.
ANATOMICAL_HEADS = frozenset({"cell", "cells", "tissue", "tissues", "layer", "mucosa", "epithelium"})

# --- ARM 6: an inverting word reaching the span THROUGH a preposition — "a decline in x",
# "loss of x". Same semantics as ARM 4; ARM 4 misses them because the adjacent token is the
# preposition. Only these three prepositions, and only the ARM-4 vocabulary.
INVERTING_PREPS = frozenset({"in", "of", "to"})

# --- ARM 7: the span is one conjunct of a coordinated noun phrase ("learning AND memory",
# "starch AND sucrose metabolism"). The sentence names the pair; the bare conjunct is a fragment.
COORD_TOKENS = frozenset({"and", "or"})

# --- ARM 8: `anti-<X>` names a therapeutic AGENT, not the target. "anti-PD-1 therapy" is an
# antibody; PD-1 the receptor is not what the sentence is about. Hyphen-attached, so unambiguous.
AGENT_PREFIXES = ("anti-", "anti‐", "α-", "alpha-")
AGENT_CLASSES = frozenset({"Receptor", "Cytokine"})

# --- ARM 9: a HYPHEN-ATTACHED qualifier ("T2DM-associated glucose homeostasis") makes the span
# specific, so the bare span is a span defect. Hyphen attachment is the discriminator that keeps
# this narrow — a free-standing adjective does NOT fire (E014 `Deregulated serine metabolism` is
# an expert ACCEPT and must survive).
HYPHEN_QUALIFIED_CLASSES = frozenset({"Pathway", "Complex"})
QUALIFIER_SUFFIXES = frozenset({
    "associated", "induced", "related", "mediated", "dependent", "driven", "linked", "specific",
    "stimulated", "triggered", "evoked", "derived",
})

# --- ARM 11: the span is what a pathway ACTS ON, not the pathway — "influence X THROUGH multiple
# pathways". The sentence itself distinguishes them.
VIA_TOKENS = frozenset({"through", "via", "by"})

# --- ARM 13: a Pathway span of the shape "<CYTOKINE> production|secretion|release". The sentence
# is about the MEDIATOR, which the evidence graph models as its own Cytokine class with its own UniProt
# identity — typing the event as a Pathway asserts a mechanism the sentence does not name.
# Checked against every Pathway span the expert ACCEPTED (serine metabolism, beta-oxidation,
# lysine biosynthesis, complement activation, acute-phase response, ...): none has this shape,
# so the arm cannot reach them.
CYTOKINE_EVENT_HEADS = frozenset({"production", "secretion", "release", "expression"})

# --- ARM 12: a textbook role statement — "X plays a vital role in Y" — asserts no mechanism.
# Independently motivated: the outcome-lane curation already rules that textbook/circular/tautology
# sentences are dropped before the Opus gate.
ROLE_PHRASE = re.compile(r"^\s*(?:plays?|play|has|have|is|are)\s+(?:an?\s+)?"
                         r"(?:vital|key|important|crucial|critical|major|central|essential|"
                         r"significant|pivotal)?\s*roles?\s+in\b", re.IGNORECASE)

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9\-]*")
_DROP_CAP = 20000
_DROPS: list = []


def guard_enabled(flag: Optional[bool] = None) -> bool:
    """``None`` -> the registered ``EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD`` default, resolved at CALL time.

    Goes through ``resolve_flag`` rather than ``os.environ``: ``tests/test_flag_resolver_wiring.py``
    hard-fails on a registered flag read directly from the environment, because a pin that bypasses
    the resolver is inert."""
    if flag is not None:
        return bool(flag)
    from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag  # noqa: PLC0415 (call-time)
    return resolve_flag("EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD",
                        FLAG_DEFAULTS["EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD"])


def retype_arm_enabled(flag: Optional[bool] = None) -> bool:
    """ARM 3. Separate flag because its evidence is 1 wrong / 5 unsure — see the module docstring."""
    if flag is not None:
        return bool(flag)
    from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag  # noqa: PLC0415 (call-time)
    return resolve_flag("EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD_RETYPE",
                        FLAG_DEFAULTS["EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD_RETYPE"])


def next_token_after(sentence: str, end: int) -> Optional[str]:
    """The next alphabetic token, ONLY if it is directly adjacent — separated from the span by
    nothing but spaces/hyphens. A token behind a comma, bracket or another word is not a head noun
    of this span, and treating it as one is how a narrow guard turns into a broad one."""
    if end is None or end < 0 or end > len(sentence):
        return None
    m = _TOKEN.search(sentence, end)
    if not m:
        return None
    gap = sentence[end:m.start()]
    if gap.strip(" -‐‑‒–—") != "":
        return None
    if len(gap) > 2:
        return None
    return m.group(0).lower()


def prev_token_before(sentence: str, start: int) -> Optional[str]:
    """The preceding alphabetic token, ONLY if directly adjacent (spaces/hyphens between).
    Mirrors ``next_token_after``; the same adjacency fence applies for the same reason."""
    if start is None or start <= 0 or start > len(sentence):
        return None
    head = sentence[:start]
    toks = list(_TOKEN.finditer(head))
    if not toks:
        return None
    m = toks[-1]
    gap = head[m.end():]
    if gap.strip(" -‐‑‒–—") != "" or len(gap) > 2:
        return None
    return m.group(0).lower()


@functools.lru_cache(maxsize=1)
def _mirror_class_index() -> dict:
    """surface_lower -> {node_class}. Read once from the CANONICAL mirror.

    Used only by ARM 7b, to ask whether the OTHER conjunct of a coordination is itself a grounded
    surface of the same class. Loaded lazily so importing this module stays free."""
    import sqlite3
    from src.config import CANONICAL_MIRROR
    idx: dict = {}
    try:
        con = sqlite3.connect(CANONICAL_MIRROR)
        for nc, s in con.execute("select node_class, surface_lower from grounding"):
            idx.setdefault(s, set()).add(nc)
        con.close()
    except Exception:          # a missing mirror makes ARM 7b inert, never permissive
        return {}
    return idx


def default_same_class_surface(text: str, node_class: str) -> bool:
    """Is ``text`` a grounded surface of ``node_class`` in the canonical mirror?"""
    return node_class in _mirror_class_index().get((text or "").strip().lower(), ())


def _leading_candidates(s: str) -> list:
    """Progressively SHORTER noun-phrase candidates from the start of `s` (4 tokens down to 1).

    Trying only the 4-token form silently missed real coordinations — "…and energy metabolism was
    enriched" yields "energy metabolism was enriched", which is not a surface, while the true peer
    "energy metabolism" is. Every length is offered and the caller takes the first that grounds."""
    toks = [m.group(0) for m in _TOKEN.finditer(s)][:4]
    # Floor of two tokens. A single-token peer is NOT safe: "…biosynthesis and
    # TRANSPORT pathways" yields the 1-token peer "transport", which IS a grounded
    # Pathway surface, and firing on it deletes E143 — an expert ACCEPT. Measured.
    return [" ".join(toks[:k]).lower().strip() for k in range(len(toks), 1, -1)]


def _trailing_candidates(s: str) -> list:
    """Progressively shorter noun-phrase candidates from the END of `s` (4 tokens down to 1)."""
    toks = _TOKEN.findall(s)[-4:]
    return [" ".join(toks[i:]).lower().strip() for i in range(len(toks) - 1)]


def classify(surface: str, node_class: Optional[str], sentence: str, end: int, *,
             retype: Optional[bool] = None, start: Optional[int] = None,
             same_class_surface=None) -> Optional[tuple]:
    """Return ``(arm, token, reason)`` if this span's binding is falsified by an adjacent token,
    else ``None``. Pure; no I/O; safe to call per span.

    ``start`` enables ARM 4 (left-side negation). It is optional so existing callers that only
    have ``end`` keep working unchanged rather than silently losing the right-side arms."""
    cls = str(node_class or "")

    # ARM 8 — `anti-X` PREFIX — built, measured, vetoed 2026-08-06. NOT SHIPPED.
    # The idea: "anti-PD-1 therapy" names an antibody, not the receptor, and the hyphen makes it
    # unambiguous. It catches E046 — and drops two expert accepts:
    #     E048 `anti-CTLA4 and/or PD-1 ... treatments`            -> marked CORRECT
    #     E179 `Anti-PD-1 immunotherapy (Nivolumab, durvalumab)`  -> marked CORRECT
    # The expert accepts the SAME construction in two sentences and rejects it in a third, so
    # `anti-` is not a discriminator at all — it is TIER-2 context. Recall control 130/130 -> 128/130.
    # Kept as a comment rather than a flag: there is no configuration that clears the veto.

    if start is not None and cls in INVERTING_LEFT_CLASSES:
        toks = [m.group(0).lower() for m in _TOKEN.finditer(sentence[:start])]
        prv = prev_token_before(sentence, start)

        # ARM 9 — a COMPOUND QUALIFIER immediately precedes the span ("T2DM-ASSOCIATED glucose
        # homeostasis", "LPS-INDUCED inflammation"). The `<X>-associated|induced|related|mediated|
        # dependent` construction is the standard biomedical way of naming a qualified, more
        # specific concept, so the bare span is a span defect. The hyphen lives INSIDE the
        # qualifier token, which is what makes this narrow: a free-standing adjective does not
        # fire, so E014 `Deregulated serine metabolism` (an expert ACCEPT) survives.
        if prv and "-" in prv and prv.rsplit("-", 1)[-1] in QUALIFIER_SUFFIXES:
            return ("compound_qualifier", prv,
                    f"{cls} span {surface!r} is immediately preceded by the compound qualifier "
                    f"{prv!r}; the sentence names a QUALIFIED, more specific concept and the bare "
                    f"span is a span defect")

        # ARM 11 — the span is acted ON by pathways, so it is not itself the pathway.
        nxt2 = next_token_after(sentence, end)
        if nxt2 in VIA_TOKENS:
            tail = _TOKEN.findall(sentence[end:end + 60].lower())
            if any(t in ("pathway", "pathways", "mechanism", "mechanisms") for t in tail[:5]):
                return ("acted_on_via_pathway", nxt2,
                        f"{cls} span {surface!r} is followed by {nxt2!r} + 'pathway(s)'; the "
                        f"sentence says a pathway acts ON this, so this is the EFFECT, not the "
                        f"pathway")

        # ARM 13 — "<cytokine> production" is about the mediator, not a pathway.
        if same_class_surface is not None:
            sw = _TOKEN.findall(surface.lower())
            if len(sw) >= 2 and sw[-1] in CYTOKINE_EVENT_HEADS:
                stem = " ".join(sw[:-1])
                if same_class_surface(stem, "Cytokine"):
                    return ("cytokine_event", sw[-1],
                            f"{cls} span {surface!r} is a <Cytokine> {sw[-1]} event — {stem!r} is a "
                            f"grounded Cytokine surface. The sentence is about the MEDIATOR, which "
                            f"has its own node class and UniProt identity; typing the event as a "
                            f"Pathway asserts a mechanism the sentence does not name")

        # ARM 12 — textbook role statement, asserts no mechanism.
        if ROLE_PHRASE.match(sentence[end:end + 60]):
            return ("textbook_role", "plays a role in",
                    f"{cls} span {surface!r} is the subject of a textbook role statement "
                    f"('plays a ... role in'); no mechanism is asserted")

        # ARM 5 — tissue/cell-type qualifier: the sentence names a tissue-specific process.
        if prv in ANATOMICAL_LEFT:
            return ("anatomical_left", prv,
                    f"{cls} span {surface!r} is immediately preceded by the tissue/cell qualifier "
                    f"{prv!r}; the sentence names a tissue-SPECIFIC process and the bare span is a "
                    f"span defect (the project documentation: a more specific name present in the sentence is a "
                    f"span defect, WRONG either side)")
        if prv in ANATOMICAL_HEADS and len(toks) >= 2 and toks[-2] in ANATOMICAL_LEFT:
            return ("anatomical_left", f"{toks[-2]} {prv}",
                    f"{cls} span {surface!r} is preceded by the cell-type qualifier "
                    f"{toks[-2]} {prv!r}; tissue-specific process, bare span is a span defect")

        # ARM 6 — a negation reaching the span through a preposition: "a DECLINE IN x".
        if prv in INVERTING_PREPS and len(toks) >= 2 and toks[-2] in INVERTING_LEFT:
            return ("inverting_left_prep", f"{toks[-2]} {prv}",
                    f"{cls} span {surface!r} is negated through a preposition "
                    f"({toks[-2]} {prv}); the CURIE denotes the intact process, so the binding "
                    f"asserts the INVERSE")

        # ARM 7b — COORDINATION, REFINED. Fires only when the OTHER conjunct is itself a grounded
        # surface of the SAME node class, i.e. the sentence names a genuine PAIR of same-kind
        # entities and the bare conjunct is a fragment of that pair. That extra condition is what
        # the blanket version (ARM 7, vetoed below) lacked:
        #     "learning AND memory"                     -> memory IS a Pathway surface  => fires
        #     "amino acid biosynthesis AND transport pathways" -> not a Pathway surface => silent
        # `same_class_surface` is injected so this stays pure and testable; without it the arm is
        # inert rather than silently permissive.
        if same_class_surface is not None:
            nxt_c = next_token_after(sentence, end)
            if nxt_c in COORD_TOKENS:
                after = sentence[end:]
                m = re.search(r"\b(?:and|or)\b\s+(.{2,60})", after, re.IGNORECASE)
                peer = next((c for c in _leading_candidates(m.group(1))
                             if same_class_surface(c, cls)), None) if m else None
                if peer:
                    return ("coordinated_same_class", f"and {peer}",
                            f"{cls} span {surface!r} is coordinated with {peer!r}, which is itself "
                            f"a grounded {cls} surface; the sentence names the PAIR and the bare "
                            f"conjunct is a fragment of it")
            if prv in COORD_TOKENS:
                before = sentence[:start]
                m = re.search(r"(.{2,60}?)\s+\b(?:and|or)\b\s*$", before, re.IGNORECASE)
                peer = next((c for c in _trailing_candidates(m.group(1))
                             if same_class_surface(c, cls)), None) if m else None
                if peer:
                    return ("coordinated_same_class", f"{peer} and",
                            f"{cls} span {surface!r} is coordinated with {peer!r}, which is itself "
                            f"a grounded {cls} surface; bare conjunct is a fragment of the pair")

        # ARM 7 — COORDINATION (blanket) — built, measured, and vetoed 2026-08-06. NOT SHIPPED.
        # The idea: a span adjacent to "and"/"or" is one conjunct of a coordinated noun phrase, so
        # the bare conjunct is a fragment ("learning AND memory", "starch AND sucrose metabolism").
        # It catches 3 of the residual errors — and it drops two bindings the expert marked correct:
        #     E143 `amino acid biosynthesis`        in "amino acid biosynthesis AND transport pathways"
        #     E193 `Hepatic stellate cell activation` in "...activation AND senescence induced by..."
        # Recall control 130/130 -> 128/130. A conjunct of a coordination is very often still a
        # complete, correct entity; the coordination says nothing about whether THIS conjunct is
        # one. Per the project documentation a false DROP is permanent and invisible, so a 3-for-2 trade is
        # refused outright. Kept as a comment, not a flag, because there is no configuration of it
        # that clears the veto.

    # ARM 4: a left negation falsifies the binding regardless of what follows.
    if start is not None and cls in INVERTING_LEFT_CLASSES:
        prv = prev_token_before(sentence, start)
        if prv in INVERTING_LEFT:
            return ("inverting_left", prv,
                    f"{cls} span {surface!r} is immediately preceded by {prv!r}; the sentence "
                    f"describes the IMPAIRED form while the bare span's CURIE denotes the intact "
                    f"process, so the binding asserts the INVERSE")
    nxt = next_token_after(sentence, end)
    if not nxt:
        return None
    if nxt in INVERTING_HEADS and cls in INVERTING_CLASSES:
        return ("inverting", nxt,
                f"{cls} span {surface!r} is immediately negated by {nxt!r}; the bare span's CURIE "
                f"denotes the intact process, so the binding asserts the INVERSE of the sentence")
    if nxt in GENIC_HEADS and cls in GENIC_CLASSES:
        return ("genic", nxt,
                f"{cls} span {surface!r} is immediately followed by {nxt!r}; the sentence is about "
                f"the GENE, and the evidence graph models no Gene class (mirror holds 0 HGNC rows), so the "
                f"mention is out of scope rather than a protein node")
    if retype_arm_enabled(retype) and nxt in RETYPE_HEADS and cls in RETYPE_CLASSES:
        return ("retype_pathway", nxt,
                f"{cls} span {surface!r} is immediately followed by {nxt!r}; the entity named is "
                f"the PATHWAY, not the receptor (span-extent defect)")
    return None


def divert_adjacent_head_spans(sentences: list, per_sentence_spans: list, *,
                               enabled: Optional[bool] = None,
                               retype: Optional[bool] = None) -> tuple:
    """Drop spans whose binding the immediately-following token falsifies.

    ``per_sentence_spans[i]`` holds the spans for ``sentences[i]`` — the shape every extraction
    builder already passes to ``group_pairs_by_distinct``. Returns ``(filtered_spans, dropped)``.

    Mirrors ``divert_attributed_spans`` / ``divert_abbrev_mismatch_spans`` so all three prefilters
    compose at the one chokepoint and none needs a per-entry-point wiring."""
    if not guard_enabled(enabled):
        return per_sentence_spans, []
    out, dropped = [], []
    for sent, spans in zip(sentences, per_sentence_spans):
        keep = []
        for sp in spans:
            cls = getattr(sp, "node_class", None)
            cls = getattr(cls, "value", cls)
            end = getattr(sp, "end", None)
            st = getattr(sp, "start", None)
            surf = getattr(sp, "surface", None) or getattr(sp, "text", "") or ""
            hit = (classify(surf, cls, sent, end, retype=retype, start=st,
                            same_class_surface=default_same_class_surface)
                   if end is not None else None)
            if hit is None:
                keep.append(sp)
            else:
                arm, head, reason = hit
                dropped.append({
                    "gate": "adjacent_head_guard", "arm": arm, "surface": surf,
                    "node_class": cls, "grounding": getattr(sp, "grounding", None),
                    "head_noun": head, "reason": reason, "sentence": sent[:300],
                })
        out.append(keep)
    return out, dropped


def record_drops(pmid: str, drops: list) -> None:
    """Append this paper's drop records to the process-level sink (bounded)."""
    if len(_DROPS) >= _DROP_CAP:
        return
    for d in drops:
        _DROPS.append({"pmid": pmid, **d})


def drain_drops() -> list:
    """Return every captured drop and CLEAR the sink. An empty list after a full extraction run
    means the gate never fired — which is the wiring test, because a gate that drops nothing and a
    gate that is never called look identical otherwise."""
    out = list(_DROPS)
    _DROPS.clear()
    return out

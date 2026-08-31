r"""Abbreviation-aware, offset-preserving sentence segmentation (domino C-2a).

The legacy ``src.text_ner_minerva.split_sentences`` uses a naive
``re.split(r"(?<=[.!?])\s+", text)`` scissors whose only guard fires when a genus
abbreviation is its *own* chunk.  A mid-sentence ``"the OPS from S. algae BrY [30]"``
therefore orphans ``"algae BrY [30] …"`` as a bogus unit, and >100-word sentences are
window-sliced with a 70-word stride so the *same* pair can be emitted from two
overlapping windows and no chunk is a verbatim substring of the source.

This module replaces the scissors with a boundary detector built from two layers:

1. **General SBD** — ``pysbd`` when importable (large abbreviation list, robust on
   scientific prose), otherwise a self-contained rule-based scanner.  Both return
   *character offsets* into the original text so every unit is a contiguous substring.
2. **Protected-token veto** — a domain-aware rule layer that *merges back* any boundary
   sitting immediately after a genus abbreviation (``S.``), a scientific abbreviation
   (``sp.``, ``spp.``, ``et al.``, ``e.g.``, ``i.e.``, ``Fig.`` …) or a decimal /
   EC-number (``4.5``, ``3.5.1.24``).  This is a *generalising* mechanism (a
   protected-token set + digit-context test), NOT a per-case deny-list — ``pysbd``
   mishandles e.g. ``"Clostridium sp. was …"`` and the veto corrects the whole class.

Long units are then split **offset-based** on clause boundaries (``;`` and enumerated
``, and …`` runs) and, only as a last resort, into *non-overlapping* word windows —
so verbatim provenance is preserved and no pair spans two windows.

Everything here is pure/deterministic and adds no required dependency: ``pysbd`` is
used opportunistically and the rule backend is always available.
"""
from __future__ import annotations

import re

from src.hyperparams_config import FLAG_DEFAULTS, HP, resolve_flag

# Multi-letter scientific abbreviations whose trailing period must NOT end a
# sentence.  Stored WITH the trailing dot, lowercased.  Generalises the class;
# extend here only for genuinely new abbreviation *shapes*, never for one-off
# false splits (that would be the deny-list pattern the spec rejects).
PROTECTED_MULTI_ABBREVS: frozenset[str] = frozenset(
    {
        # taxonomy
        "sp.", "spp.", "subsp.", "var.", "str.", "cf.",
        # reference / citation prose
        "al.", "et.", "e.g.", "i.e.", "viz.", "etc.", "vs.", "ca.", "approx.",
        "fig.", "figs.", "tab.", "eq.", "eqs.", "ref.", "refs.", "no.", "nos.",
        "vol.", "pp.", "chap.", "sec.",
        # titles / units commonly abutting a capital
        "dr.", "prof.", "mr.", "mrs.", "ms.", "st.", "jr.", "sr.",
    }
)

# Characters that may sit between a terminal period and the trailing whitespace
# (closing quote / bracket) without changing the boundary decision.
_CLOSERS = "\"'’”)]}"

# A candidate boundary: terminal punctuation, optional closers, whitespace, then
# a char that plausibly *starts* a new sentence (capital, digit, or an opener).
# Requiring an upper-ish start is conservative: scientific sentences are
# capitalised, so a lowercase continuation is treated as a missed abbreviation
# (keep verbatim) rather than a break.
_CANDIDATE = re.compile(
    # (a) ordinary terminator: .!? + closers + whitespace + an opener
    r"[.!?]+[" + re.escape(_CLOSERS) + r"]*\s+(?=[A-Z0-9(\[\"'“‘])"
    # (b) TERMINATOR + bare superscript citation. JATS <xref> is unwrapped, which is
    # deliberate — the citation number stays visible and evidence-traceable. But a superscript
    # reference loses its markup and lands flush against the period: "…inactivation of STAT3.45 The
    # aforementioned…" is TWO sentences with the citation "45" glued to the first. Pattern (a)
    # cannot see it, because the period is followed by digits rather than whitespace, so the two
    # sentences were served to an expert as one (kit item E188).
    # Bounded to 1–3 digits so a decimal ("4.5 Grams were added") is not swallowed, and it requires
    # a following capitalised word, which a decimal continuation does not have.
    # The lookbehind is deliberately PERMISSIVE ([A-Za-z0-9], not [A-Za-z]) because in "STAT3.45"
    # the character before the period is a DIGIT. Discrimination is left to
    # `_is_protected_period`, whose decimal branch already walks back over the digit run and asks
    # whether a LETTER precedes it — "STAT3" yes (a token, so this is a boundary), "4" no (a real
    # number, so it stays protected). One rule, checked in one place, rather than two half-rules
    # that can disagree.
    r"|(?<=[A-Za-z0-9])\.\d{1,3}(?:,\d{1,3})*(?=\s+[A-Z][a-z])"
)

_WORD = re.compile(r"\S+")


def _is_protected_period(text: str, k: int) -> bool:
    """True when ``text[k]`` (a ``.``) is part of a protected token and must NOT
    act as a sentence boundary: a decimal/EC-number dot, a single-letter genus
    abbreviation, or a member of :data:`PROTECTED_MULTI_ABBREVS`."""
    if k < 0 or k >= len(text) or text[k] != ".":
        # '!' and '?' are never abbreviation marks → always a real boundary.
        return False

    # Decimal / EC-number: digit . digit  (e.g. 4.5, 3.5.1.24).
    #
    # The digit run must be a standalone number. "STAT3.45 The aforementioned..." is a real
    # sentence boundary wearing a decimal's clothes: `45` is a SUPERSCRIPT CITATION that lost its
    # markup, and `3.4` matches digit-period-digit, so the boundary was protected and two sentences
    # were served to an expert as one. Found in the kit at E188.
    #
    # The discriminator is what precedes the digit run: in "4.5" or "3.5.1.24" it is a space or the
    # start of the string; in "STAT3.45" it is a LETTER, which means the digit is part of an
    # alphanumeric token (a gene name, a protein, a strain), not a number. A period after such a
    # token followed by a citation digit is a boundary, not a decimal point.
    if k > 0 and k + 1 < len(text) and text[k - 1].isdigit() and text[k + 1].isdigit():
        d = k - 1
        while d > 0 and text[d - 1].isdigit():
            d -= 1
        if not (d > 0 and text[d - 1].isalpha()):
            return True

    # Single-letter genus / initial abbreviation: the maximal *letter* run ending
    # at k-1 is exactly one uppercase letter ("S.", "B.", "R.").
    j = k
    while j > 0 and text[j - 1].isalpha():
        j -= 1
    letters = text[j:k]
    if len(letters) == 1 and letters.isupper():
        return True

    # Multi-letter abbreviation: the maximal run of letters+internal dots ending
    # at k, lowercased, e.g. "e.g." / "sp." / "al.".
    m = j
    while m > 0 and (text[m - 1].isalpha() or text[m - 1] == "."):
        m -= 1
    token = (text[m:k] + ".").lower()
    if token in PROTECTED_MULTI_ABBREVS:
        return True
    # Also handle a bare tail after an internal dot (".g." from a longer run):
    tail = token.rsplit(".", 2)
    if len(tail) >= 2:
        short = (tail[-2] + ".").lower()
        if short in PROTECTED_MULTI_ABBREVS:
            return True
    return False


def _strip_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Trim leading/trailing whitespace from an offset span WITHOUT breaking the
    substring invariant (the returned slice is still contiguous in ``text``)."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


# Layer 1 — general sentence-boundary offsets
def _pysbd_spans(text: str) -> list[tuple[int, int]] | None:
    try:
        import pysbd  # type: ignore
    except Exception:
        return None
    try:
        seg = pysbd.Segmenter(language="en", clean=False, char_span=True)
        spans = [(ts.start, ts.end) for ts in seg.segment(text)]
    except Exception:
        return None
    # pysbd occasionally returns spans that do not tile the source exactly; keep
    # only well-formed, source-consistent spans.
    return [(s, e) for (s, e) in spans if 0 <= s < e <= len(text)]


def _rule_spans(text: str) -> list[tuple[int, int]]:
    """Self-contained rule-based SBD (fallback when pysbd is unavailable)."""
    spans: list[tuple[int, int]] = []
    prev = 0
    for m in _CANDIDATE.finditer(text):
        # index of the last terminal punctuation char in the matched run
        k = m.start()
        while k + 1 < m.end() and text[k + 1] in ".!?":
            k += 1
        if _is_protected_period(text, k):
            continue
        spans.append((prev, m.end()))
        prev = m.end()
    if prev < len(text):
        spans.append((prev, len(text)))
    return spans or [(0, len(text))]


# A sentence may NEVER end on " X." — whitespace, one capital letter, a period. Operator rule,
# 2026-07-27. `_is_protected_period` already vetoes this boundary, so in the CURRENT pipeline this
# is unreachable; it exists because the rule was violated anyway, in the Jul-14 gold, producing
# "...host response to LPS of L." (source: "LPS of L. pneumophila"). Whatever layer did that —
# an older segmenter, a chunker, a truncation — a boundary predicate cannot stop it, because the
# predicate is consulted at CUT time and the damage can be introduced afterwards.
#
# This is a post-condition, not a predicate. It inspects the RESULT and repairs it, so it holds
# regardless of which layer produced the tail. That is the whole point: the same defect class has
# now been introduced by three different upstream layers, and only an invariant on the output
# catches all three. A single capital + period at the very end of a sentence is a genus/initial
# abbreviation whose epithet was severed — never a real terminator.
_TRAILING_INITIAL = re.compile(r"(?:^|\s)[A-Z]\.\s*$")


def ends_mid_abbreviation(sentence: str) -> bool:
    """True when ``sentence`` ends on a severed genus/initial abbreviation (" L.", " E.").

    Exposed as a public predicate so audits and kit builders can assert the invariant on stored
    text they did not segment themselves — the gold defect was only visible that way."""
    return bool(_TRAILING_INITIAL.search(sentence or ""))


# Terminator + bare superscript citation, INSIDE an already-emitted span.
# `_CANDIDATE` handles this for the rule scanner, but `segment_sentence_spans` prefers **pysbd**
# whenever it is importable — so the rule scanner is the FALLBACK, not the production detector, and
# a fix applied only there is inert in production. (Recorded because I made exactly that mistake:
# `_rule_spans` split E188 correctly while `segment_sentences` still returned one unit.)
# Applying it as a post-condition over the emitted spans makes it backend-independent.
# Multi-citation runs ("…IBD.21,23,74 In contrast…") are the same defect with a comma list; the
# single-number form missed them, found on kit item E073.
_CITATION_BOUNDARY = re.compile(r"(?<=[A-Za-z0-9])\.\d{1,3}(?:,\d{1,3})*(?=\s+[A-Z][a-z])")


def _split_citation_boundaries(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Split any span whose interior holds a terminator glued to a superscript citation.

    "…inactivation of STAT3.45 The aforementioned research…" is two sentences: the reference marker
    `45` lost its `<xref>` markup and sits flush against the period, so no backend sees whitespace
    after the terminator. `_is_protected_period` still arbitrates, which is what keeps a genuine
    decimal ("4.5 Grams were added") intact — the digit run there is preceded by a space, not by a
    letter."""
    out: list[tuple[int, int]] = []
    for s, e in spans:
        cut = s
        for m in _CITATION_BOUNDARY.finditer(text, s, e):
            if _is_protected_period(text, m.start()):
                continue
            if m.end() <= cut:
                continue
            out.append((cut, m.end()))
            cut = m.end()
        out.append((cut, e))
    return [(a, b) for a, b in out if a < b]


def _merge_protected_boundaries(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Veto layer: merge adjacent spans whose boundary period is protected, AND enforce the
    never-end-on-" X." post-condition by merging such a span into its successor."""
    if not spans:
        return spans
    merged: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        # terminal punctuation of the previous span = last .!? in [ps, pe)
        k = -1
        for i in range(pe - 1, ps - 1, -1):
            if text[i] in ".!?":
                k = i
                break
        if (k != -1 and _is_protected_period(text, k)) or ends_mid_abbreviation(text[ps:pe]):
            merged[-1] = (ps, e)  # offset-safe merge
        else:
            merged.append((s, e))
    return merged


# Layer 2 — offset-based clause splitting for over-long units
def _wc(text: str, s: int, e: int) -> int:
    return len(_WORD.findall(text[s:e]))


# `_ENUM` fires on six words that are NOT one linguistic object, and treating them as one is what
# made the first version of the enumeration guard over-fire. Measured over 223,862 distinct sentences
# from 1,200 real corpus documents:
#
#   conj      kept   suppressed   rate     what it actually is
#   and      8,882      35,794   80.1%     COORDINATING — closes a list ("A, B, and C")
#   or         291       1,646   85.0%     COORDINATING — same
#   but      1,583       1,567   49.8%     CONTRASTIVE — joins two clauses
#   while    1,349       1,734   56.2%     CONTRASTIVE
#   whereas    648         800   55.3%     CONTRASTIVE
#   in       1,947       1,155   37.2%     PREPOSITIONAL — not a coordinator at all
#
# The enumeration test asks "did a depth-0 comma already occur?", which is only evidence of a LIST
# for a coordinating conjunction. For a contrastive one the earlier comma is an introductory phrase
# or an appositive, so the test fired on ~4,100 cuts it had no business touching — and the inspected
# false suppressions cluster exactly there ("...compared to the healthy controls, while the IL-10 was
# decreased..." is a genuine clause boundary). Restricting the enumeration arm to `and`/`or` keeps
# the 80-85% suppression where it is correct and returns the contrastive cuts.
#
# `in` is left cutting for now and is FLAGGED, not fixed: ", in " introduces a prepositional phrase
# and is almost certainly not a clause delimiter at all, but removing it from `_ENUM` changes the
# tiling of 3,102 measured cuts and needs its own two-arm measurement rather than a same-diff guess.
_COORDINATING = frozenset({"and", "or"})
_CONJ_AT = re.compile(r",\s+(and|or|but|while|whereas|in)\s+", re.I)


def _is_coordinating(text: str, m: re.Match) -> bool:
    """Is this `_ENUM` match a list-closing coordinator (`and`/`or`) rather than a clause joiner?"""
    cm = _CONJ_AT.match(text, m.start())
    return bool(cm) and cm.group(1).lower() in _COORDINATING


def _depth_at(text: str, s: int, pos: int) -> int:
    """Net bracket nesting depth at ``pos``, counting from ``s``."""
    d = 0
    for ch in text[s:pos]:
        if ch in "([{":
            d += 1
        elif ch in ")]}":
            d = max(0, d - 1)
    return d


def _split_on_pattern(text: str, s: int, e: int, pattern: re.Pattern[str],
                      *, enum_guard: bool = False) -> list[tuple[int, int]]:
    """Cut ``text[s:e]`` at every ``pattern`` match, gaplessly.

    ``enum_guard`` (used for ``_ENUM``, never for ``_SEMI``) suppresses two cut classes that
    were Measured to sever real sentences on operator-supplied corpus cases:

    1. **Inside brackets.** ``"...(including Clostridia, Tenericutes, Proteus, Shigella,
       Prevotella, and Aerobacter)."`` — the ``, and `` sits at paren depth 1, so cutting there
       emits ``"...Prevotella"`` and strands ``"Aerobacter)."``. A cut inside a delimited region is
       never a clause boundary.
    2. **The tail of a coordinated list.** ``"...regulating energy homeostasis, insulin
       sensitivity, and the expression of the genes involved in lipogenesis"`` — the ``, and ``
       closes a three-item enumeration, and cutting it truncates the sentence at
       ``"insulin sensitivity"``. Signature: a depth-0 comma already occurred in this segment, so
       the conjunction is coordinating list items rather than joining independent clauses.

     The guard is deliberately NARROW. ``"...development of metabolic syndrome, but the role of
    intestinal dendritic cells (DCs) in this context is incompletely understood."`` has NO earlier
    is the arm §2c requires be measured rather than assumed: the convention "``, and`` joins
    clauses" is violated exactly where the corpus writes enumerations, which is most of the time.
"""
    out: list[tuple[int, int]] = []
    prev = s
    for m in pattern.finditer(text, s, e):
        cut = m.end()
        if cut <= prev or cut >= e:
            continue
        if enum_guard:
            if _depth_at(text, s, m.start()) > 0:
                continue                                  # (1) inside a bracketed region
            if _is_coordinating(text, m):                 # (2) closes an enumeration -- and/or ONLY
                seg = text[prev:m.start()]
                if "," in seg and _depth_at(text, prev, prev + seg.index(",")) == 0:
                    continue
        out.append((prev, cut))
        prev = cut
    out.append((prev, e))
    return [(a, b) for (a, b) in (_strip_span(text, a, b) for a, b in out) if a < b] or [(s, e)]


def _word_windows(text: str, s: int, e: int, max_words: int) -> list[tuple[int, int]]:
    """Non-overlapping word windows (stride == max_words) as an offset-based last
    resort, so no downstream pair is emitted from two overlapping windows."""
    words = list(_WORD.finditer(text[s:e]))
    if len(words) <= max_words:
        a, b = _strip_span(text, s, e)
        return [(a, b)] if a < b else []
    out: list[tuple[int, int]] = []
    for i in range(0, len(words), max_words):
        chunk = words[i : i + max_words]
        a = s + chunk[0].start()
        b = s + chunk[-1].end()
        a, b = _strip_span(text, a, b)
        if a < b:
            out.append((a, b))
    return out


# clause delimiters, in escalation order: semicolons, then enumerated runs.
_SEMI = re.compile(r";")
_ENUM = re.compile(r",\s+(?:and|or|but|while|whereas|in)\s+")


def clause_spans(text: str, start: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    """Partition ``text[start:end]`` into a **gapless, contiguous** tiling of clause
    offset spans, cut on the same delimiters the long-unit splitter uses (``;`` and
    enumerated ``, and/or/but/while/whereas/in`` runs).

    Unlike :func:`_clause_split`, there is NO word-count gate and NO whitespace
    trimming of the tiles — every character of ``[start:end]`` belongs to exactly one
    clause, so any entity offset can be located in O(log n). The delimiter run is kept
    with the PRECEDING clause. Always returns at least one span covering the whole
    input. ``text[s:e]`` is each clause's verbatim source slice.

    Because the cut is at ``m.end()``, a clause tile ENDS with the delimiter run that
    produced it — ``"... short-chain fatty acids, and "``. That is correct for the tiling
    (gapless, every offset locatable), but wrong for a stored provenance string: it reads
    as an incomplete thought. Callers that MATERIALIZE a tile into text must pass it
    through :func:`trim_enum_delimiter`; the tiling itself is deliberately untouched so
    span arithmetic and every keep/drop decision stay byte-identical.
"""
    if end is None:
        end = len(text)
    # The enumeration guard lives here too, and this is the site that actually fired on the
    # operator's corpus cases. `segment_sentence_spans` only reaches `_ENUM` via
    # `_clause_split`, i.e. for units over SEGMENTER_MAX_WORDS=100 — but all three reported
    # truncations were 33-45 word sentences, so they were cut HERE, by `provenance_scope="clause"`.
    # Diagnosing this from the segmenter alone would have found nothing; the reproduction had to be
    # run against `clause_spans` directly. See `_split_on_pattern` for the two suppressed classes.
    guarded = resolve_flag("EVIDENCE_GRAPH_ENUM_GUARD", FLAG_DEFAULTS["EVIDENCE_GRAPH_ENUM_GUARD"])
    cuts: set[int] = set()
    for pattern in (_SEMI, _ENUM):
        for m in pattern.finditer(text, start, end):
            c = m.end()
            if not (start < c < end):
                continue
            if guarded and pattern is _ENUM:
                if _depth_at(text, start, m.start()) > 0:
                    continue                                   # inside a bracketed region
                if _is_coordinating(text, m):
                    prior = max([x for x in cuts if x <= m.start()], default=start)
                    seg = text[prior:m.start()]
                    if "," in seg and _depth_at(text, prior, prior + seg.index(",")) == 0:
                        continue                               # closes an enumeration
            cuts.add(c)
    bounds = [start, *sorted(cuts), end]
    spans = [(a, b) for a, b in zip(bounds, bounds[1:]) if a < b]
    return spans or [(start, end)]


# the trailing half of `_ENUM`/`_SEMI` left on a clause tile by `clause_spans`.
_TRAILING_DELIM = re.compile(r"(?:,\s+(?:and|or|but|while|whereas|in)|;)\s*$", re.IGNORECASE)


def trim_enum_delimiter(text: str) -> str:
    """Strip the clause delimiter that :func:`clause_spans` leaves on a tile's tail.

    ``"...produce acetate, propionate, and "`` -> ``"...produce acetate, propionate"``.
    Only the delimiter THIS module introduced is removed, so no source content is lost;
    it is applied at materialization, never to the offsets.

    Runs to a FIXED POINT, because a tile can end in a delimiter RUN: `_SEMI` and `_ENUM`
    both cut, so ``"...acetate, whereas, and "`` needs two passes. A single anchored
    `sub` left 35 such tails per 400,000 pool rows -- rare, but they are exactly the
    dangling strings this function exists to remove, and a half-trimmed tail is the same
    incomplete-thought defect one delimiter shorter."""
    out = text.strip()
    while True:
        nxt = _TRAILING_DELIM.sub("", out).rstrip()
        if nxt == out:
            return out
        out = nxt


# Mid-clause tile repair — the OVER-SPLIT post-condition
# The defect this exists for, and why nothing already here caught it.
#
# Every guard above this line detects OVER-MERGING: two sentences left joined
# (`_split_citation_boundaries`), or a boundary that should not have fired
# (`_merge_protected_boundaries`). the project documentation measures that class and only that
# class. This is the mirror image — ONE sentence cut into fragments — and the existing detectors are
# structurally blind to it because they scan for joins, not for tears.
#
# The first sentence is 111 words, so `_clause_split` fires (SEGMENTER_MAX_WORDS=100) and `_ENUM`
# tiles it mid-clause. `Rhizobium etli`'s provenance became:
#
#     "a keto-sugar, 2-acetamido-2,6-dideoxy-d-xylo-hexos-4-ulose, previously found only in the LPS
#      of the mutant strain Rhizobium etli CE166 as the junction point of the OPS to the core [31],
#      and"
#
# — lowercase start, dangling ", and", and an unbalanced ")" in the sibling tile. That string is
# NOT a sentence the paper contains as a thought; it is one this module manufactured. On a
# provenance-gated graph whose entire novelty claim is "PMID + verbatim sentence", emitting a
# fabricated thought unit is the most expensive defect shape available, because the SHA still
# verifies — the substring really is in the source. Verbatim is necessary and not sufficient.
#
# TWO PREDICATES, both pure form, no domain knowledge, no LLM:
#   * a tile starting with a lowercase letter did not start a clause (the codebase already leans on
#     this asymmetry in `_CANDIDATE`);
#   * a tile holding more closers than openers was cut inside a delimited region.
# Anything requiring "does this fragment actually ASSERT the relation" is NOT here — that is
# sentence-scope semantics and belongs to the LLM tier (§3.4's jointly-nonsense class).
#
# Repair is by merge-back, never by drop: §3's negative-space rule makes a silent deletion the one
# unrecoverable move, and the merged span stays a contiguous verbatim slice so the provenance
# invariant holds by construction. The cost is that a repaired unit can exceed `max_words` — which
# is the correct trade: `max_words` bounds LENGTH, and a bounded-but-fabricated sentence is worse
# than a long true one.
_TILE_OPENERS = {")": "(", "]": "[", "}": "{"}
_TERMINATORS = ".!?"

# A citation marker orphaned onto the HEAD of the following sentence: "...inflammation.[ 73 ] Bile
# acids further contribute..." segments with `[ 73 ]` leading the SECOND unit, because the terminator
# precedes the bracket. The bracket belongs to the sentence that earned the citation. Tolerates the
# space-injected form ("[ 73 ]") because the shipped JATS flatten produces exactly that.
# NO `^` ANCHOR: this is used with `pattern.match(text, s, e)`, which already anchors at `s`, while
# `^` would still mean STRING start and therefore never match for s > 0. That silently disabled the
# rule on every span except the first — caught by testing the real case, not by reading the regex.
_LEADING_CITATION = re.compile(r"\[\s*\d{1,3}(?:\s*[,–—-]\s*\d{1,3})*\s*\]\s*")


def _starts_at_sentence_boundary(text: str, s: int) -> bool:
    """Is position ``s`` preceded by an actual sentence terminator (or start-of-text)?

     This is the load-bearing predicate, and it is POSITIONAL rather than lexical. A tile emitted
    by `_clause_split` was cut at a comma or semicolon, so the character behind it is `,` or `;` —
    never `.`/`!`/`?`. That is true by construction and needs no guess about what a sentence "looks
    like", which is what a capitalization test is reduced to guessing.

    "but the role of..." and "the expression of the genes...", and MISSES
    "ILA by A. muciniphila BAA-835T." — a fragment beginning with an all-caps metabolite acronym.
    Capitalization cannot separate "ILA by ..." from a genuine sentence opening on an acronym;
    the preceding comma separates them perfectly.
"""
    k = s - 1
    while k >= 0 and text[k].isspace():
        k -= 1
    # Skip back over closing quotes/brackets: `...integrity [30,31].` and `..."quoted."` both end on
    # a closer, and the terminator sits behind it.
    while k >= 0 and text[k] in _CLOSERS:
        k -= 1
    if k < 0:
        return True                      # start of text
    return text[k] in _TERMINATORS


def _is_mid_clause_tile(text: str, s: int, e: int) -> str | None:
    """Return the reason this span is a fragment rather than a sentence, or None if well formed."""
    frag = text[s:e]
    if not frag:
        return None
    if not _starts_at_sentence_boundary(text, s):
        return "no-preceding-terminator"
    depth = {"(": 0, "[": 0, "{": 0}
    for ch in frag:
        if ch in depth:
            depth[ch] += 1
        elif ch in _TILE_OPENERS:
            opener = _TILE_OPENERS[ch]
            if depth[opener] == 0:
                return f"unbalanced-{ch}"
            depth[opener] -= 1
    return None


def repair_mid_clause_tiles(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge any fragment span back into its predecessor. Offset-only; content is never rewritten.

    A fragment with NO predecessor (the first span) is kept as-is — it is the paragraph's own head,
    and merging it forward would attach it to a sentence it does not belong to. That asymmetry is
    deliberate: this repairs tears, it does not re-flow prose.
"""
    if not spans:
        return spans
    out: list[tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        if _is_mid_clause_tile(text, s, e) is not None:
            ps, _pe = out[-1]
            out[-1] = (ps, e)          # absorb: predecessor now spans through this fragment
            continue
        # Orphaned leading citation: SHIFT the boundary, never merge. The two units really are two
        # sentences; only the marker is on the wrong side, so absorbing the whole span would destroy
        # a correct split to fix a 6-character defect.
        m = _LEADING_CITATION.match(text, s, e)
        if m and out:
            ps, pe = out[-1]
            out[-1] = (ps, m.end())    # predecessor keeps its own citation
            s = m.end()
            s, e = _strip_span(text, s, e)
            if s >= e:
                continue
        out.append((s, e))
    return out


def _clause_split(text: str, s: int, e: int, max_words: int) -> list[tuple[int, int]]:
    if _wc(text, s, e) <= max_words:
        a, b = _strip_span(text, s, e)
        return [(a, b)] if a < b else []
    result: list[tuple[int, int]] = []
    for a, b in _split_on_pattern(text, s, e, _SEMI):
        if _wc(text, a, b) <= max_words:
            result.append((a, b))
            continue
        for a2, b2 in _split_on_pattern(text, a, b, _ENUM, enum_guard=resolve_flag("EVIDENCE_GRAPH_ENUM_GUARD", FLAG_DEFAULTS["EVIDENCE_GRAPH_ENUM_GUARD"])):
            if _wc(text, a2, b2) <= max_words:
                result.append((a2, b2))
            else:
                result.extend(_word_windows(text, a2, b2, max_words))
    return result


# Public API
def segment_sentence_spans(
    text: str, *, max_words: int = HP.Harvest.SEGMENTER_MAX_WORDS, backend: str | None = None
) -> list[tuple[int, int]]:
    """Return offset spans ``(start, end)`` such that ``text[start:end]`` is each
    unit's exact verbatim source slice (leading/trailing whitespace trimmed).

    ``backend``: ``"pysbd"`` forces pysbd, ``"rule"`` forces the rule scanner,
    ``None`` auto-selects (pysbd if importable, else the rule scanner).
"""
    if not text or not text.strip():
        return []

    if backend == "rule":
        base = _rule_spans(text)
    elif backend == "pysbd":
        base = _pysbd_spans(text)
        if base is None:
            raise RuntimeError("pysbd backend requested but pysbd is not importable")
    else:
        base = _pysbd_spans(text)
        if base is None:
            base = _rule_spans(text)

    base = _split_citation_boundaries(text, base)
    base = _merge_protected_boundaries(text, base)

    spans: list[tuple[int, int]] = []
    for s, e in base:
        s, e = _strip_span(text, s, e)
        if s >= e:
            continue
        spans.extend(_clause_split(text, s, e, max_words))

    # Over-split post-condition. Default OFF: this changes what Stage-B READS (a repaired unit can
    # exceed max_words), so it ships only behind a measured two-arm comparison — §2c, a one-line
    # deterministic rule fails exactly where its convention is violated, and the arm that must be
    # measured is the one the convention says cannot happen.
    if resolve_flag("EVIDENCE_GRAPH_SBD_REPAIR_TILES", FLAG_DEFAULTS["EVIDENCE_GRAPH_SBD_REPAIR_TILES"]):
        spans = repair_mid_clause_tiles(text, spans)
    return spans


def segment_sentences(
    text: str, *, max_words: int = HP.Harvest.SEGMENTER_MAX_WORDS, backend: str | None = None
) -> list[str]:
    """Abbreviation-aware sentence segmentation.

    Every returned chunk is a contiguous substring of ``text`` (provenance
    invariant), genus abbreviations / decimals / scientific abbreviations never
    force a break, and over-long units are split offset-based on clause
    boundaries with a non-overlapping word-window fallback.
"""
    return [text[s:e] for (s, e) in segment_sentence_spans(text, max_words=max_words, backend=backend)]

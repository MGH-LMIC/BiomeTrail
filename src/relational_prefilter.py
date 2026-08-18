"""Relational-cue pre-filter — a cheap, recall-first gate for full-text extraction.

Full text is ~10-30x the sentences of an abstract, and most of those (methods, demographics,
stats, figure captions, references, affiliations) assert no microbe/metabolite/receptor/
pathway relation. Running the expensive generative relation + entailment gates on all of
them is intractable at 84k scale. This filter keeps a sentence iff it carries a *relation
cue* — a production/binding/signalling/association verb, a hyphenated construction
("LPS-induced"), or a prepositional-origin phrase ("metabolite from/of <Genus>") — so the
LLM stages only see sentences that could plausibly yield a spine edge.

RECALL-FIRST (operator mandate: "must not ignore important and relevant sentences"). A false
KEEP is cheap — the downstream gates reject it. A false DROP is a lost edge. So the cue set is
deliberately broad and is validated against the 189 sentence-faithful edges:

  * sentence-level retention ~96%; edge-level recall ~97% (the same triple recurs across many
    sentences, so keeping >=1 cued sentence per edge loses no edge).
  * The residual is a known class: VERBLESS POSSESSIVE constructions ("Campylobacter jejuni
    N-glycan") with no preposition. A pure *text* pre-filter cannot catch these without keeping
    essentially every entity-bearing sentence (which would defeat the compute purpose and needs
    NER anyway). So the filter is OPT-IN, and ``filter_relational_with_report`` returns the drop
    count so a run LOGS what it skipped — never a silent truncation. Disable it for a
    guaranteed-complete (slower) run.

Regression-guarded by tests/test_relational_prefilter.py (hermetic per-edge-type sentences +
measured recall floors on the real 189).
"""
from __future__ import annotations

import re
from typing import Iterable

# Word-initial stems (matched after a word boundary, so morphology is covered: "produc" ->
# produce/produces/produced/producing/production/producer). Union over every spine relation
# family + association/quantitative language. Broad on purpose (recall-first). Deliberately
# EXCLUDES generic non-relational tokens (is/are/show/observe/measure/sample/abundance/
# expression) so methods/background sentences are dropped.
_STEMS = [
    # production / conversion (Microbe -> Metabolite)
    "produc", "generat", "synthesi", "biosynth", "secret", "releas", "ferment", "fermentat",
    "metaboli", "conver", "degrad", "hydroly", "hydroxylat", "dehydrox", "dehydrogenat",
    "hydrogenat", "biotransform", "catabol", "anaboli", "excret", "deconjugat", "transform",
    "saccharo", "elongat", "combin", "cleav", "oxidi", "decarboxylat", "methylat", "deacetylat",
    # binding / activation / inactivation (Metabolite -> Receptor; Drug lane INACTIVATES edge)
    "activat", "inactivat", "reactivat", "bind", "agonis", "antagonis", "ligand", "stimulat", "recogni", "engag", "interact",
    # receptor -> pathway / signalling
    "trigger", "induc", "modulat", "regulat", "mediat", "promot", "suppress", "inhibit",
    "attenuat", "enhanc", "potentiat", "dampen", "upregulat", "downregulat", "signal",
    "phosphorylat", "transactivat", "sensiti",
    # association / outcome / quantitative
    "associat", "correlat", "implicat", "contribut", "amelior", "exacerbat", "aggravat",
    "allevi", "predispos", "prevent", "protect", "improv", "worsen", "influenc", "involv",
    "increas", "decreas", "elevat", "reduc", "rais", "lower", "alter", "affect", "impact",
    "caus", "driv", "depend", "requir", "lead", "result", "target", "restor", "disrupt",
    "deplet", "enrich",
]

_EXTRA_PATTERNS = [
    r"-(?:mediat|induc|dependent|driven|responsive|activat|stimulat|deriv|coupl|link|associat|regulat|sensing)",
    r"\bact(?:s|ing|ed)?\s+(?:on|at|via|through|as|upon)\b",
    r"\bbound\b",
    r"\brole\s+(?:of|in|for)\b",
    r"\brisk\s+(?:of|for)\b",
    r"\breceptor\s+for\b",
    r"\bgives?\s+rise\b",
]

# Case-insensitive: verbs + hyphenated/multiword constructions.
_CUE_RE = re.compile(r"\b(?:" + "|".join(_STEMS) + r")|" + "|".join(_EXTRA_PATTERNS), re.IGNORECASE)
# Case-SENSITIVE: prepositional origin/agent + a Capitalized genus/abbreviation
# ("LPS from Escherichia", "O-polysaccharide of E. coli", "exopolysaccharide for Lactobacillus").
# This is genuine production/origin language, the construction in which surface molecules are
# stated possessively rather than with a verb.
_ORIGIN_RE = re.compile(r"\b(?:from|of|by|for)\s+(?:the\s+)?[A-Z]")


def has_relational_cue(sentence: str) -> bool:
    """True iff the sentence carries a relation cue (verb / construction / prepositional
    origin). Recall-first: broad by design."""
    s = sentence or ""
    return bool(_CUE_RE.search(s) or _ORIGIN_RE.search(s))


def filter_relational(sentences: Iterable[str]) -> list:
    """Keep, in order, only sentences carrying a relation cue."""
    return [s for s in sentences if has_relational_cue(s)]


def filter_relational_with_report(sentences: Iterable[str]) -> tuple[list, dict]:
    """Like ``filter_relational`` but also return ``{"total","kept","dropped"}`` so a run can
    LOG what the pre-filter skipped (no silent truncation — the project's "name the failure
    mode" rule)."""
    sents = list(sentences)
    # A sentence must carry a relational cue AND be genuine prose: full-text flattening
    # leaks table rows / numeric data / abbreviation glossaries / keyword lists that have
    # entity tokens but no relational claim (they collapsed Metabolite->Outcome precision
    # to 0.33 on the new-lane gold). is_prose_sentence drops them BEFORE the NER fires.
    kept = [s for s in sents if has_relational_cue(s) and is_prose_sentence(s)]
    return kept, {"total": len(sents), "kept": len(kept), "dropped": len(sents) - len(kept)}


# Prose-sentence gate — blocks non-prose fragments from full-text extraction.
#
# Full-text flattening passes table bodies, numeric data rows, abbreviation
# glossaries, and keyword lists as "sentences". These are non-prose: they
# carry entity tokens but no relational claim, so they generate false
# Metabolite→Outcome and similar candidates when the NER fires on them.
#
# Design: three independent Boolean signals; a sentence is non-prose when
# ANY strong signal fires alone, OR two signals co-fire.  The thresholds are
# tuned conservatively against the five gold non-prose fragments and three
# gold prose sentences (see tests/test_precision_bugs.py FIX 2 fixtures).
#
# Failure mode: OVER-filtering is worse than UNDER-filtering here because a
# false DROP is a lost edge (recall-first mandate). All three signals have
# deliberate margins above the real-prose sentences.

# Bracket citation references of the form [N] or [N,M] — appear in table bodies
# when rows are concatenated from a table with an inline reference column.
_BRACKET_REF_RE = re.compile(r"\[\d+(?:[,\s]\d+)*\]")

# Tokens that are pure numbers, contain measurement symbols, or look like
# cell-separator dashes (–, −, —, -) standing alone.
_NUMERIC_TOKEN_RE = re.compile(
    r"^(?:"
    r"\d[\d,./]*"          # numbers, decimals, fractions
    r"|[±\-−–—~∼≈]+"       # standalone measurement/separator symbols
    r"|[<>≤≥±∼]?\d[\d.]*[a-zA-Z%]*"  # values like 51.6, 28%, <0.05
    r")$"
)
_MEASUREMENT_CHARS = frozenset("±−–—~∼≈<>≤≥")

# Glossary/keyword heading patterns.
_GLOSSARY_HEAD_RE = re.compile(
    r"^(?:abbreviations?\b|keywords?\s*:)",
    re.IGNORECASE,
)
# A single "ABBR, expansion;" definition unit — capital acronym, comma, text, semicolon.
_ABBR_UNIT_RE = re.compile(r"[A-Z][A-Z0-9\-]{1,9},\s+[^;]{3,60};")

# Flattened key-value TABLE rows (DrugBug / prediction tables, data records) stack multiple
# "Capitalized field-label:" fields — e.g. "Organism:", "Type of reaction:", "EC:", "Enzyme:".
# >=2 such labels in one "sentence" is a flattened record, not prose: real prose almost never
# stacks two capitalized colon-labels, while a single lead-in ("Conclusion:", "Results:") is
# common in abstracts — so the threshold is >=2. This is the signal the bifidobacterium ->
# ginsenoside rb1 leak (PMID 28852076) needed: that DrugBug table carried the function word
# "and" + low numeric density, so the numeric/glossary/capital-ratio signals all missed it.
_FIELD_LABEL_RE = re.compile(r"(?:^|\s)[A-Z][A-Za-z]+(?:\s[A-Za-z]+){0,3}:\s")

# Token-LIST signals (gene/antibody panels, phylum lists). These leaked the other gates because
# they carry a few prose words ("genes"/"panel"/"and"), so Signal F fires regardless of has_prose:
#  (a) >=3 comma-separated Capitalized terms — a taxa/phylum list ("Cyanobacteria, Deferribacteres,…");
#  (b) a long token run dominated by symbol-like tokens (all-caps >=2 OR digit-bearing: IL12B / CD40LG /
#      HLA-DR / W02H5.8) — a gene/antibody panel, not a mechanistic sentence. Root cause of the
#      later-44g residual (superoxide-dismutase->zinc, bacteroidetes->gmp-reductase from such lists).
_COMMA_LIST_RE = re.compile(r"(?:,\s*[A-Z][A-Za-z]+){3,}")


def _is_symbol_token(tok: str) -> bool:
    """A 'symbol-like' token — a gene/antibody/marker symbol: all-caps (>=2) or contains a digit."""
    w = re.sub(r"[^A-Za-z0-9]", "", tok)
    return len(w) >= 2 and (w.isupper() or any(c.isdigit() for c in w))


def _numeric_density(tokens: list[str]) -> float:
    """Fraction of tokens that are numeric/symbol values."""
    if not tokens:
        return 0.0
    count = sum(
        1 for t in tokens
        if _NUMERIC_TOKEN_RE.match(t)
        or any(c in _MEASUREMENT_CHARS for c in t)
    )
    return count / len(tokens)


def _is_glossary_or_keyword(sentence: str) -> bool:
    """True when the sentence is a glossary definition list or keyword header."""
    s = sentence.strip()
    # Explicit heading
    if _GLOSSARY_HEAD_RE.match(s):
        return True
    # Many semicolon-separated "ABBR, phrase;" units (≥3) — glossary body
    abbr_hits = len(_ABBR_UNIT_RE.findall(s))
    if abbr_hits >= 3:
        return True
    # Semicolon-heavy with short comma-separated pairs but no sentence verbs:
    # count "WORD, phrase" chunks separated by semicolons
    parts = [p.strip() for p in s.split(";") if p.strip()]
    if len(parts) >= 4:
        # Each part is short and starts with an abbreviation-like token
        abbr_parts = sum(
            1 for p in parts
            if re.match(r"^[A-Z][A-Z0-9\-]{0,9}(?:\s*[,(]|$)", p)
        )
        if abbr_parts >= 3:
            return True
    return False


# Grammatical function words that appear only in real prose — NOT in table cells
# or data rows.  Restricted deliberately to closed-class function words and a
# small set of unambiguous prose-only connectors.  Do NOT add content words
# (nouns, verbs, adjectives) here even if they frequently appear in real prose,
# because the same words appear as table column values (e.g. "blood",
# "decreases", "increases").
_PROSE_FUNCTION_WORDS = frozenset({
    # Auxiliary / copular verbs — genuine sentence structure
    "is", "are", "was", "were", "has", "have", "had",
    "be", "been", "being",
    # Articles and determiners
    "the", "a", "an", "this", "these", "those",
    # Conjunctions and prepositions that only appear in grammatical phrases
    "and", "or", "but", "nor",
    "in", "on", "to", "of", "by", "for", "with",
    "that", "which", "who", "whom",
    "from", "at", "as", "via", "through",
    "without", "into", "onto", "upon", "about",
    "after", "before", "while", "when", "where",
    "than", "also", "both", "such",
    # Personal/possessive pronouns
    "it", "its", "they", "their", "our", "we",
    # Modal / negation
    "can", "may", "not", "no",
})


def _has_prose_structure(tokens: list[str]) -> bool:
    """True when the token list contains at least one lowercase function/verb word."""
    lower_tokens = {t.lower() for t in tokens}
    return bool(lower_tokens & _PROSE_FUNCTION_WORDS)


def is_prose_sentence(sentence: str) -> bool:
    """Return True iff *sentence* looks like real prose (not a table row, numeric
    data row, abbreviation glossary, or keyword list).

    Conservative (recall-first): a false True (non-prose kept) is acceptable;
    a false False (prose dropped) is a lost edge and is NOT acceptable.

    Three signals are computed; non-prose is declared when:
      - Signal A alone: numeric/symbol density > 0.40 (table/data rows)
      - Signal B alone: glossary or keyword heading pattern fires
      - Signal C alone: capital-token ratio > 0.55 AND no prose function words
      - Signals A+C together: density > 0.20 AND cap ratio > 0.40
"""
    if not sentence or not sentence.strip():
        return False

    tokens = sentence.split()
    if not tokens:
        return False

    # Signal A — numeric/symbol density
    sig_a = _numeric_density(tokens)

    # Signal B — glossary/keyword structure
    sig_b = _is_glossary_or_keyword(sentence)

    # Signal C — capital-token ratio (≥2-char all-caps or Title-Case abbreviation)
    cap_count = sum(
        1 for t in tokens
        # strip trailing punctuation before checking case
        if re.sub(r"[^A-Za-z0-9]", "", t).isupper()
        and len(re.sub(r"[^A-Za-z0-9]", "", t)) >= 2
    )
    cap_ratio = cap_count / len(tokens)
    has_prose = _has_prose_structure(tokens)

    # Signal D — inline bracket citation references ([N]) combined with absence
    # of prose function words. This pattern identifies flattened table bodies
    # where a "Reference(s)" column was concatenated into the row text.
    # Real prose sentences cite with (Author, year) or superscript, not bare [N].
    bracket_ref_count = len(_BRACKET_REF_RE.findall(sentence))
    if bracket_ref_count >= 2 and not has_prose:
        return False

    # Signal E — flattened key-value table row: >=2 "Capitalized field-label:" fields. Fires
    # REGARDLESS of prose function words (the ginsenoside DrugBug table contained "and", so the
    # capital-ratio signal missed it); a record with two stacked field-labels is never prose.
    if len(_FIELD_LABEL_RE.findall(sentence)) >= 2:
        return False

    # Signal F — gene/antibody PANEL or TAXA LIST (also fires regardless of prose words):
    #  (a) >=3 comma-separated Capitalized terms (phylum/genus list);
    #  (b) >=8 tokens AND >50% symbol-like tokens (gene/antibody panel, annotation table).
    if _COMMA_LIST_RE.search(sentence):
        return False
    if len(tokens) >= 8 and sum(_is_symbol_token(t) for t in tokens) / len(tokens) > 0.5:
        return False

    # Strong single signals
    if sig_a > 0.40:
        return False
    if sig_b:
        return False
    if cap_ratio > 0.55 and not has_prose:
        return False

    # Combined weak signals
    if sig_a > 0.20 and cap_ratio > 0.40 and not has_prose:
        return False

    return True

"""Query-time structural NORMALIZATION classes for surface->CURIE grounding recovery (Lane 1).

The offline mirror grounds by EXACT ``(class, surface) -> CURIE`` lookup. A drop-audit of the
``ungrounded`` gate showed it is SOUND (recall-unsafe-rule = 0): ~96% of its false-drops already
have their CURIE loaded in the mirror — the gap is surface->CURIE COVERAGE, not a missing concept.
That gap is closed by GENERALIZING normalization CLASSES (not one-off surface adds, which never
converge — a fresh corpus reintroduces a new head). Each class is a transform tried ONLY after an
exact-lookup (and inflection) MISS, exactly like ``grounding_mirror.inflection_variants``. Recall is
safe by construction: a variant that matches nothing is harmless; a wrong match is the only risk, so
every transform is precision-first and the polarity-inverting band is HARD-BLOCKED.

Classes
  1. ORTHOGRAPHY  — greek glyph -> latin letter-name (β -> beta, κ -> kappa), unicode-dash folding,
                    per-boundary hyphen<->space toggles. Pure, data-free. ``orthography_variants``.
  2. ABBREVIATION — a small POSITIVE-SYSTEM (enumerated) map of unambiguous domain abbreviations
                    whose expansion is itself a grounded surface. ``abbreviation_variants``. Genus-
                    initial abbreviations (``b. vulgatus``) are NOT here — see class 3.
  3. TAXONOMY     — ``MicrobeSynonymExpander``: the spine microbe lexicon already CLUSTERS an
                    organism's surfaces (reclassified genus + genus-initial abbreviation) as
                    synonyms; on a Microbe miss, try the curated siblings and take the first that
                    grounds. Data-driven and generalizing (one source recovers every reclassification).
  4. OBO SCOPE    — source-side, in ``grounding_mirror_sources.parse_obo_names`` (RELATED/BROAD/NARROW
                    ingest behind a default-OFF flag). Not query-time; lives with the parser.

SIGNED-INVERSE guardrail (CRITICAL). ~22% of the ungrounded band is polarity-inverted vocabulary:
a surface that is the ANTONYM of a grounded base concept. Normalizing it to the base CURIE would
silently INVERT edge polarity and corrupt every signed edge that consumes it. The named pairs:

  * 'intestinal permeability' / 'gut permeability'  is the INVERSE of barrier function GO:0030277
  * 'insulin sensitivity'     / 'insulin sensitive'  is the INVERSE of insulin resistance HP:0000855

``is_signed_inverse`` short-circuits ALL normalization for such a surface; ``normalization_variants``
returns [] for it; a later signed-mapping lane will handle these deliberately. Base concepts
themselves ('insulin resistance', 'leptin resistance') are NOT inverses and stay groundable.
"""
from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Iterable, List

from src.hyperparams_config import HP
from src.text_norm import normalize_key

# Class 1 — ORTHOGRAPHY

# Greek GLYPH -> latin letter-NAME. Glyph replacement is unambiguous; the reverse (latin word ->
# greek glyph) is deliberately NOT attempted — the mirror stores latin, so greek->latin is the only
# direction that bears recall, and latin->greek would over-generate on ordinary words ("beta cell").
GREEK_TO_LATIN: dict[str, str] = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "epsilon",
    "ζ": "zeta", "η": "eta", "θ": "theta", "ι": "iota", "κ": "kappa",
    "λ": "lambda", "μ": "mu", "ν": "nu", "ξ": "xi", "ο": "omicron",
    "π": "pi", "ρ": "rho", "σ": "sigma", "ς": "sigma", "τ": "tau",
    "υ": "upsilon", "φ": "phi", "χ": "chi", "ψ": "psi", "ω": "omega",
}

# Unicode dash/hyphen glyphs that scientific text uses interchangeably with ASCII '-'.
_DASHES = "‐‑‒–—―−"  # hyphen, NB-hyphen, figure/en/em dash, minus
_DASH_TABLE = {ord(ch): "-" for ch in _DASHES}

# Bound the per-surface fan-out (each variant is one extra SQL lookup on a MISS only).
_MAX_VARIANTS = HP.Grounding.NORMALIZE_MAX_VARIANTS


def _fold_unicode(s) -> str:
    """NFKC-normalize and fold unicode dashes to ASCII '-'. Case/whitespace are left to
    ``normalize_key`` so this composes with the mirror's ingest/lookup key exactly."""
    return unicodedata.normalize("NFKC", str(s or "")).translate(_DASH_TABLE)


def greek_to_latin(s) -> str:
    """Transliterate greek glyphs to their latin letter-names (β -> beta, nf-κb -> nf-kappab).
    Dash-folds first so 'β\\u2011oxidation' behaves like 'β-oxidation'. Case-preserving; a string
    with no greek glyph is returned NFKC/dash-folded but otherwise unchanged."""
    out = _fold_unicode(s)
    for glyph, name in GREEK_TO_LATIN.items():
        if glyph in out:
            out = out.replace(glyph, name)
    return out


def _hyphen_boundary_variants(s: str) -> List[str]:
    """Toggle each single space<->hyphen boundary INDIVIDUALLY, plus the whole-string
    space->hyphen / hyphen->space / hyphen-strip forms. Toggling one boundary at a time is what
    recovers 'short chain fatty acid' -> 'short-chain fatty acid' (the mirror's form) without
    over-hyphenating to 'short-chain-fatty-acid'."""
    out: List[str] = []

    def _push(x: str) -> None:
        if x and x != s and x not in out:
            out.append(x)

    for i, ch in enumerate(s):
        if ch == " ":
            _push(s[:i] + "-" + s[i + 1:])
        elif ch == "-":
            _push(s[:i] + " " + s[i + 1:])
            _push(s[:i] + s[i + 1:])
    _push(s.replace(" ", "-"))
    _push(s.replace("-", " "))
    _push(s.replace("-", ""))
    return out


def orthography_variants(surface) -> List[str]:
    """Ordered, de-duplicated orthographic alternates of ``surface`` to try after an exact miss.

    Excludes the exact normalized key the adapter already looked up (a re-query is pointless), so a
    variant that differs from the input ONLY by unicode/greek folding is still emitted. Bounded."""
    exact = normalize_key(surface)
    if not exact:
        return []
    folded = normalize_key(_fold_unicode(surface))
    greek = normalize_key(greek_to_latin(surface))

    forms: List[str] = []
    for f in (folded, greek):
        if f and f not in forms:
            forms.append(f)

    out: List[str] = []

    def _push(x: str) -> None:
        if x and x != exact and x not in out:
            out.append(x)

    for f in forms:
        _push(f)                                  # the folded / greek form itself
        for v in _hyphen_boundary_variants(f):
            _push(v)
    return out[:_MAX_VARIANTS]


# Class 2 — ABBREVIATION (positive-system enumeration; unambiguous only)

# Enumerate ONLY domain-standard abbreviations whose expansion is itself a grounded surface. Kept
# deliberately tiny — precision-first. NOT a place for ambiguous metabolite acronyms (pcs / iald /
# pagln) whose expansion is context-dependent; those go through the LLM tier, never a static map.
ABBREVIATION_EXPANSIONS: dict[str, str] = {
    "scfa": "short-chain fatty acid",
    "scfas": "short-chain fatty acids",
}


def abbreviation_variants(surface) -> List[str]:
    """Expansion(s) of a known unambiguous abbreviation, or []. Positive-system: only enumerated
    keys expand; every other surface is a no-op."""
    key = normalize_key(surface)
    exp = ABBREVIATION_EXPANSIONS.get(key)
    return [exp] if exp and exp != key else []


# SIGNED-INVERSE guardrail

# The polarity-inverted band: antonyms of a grounded base concept. Compared hyphen/space/case-
# insensitively so 'insulin-sensitive' == 'insulin sensitive'. Base concepts (insulin/leptin
# resistance) are intentionally ABSENT — they are the correct polarity and must stay groundable.
SIGNED_INVERSE_SURFACES: frozenset[str] = frozenset({
    "intestinal permeability",
    "gut permeability",
    "increased intestinal permeability",
    "increased gut permeability",
    "intestinal hyperpermeability",
    "gut hyperpermeability",
    "insulin sensitivity",
    "insulin sensitive",
})


def _inverse_key(s) -> str:
    """Hyphen/space/case-insensitive key: normalize, treat '-' as a space, re-collapse."""
    return " ".join(normalize_key(s).replace("-", " ").split())


_SIGNED_INVERSE_KEYS: frozenset[str] = frozenset(_inverse_key(x) for x in SIGNED_INVERSE_SURFACES)


def is_signed_inverse(surface) -> bool:
    """True iff ``surface`` is a known polarity-inverted antonym that must NOT be normalized to its
    base CURIE (doing so would invert edge polarity). The hard guardrail."""
    return _inverse_key(surface) in _SIGNED_INVERSE_KEYS


# Top-level query-time entry point (orthography + abbreviation)

def normalization_variants(surface) -> List[str]:
    """All query-time surface variants to try after an exact + inflection MISS. Returns [] for a
    signed-inverse surface (the guardrail short-circuit) so no orthography/abbreviation transform
    can ever reach a base CURIE for it. Microbe sibling expansion is applied separately (it needs
    the node class + DB) via ``MicrobeSynonymExpander`` inside the adapter."""
    if is_signed_inverse(surface):
        return []
    out = orthography_variants(surface)
    seen = set(out)
    for v in abbreviation_variants(surface):
        if v not in seen:
            out.append(v)
            seen.add(v)
    return out[:_MAX_VARIANTS]


# Class 3 — TAXONOMY (microbe reclassification + genus-initial abbreviation)

DEFAULT_MICROBE_VOCAB: Path = (
    Path(__file__).resolve().parent.parent / "data" / "spine_lexicon" / "microbes.json"
)

_VOCAB_EXPANDER_CACHE: "dict[str, MicrobeSynonymExpander]" = {}


class MicrobeSynonymExpander:
    """Curated microbe synonym clusters -> sibling lookup for query-time reclassification recovery.

    Each cluster is the set of surfaces the spine lexicon groups under one organism (canonical +
    synonyms), e.g. {Bacteroides vulgatus, B. vulgatus, Phocaeicola vulgatus}. On a Microbe-class
    miss the adapter asks for ``siblings(surface)`` and tries each — so a surface whose own genus was
    reclassified out of the mirror ('bacteroides vulgatus') still grounds via a sibling that IS in
    the mirror ('phocaeicola vulgatus' -> NCBITaxon:821). This is the GENERALIZING form of the
    taxonomic-authority / reclassification class: one curated data source, every organism, no
    per-surface add. Grounding still requires a sibling to actually resolve, so a wrong cluster is a
    curated-data question, never a silent false ground here."""

    def __init__(self, clusters: Iterable[Iterable[str]]):
        index: dict[str, List[str]] = {}
        for cluster in clusters:
            keys: List[str] = []
            for surface in cluster:
                k = normalize_key(surface)
                if k and k not in keys:
                    keys.append(k)
            for k in keys:
                sibs = index.setdefault(k, [])
                for other in keys:
                    if other != k and other not in sibs:
                        sibs.append(other)
        self._index = index

    def siblings(self, surface) -> List[str]:
        """Curated sibling surfaces of ``surface`` (never the surface itself); [] if unknown."""
        return list(self._index.get(normalize_key(surface), ()))

    def __len__(self) -> int:
        return len(self._index)

    @classmethod
    def from_vocab(cls, path=None) -> "MicrobeSynonymExpander":
        """Build from the spine microbe lexicon JSON (a list of ``{canonical, synonyms, ...}``).
        Cached per resolved path. A missing/unreadable file yields an empty (inert) expander."""
        p = Path(path) if path else DEFAULT_MICROBE_VOCAB
        key = str(p.resolve()) if p.exists() else str(p)
        cached = _VOCAB_EXPANDER_CACHE.get(key)
        if cached is not None:
            return cached
        clusters: List[List[str]] = []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = []
        if isinstance(data, list):
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                syns = list(entry.get("synonyms") or [])
                canonical = entry.get("canonical")
                if canonical:
                    syns.append(canonical)
                if syns:
                    clusters.append(syns)
        expander = cls(clusters)
        _VOCAB_EXPANDER_CACHE[key] = expander
        return expander

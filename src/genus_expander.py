"""Genus-abbreviation expander (Fix #2, 2026-07-06).

The dict-NER emits abbreviated binomials ('e. coli', 'b. fragilis', 'f. nucleatum') that the grounding
mirror does NOT key (it only stores the fully-spelled 'escherichia coli' -> NCBITaxon:562). So the
abbreviated surface resolves to a null CURIE, and the downstream null-CURIE gate then DROPS the pair —
deleting real, high-value microbes (measured: 'e. coli' alone is 78.7% of null-CURIE endpoints).

This module resolves 'X. species' -> the full binomial BEFORE grounding, so the pair keeps a real
NCBITaxon CURIE at the local validation pass. Recall-safe: it NEVER guesses. Two resolution tiers:

  1. paper-local (highest precision): the full binomial is almost always spelled out on first mention
     in the same paper; if that paper's full binomials are supplied, match the initial+species against
     them ('escherichia coli' present -> 'e. coli' resolves to it).
  2. corpus fallback: a UNIQUE NCBITaxon binomial 'genus species' whose genus starts with the initial.
     If zero or >1 candidates, return None (leave null rather than mis-ground a different organism).
"""
from __future__ import annotations

import gzip
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_BINOMIAL_DUMP = _ROOT / "artifacts" / "grounding" / "ncbitaxon_binomial.txt.gz"
# "e. coli" / "b. fragilis" / "f. nucleatum" (single-initial genus abbreviation + species epithet)
_ABBR_RE = re.compile(r"^\s*([a-z])\.\s+([a-z][a-z-]+)\s*$")

_BY_SPECIES: "dict[str, set[str]] | None" = None  # species epithet -> {full 'genus species' binomials}

# Curated canonical abbreviations: where the corpus unique-match is AMBIGUOUS (several
# genera share the initial+species) but biomedical CONVENTION is unambiguous — 'e. coli' ALWAYS means
# Escherichia coli, never Enterobacter coli. Bounded, high-confidence, recall-safe (these are the
# conventional gut/clinical readings). (initial, species) -> the full binomial to ground. Verified to
# ground in mirror_v4 (see tests). Extend only for genuinely conventional abbreviations.
_CANONICAL_ABBREV: "dict[tuple[str, str], str]" = {
    ("e", "coli"): "escherichia coli",
    ("s", "aureus"): "staphylococcus aureus",
    ("c", "difficile"): "clostridioides difficile",
    ("b", "fragilis"): "bacteroides fragilis",
    ("p", "aeruginosa"): "pseudomonas aeruginosa",
    ("f", "prausnitzii"): "faecalibacterium prausnitzii",
    ("b", "longum"): "bifidobacterium longum",
    ("b", "breve"): "bifidobacterium breve",
    ("b", "thetaiotaomicron"): "bacteroides thetaiotaomicron",
    ("l", "rhamnosus"): "lacticaseibacillus rhamnosus",
    ("l", "reuteri"): "limosilactobacillus reuteri",
    ("l", "plantarum"): "lactiplantibacillus plantarum",
    ("h", "pylori"): "helicobacter pylori",
    ("s", "typhimurium"): "salmonella typhimurium",
    ("s", "enterica"): "salmonella enterica",
    ("l", "monocytogenes"): "listeria monocytogenes",
    ("e", "faecalis"): "enterococcus faecalis",
    ("e", "faecium"): "enterococcus faecium",
    ("s", "pneumoniae"): "streptococcus pneumoniae",
    ("s", "thermophilus"): "streptococcus thermophilus",
    ("v", "cholerae"): "vibrio cholerae",
    ("c", "jejuni"): "campylobacter jejuni",
    ("c", "albicans"): "candida albicans",
    ("r", "gnavus"): "ruminococcus gnavus",
    ("a", "muciniphila"): "akkermansia muciniphila",
    ("k", "pneumoniae"): "klebsiella pneumoniae",
    ("f", "nucleatum"): "fusobacterium nucleatum",
}


def _load_binomials() -> None:
    global _BY_SPECIES
    if _BY_SPECIES is not None:
        return
    idx: "dict[str, set[str]]" = {}
    if _BINOMIAL_DUMP.exists():
        with gzip.open(_BINOMIAL_DUMP, "rt", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                b = line.strip().lower()
                parts = b.split()
                if len(parts) == 2 and parts[0].isalpha():  # exactly 'genus species'
                    idx.setdefault(parts[1], set()).add(b)
    _BY_SPECIES = idx


def is_genus_abbrev(surface: str | None) -> bool:
    """True if the surface looks like an abbreviated binomial ('e. coli')."""
    return bool(surface) and bool(_ABBR_RE.match(surface.lower()))


def expand_genus_abbrev(surface: str | None, paper_binomials: "set[str] | None" = None) -> "str | None":
    """Resolve 'X. species' -> the full 'genus species' binomial, or None if unresolvable/ambiguous.

    ``paper_binomials`` (lowercased full binomials mentioned elsewhere in the same paper) is the
    high-precision tier; the corpus unique-match is the fallback. Recall-safe: never guesses among
    multiple candidate genera."""
    m = _ABBR_RE.match((surface or "").lower())
    if not m:
        return None
    initial, species = m.group(1), m.group(2)

    # Tier 1 — paper-local first-mention (most reliable).
    if paper_binomials:
        local = [b for b in paper_binomials
                 if b.split(" ", 1)[0][:1] == initial and b.split(" ", 1)[-1] == species]
        if len(set(local)) == 1:
            return local[0]

    # Tier 2 — curated canonical (conventional gut/clinical readings the corpus match is ambiguous on).
    if (initial, species) in _CANONICAL_ABBREV:
        return _CANONICAL_ABBREV[(initial, species)]

    # Tier 3 — corpus fallback: a UNIQUE NCBITaxon binomial with that initial + species.
    _load_binomials()
    assert _BY_SPECIES is not None
    cands = {b for b in _BY_SPECIES.get(species, ()) if b.split(" ", 1)[0][:1] == initial}
    return next(iter(cands)) if len(cands) == 1 else None


def collect_paper_binomials(surfaces) -> "set[str]":
    """From all microbe surfaces seen in one paper, keep the FULLY-SPELLED binomials ('escherichia
    coli') so abbreviated forms in the same paper can resolve against them."""
    out: "set[str]" = set()
    for s in surfaces:
        s = (s or "").strip().lower()
        parts = s.split()
        if len(parts) == 2 and len(parts[0]) > 1 and parts[0].isalpha() and parts[1].isalpha():
            out.add(s)
    return out

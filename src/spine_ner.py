"""Metabolite-Receptor Spine dictionary NER (pipeline stage 6).

Closed-vocabulary, deterministic gazetteer matching over the curated spine lexicon —
**Microbe, Metabolite, Receptor, Pathway, Outcome, Drug, and Enzyme** (see ``SPINE_NER_CLASSES``).
Metabolite/Receptor/Pathway/Drug are dictionary-served; Microbe and Outcome are ALSO
produced by the open-vocab model extractors in ``src.text_ner_minerva`` — the gazetteer
here is the precision-first seed for those two, composed with the model proposals at the
orchestration layer (``src.hybrid_ner``) by leftmost-longest span arbitration. The Outcome
bucket carries the curated conditions/phenotypes (e.g. "insulin resistance") so a nested
ligand is consumed deterministically rather than by a hand-maintained guard.

Why a dictionary and not a model: the PoC metabolic-axis vocabulary is closed,
and the spans must be exact for provenance. A gazetteer is deterministic,
auditable, free/local, and pre-stages grounding (each entry names its CURIE
target). The matcher returns provenance-safe ``SpineEntitySpan``s — each span's
``text`` is the verbatim substring at its char offsets — so the protected-novelty
provenance contract holds by construction. Grounding CURIEs themselves are
resolved by the stage-8 adapter, never recalled here: entries carry
``grounding=None`` until verified.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

from src.spine_ontology import NodeClass, SpineEntitySpan
from src.text_norm import collapse_ws

DEFAULT_LEXICON_DIR = Path(__file__).resolve().parents[1] / "data" / "spine_lexicon"

# String-collision handling is data-driven, not special-cased.
#
# A ligand/condition collision — "insulin" the hormone vs. "insulin resistance" the
# phenotype, "insulin signaling" the process — is resolved by leftmost-longest token
# consumption over the curated lexicon (see ``SpineDictionaryNER`` below): the longer
# entry wins at a shared start position and consumes the nested shorter one. So
# conditions/phenotypes live in the Outcome bucket (data/spine_lexicon/outcomes.json)
# and physiological processes in the Pathway bucket. "insulin resistance" (Outcome) and
# "insulin signaling" (Pathway) each consume the nested "insulin" ligand by the SAME
# general rule that already made "free fatty acid receptor 2" win over "receptor".
#
# A new collision is fixed by adding a lexicon entry, never by editing code. This
# replaced a hand-maintained ``_CONDITION_STOP_WORDS`` / next-word peek-ahead patch
# that only covered insulin/leptin and only suppressed (never typed) the condition.

# The entity classes this dictionary NER owns. Microbe and Outcome are ALSO served by
# model-based extractors in src.text_ner_minerva (open-vocab recall); the curated
# gazetteer here is the precision-first seed for both — composed at the orchestration
# layer (src.hybrid_ner) by leftmost-longest span arbitration. Outcome carries the
# curated conditions/phenotypes (insulin resistance, the metabolic-axis outcomes) so a
# nested ligand is consumed deterministically; the model extractor adds the long tail.
# Drug uses a closed positive-system dictionary (data/spine_lexicon/drugs.json) —
# NOT open-vocab GLiNER — so it is gated by curated entry, not model proposal.
SPINE_NER_CLASSES: tuple[NodeClass, ...] = (
    NodeClass.MICROBE,
    NodeClass.METABOLITE,
    NodeClass.RECEPTOR,
    NodeClass.PATHWAY,
    NodeClass.OUTCOME,
    NodeClass.DRUG,
    # carries the toxicomicrobiomics mechanism (beta-glucuronidase / azoreductase /
    # nitroreductase / BSH). Hand-seed only for now; the mirror bulk-import (EC/UniProt/
    # KEGG-KO) is the continuation. Transporter/TF hand-seeds deferred to that pass.
    NodeClass.ENZYME,
)

# Node class is implied by the file name, so each JSON entry omits node_class.
_CLASS_FILES: dict[NodeClass, str] = {
    NodeClass.MICROBE: "microbes.json",
    NodeClass.METABOLITE: "metabolites.json",
    NodeClass.RECEPTOR: "receptors.json",
    NodeClass.PATHWAY: "pathways.json",
    NodeClass.OUTCOME: "outcomes.json",
    NodeClass.DRUG: "drugs.json",
    NodeClass.ENZYME: "enzymes.json",
}


@dataclass(frozen=True)
class LexiconEntry:
    """One curated spine vocabulary entry.

    ``synonyms`` is the set of matchable surface forms (include the canonical
    form). ``grounding`` is a CURIE (e.g. "CHEBI:17968") or ``None`` when not yet
    verified against the source ontology — the stage-8 adapter fills it.
"""

    canonical: str
    node_class: NodeClass
    synonyms: tuple[str, ...]
    grounding: Optional[str] = None
    source_note: str = ""


def _normalize_ws(text: str) -> str:
    return collapse_ws(text)


def _synonym_pattern(synonym: str) -> str:
    # Whitespace-flexible (handles line-wrapped terms in source text); hyphens
    # stay literal so 'short-chain' is one token.
    return r"\s+".join(re.escape(tok) for tok in synonym.split())


class SpineDictionaryNER:
    r"""Deterministic gazetteer NER over a curated spine lexicon.

    Matching is:
      * case-insensitive, but the returned ``text`` is verbatim;
      * word-boundary aware using ``\w`` boundaries — hyphen is a separator, so
        'FFAR2-mediated' matches FFAR2 while 'isobutyrate' does not match the bare
        'butyrate' term;
      * whitespace-flexible across multi-word terms;
      * leftmost-longest / non-overlapping — longer synonyms win at a position, so
        'free fatty acid receptor 2' is one span, not a nested fragment.

    Construction fails fast (``ValueError``) if one surface form is claimed by two
    different node classes — an ontology-type ambiguity that must not be papered
    over downstream.
    """

    def __init__(self, entries: Iterable[LexiconEntry]) -> None:
        self._entries: list[LexiconEntry] = list(entries)
        self._by_surface: dict[str, LexiconEntry] = {}
        surfaces: list[str] = []
        for entry in self._entries:
            for syn in entry.synonyms:
                key = _normalize_ws(syn).lower()
                if not key:
                    continue
                prev = self._by_surface.get(key)
                if prev is not None and prev.node_class is not entry.node_class:
                    raise ValueError(
                        f"ambiguous synonym {syn!r} claimed by "
                        f"{prev.node_class.value} ({prev.canonical}) and "
                        f"{entry.node_class.value} ({entry.canonical})"
                    )
                self._by_surface[key] = entry
                surfaces.append(key)

        self._regex: Optional[re.Pattern] = None
        if surfaces:
            # Longest surface form first → the longest match wins at any position.
            ordered = sorted(set(surfaces), key=lambda s: (-len(s), s))
            alternation = "|".join(_synonym_pattern(s) for s in ordered)
            self._regex = re.compile(rf"(?<!\w)(?:{alternation})(?!\w)", re.IGNORECASE)

    def extract(self, sentence: str) -> list[SpineEntitySpan]:
        if not sentence or self._regex is None:
            return []
        spans: list[SpineEntitySpan] = []
        for m in self._regex.finditer(sentence):
            surface = m.group(0)
            key = _normalize_ws(surface).lower()
            entry = self._by_surface.get(key)
            if entry is None:  # pragma: no cover — whitespace-normalized key always resolves
                continue

            spans.append(
                SpineEntitySpan(
                    text=surface,
                    start=m.start(),
                    end=m.end(),
                    node_class=entry.node_class,
                    canonical=entry.canonical,
                    grounding=entry.grounding,
                    matched_synonym=key,
                    score=1.0,
                )
            )
        return spans


def load_lexicon_entries(lexicon_dir: Path | str = DEFAULT_LEXICON_DIR) -> list[LexiconEntry]:
    """Load the curated spine lexicon from JSON. Node class is implied by the
    file name, so each entry is just {canonical, synonyms[], grounding, source_note}."""
    base = Path(lexicon_dir)
    entries: list[LexiconEntry] = []
    for node_class in SPINE_NER_CLASSES:
        raw = json.loads((base / _CLASS_FILES[node_class]).read_text(encoding="utf-8"))
        for item in raw:
            entries.append(
                LexiconEntry(
                    canonical=item["canonical"],
                    node_class=node_class,
                    synonyms=tuple(item["synonyms"]),
                    grounding=item.get("grounding"),
                    source_note=item.get("source_note", ""),
                )
            )
    return entries


@lru_cache(maxsize=1)
def default_ner() -> SpineDictionaryNER:
    """Process-wide spine NER built from the shipped lexicon (cached)."""
    return SpineDictionaryNER(load_lexicon_entries())


def extract_spine_entities(sentence: str) -> list[SpineEntitySpan]:
    """Module entrypoint used by src.spine_pipeline — extract Metabolite / Receptor
    / Pathway spans from one verbatim source sentence using the default lexicon."""
    return default_ner().extract(sentence)

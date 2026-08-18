"""Hybrid spine NER — dictionary seed ∪ open-vocab model proposals filtered by the
grounding gate.

Recall comes from an open-vocab model proposer; precision comes from the Stage-8
grounding adapters. A model-proposed span is kept ONLY if it grounds to a verified
CURIE — otherwise it is dropped, never guessed. The dictionary NER stays as a
high-confidence seed and wins on overlap. The provenance invariant
``sentence[start:end] == span.text`` is enforced on every emitted span.

is pluggable behind ``CandidateProposer``; this module is the backend-agnostic wiring,
unit-tested with fakes (no model, no network).
"""
from __future__ import annotations

import concurrent.futures
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol

from src.grounding_adapters import default_adapters
from src.hyperparams_config import HP
from src.span_cleanup import object_hygiene_ok
from src.spine_ner import default_ner
from src.spine_ontology import NodeClass, SpineEntitySpan

# Classes a hint-less proposal is tried against, in order. Pathway/GO is omitted:
# GO labels rarely exact-match free-text surface forms, so model-proposed pathways
# almost never ground — pathways stay dictionary-served (see design doc).
_GROUNDABLE_CLASSES: tuple = (
    NodeClass.METABOLITE,
    NodeClass.RECEPTOR,
    NodeClass.MICROBE,
    NodeClass.OUTCOME,
    NodeClass.DRUG,
)


@dataclass(frozen=True)
class ProposedSpan:
    """An open-vocab candidate from a model proposer. ``hinted_class`` is the
    proposer's class guess (e.g. CHEMICAL→METABOLITE); ``None`` means "try all
    groundable classes"."""

    text: str
    start: int
    end: int
    hinted_class: Optional[NodeClass] = None


class CandidateProposer(Protocol):
    def propose(self, sentence: str) -> list[ProposedSpan]: ...


class GroundingGate:
    """The precision filter: wraps the Stage-8 adapters and memoizes
    ``(class, surface) → CURIE|None`` so each distinct surface form is resolved once
    (mandatory at corpus scale — one live lookup per surface, then cached)."""

    def __init__(self, adapters: Optional[dict] = None, *, cache: Optional[dict] = None):
        self._adapters = adapters if adapters is not None else default_adapters()
        self._cache: dict = cache if cache is not None else {}

    def resolve(self, surface: str, node_class: NodeClass) -> Optional[str]:
        key = f"{node_class.value}\t{surface.strip().lower()}"   # JSON-serializable for persistence
        if key in self._cache:
            return self._cache[key]
        adapter = self._adapters.get(node_class)
        curie = adapter.ground(surface, node_class) if adapter is not None else None
        self._cache[key] = curie
        return curie

    def resolve_many(self, items, *, max_workers: int = HP.Cost.GROUNDING_MAX_WORKERS) -> None:
        """Resolve a batch of (surface, node_class) CONCURRENTLY, filling the cache.
        Grounding is network-I/O-bound, so a thread pool gives near-linear speedup over
        the per-surface live calls. Already-cached items are skipped; failures cache as
        None (fail-closed, same as resolve)."""
        uniq: dict = {}
        for surface, node_class in items:
            key = f"{node_class.value}\t{surface.strip().lower()}"
            if key not in self._cache and key not in uniq:
                uniq[key] = (surface, node_class)
        if not uniq:
            return

        def _one(kv):
            key, (surface, node_class) = kv
            adapter = self._adapters.get(node_class)
            try:
                return key, (adapter.ground(surface, node_class) if adapter is not None else None)
            except Exception:
                return key, None

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            for key, curie in ex.map(_one, list(uniq.items())):
                self._cache[key] = curie


def load_grounding_cache(path) -> dict:
    """Load a persisted (class\\tsurface)->CURIE cache, or {} if absent.

    None-valued entries are STRIPPED on load.  A None in a persisted cache means
    "this surface was not found by a previous adapter run."  Loading it verbatim
    would short-circuit the GroundingGate for the whole run, preventing a stronger
    adapter (e.g. the mirror-backed 94k run) from ever being consulted — graph-wide
    node-identity fracture for every entity cached as None.  Stripping on load makes
    those entries invisible to the gate so the adapter gets a fresh chance.

    In-memory None-memoisation within a single run is still valid (same adapter for
    the whole run; caching None avoids redundant live calls) — that behaviour lives
    in GroundingGate.resolve and is intentionally unchanged."""
    p = Path(path)
    if p.exists():
        raw = json.loads(p.read_text(encoding="utf-8"))
        return {k: v for k, v in raw.items() if v is not None}
    return {}


def save_grounding_cache(path, cache: dict) -> None:
    """Persist non-None cache entries only.

    None values must never be written to disk: a persisted None would poison any
    future run that loads the cache, regardless of adapter strength.
    In-memory None entries (from failed lookups within the current run) are silently
    excluded here; they will be re-tried on the next run."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in cache.items() if v is not None}
    p.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")


def _overlaps(start: int, end: int, occupied: list) -> bool:
    return any(start < o_end and o_start < end for o_start, o_end in occupied)


def _ground_seed(span, gate):
    """Fill a dictionary-seed span's grounding via the gate when it is unfilled
    (lexicon CURIEs are currently empty). The CURIE threads into the Neo4j MERGE key,
    so an ungrounded seed yields a synonym-fragmented node. Resolve on the lexicon
    ``canonical`` (the gate normalizes), and keep every other field VERBATIM so the
    provenance invariant ``sentence[start:end]==text`` still holds. A seed that already
    carries a CURIE is returned untouched (gate not re-queried)."""
    if span.grounding is not None:
        return span
    curie = gate.resolve(span.canonical, span.node_class)
    if curie is None:
        return span
    return SpineEntitySpan(
        text=span.text, start=span.start, end=span.end,
        node_class=span.node_class, canonical=span.canonical, grounding=curie,
        matched_synonym=span.matched_synonym, score=span.score,
    )


# Source precedence for EQUAL-LENGTH overlap ties: a curated dictionary seed outranks
# an open-vocab model proposal (precision-first). Length always dominates source —
# a longer span wins regardless of which extractor produced it.
_SEED_PRIORITY = 1
_MODEL_PRIORITY = 0


def _proposal_passes_object_hygiene(surface: str, node_class: NodeClass) -> bool:
    """Object-side span hygiene for OPEN-VOCAB proposals — delegates to the single-source
    ``span_cleanup.object_hygiene_ok`` (shared with the production dict path in
    ``run_stage_a_pairs`` so the gate can't be present in one emit path and missing in another)."""
    return object_hygiene_ok(surface, node_class)


def _assemble(sentence, seed, proposed, gate, classes):
    """Dictionary seed ∪ grounded proposals for one sentence, resolved by leftmost-longest
    span arbitration (the spaCy ``filter_spans`` rule).

    Build the candidate set: every dict seed (grounding resolved via the cached gate so
    its verified CURIE reaches the write path), plus every model proposal that
    (1) satisfies the provenance invariant ``sentence[start:end] == text`` and (2) grounds
    to a CURIE via the gate (ungrounded proposals are dropped, never guessed).

    Then keep a non-overlapping set by maximal munch: sort by (length DESC, source
    precedence DESC, start ASC) and greedily accept spans that do not overlap an
    already-accepted one. So a LONGER grounded model span consumes a nested shorter dict
    seed (e.g. a model 'insulin resistance' Outcome consumes a dict 'insulin' Metabolite —
    this is what replaced the hand-maintained ligand-suppression patch in spine_ner); an
    EQUAL-length overlap goes to the curated dictionary seed (precision-first)."""
    candidates: list[tuple[int, SpineEntitySpan]] = [
        (_SEED_PRIORITY, _ground_seed(s, gate)) for s in seed
    ]
    for p in proposed:
        if sentence[p.start:p.end] != p.text:
            continue
        candidate_classes = (p.hinted_class,) if p.hinted_class is not None else classes
        for nc in candidate_classes:
            if not _proposal_passes_object_hygiene(p.text, nc):
                continue
            curie = gate.resolve(p.text, nc)
            if curie:
                candidates.append((_MODEL_PRIORITY, SpineEntitySpan(
                    text=p.text, start=p.start, end=p.end,
                    node_class=nc, canonical=p.text, grounding=curie,
                )))
                break
    candidates.sort(key=lambda c: (-(c[1].end - c[1].start), -c[0], c[1].start))
    out: list[SpineEntitySpan] = []
    occupied: list = []
    for _prio, span in candidates:
        if _overlaps(span.start, span.end, occupied):
            continue
        out.append(span)
        occupied.append((span.start, span.end))
    out.sort(key=lambda s: s.start)
    return out


def hybrid_extract(
    sentence: str, *, proposer: CandidateProposer, gate: GroundingGate,
    dictionary_ner=None, classes: tuple = _GROUNDABLE_CLASSES,
) -> list[SpineEntitySpan]:
    """Dictionary spans ∪ grounded model proposals for one sentence (sequential grounding)."""
    ner = dictionary_ner if dictionary_ner is not None else default_ner()
    return _assemble(sentence, list(ner.extract(sentence)), proposer.propose(sentence), gate, classes)


def hybrid_extract_batch(
    sentences: list, *, proposer: CandidateProposer, gate: GroundingGate,
    dictionary_ner=None, classes: tuple = _GROUNDABLE_CLASSES,
) -> list:
    """Per-paper batch: propose all sentences, ground their distinct surfaces CONCURRENTLY
    (the speed lever — grounding is I/O-bound), then assemble each sentence from the warm
    cache. Returns one span-list per input sentence, in order — identical output to calling
    hybrid_extract per sentence, but the grounding round-trips run in parallel."""
    ner = dictionary_ner if dictionary_ner is not None else default_ner()
    seeds = [list(ner.extract(s)) for s in sentences]
    proposals = [proposer.propose(s) for s in sentences]
    items = []
    for props in proposals:
        for p in props:
            for nc in ((p.hinted_class,) if p.hinted_class is not None else classes):
                items.append((p.text, nc))
    # Also warm the seed canonicals so their grounding resolves concurrently (same
    # cached gate _ground_seed reads from) — output is identical to sequential either way.
    for seed in seeds:
        for s in seed:
            if s.grounding is None:
                items.append((s.canonical, s.node_class))
    gate.resolve_many(items)        # concurrent warm of the cache
    return [_assemble(s, seed, props, gate, classes)
            for s, seed, props in zip(sentences, seeds, proposals)]

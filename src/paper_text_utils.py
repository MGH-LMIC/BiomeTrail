from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# P0 (audit 2026-06-24): the full-text index (artifacts/papers_spine_all_years_fulltext.jsonl) was
# written with full_text_path pointing at the OLD itertext cache (.../full_text/text/), which the
# 2026-06-24 table-free refetch superseded with a PARALLEL dir (.../full_text/text_tablefree/) and
# left the old cache to be cleaned — so it is no longer on disk. A raw indexed path therefore
# resolves to NOTHING, and the loader USED TO fall back to abstract-only SILENTLY, zeroing full-text
# usage across the entire corpus with zero signal (only 39% of records even declare a path, and
# 100% of those declared paths were dead). The fix: re-point a declared-but-missing path by basename
# to this canonical table-free dir, and emit a LOUD warning (or raise, under strict=) when a DECLARED
# full text cannot be found/read anywhere — never a silent degrade. A paper with NO declared
# full_text_path is a legitimate abstract-only paper and stays silent.
_REPO_ROOT = Path(__file__).resolve().parents[1]
_CANONICAL_TEXT_DIR = _REPO_ROOT / "artifacts" / "full_text" / "text_tablefree"


def _safe_read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


def _resolve_full_text_path(full_text_path: str, text_dir: Optional[Path]) -> Optional[Path]:
    """Resolve a declared ``full_text_path`` to an existing file, or ``None``.

    Tries the indexed path verbatim first; if that file is missing (the stale-index case:
    ``.../text/`` vs ``.../text_tablefree/``), re-points by basename to ``text_dir`` (caller
    override) then the canonical table-free dir. The basename re-point is what survives the index
    path mismatch without rewriting the 210k-row index in place.
"""
    direct = Path(full_text_path)
    if direct.is_file():
        return direct
    base = direct.name
    for d in (text_dir, _CANONICAL_TEXT_DIR):
        if d is not None:
            cand = Path(d) / base
            if cand.is_file():
                return cand
    return None


def paper_text(
    paper: dict[str, Any],
    *,
    text_dir: Optional[str | Path] = None,
    strict: bool = False,
) -> tuple[str, str]:
    """Assemble the text a paper contributes to relation extraction.

    For an OA paper we PREPEND title + abstract to the table-free JATS <body> rather than
    returning the body alone: the JATS <body> excludes <abstract> (it lives in <front>), so a
    body-only return silently drops the single most claim-dense, cleanest prose in the paper for
    the ~37% of papers that have a body — a real recall loss exactly where we have the most text,
    and it forfeits the abstract<->body corroboration the Evidence Strength score reads. Duplicate
    triples (an abstract claim restated in the body) collapse at group_pairs_by_distinct / the graph
    MERGE and become corroboration, not double-counting (same PMID, so no corroboration inflation).
    The source label stays "pmc_full_text" (it IS a full-text paper) so downstream OA/abstract
    accounting is unchanged.

    Path resolution (P0 fix, 2026-06-24): a DECLARED ``full_text_path`` missing on disk is re-pointed
    by basename to ``text_dir`` (if given) then the canonical table-free dir. If it still cannot be
    found or read, the loader LOGS a warning (or raises ``FileNotFoundError`` under ``strict=True``)
    instead of silently degrading to abstract-only. A paper with NO ``full_text_path`` is a
    legitimate abstract-only paper and stays silent.
"""
    title = str(paper.get("title") or "").strip()
    abstract = str(paper.get("abstract") or "").strip()
    full_text_path = str(paper.get("full_text_path") or "").strip()
    # "None" is the on-disk sentinel the harvester writes for abstract-only records — treat it as
    # "no declared full text", not as a path to resolve.
    if full_text_path.lower() == "none":
        full_text_path = ""

    if full_text_path:
        resolved = _resolve_full_text_path(
            full_text_path, Path(text_dir) if text_dir else None
        )
        full_text = _safe_read_text(resolved) if resolved is not None else ""
        if full_text:
            head = ". ".join(p for p in (title, abstract) if p)
            combined = f"{head}. {full_text}" if head else full_text
            return combined, "pmc_full_text"
        # Declared full text but unfindable/unreadable: LOUD, not silent.
        pmid = str(paper.get("pmid") or "?")
        if resolved is None:
            msg = (
                f"paper_text: declared full_text_path not found on disk (pmid={pmid}): "
                f"{full_text_path!r}; basename re-point missed under "
                f"{text_dir or _CANONICAL_TEXT_DIR}"
            )
        else:
            msg = (
                f"paper_text: full_text file resolved but empty/unreadable "
                f"(pmid={pmid}): {resolved}"
            )
        if strict:
            raise FileNotFoundError(msg)
        logger.warning(msg)

    if abstract:
        return f"{title}. {abstract}".strip(), "title_abstract"
    return title, "title"


def build_corpus_lookup(
    corpus_path: str | Path,
    *,
    text_dir: Optional[str | Path] = None,
) -> Callable[[str], Optional[str]]:
    """Build a ``pmid -> local table-free full text`` callable for the Stage-B sentence->paper forgery
    guard (``emit_edge(corpus_lookup=...)`` in ``src.spine_pipeline``).

    Where the guard belongs (2026-07-16 correction). Stage-A emits candidate PAIRS whose sentences are
    verbatim substrings of the source *by construction* (split_sentences -> NER match), so Stage-A has
    nothing to forge and needs no guard. Stage-B emits EDGES whose ``sentence`` is the LLM-returned
    ``cited`` string — the one place a synthesized sentence can enter — so the guard belongs at the
    Stage-B emit sites, and it needs a way to fetch a paper's local text by PMID. This is that callable.

    The corpus record carries NO inline body — only a ``full_text_path`` pointer (often stale) — so the
    text is resolved through ``paper_text`` (which self-heals a stale path by basename to the canonical
    table-free dir) rather than by opening the pointer directly. The returned text is
    ``"title. abstract. <table-free body>"`` — the SAME text Stage-A tokenized, so every faithful
    ``cited`` sentence is a verbatim substring and only a synthesized one is rejected.

    Cost: the corpus is streamed ONCE into a ``pmid -> record`` index (tiny metadata dicts; NO bodies
    held in memory), and each ``.txt`` is read at most once (``lru_cache``), so lookups cost O(distinct
    emitted PMIDs), not O(corpus). An unknown or abstract-only PMID returns ``None`` -> the guard falls
    back to the relaxed sha1 check and ADMITS the edge (fail-open: the mere absence of local full text
    is never treated as forgery, so no real edge is lost).
"""
    from src.artifact_utils import iter_jsonl  # noqa: PLC0415  (low-level IO; avoids an import cycle)

    rec_by_pmid: dict[str, dict[str, Any]] = {}
    for rec in iter_jsonl(corpus_path):
        pmid = str(rec.get("pmid") or "").strip()
        if pmid and pmid not in rec_by_pmid:
            rec_by_pmid[pmid] = rec

    @functools.lru_cache(maxsize=None)
    def _lookup(pmid: str) -> Optional[str]:
        rec = rec_by_pmid.get(str(pmid).strip())
        if rec is None:
            return None
        text, _ = paper_text(rec, text_dir=text_dir)
        return text or None

    return _lookup


__all__ = ["build_corpus_lookup", "paper_text"]

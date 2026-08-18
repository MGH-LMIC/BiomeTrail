"""PubMed efetch enrichment: PMID -> MeSH PublicationType strings.

Why this exists
``src.study_quality.score_edge`` accepts ``pub_types=`` (PubMed publication
types, e.g. ``["Randomized Controlled Trial"]``) and ranks methodology with
``study_type_rank``. Nothing populated ``pub_types`` until now: the loader ran
on corroboration alone. This module is the missing producer — a batchable NCBI
EUtils ``efetch`` call that maps each PMID to its ``<PublicationType>`` texts so
the study-quality composite tier can use the methodology signal.

DESIGN
- Pure metadata fetch. It NEVER drops or gates an edge; it only supplies the
  optional ``pub_types`` that ``score_edge`` already degrades around.
- No new dependencies. Uses ``urllib`` (imitating ``src.model_backends`` and
  ``src.harvest_pubmed``) and ``xml.etree`` for parsing.
- Batched: ``efetch`` accepts many ids per call (default 200). Batch ids are
  comma-joined and sent via POST body (the id csv can exceed GET URL limits for
  the 94k corpus).
- Rate-limited: NCBI allows ~3 req/s without an API key and ~10/s with one;
  ``sleep_s`` (default 0.34) is slept after each successful batch. An optional
  ``api_key`` / ``NCBI_API_KEY`` is appended to the request and lets the caller
  drop ``sleep_s``.
- On-disk JSON cache (pmid -> types): re-runs and the 94k corpus do not re-fetch
  already-known PMIDs. New results are MERGED into the cache after each batch so
  a long run that dies partway keeps its progress.
- Per-batch fault isolation: a network OR parse error in one batch is logged and
  skipped; its PMIDs are simply absent from the result (``score_edge`` treats an
  absent / empty ``pub_types`` as "no methodology signal", not a drop).

FETCH vs LOAD
Fetching is an EXPLICIT, separate step that writes the cache. The Neo4j loader
reads the cache only (``--pubtypes-cache``) and never touches the network during
a load — see ``scripts/neo4j_load_spine.py``.
"""
from __future__ import annotations

import json
import logging
import os
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from src.hyperparams_config import HP

logger = logging.getLogger(__name__)

EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
DEFAULT_BATCH_SIZE = HP.Fetch.EFETCH_BATCH_SIZE  # was 200
DEFAULT_SLEEP_S = 0.34  # ~3 req/s ceiling without an NCBI api_key


# On-disk cache helpers.
def load_pubtypes_cache(path: str | Path | None) -> dict[str, list[str]]:
    """Load a pmid -> publication-types JSON cache.

    Missing / unreadable / malformed files degrade to an empty cache (the
    enrichment is descriptive, never load-bearing for acceptance).
"""
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("pubtypes cache unreadable (%s): %s", p, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("pubtypes cache is not a JSON object: %s", p)
        return {}
    # Coerce to the contract: str pmid -> list[str].
    out: dict[str, list[str]] = {}
    for k, v in data.items():
        if isinstance(v, list):
            out[str(k)] = [str(x) for x in v]
    return out


def _write_pubtypes_cache(path: str | Path, cache: dict[str, list[str]]) -> None:
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True), encoding="utf-8")


# XML parsing.
def _parse_publication_types(xml_blob: str) -> dict[str, list[str]]:
    """Parse one efetch XML response into pmid -> [PublicationType, ...].

    Each ``<PubmedArticle>`` yields its ``MedlineCitation/PMID`` and the texts of
    every ``MedlineCitation/Article/PublicationTypeList/PublicationType``.
    Articles without a PMID are skipped. Raises on malformed XML so the caller's
    per-batch try/except can isolate the failure.
"""
    root = ET.fromstring(xml_blob)
    out: dict[str, list[str]] = {}
    for article in root.iter("PubmedArticle"):
        pmid_el = article.find("MedlineCitation/PMID")
        if pmid_el is None or not (pmid_el.text or "").strip():
            continue
        pmid = pmid_el.text.strip()
        types: list[str] = []
        for pt in article.findall(
            "MedlineCitation/Article/PublicationTypeList/PublicationType"
        ):
            text = (pt.text or "").strip()
            if text and text not in types:
                types.append(text)
        out[pmid] = types
    return out


# HTTP (POST body so the id csv never blows the GET URL length limit).
def _efetch_xml(ids: list[str], *, api_key: str | None, timeout: int = HP.Fetch.EFETCH_TIMEOUT_SECONDS) -> str:  # timeout was 60
    params: dict[str, str] = {
        "db": "pubmed",
        "id": ",".join(ids),
        "retmode": "xml",
    }
    if api_key:
        params["api_key"] = api_key
    encoded = urlparse.urlencode(params).encode("utf-8")
    request = urlrequest.Request(EFETCH_URL, data=encoded, method="POST")
    with urlrequest.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8")


# Public API.
def fetch_publication_types(
    pmids: list[str],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    cache_path: str | Path | None = None,
    api_key: str | None = None,
    sleep_s: float = DEFAULT_SLEEP_S,
) -> dict[str, list[str]]:
    """Map each PMID to its PubMed PublicationType strings via NCBI efetch.

    Args:
        pmids: PMIDs to resolve (duplicates and falsy entries are ignored).
        batch_size: max ids per efetch call (NCBI accepts large batches; <=200).
        cache_path: optional JSON cache (pmid -> types). Cached PMIDs are served
            without a network call; new results are merged back into the cache
            after each successful batch.
        api_key: NCBI API key (raises the rate ceiling). Falls back to the
            ``NCBI_API_KEY`` env var when not passed.
        sleep_s: seconds slept after each successful batch (rate-limit politeness;
            pass 0 in tests).

    Returns:
        A dict of pmid -> list[str] for every PMID that resolved (from cache or
        network). PMIDs in a failed batch, or absent from the efetch response,
        are simply missing — callers (``score_edge``) degrade gracefully.

    Per-batch network/parse errors are logged and skipped; they never abort the
    whole run.
"""
    if api_key is None:
        api_key = os.environ.get("NCBI_API_KEY") or None

    cache = load_pubtypes_cache(cache_path) if cache_path else {}

    # De-dup, preserve order, drop falsy.
    wanted: list[str] = []
    seen: set[str] = set()
    for p in pmids:
        if not p:
            continue
        sp = str(p)
        if sp not in seen:
            seen.add(sp)
            wanted.append(sp)

    result: dict[str, list[str]] = {}
    to_fetch: list[str] = []
    for pmid in wanted:
        if pmid in cache:
            result[pmid] = cache[pmid]
        else:
            to_fetch.append(pmid)

    if not to_fetch:
        return result

    bsize = max(1, int(batch_size))
    for i in range(0, len(to_fetch), bsize):
        batch = to_fetch[i : i + bsize]
        try:
            xml_blob = _efetch_xml(batch, api_key=api_key)
            parsed = _parse_publication_types(xml_blob)
        except (urlerror.URLError, ET.ParseError, ValueError, OSError) as exc:
            logger.warning(
                "efetch batch failed (%d ids, first=%s): %s — skipping batch",
                len(batch),
                batch[0] if batch else "?",
                exc,
            )
            continue

        for pmid, types in parsed.items():
            result[pmid] = types
            cache[pmid] = types

        if cache_path:
            try:
                _write_pubtypes_cache(cache_path, cache)
            except OSError as exc:
                logger.warning("could not write pubtypes cache %s: %s", cache_path, exc)

        if sleep_s:
            time.sleep(sleep_s)

    return result


__all__ = [
    "EFETCH_URL",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_SLEEP_S",
    "fetch_publication_types",
    "load_pubtypes_cache",
]

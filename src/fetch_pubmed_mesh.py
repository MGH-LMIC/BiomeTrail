"""Fetch PubMed MeSH headings + publication types for PMIDs (the input to evidence_level tagging).

The corpus harvest stored only journal/IF metadata, not MeSH — so we fetch it on demand via
E-utilities efetch (db=pubmed, free, batched ≤200 ids/call). `parse_pubmed_xml` is split out and
pure so it can be unit-tested offline without the network. Results cache to a JSONL so re-runs are
incremental.
"""
from __future__ import annotations
import json
import logging
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from src.config import MESH_CACHE
from src.http_resilience import http_get_text as _resilient_get_text
from src.hyperparams_config import HP

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
CACHE = ROOT / MESH_CACHE


def parse_pubmed_xml(xml_text: str) -> dict[str, dict[str, list[str]]]:
    """Parse an efetch db=pubmed XML set -> {pmid: {"mesh": [...], "pub_types": [...]}}."""
    out: dict[str, dict[str, list[str]]] = {}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for art in root.iter("PubmedArticle"):
        cit = art.find("MedlineCitation")
        if cit is None:
            continue
        pmid_el = cit.find("PMID")
        pmid = (pmid_el.text or "").strip() if pmid_el is not None else ""
        if not pmid:
            continue
        mesh = [d.text.strip() for d in cit.iterfind(".//MeshHeadingList/MeshHeading/DescriptorName")
                if d.text and d.text.strip()]
        pubs = [p.text.strip() for p in art.iterfind(".//PublicationTypeList/PublicationType")
                if p.text and p.text.strip()]
        out[pmid] = {"mesh": mesh, "pub_types": pubs}
    return out


def fetch_mesh_batch(
    pmids: list[str],
    *,
    timeout: int = HP.Fetch.MESH_TIMEOUT_SECONDS,
    retries: int = HP.Fetch.MESH_MAX_RETRIES,
) -> dict:
    """efetch one batch (<=200 pmids) -> {pmid: {mesh, pub_types}}.

    Uses the resilient HTTP layer (exponential backoff, logged retries).
    Raises on final failure — NEVER silently returns {}.  Callers that want
    batch-level resilience must catch and log explicitly (see fetch_mesh).
"""
    url = EFETCH_URL + "?" + urllib.parse.urlencode(
        {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"})
    # _resilient_get_text raises on final failure; no silent swallow here.
    xml_text = _resilient_get_text(url, timeout=timeout, max_retries=retries, backoff_base=2.0)
    return parse_pubmed_xml(xml_text)


def fetch_mesh(
    pmids,
    *,
    batch: int = HP.Fetch.MESH_BATCH_SIZE,
    sleep: float = 0.35,
    use_cache: bool = True,
) -> dict:
    """Fetch (and cache) MeSH for many PMIDs. Returns {pmid: {mesh, pub_types}}.

    A batch that permanently fails is logged at ERROR (naming the exact lost PMIDs)
    and counted; remaining batches continue. Partial results are returned — but no
    failure is ever silent.
"""
    pmids = [str(p) for p in dict.fromkeys(pmids)]  # de-dup, keep order
    cached: dict[str, dict] = {}
    if use_cache and CACHE.exists():
        for line in CACHE.open():
            d = json.loads(line)
            cached[d["pmid"]] = {"mesh": d["mesh"], "pub_types": d["pub_types"]}
    todo = [p for p in pmids if p not in cached]
    failed_batches = 0
    if todo:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        with CACHE.open("a", encoding="utf-8") as f:
            for i in range(0, len(todo), batch):
                batch_pmids = todo[i:i + batch]
                try:
                    got = fetch_mesh_batch(batch_pmids)
                except Exception as exc:
                    failed_batches += 1
                    logger.error(
                        "fetch_mesh_batch: permanent failure for %d PMIDs "
                        "[%s... %s] (%s: %s) — these PMIDs will have no MeSH data",
                        len(batch_pmids),
                        batch_pmids[0],
                        batch_pmids[-1],
                        type(exc).__name__,
                        exc,
                    )
                    # Skip caching for this batch; continue with remaining batches.
                    continue
                for p in batch_pmids:
                    rec = got.get(p, {"mesh": [], "pub_types": []})
                    cached[p] = rec
                    f.write(json.dumps({"pmid": p, **rec}) + "\n")
                f.flush()
                time.sleep(sleep)
    if failed_batches:
        logger.error(
            "fetch_mesh: %d batch(es) failed permanently; "
            "affected PMIDs have no MeSH data in this run",
            failed_batches,
        )
    return {p: cached[p] for p in pmids if p in cached}


def main() -> int:
    # CLI: read PMIDs (one per line) from argv[1], fetch+cache MeSH.
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    pmids = [l.strip() for l in src.open()] if src else []
    res = fetch_mesh([p for p in pmids if p])
    print(f"fetched MeSH for {len(res)} PMIDs -> {CACHE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

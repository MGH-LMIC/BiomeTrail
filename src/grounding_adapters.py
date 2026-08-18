"""Grounding adapters — resolve a spine node's surface form to a VERIFIED CURIE.

Anti-hallucination contract (load-bearing): a CURIE is returned ONLY when the
authoritative ontology service returns an entry whose label / synonym / scientific
name **exactly equals** the surface form (whitespace+case normalized). No match,
ambiguity, wrong namespace, or network error → ``None``. IDs are never recalled
from memory — they come from the live service. (OLS returns near-matches like
"p-nitrophenyl butyrate" for "butyrate"; the whole-string check rejects them.)

Services: NCBI E-utilities (NCBITaxon), EBI OLS4 (ChEBI / GO / MONDO), UniProt REST
(receptors; reviewed/SwissProt, human). Each adapter takes an injectable ``fetch``
(url → parsed JSON) so the matching logic is unit-tested without network.
"""
from __future__ import annotations

import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from typing import Optional

logger = logging.getLogger(__name__)
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote

from src.http_resilience import http_get_json as _resilient_get_json
from src.http_resilience import http_get_text as _resilient_get_text
from src.hyperparams_config import HP
from src.spine_ontology import NodeClass
from src.text_norm import normalize_key

_UA = "sanomap-metabolome-hub/0.1 (metabolite-receptor spine grounding)"
_WS = re.compile(r"\s+")


def _norm(s) -> str:
    return normalize_key(s)   # single source: src.text_norm (ingest≡lookup invariant)


def _http_get_json(
    url: str,
    *,
    timeout: int = HP.Fetch.ADAPTER_HTTP_TIMEOUT_SECONDS,
    retries: int = HP.Fetch.ADAPTER_HTTP_MAX_RETRIES,
) -> dict:
    """Delegate to http_resilience with true exponential backoff (replaces linear backoff)."""
    return _resilient_get_json(url, timeout=timeout, max_retries=retries, backoff_base=2.0)


def _http_get_text(
    url: str,
    *,
    timeout: int = HP.Fetch.ADAPTER_HTTP_TIMEOUT_SECONDS,
    retries: int = HP.Fetch.ADAPTER_HTTP_MAX_RETRIES,
) -> str:
    """Delegate to http_resilience with true exponential backoff (replaces linear backoff)."""
    return _resilient_get_text(url, timeout=timeout, max_retries=retries, backoff_base=2.0)


class NcbiTaxonAdapter:
    """NCBI Taxonomy via E-utilities — exact scientific-name match RESTRICTED to
    microbial lineages (Bacteria / Archaea / Viruses / Fungi) → NCBITaxon:<id>.
    Plants, animals, and other eukaryotes are rejected even though they carry valid
    TaxIDs (the class gate: a real id is necessary but not sufficient — it must be
    the right *kind*)."""

    namespace = "NCBITaxon"
    _MICROBIAL_CLADES = {"bacteria", "archaea", "viruses", "viroids", "fungi"}

    def __init__(self, *, fetch=None, fetch_text=None):
        self._fetch = fetch or _http_get_json
        self._fetch_text = fetch_text or _http_get_text

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None) -> Optional[str]:
        q = str(surface_form or "").strip()
        if not q:
            return None
        url = ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
               "?db=taxonomy&retmode=json&term=" + quote(q + "[Scientific Name]"))
        try:
            data = self._fetch(url)
        except Exception as exc:
            logger.warning(
                "NcbiTaxonAdapter: fetch failed for %r (%s); returning None",
                q, type(exc).__name__,
            )
            return None
        ids = ((data.get("esearchresult") or {}).get("idlist")) or []
        if len(ids) != 1:                          # 0 or ambiguous → null
            return None
        if not self._is_microbial(ids[0]):         # class gate → reject plants/animals
            return None
        return f"NCBITaxon:{ids[0]}"

    def _is_microbial(self, taxid: str) -> bool:
        """True iff the taxon's lineage includes a microbial clade. Fail-closed."""
        url = ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
               f"?db=taxonomy&id={quote(str(taxid))}&retmode=xml")
        try:
            root = ET.fromstring(self._fetch_text(url))
        except Exception as exc:
            logger.warning(
                "NcbiTaxonAdapter: lineage/microbial check failed for taxid %r (%s); failing closed",
                taxid, type(exc).__name__,
            )
            return False
        lineage = root.findtext(".//Taxon/Lineage") or ""
        tokens = {t.strip().lower() for t in lineage.split(";")}
        return bool(tokens & self._MICROBIAL_CLADES)


class OlsAdapter:
    """Exact-match grounding against an EBI OLS4 ontology (chebi / go / mondo)."""

    def __init__(self, ontology: str, namespace: str, *, fetch=None):
        self.ontology = ontology
        self.namespace = namespace
        self._fetch = fetch or _http_get_json

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None) -> Optional[str]:
        q = str(surface_form or "").strip()
        if not q:
            return None
        url = (f"https://www.ebi.ac.uk/ols4/api/search?q={quote(q)}&ontology={self.ontology}"
               f"&exact=true&queryFields=label,synonym&fieldList=obo_id,label,synonym"
               f"&rows={HP.Grounding.ADAPTER_ROWS_CAP}")
        try:
            data = self._fetch(url)
        except Exception as exc:
            logger.warning(
                "OlsAdapter(%s): fetch failed for %r (%s); returning None",
                self.ontology, q, type(exc).__name__,
            )
            return None
        for doc in ((data.get("response") or {}).get("docs")) or []:
            obo_id = doc.get("obo_id")
            if not obo_id or not str(obo_id).upper().startswith(self.namespace.upper() + ":"):
                continue
            candidates = [doc.get("label"), *(doc.get("synonym") or [])]
            if any(_norm(c) == _norm(q) for c in candidates):
                return str(obo_id)
        return None


class UniProtAdapter:
    """Receptors via UniProtKB REST — exact gene-symbol/synonym match (reviewed, human)
    RESTRICTED to proteins annotated as receptors (Receptor keyword kw-0675 or GO
    signaling-receptor-activity 0038023). The class gate rejects kinases, structural
    proteins, and other non-receptor genes that would otherwise ground to a valid id."""

    namespace = "UniProtKB"
    _RECEPTOR_FILTER = "%28keyword:KW-0675+OR+go:0038023%29"   # receptor KW or signaling-receptor-activity

    def __init__(self, *, fetch=None, organism: str = "9606"):
        self._fetch = fetch or _http_get_json
        self.organism = organism

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None) -> Optional[str]:
        q = str(surface_form or "").strip()
        if not q:
            return None
        url = (f"https://rest.uniprot.org/uniprotkb/search?query=gene:{quote(q)}"
               f"+AND+organism_id:{self.organism}+AND+reviewed:true"
               f"+AND+{self._RECEPTOR_FILTER}"
               f"&fields=accession,gene_names&format=json&size={HP.Grounding.ADAPTER_SIZE_CAP}")
        try:
            data = self._fetch(url)
        except Exception as exc:
            logger.warning(
                "UniProtAdapter: fetch failed for %r (%s); returning None",
                q, type(exc).__name__,
            )
            return None
        for r in data.get("results") or []:
            acc = r.get("primaryAccession")
            names: list = []
            for gene in r.get("genes") or []:
                primary = (gene.get("geneName") or {}).get("value")
                if primary:
                    names.append(primary)
                for syn in gene.get("synonyms") or []:
                    val = syn.get("value")
                    if val:
                        names.append(val)
            if acc and any(_norm(n) == _norm(q) for n in names):
                return f"UniProtKB:{acc}"
        return None


class GtoPdbAdapter:
    """Receptors via the IUPHAR/Guide to Pharmacology web service — exact match on a
    target's name/abbreviation/systematic-name (or a unique gene-symbol hit) → GtoPdb:<id>.
    Complements UniProt: GtoPdb is keyed by receptor *names* ("free fatty acid receptor 2",
    "FFA2") that UniProt's gene-symbol search misses, so it lifts receptor recall — the
    spine's thinnest layer — without weakening the exact-match-or-null contract."""

    namespace = "GtoPdb"
    _BASE = "https://www.guidetopharmacology.org/services/targets"
    _MATCH_FIELDS = ("name", "abbreviation", "systematicName")

    def __init__(self, *, fetch=None):
        self._fetch = fetch or _http_get_json

    def _targets(self, url: str) -> list:
        try:
            data = self._fetch(url)
        except Exception as exc:
            # Was a SILENT swallow (trace audit 2026-06-24): a GtoPdb fetch failure returned [] with
            # no signal, silently capping receptor grounding recall. Log it so the failure is
            # observable; still degrade to [] (exact-match-or-null contract — never guess a CURIE).
            logger.warning("GtoPdbAdapter: target fetch failed (%s); returning no match for %s",
                           type(exc).__name__, url)
            return []
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("targets") or []
        return []

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None) -> Optional[str]:
        q = str(surface_form or "").strip()
        if not q:
            return None
        # (a) name search — accept only a client-verified whole-string exact match.
        nq = _norm(q)
        targets = self._targets(f"{self._BASE}?name={quote(q)}")
        ids = {t.get("targetId") for t in targets
               if t.get("targetId") is not None
               and any(_norm(t.get(f)) == nq for f in self._MATCH_FIELDS)}
        if len(ids) == 1:
            return f"GtoPdb:{ids.pop()}"
        # (b) gene-symbol search — server-side exact symbol filter; accept a unique hit.
        targets = self._targets(f"{self._BASE}?geneSymbol={quote(q)}")
        ids = {t.get("targetId") for t in targets if t.get("targetId") is not None}
        if len(ids) == 1:
            return f"GtoPdb:{ids.pop()}"
        return None


class FirstHitAdapter:
    """Compose adapters: return the first non-null grounding. A recall fallback (e.g.
    UniProt primary, GtoPdb secondary) that preserves every adapter's exact-match-or-null
    contract — it only widens *which* authority can answer, never relaxes the match."""

    def __init__(self, adapters):
        self.adapters = list(adapters)
        self.namespace = self.adapters[0].namespace if self.adapters else None

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None) -> Optional[str]:
        for adapter in self.adapters:
            curie = adapter.ground(surface_form, node_class)
            if curie:
                return curie
        return None


def default_adapters() -> dict:
    return {
        NodeClass.MICROBE: NcbiTaxonAdapter(),
        NodeClass.METABOLITE: OlsAdapter("chebi", "CHEBI"),
        # UniProt primary (stable gene-symbol groundings) + GtoPdb recall fallback.
        NodeClass.RECEPTOR: FirstHitAdapter([UniProtAdapter(), GtoPdbAdapter()]),
        NodeClass.PATHWAY: OlsAdapter("go", "GO"),
        NodeClass.OUTCOME: OlsAdapter("mondo", "MONDO"),
    }


def ground_node(surface_form: str, node_class: NodeClass, adapters: Optional[dict] = None) -> Optional[str]:
    """Resolve one node to a verified CURIE (or None). Dispatches by node class."""
    adapters = adapters if adapters is not None else default_adapters()
    adapter = adapters.get(node_class)
    return adapter.ground(surface_form, node_class) if adapter else None

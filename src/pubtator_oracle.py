"""PubTator Central (PubTator3) as an INDEPENDENT contradiction oracle for entity grounding.

Why an external oracle at all. Every gate upstream of this one reads the same text with the same
its own taggers) and a different vocabulary (MeSH/NCBI Taxon). Where it disagrees with us about the
SAME span, that disagreement is evidence no internal gate can produce.

Contradiction-only, by construction. ``verdict`` returns CONTRADICT or UNCLEAR — never CONFIRM.
PubTator agreeing with us is not evidence we are right; it is the absence of evidence we are wrong,
and letting it confirm would silently import its errors into our graph. Asymmetry is the point.

Concept-level, not identifier-level. MONDO/HP frequently carry no MeSH xref, so comparing raw ids
scored `crc` (MONDO:0024331) against MESH:D015179 "Colorectal Neoplasms" as a DISAGREEMENT. That
confound produced a 51% false-fire reading on 2026-07-25; resolving each descriptor to its own term
labels and comparing through ``abbrev_resolver.label_agreement`` corrected it to ~4.5%. The same
matcher backs both levers on purpose — one instrument, one measured precision.

FAIL-OPEN. An unreachable or malformed response degrades every verdict to UNCLEAR and sets
``degraded``; it must never manufacture a drop. The flag exists because a silently degraded oracle
reporting zero contradictions is indistinguishable from a clean lane.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from src.abbrev_resolver import label_agreement

PUBTATOR_URL = ("https://www.ncbi.nlm.nih.gov/research/pubtator3-api/publications/export/biocjson"
                "?pmids={pmids}&full=true")
MESH_URL = "https://id.nlm.nih.gov/mesh/lookup/details?descriptor={descriptor}"

# only short surfaces are worth annotating against — the ambiguity this oracle exists to catch is an
# acronym problem, and keeping the parsed payload small keeps a full-text document cheap to hold.
MAX_SURFACE_LEN = 5


def _urlopen_text(url: str, timeout: int = 120) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _default_mesh_lookup(descriptor: str) -> list[str]:
    try:
        body = _urlopen_text(MESH_URL.format(descriptor=urllib.parse.quote(descriptor)), timeout=30)
        return [t["label"] for t in json.loads(body).get("terms", []) if t.get("label")]
    except Exception:  # noqa: BLE001 - a missing descriptor must not break the caller
        return []


@dataclass
class PubTatorOracle:
    """Batched, cached, rate-limited access to PubTator3 annotations, exposed as a one-way gate."""

    VERDICTS = ("CONTRADICT", "UNCLEAR")

    fetch: Callable[[str], str] = _urlopen_text
    mesh_lookup: Callable[[str], list[str]] = _default_mesh_lookup
    batch_size: int = 20
    min_interval_s: float = 0.34          # NCBI asks for <= 3 requests/second
    degraded: bool = False
    _docs: dict = field(default_factory=dict)      # pmid -> {surface: [type|identifier, ...]}
    _mesh: dict = field(default_factory=dict)      # descriptor -> [term label, ...]
    _last_call: float = 0.0
    stats: dict = field(default_factory=lambda: {"fetches": 0, "fetch_failures": 0,
                                                 "pmids_cached": 0, "contradictions": 0})

    # --- fetching -------------------------------------------------------------------------------
    def _batches(self, pmids) -> list[list[str]]:
        items = list(pmids)
        return [items[i:i + self.batch_size] for i in range(0, len(items), self.batch_size)]

    def _throttle(self) -> None:
        if self.min_interval_s <= 0:
            return
        gap = time.monotonic() - self._last_call
        if gap < self.min_interval_s:
            time.sleep(self.min_interval_s - gap)
        self._last_call = time.monotonic()

    def prefetch(self, pmids: Iterable[str]) -> None:
        """Populate the cache for ``pmids``. Every PMID asked for is marked as attempted, so a failed
        batch is not retried forever and a missing document reads as 'no annotations', not 'unknown'."""
        todo = [p for p in dict.fromkeys(str(p) for p in pmids) if p not in self._docs]
        for chunk in self._batches(todo):
            self._throttle()
            try:
                body = self.fetch(PUBTATOR_URL.format(pmids=",".join(chunk)))
                self.stats["fetches"] += 1
                parsed = self._parse(body)
            except Exception:  # noqa: BLE001 - network/JSON failures are expected; fail OPEN
                self.stats["fetch_failures"] += 1
                self.degraded = True
                parsed = {}
            for pmid, anns in parsed.items():
                self._docs[pmid] = anns
            for p in chunk:                       # attempted-but-absent -> empty, never re-fetched
                self._docs.setdefault(p, {})
            self.stats["pmids_cached"] = len(self._docs)

    @staticmethod
    def _parse(body: str) -> dict:
        """PubTator returns one JSON document per line. Malformed lines are skipped, not raised on."""
        out: dict = {}
        chunks = [ln for ln in (body or "").splitlines() if ln.strip()]
        docs = []
        for line in chunks:
            try:
                docs.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
        if not docs and chunks:
            # the endpoint normally emits JSONL, but a single pretty-printed object is also valid;
            # falling back keeps a formatting change from silently yielding zero annotations
            try:
                docs.append(json.loads(body))
            except Exception:  # noqa: BLE001
                return out
        for doc in docs:
            for d in (doc.get("PubTator3") or [doc]):
                pmid = str(d.get("pmid") or "")
                if not pmid:
                    continue
                anns: dict = out.setdefault(pmid, {})
                for pas in d.get("passages", []) or []:
                    for a in pas.get("annotations", []) or []:
                        text = (a.get("text") or "").strip().lower()
                        if not text or len(text) > MAX_SURFACE_LEN:
                            continue
                        infons = a.get("infons") or {}
                        ident = infons.get("identifier")
                        if not ident or ident == "-":
                            continue
                        anns.setdefault(text, []).append(f"{infons.get('type')}|{ident}")
        return out

    # --- concept resolution ---------------------------------------------------------------------
    def _concept_terms(self, identifier: str) -> list[str]:
        """Human-readable terms for one PubTator identifier, or [] when it is not a MeSH descriptor
        (a Gene or Species id has no comparable label, so it stays undecidable rather than wrong)."""
        if "MESH:" not in identifier:
            return []
        desc = identifier.split("MESH:")[-1]
        if desc not in self._mesh:
            try:
                self._mesh[desc] = self.mesh_lookup(desc) or []
            except Exception:  # noqa: BLE001
                self._mesh[desc] = []
        return self._mesh[desc]

    # --- the gate --------------------------------------------------------------------------------
    def verdict(self, surface: str, curie_labels, pmid: str) -> str:
        """CONTRADICT when PubTator's concept for this exact span denotes something else; else UNCLEAR.

        CONTRADICT requires that EVERY decidable annotation of the span mismatches our labels. One
        agreeing sense is enough to withhold the drop — the recall side of the fence.
"""
        labels = [x for x in (curie_labels or []) if x and x.strip()]
        surface = (surface or "").strip().lower()
        if not surface or not labels:
            return "UNCLEAR"
        pmid = str(pmid)
        if pmid not in self._docs:
            self.prefetch([pmid])
        if self.degraded and pmid not in self._docs:
            return "UNCLEAR"
        idents = (self._docs.get(pmid) or {}).get(surface) or []
        verdicts = set()
        for ident in idents:
            terms = self._concept_terms(ident)
            if not terms:
                continue                       # non-MeSH or unresolvable -> undecidable, not a drop
            verdicts.add(label_agreement(terms[0], labels)
                         if len(terms) == 1 else self._best(terms, labels))
        if verdicts and verdicts <= {"MISMATCH"}:
            self.stats["contradictions"] += 1
            return "CONTRADICT"
        return "UNCLEAR"

    @staticmethod
    def _best(terms: list[str], labels) -> str:
        """A descriptor carries several entry terms; the most favourable one wins, so a wording quirk
        in one synonym cannot manufacture a contradiction."""
        seen = {label_agreement(t, labels) for t in terms}
        if "MATCH" in seen:
            return "MATCH"
        if "UNCLEAR" in seen:
            return "UNCLEAR"
        return "MISMATCH"


def build_oracle(cache: Optional[dict] = None, **kw) -> PubTatorOracle:
    """Factory used by the pipeline; ``cache`` lets a caller persist ``_docs`` across runs."""
    o = PubTatorOracle(**kw)
    if cache:
        o._docs.update(cache)
        o.stats["pmids_cached"] = len(o._docs)
    return o

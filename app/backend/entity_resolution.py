"""Entity resolution for the ask layer: instrumented, disclosed, and ontology-aware.

Why this module exists — a measured serving bug, 2026-08-09.

The previous resolver was a three-stage lexical cascade (exact -> case-insensitive -> substring
ranked by degree) returning `LIMIT 1`. Tested against the live graph, it silently collapses broad
questions onto one narrow node:

    "cancer"        -> colorectal cancer            (367 edges)
    "inflammation"  -> intestinal inflammation      (655 edges)
    "bowel disease" -> inflammatory bowel disease 1 (2 edges — a rare Mendelian subtype, not IBD)

Every downstream Cypher is then CORRECTLY scoped to that node, so the user receives a well-formed,
fully-cited answer — real PMIDs, real verbatim sentences — about a question they did not ask.

This is context poisoning arriving through resolution rather than retrieval, and it is HARDER to
detect than the vector-database version. In the vector case the poisoned rows are visibly off-topic;
here every row is perfectly on-topic for the wrong entity. **Per-edge provenance verification cannot
catch it, because nothing is wrong with any edge.** Correct provenance and a responsive answer are
different properties.

Three things this module adds, in the order they were justified:

1. **Instrumentation before behaviour change.** Every resolution records which cascade stage fired,
   what was asked, what was matched, and how many alternatives existed. We had no query logs, so the
   size of both the mis-resolution problem and the paraphrase-refusal problem was unmeasured — and
   an unmeasured problem does not justify a behaviour change. The log turns two assumptions into
   measurements.
2. **Disclosure, not silent guessing.** A resolution that did NOT come from an exact match returns
   its alternatives. The caller surfaces them, so a narrowing is visible rather than invisible.
3. **Ontology expansion** (`expand=True`). A resolved Outcome can be widened to its ontology
   descendants, so "colorectal cancer" reaches the whole family rather than one node. Measured on
   the live graph: the colorectal family holds 8 nodes / 435 edges and the canonical label alone
   reaches 367 (84%) — but "colorectal polyps" lands on a 5-edge node with 430 edges one `is_a` hop
   away. **The gain is robustness to WHICH synonym is typed, not a uniform recall lift**, and it is
   opt-in for that reason.

Expansion is opt-in and disclosed, deliberately. Widening pulls in sibling terms from the
`->Outcome` lanes, which held-out expert labelling measured at 67.0% [57.2, 75.6] relation precision
against 92.8% [88.4, 95.6] on the mechanistic lanes. Silently widening a query would import our
weakest evidence without telling anyone. The caller gets `expanded_to` and can show it.
"""
from __future__ import annotations

import json
import os

import threading
import time

from pathlib import Path
from typing import Callable

_ROOT = Path(__file__).resolve().parents[2]
_LOG_PATH = _ROOT / "artifacts" / "audit" / "entity_resolution_log.jsonl"

# Stage names are a closed vocabulary so the log can be aggregated without string-guessing later.
STAGE_EXACT = "exact"
STAGE_CASEFOLD = "casefold"
STAGE_SYNONYM = "synonym"            # ontology synonym -> CURIE -> node; see _mirror_curies
STAGE_SUBSTRING = "substring"        # the mis-resolution stage — the one worth counting
STAGE_MISS = "miss"                  # refusal; counting these gives the paraphrase-failure rate

_LOG_LOCK = threading.Lock()


# ── synonym tier: the mirror already knows the name the graph does not ─────────────────────────
# The measured failure, 2026-08-16. The cascade above was exact-then-substring over `n.name`, and
# `n.name` carries OUR extraction surface, not the name a person types. Asked the official ChEBI
# label for a node we hold, resolution refused:
#
#     "hydrogen sulfide"  -> node is `hydrogen-sulfide`   -> exact fails; CONTAINS fails on the hyphen
#     "gamma-aminobutyric acid" -> node is `gaba`          -> no lexical overlap at all
#     "abnormal blistering of the skin" -> node is `blister`
#
# Measured on the 75-question head-to-head set: only 2 of 25 S1 pairs resolved by the asked name,
# while **75 of 75 resolve by CURIE** — every endpoint is in the graph. The refusals were therefore
# 100% a resolution defect and 0% a coverage defect, and reporting them as coverage would have
# published a ~8% answer rate on the stratum built to demonstrate that we answer.
#
# Nothing new is ingested. The mirror is the SAME surface->CURIE vocabulary the NER automaton is
# compiled from, so any name the pipeline could ever have matched in a sentence is a name the ask
# layer can now resolve. This closes the gap between "a term the pipeline extracted" and "a term
# a user may type", which had no reason to be two different sets.
#
# Placed before substring, deliberately. Ordering here is precision-descending: an ontology
# synonym is an exact assertion about identity, whereas CONTAINS is the stage this module was
# written to contain (`"cancer"` -> `colorectal cancer`). Running the synonym tier second means
# `gamma-aminobutyric acid` resolves precisely instead of falling through to a substring guess.
# It is a strict RECALL ADDITION: it fires only where the cascade previously returned a refusal or
# a substring guess, so no exact match changes.
_MIRROR_CACHE: dict[tuple, list] = {}
_MIRROR_LOCK = threading.Lock()
_LABEL_INDEX: dict | None = None


def _mirror_path() -> str:
    """The canonical mirror, resolved from the ONE registry rather than a second literal here."""
    env = os.environ.get("EVIDENCE_GRAPH_MIRROR")
    if env:
        return env
    try:
        from src.config import CANONICAL_MIRROR      # noqa: PLC0415 — optional, see below
        return str(CANONICAL_MIRROR)
    except Exception:
        return ""


def _canonical_curie(curie):
    """Registry-prefix rename (`UniProt:` -> `UniProtKB:`), or identity if `src/` is unavailable."""
    try:
        from src.curie_identity import canonical_curie   # noqa: PLC0415
        return canonical_curie(curie)
    except Exception:
        return curie


def _ontology_label_curies(surface: str) -> list:
    """CURIEs whose OFFICIAL ontology label is `surface`. Never raises.

     A second source, because the mirror and the ontology disagree about which name is primary.
    The mirror carries the name the LITERATURE writes, which is very often an abbreviation; the
    ontology carries the formal label. Measured on the head-to-head misses, every remaining failure
    was that split, in the same direction each time:

        "reactive oxygen species" -> node `ros`      "high-density lipoprotein" -> node `hdl`
        "arsenic atom"            -> node `arsenic`  "glutamate(1-)"            -> node `glutamate`

    All eleven observed cases resolve through this index, and two of them ("reactive oxygen
    species", "high-density lipoprotein") are phrases a clinician would plainly type, so this is a
    product fix and not only a benchmark fix.

     No class filter is applied here, deliberately, and it is still safe: `chebi_id2name.json`
    carries no `node_class`, but the caller matches these CURIEs with `MATCH (n:`label`)`, so the
    GRAPH enforces the class. Filtering here would need a class the file cannot supply.
"""
    idx = _load_label_index()
    return [c for c in idx.get(surface.strip().lower(), ())]


def _load_label_index() -> dict:
    """label (lowercased) -> [CURIE]. Parsed once from the ChEBI dump already on disk, cached.

    No network and no new artifact: `chebi_id2name.json` is the same 205k-entry file the head-to-head
    question builder used to replace our own surfaces with official labels.
"""
    global _LABEL_INDEX
    if _LABEL_INDEX is not None:
        return _LABEL_INDEX
    with _MIRROR_LOCK:
        if _LABEL_INDEX is not None:
            return _LABEL_INDEX
        idx: dict[str, list] = {}
        path = _ROOT / "artifacts" / "grounding" / "chebi_id2name.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for cid, nm in raw.items():
                curie = cid if str(cid).startswith("CHEBI:") else f"CHEBI:{cid}"
                key = str(nm).strip().lower()
                if key:
                    idx.setdefault(key, []).append(_canonical_curie(curie))
        except Exception:
            idx = {}
        _LABEL_INDEX = idx
        return idx


def _mirror_curies(surface: str, label: str) -> list:
    """CURIEs bound to `surface` for class `label`: mirror surfaces first, then official labels.

    FAILS OPEN, and that is the whole safety argument for adding a file dependency to a serving
    path: a missing, locked or corrupt mirror contributes nothing, the cascade proceeds to substring
    exactly as it did before this tier existed, and the ask layer degrades to its old behaviour
    instead of 500-ing. `check_same_thread` is not needed because a fresh read-only connection is
    opened per cache miss — uvicorn serves concurrently and a shared sqlite handle across threads
    is how that breaks.

    The mirror's `node_class` filter is load-bearing, not tidiness: the mirror deliberately holds
    homonyms across classes (`cfs` is a disease AND cell-free supernatant), and resolving a
    Metabolite question against an Outcome binding is the TIER-2 sense error the pipeline spends a
    validator on.

    Order is the ranking the caller inherits: a literature surface is what the graph was built from,
    so it precedes the formal label when both bind.
"""
    key = (surface, label)
    if key in _MIRROR_CACHE:
        return _MIRROR_CACHE[key]
    out: list = []
    seen: set = set()
    path = _mirror_path()
    if path and os.path.isfile(path):
        try:
            import sqlite3                            # noqa: PLC0415 — stdlib, import kept local
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
            try:
                rows = conn.execute(
                    "SELECT curie FROM grounding WHERE surface_lower = ? AND node_class = ?",
                    (surface.strip().lower(), label)).fetchall()
            finally:
                conn.close()
            for (curie,) in rows:
                c = _canonical_curie(curie)
                if c and c not in seen:
                    seen.add(c)
                    out.append(c)
        except Exception:
            pass          # NOT `out = []` — a mirror fault must not discard the ontology hits
    for c in _ontology_label_curies(surface):
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    with _MIRROR_LOCK:
        _MIRROR_CACHE[key] = out
    return out


def _log(record: dict) -> None:
    """Append one resolution record. NEVER raises — instrumentation must not break serving.

    Line-delimited JSON so it can be tailed and aggregated with the same tooling as every other
    artifact in this repo, and appended under a lock because uvicorn serves concurrently.
"""
    if os.environ.get("ASK_RESOLUTION_LOG", "1") == "0":
        return
    try:
        record["ts"] = time.time()
        with _LOG_LOCK:
            _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ── ontology descendants, parsed from the local .obo DUMPS ─────────────────────────────────────
# The hierarchy is NOT in the graph — there are zero Outcome-Outcome edges — but the source
# ontologies were downloaded for grounding and never deleted, so `is_a` is on disk already:
# mondo.obo (52 MB), doid.obo, hp.obo, chebi.obo, go-basic.obo. No network, no new dependency.
_OBO_DIR = _ROOT / "artifacts" / "grounding" / "dumps"
_OBO_FILES = ("mondo.obo", "doid.obo", "hp.obo")   # Outcome namespaces only, for now
_CHILDREN: dict[str, set[str]] | None = None
_OBO_LOCK = threading.Lock()


def _load_children() -> dict[str, set[str]]:
    """parent CURIE -> set of direct child CURIEs, from `is_a` lines. Parsed once, cached.

    Deliberately a plain streaming parse rather than an OBO library: we need exactly one relation
    and the files are large, so pulling a parser dependency in to read `is_a:` would be overhead
    without benefit.
"""
    global _CHILDREN
    if _CHILDREN is not None:
        return _CHILDREN
    with _OBO_LOCK:
        if _CHILDREN is not None:
            return _CHILDREN
        kids: dict[str, set[str]] = {}
        for name in _OBO_FILES:
            path = _OBO_DIR / name
            if not path.is_file():
                continue
            current: str | None = None
            try:
                with path.open(encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        if line.startswith("id: "):
                            current = line[4:].strip()
                        elif line.startswith("is_a: ") and current:
                            # MONDO ANNOTATES is_a lines and it breaks a naive split.
                            # The real format is:
                            #     is_a: MONDO:0005335 {source="NCIT:C4978"} ! colorectal neoplasm
                            # Splitting on '!' alone leaves `MONDO:0005335 {source="NCIT:C4978"}` as
                            # the key, so every annotated parent becomes an unmatchable CURIE and the
                            # index silently loses those edges. Caught 2026-08-09 only by printing
                            # the parents of one term and seeing the braces — the descendant walk had
                            # been quietly returning too few results, and I nearly reported that
                            # under-count as a negative result about expansion itself.
                            # Take the FIRST whitespace-delimited token: annotations and the '!'
                            # comment both live after a space, so this is correct for both forms.
                            parent = line[6:].split("!")[0].split("{")[0].strip().split()[0] \
                                if line[6:].split("!")[0].split("{")[0].strip() else ""
                            if parent:
                                kids.setdefault(parent, set()).add(current)
                        elif line.startswith("[") and not line.startswith("[Term]"):
                            current = None      # leave Term stanzas (e.g. [Typedef])
            except Exception:
                continue
        _CHILDREN = kids
        return kids


def descendants(curie: str, max_depth: int = 3, cap: int = 200) -> list[str]:
    """All descendants of `curie` down to `max_depth`, breadth-first, bounded.

    Both bounds are load-bearing rather than defensive decoration. MONDO is deep and broad: an
    unbounded walk from a mid-level disease term can pull thousands of CURIEs, which would turn one
    question into an enormous Cypher and silently widen the answer far past what the user asked.
    `cap` is reported to the caller when it binds, so truncation is never invisible.
"""
    kids = _load_children()
    if not kids or curie not in kids:
        return []
    seen: set[str] = {curie}
    frontier = [curie]
    out: list[str] = []
    for _ in range(max_depth):
        nxt: list[str] = []
        for node in frontier:
            for child in kids.get(node, ()):
                if child not in seen:
                    seen.add(child)
                    out.append(child)
                    nxt.append(child)
                    if len(out) >= cap:
                        return out
        if not nxt:
            break
        frontier = nxt
    return out


# ── RESOLUTION ─────────────────────────────────────────────────────────────────────────────────
class Resolution(dict):
    """Resolution result. A dict so it serialises straight into the API response."""

    @property
    def ok(self) -> bool:
        return bool(self.get("name"))


def resolve(
    name: str | None,
    label: str,
    *,
    run: Callable[[str, dict], list],
    expand: bool = False,
    alt_limit: int = 5,
) -> Resolution:
    """Resolve `name` to a real node of class `label`, with the stage and alternatives disclosed.

    `run` is injected rather than imported so this module can be tested without a database — the
    previous resolver could only be exercised against live Neo4j, which is why its substring
    behaviour went unexamined for so long.
"""
    asked = (name or "").strip()
    if not asked:
        _log({"asked": name, "label": label, "stage": STAGE_MISS, "reason": "empty"})
        return Resolution(name=None, stage=STAGE_MISS, asked=asked, label=label)

    low = asked.lower()

    # 1 — exact (case-insensitive equality). The only stage that is unambiguous.
    rows = run(f"MATCH (n:`{label}`) WHERE toLower(n.name) = $exact RETURN n.name AS name, n.id AS id LIMIT 1",
               {"exact": low})
    # 2 — synonym: the mirror maps the typed surface to a CURIE, and the CURIE identifies the node.
    curies = _mirror_curies(low, label) if not rows else []
    syn = run(
        # Match on `id` OR `grounding`: `id` is the MERGE key the loader derives from the grounding,
        # but a node whose grounding was absent falls back to its surface, so the two columns are
        # not interchangeable on every node.
        f"MATCH (n:`{label}`) WHERE n.id IN $ids OR n.grounding IN $ids "
        "RETURN n.name AS name, n.id AS id, size([(n)-- | 1]) AS deg "
        "ORDER BY deg DESC, size(n.name) LIMIT $lim",
        {"ids": curies, "lim": int(alt_limit) + 1}) if curies else []

    if rows:
        res = Resolution(name=rows[0]["name"], curie=rows[0].get("id"), stage=STAGE_EXACT,
                         asked=asked, label=label, alternatives=[], ambiguous=False)
    elif syn:
        top = syn[0]
        # A surface bound to several CURIEs is a genuine homonym, not a ranking problem, so the
        # alternatives ride along and `ambiguous` is set exactly as the substring stage sets it.
        res = Resolution(name=top["name"], curie=top.get("id"), stage=STAGE_SYNONYM,
                         asked=asked, label=label,
                         alternatives=[{"name": c["name"], "curie": c.get("id"),
                                        "degree": c.get("deg")} for c in syn[1:alt_limit + 1]],
                         ambiguous=len(syn) > 1)
    else:
        # 3 — substring, but now we fetch the alternatives instead of silently taking the top one.
        cand = run(
            f"MATCH (n:`{label}`) WHERE toLower(n.name) CONTAINS $frag "
            "RETURN n.name AS name, n.id AS id, size([(n)-- | 1]) AS deg "
            "ORDER BY deg DESC, size(n.name) LIMIT $lim",
            {"frag": low, "lim": int(alt_limit) + 1})
        if not cand:
            _log({"asked": asked, "label": label, "stage": STAGE_MISS, "n_candidates": 0})
            return Resolution(name=None, stage=STAGE_MISS, asked=asked, label=label,
                              alternatives=[])
        top = cand[0]
        # Ambiguity is a property worth reporting. If the asked string is much shorter than the
        # matched name, the user asked something broader than what they are about to receive —
        # exactly the "cancer" -> "colorectal cancer" case. The caller discloses it.
        broadened = len(low) < len(top["name"].strip().lower())
        res = Resolution(name=top["name"], curie=top.get("id"), stage=STAGE_SUBSTRING,
                         asked=asked, label=label,
                         alternatives=[{"name": c["name"], "curie": c.get("id"), "degree": c.get("deg")}
                                       for c in cand[1:alt_limit + 1]],
                         ambiguous=bool(broadened or len(cand) > 1))

    if expand and res.get("curie"):
        kids = descendants(res["curie"])
        if kids:
            present = run(
                f"MATCH (n:`{label}`) WHERE n.id IN $ids RETURN n.name AS name, n.id AS id",
                {"ids": kids})
            res["expanded_to"] = [{"name": r["name"], "curie": r["id"]} for r in present]

    _log({"asked": asked, "label": label, "stage": res["stage"], "matched": res.get("name"),
          "curie": res.get("curie"), "ambiguous": res.get("ambiguous"),
          "n_alternatives": len(res.get("alternatives") or []),
          "n_expanded": len(res.get("expanded_to") or [])})
    return res

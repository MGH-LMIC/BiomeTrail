"""``(:Paper)`` — the PAPER-FACT node, and the structural cure for the forgettable-kwarg bug.

Why this exists (the causal chain, 2026-07-13)
``study_type_rank`` was ``None`` on **100% (332/332)** of served edges. Not because the data was
missing — ``artifacts/pubmed_mesh_cache.jsonl`` sat on disk with MeSH + PublicationType for 288 of the
312 served PMIDs — but because ``scripts/build_served_graph.py`` called ``aggregate_edges(rows)`` with
**no ``mesh=`` / ``pubtypes=`` kwarg**. A kwarg someone can forget silently killed a 0.30-weight term in
the Evidence-Strength score for weeks, and nothing failed. ``scripts/neo4j_load_spine.py`` had the same
hole in a different shape: its ``--mesh-cache`` flag reads ONLY the ``mesh`` key, so the ``pub_types``
sitting in the SAME file was dropped by the same load.

Three MORE per-PMID attributes are arriving (``study_design`` / ``sample_size`` / ``assay_tier``) —
i.e. three more kwargs to forget. **A node you must ``MATCH`` cannot be silently omitted the way a kwarg
can.** That is the whole point of this module: the per-paper facts stop being optional function
arguments and become a first-class node, and ``ev_pmids[]`` (already on every edge) IS the foreign key.

The split test — where does a field live?
    "If this same PMID cited a DIFFERENT claim, would this value change?"

    * **No**  -> it is a PAPER fact  -> ``(:Paper)`` node   (pmid, title, year, journal, mesh,
      pub_types, study_design, sample_size, assay_tier, tier_evidence_span)
    * **Yes** -> it is a CLAIM x PAPER fact -> the EDGE     (``ev_sentences[]`` — a paper has thousands
      of sentences and only one asserts THIS claim; and the per-claim assay tier, because a mixed paper
      can support one claim by binding assay and another by mouse experiment)

Not a reification (explicitly rejected)
There is **no ``(:Claim)`` node and no ``[:SUBJECT]``/``[:OBJECT]`` indirection**. The claim STAYS a
direct ``(:Microbe)-[:PRODUCES]->(:Metabolite)`` edge, so every existing traversal keeps its hop count
and its speed. ``(:Paper)`` hangs off the side as a provenance lookup joined on ``e.ev_pmids``; it is
NOT on the traversal path. For the same reason ``Paper`` is deliberately **not** a member of
``spine_ontology.NodeClass`` — NodeClass enumerates the legal ENDPOINTS of a spine edge, and no spine
edge may ever point at a Paper. ``tests/test_paper_node.py`` pins that.

ENRICHED vs UNENRICHED — ``None`` is not ``[]``
24 of the 312 served PMIDs have no entry in the MeSH cache at all. They still get a ``(:Paper)`` node
(the structural invariant is total: EVERY cited pmid has a Paper), but with ``mesh=None`` /
``pub_types=None`` — meaning **unknown**, not "this paper has no MeSH terms". 85 of the 288 cached PMIDs
genuinely carry an empty MeSH list; those get ``mesh=[]``. Collapsing the two would fabricate a fact.
``MATCH (p:Paper) WHERE p.mesh IS NULL`` is the enrichment backlog, queryable and visible instead of
silent.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Iterable, Iterator

# Schema
PAPER_LABEL = "Paper"
PAPER_KEY = "pmid"


@dataclass(frozen=True)
class Paper:
    """One PubMed paper. ``pmid`` is the MERGE key (the foreign key ``ev_pmids[]`` already points at).

    Every non-key field is NULLABLE by design:
      * ``mesh`` / ``pub_types`` — populated from ``artifacts/pubmed_mesh_cache.jsonl`` today.
        ``None`` = the PMID is not in the cache (UNKNOWN); ``[]`` = cached, genuinely no terms.
      * ``title`` / ``year`` / ``journal`` — a later PubMed efetch fills these.
      * ``study_design`` / ``sample_size`` / ``assay_tier`` / ``tier_evidence_span`` — the STREAM-3ii
        labeler lane, LANDED 2026-07-13 for all 312 served PMIDs
        (``artifacts/canary_loop/sq312_labels_*.json``, provenance ``sonnet-5-weak-label``).
        ``assay_tier`` is the **T1..T5 mechanistic assay tier** (an INT — see
        `the project documentation` §4), ``sample_size`` is the paper's reported ``true_N``, and
        ``study_design`` is the model-system descriptor (animal / in-vitro / human / mixed /
        computational / unclear). ``tier_evidence_span`` is the VERBATIM abstract quote that earned the
        tier — the audit trail (R3); a tier without it is invalid.
        ``assay_tier`` and ``sample_size`` ARE now consumed by ``study_quality.evidence_strength_score``
        (they replaced the MeSH design rank and the regex sample size on 2026-07-13).
"""

    pmid: str
    title: str | None = None
    year: int | None = None
    journal: str | None = None
    mesh: list[str] | None = None
    pub_types: list[str] | None = None
    # --- STREAM 3ii labeler lane (landed 2026-07-13; nullable — an unlabeled paper stays None) --- #
    study_design: str | None = None
    sample_size: int | None = None
    assay_tier: int | None = None          # T1..T5 — an INT, not a tag
    tier_evidence_span: str | None = None

    @property
    def enriched(self) -> bool:
        """True iff the PubMed enrichment (MeSH / PublicationType) has been resolved for this PMID.
        Derived, never stored — a stored copy could drift from the fields it describes."""
        return self.mesh is not None or self.pub_types is not None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


#: Non-key properties, in a deterministic order (the Cypher SET clause + the JSONL column order).
PAPER_PROPS: tuple[str, ...] = tuple(f.name for f in fields(Paper) if f.name != PAPER_KEY)
#: Every property the node carries, key first.
PAPER_FIELDS: tuple[str, ...] = (PAPER_KEY,) + PAPER_PROPS


# The foreign key: ev_pmids[] on the edge
def edge_pmids(edge: dict) -> list[str]:
    """The distinct PMIDs one edge cites, in first-seen order — the foreign key into ``(:Paper)``.

    Reads whichever provenance shape the row carries, so the SAME function works on a raw pre-aggregation
    edge row (``pmid``), an aggregated served record (``ev_pmids`` / ``pmids``), and a loader group. No
    new join is invented: these are the fields the edge already has.
"""
    out: list[str] = []
    seen: set[str] = set()
    scalar = edge.get("pmid")
    candidates: list[Any] = [scalar] if scalar else []
    for key in ("ev_pmids", "pmids"):
        v = edge.get(key)
        if isinstance(v, (list, tuple)):
            candidates.extend(v)
    for p in candidates:
        if p is None:
            continue
        s = str(p).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def all_edge_pmids(edges: Iterable[dict]) -> list[str]:
    """Every distinct PMID cited by any edge in ``edges``, deterministically ordered."""
    seen: set[str] = set()
    for e in edges:
        seen.update(edge_pmids(e))
    return sort_pmids(seen)


def sort_pmids(pmids: Iterable[str]) -> list[str]:
    """Deterministic PMID order: numeric when the id is all-digits, lexicographic otherwise. Used for
    every serialized output so a re-run is byte-identical (the idempotency proof)."""
    return sorted(pmids, key=lambda s: (0, int(s), "") if str(s).isdigit() else (1, 0, str(s)))


# The store
class PaperStore:
    """``{pmid -> Paper}``, the file-backed mirror of the ``(:Paper)`` node set.

    Passed EXPLICITLY into every build/load path (``aggregate_edges(..., papers=...)``,
    ``gated_served_records(..., papers=...)``). It is a REQUIRED keyword argument, not an optional one:
    forgetting it is a ``TypeError`` at the call site, which is exactly the failure mode the old
    ``mesh=``/``pubtypes=`` kwargs did not have.
"""

    def __init__(self, papers: dict[str, Paper] | None = None) -> None:
        self._papers: dict[str, Paper] = dict(papers or {})

    # --- construction ------------------------------------------------------ #
    @classmethod
    def from_papers(cls, papers: Iterable[Paper]) -> "PaperStore":
        return cls({p.pmid: p for p in papers})

    @classmethod
    def from_records(cls, rows: Iterable[dict]) -> "PaperStore":
        """From plain dicts (a JSONL read). Unknown keys are ignored; missing keys default to None."""
        out: dict[str, Paper] = {}
        for r in rows:
            pmid = r.get(PAPER_KEY)
            if not pmid:
                continue
            kwargs = {k: r.get(k) for k in PAPER_FIELDS if k in r}
            kwargs[PAPER_KEY] = str(pmid)
            out[str(pmid)] = Paper(**kwargs)  # type: ignore[arg-type]
        return cls(out)

    @classmethod
    def from_jsonl(cls, path: str | Path) -> "PaperStore":
        """Load the migration's output (``artifacts/paper_nodes.jsonl``)."""
        rows: list[dict] = []
        with Path(path).open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return cls.from_records(rows)

    @classmethod
    def from_mesh_cache(cls, path: str | Path) -> "PaperStore":
        """From ``artifacts/pubmed_mesh_cache.jsonl`` — one ``{"pmid", "mesh", "pub_types"}`` per line.

        Note the key name: ``pub_types``, with an underscore. A ``pubtypes`` typo reads ``None`` for every
        row and silently drops the entire PublicationType signal — that bug has already cost one wrong
        measurement. This is the ONLY place the cache's key names are spelled, so the typo has exactly
        one place to live and one test to catch it.

        Papers here are ENRICHED by construction (``mesh``/``pub_types`` are lists, possibly empty).
        PMIDs absent from the cache get no Paper at all — use :meth:`for_pmids` to make the coverage
        total.
"""
        papers: dict[str, Paper] = {}
        with Path(path).open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                pmid = d.get("pmid")
                if not pmid:
                    continue
                papers[str(pmid)] = Paper(
                    pmid=str(pmid),
                    title=d.get("title"),
                    year=d.get("year"),
                    journal=d.get("journal"),
                    mesh=list(d.get("mesh") or []),
                    pub_types=list(d.get("pub_types") or []),
                )
        return cls(papers)

    @staticmethod
    def read_label_files(paths: Iterable[str | Path]) -> dict[str, dict]:
        """``{pmid -> label}`` from the STREAM-3ii labeler JSONs (``sq312_labels_*.json`` — each a JSON
        LIST of per-PMID label objects).

        FIELD MAPPING (the labeler's schema -> the (:Paper) schema). Spelled ONCE, here, for the same
        reason ``from_mesh_cache`` spells the cache's keys once — a rename that silently reads ``None``
        has already cost this project one wrong measurement:

            assay_tier          <- assay_tier          (INT T1..T5)
            sample_size         <- sample_size         (INT true_N, or null)
            tier_evidence_span  <- tier_evidence_span  (VERBATIM abstract quote — the audit trail)
            study_design        <- model_system        (animal / in-vitro / human / mixed / ...)

        ``ebm_rank`` is deliberately NOT landed: the design term it fed was DROPPED, so it has no
        consumer, and it is itself degenerate on this corpus (269/312 = 86.2% at rank 1). It stays in the
        label artifact — the drop's evidence is preserved, it is simply not written to the node.

        A LATER file wins on a per-FIELD basis, and a null never overwrites a value (the file-side twin
        of the Cypher ``coalesce($x, p.x)``), so re-running the migration with a partial label pass is
        safe in either order.
"""
        out: dict[str, dict] = {}
        for path in paths:
            rows = json.loads(Path(path).read_text(encoding="utf-8"))
            for r in rows:
                pmid = r.get("pmid")
                if not pmid:
                    continue
                cur = out.setdefault(str(pmid), {})
                for dst, src in (("assay_tier", "assay_tier"), ("sample_size", "sample_size"),
                                 ("tier_evidence_span", "tier_evidence_span"),
                                 ("study_design", "model_system")):
                    v = r.get(src)
                    if v is not None and v != "":
                        cur[dst] = v
        return out

    def with_labels(self, labels: dict[str, dict]) -> "PaperStore":
        """A store with the STREAM-3ii label fields overlaid onto the papers it already holds.

        COALESCE, both ways: a label pass carries no MeSH, so it can never NULL out ``mesh`` /
        ``pub_types`` an earlier pass populated (the fields it does not mention are untouched); and a
        label whose value is ``None`` never overwrites a populated field. This is the file-side mirror of
        ``paper_merge_statement``'s ``SET p.x = coalesce($x, p.x)`` — the two paths must agree or the
        JSONL store and the live graph would drift.

        Labels for PMIDs this store does not hold are IGNORED (not minted): the store's membership is
        defined by what the EDGES cite, and a label for an uncited paper is not a served-graph fact."""
        out: dict[str, Paper] = {}
        for pmid, paper in self._papers.items():
            lab = labels.get(pmid)
            if not lab:
                out[pmid] = paper
                continue
            patch = {k: v for k, v in lab.items() if k in PAPER_PROPS and v is not None}
            out[pmid] = replace(paper, **patch) if patch else paper
        return PaperStore(out)

    def for_pmids(self, pmids: Iterable[str]) -> "PaperStore":
        """A store restricted to ``pmids``, with a STUB ``Paper`` minted for every pmid this store does
        not know. The stub carries ``mesh=None`` / ``pub_types=None`` — **unknown**, never ``[]``, so an
        un-enriched paper is not fabricated into a paper with no MeSH terms.

        This is what makes the structural invariant TOTAL: every cited PMID has a ``(:Paper)``, so the
        tripwire (:func:`assert_paper_coverage`) can demand 100% coverage, while the enrichment gap
        stays visible and queryable (``MATCH (p:Paper) WHERE p.mesh IS NULL``).
"""
        out: dict[str, Paper] = {}
        for p in sort_pmids(set(str(x) for x in pmids if x)):
            out[p] = self._papers.get(p) or Paper(pmid=p)
        return PaperStore(out)

    @classmethod
    def for_edges(cls, edges: Iterable[dict], mesh_cache: str | Path | None = None) -> "PaperStore":
        """Total coverage over ``edges``: one Paper per cited PMID, enriched from ``mesh_cache`` when the
        cache has it. With no cache every Paper is an honest un-enriched stub — which is what a unit test
        with hand-built rows means when it says "I have no PubMed enrichment", stated EXPLICITLY rather
        than by omitting a kwarg."""
        edges = list(edges)
        base = cls.from_mesh_cache(mesh_cache) if mesh_cache else cls()
        return base.for_pmids(all_edge_pmids(edges))

    # --- accessors --------------------------------------------------------- #
    def __contains__(self, pmid: object) -> bool:
        return str(pmid) in self._papers

    def __len__(self) -> int:
        return len(self._papers)

    def __iter__(self) -> Iterator[Paper]:
        """Papers in deterministic PMID order."""
        for p in sort_pmids(self._papers):
            yield self._papers[p]

    def get(self, pmid: str) -> Paper | None:
        return self._papers.get(str(pmid))

    @property
    def pmids(self) -> list[str]:
        return sort_pmids(self._papers)

    def mesh_map(self) -> dict[str, list[str]]:
        """``{pmid -> [MeSH descriptor, ...]}`` for ``aggregate_edges(mesh=...)``. Only papers with a
        NON-EMPTY term list appear — an un-enriched paper (``None``) and a genuinely term-less paper
        (``[]``) both contribute nothing to the union, so the map is byte-for-byte what the legacy
        ``load_mesh_cache`` produced for those PMIDs."""
        return {p.pmid: list(p.mesh) for p in self if p.mesh}

    def pub_types_map(self) -> dict[str, list[str]]:
        """``{pmid -> [PublicationType, ...]}`` for ``aggregate_edges(pubtypes=...)`` — the signal the
        loader's ``--mesh-cache`` path silently dropped (it read only the ``mesh`` key of the very same
        file)."""
        return {p.pmid: list(p.pub_types) for p in self if p.pub_types}

    # --- the STREAM-3ii label lane: paper facts the strength scorer reads --------------------- #
    def assay_tier_map(self) -> dict[str, int]:
        """``{pmid -> T1..T5}`` for the papers that carry a mechanistic assay tier. Unlabeled papers are
        OMITTED (never defaulted to a tier) — a missing label must stay missing all the way into
        ``evidence_strength_score``, which degrades to the verb-directness fallback rather than
        fabricating a quality signal from absence."""
        return {p.pmid: int(p.assay_tier) for p in self if p.assay_tier is not None}

    def true_n_map(self) -> dict[str, int]:
        """``{pmid -> true_N}`` for the papers whose reported sample size the labeler could read off the
        abstract. Omitted otherwise — same no-fabrication rule as ``assay_tier_map``."""
        return {p.pmid: int(p.sample_size) for p in self if p.sample_size is not None}

    def edge_assay_tier(self, pmids: Iterable[str]) -> int | None:
        """The MAX assay tier over an edge's cited PMIDs — the edge's best mechanistic evidence.

        MAX, not mean: an edge asserted by a knockout-with-rescue paper AND a correlative one IS
        supported by a knockout — averaging would let weak corroborating papers DILUTE a strong
        demonstration, which inverts what the tier measures. ``None`` when no cited paper is labeled."""
        tiers = [t for t in (self._tier_of(p) for p in pmids) if t is not None]
        return max(tiers) if tiers else None

    def edge_true_n(self, pmids: Iterable[str]) -> int | None:
        """The MAX reported sample size over an edge's cited PMIDs. ``None`` when none is labeled."""
        ns = [n for n in (self._n_of(p) for p in pmids) if n is not None]
        return max(ns) if ns else None

    def _tier_of(self, pmid: str) -> int | None:
        p = self._papers.get(str(pmid))
        return int(p.assay_tier) if p is not None and p.assay_tier is not None else None

    def _n_of(self, pmid: str) -> int | None:
        p = self._papers.get(str(pmid))
        return int(p.sample_size) if p is not None and p.sample_size is not None else None

    def enrichment_summary(self) -> dict[str, int]:
        """Descriptive coverage counts — the enrichment backlog, made visible at build time."""
        n = len(self._papers)
        enriched = sum(1 for p in self if p.enriched)
        with_mesh = sum(1 for p in self if p.mesh)
        with_pt = sum(1 for p in self if p.pub_types)
        labeled = sum(1 for p in self if p.study_design or p.assay_tier or p.sample_size)
        return {
            "papers": n,
            "enriched": enriched,
            "unenriched": n - enriched,
            "with_mesh_terms": with_mesh,
            "with_pub_types": with_pt,
            "stream3ii_labeled": labeled,
        }

    # --- serialization ----------------------------------------------------- #
    def to_jsonl(self, path: str | Path) -> int:
        """Write the store as JSONL, sorted by PMID with sorted keys. DETERMINISTIC: the same inputs
        produce a byte-identical file, which is what makes the migration re-runnable and its idempotency
        checkable with a checksum."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as fh:
            for paper in self:
                fh.write(json.dumps(paper.to_dict(), sort_keys=True, ensure_ascii=False) + "\n")
        return len(self._papers)


# THE TRIPWIRE — the guard that makes the join structural instead of optional
class PaperCoverageError(RuntimeError):
    """Raised when an edge cites a PMID that has no ``(:Paper)``.

    This is the whole reason the node exists. An edge whose paper facts cannot be resolved is an edge
    whose ``study_type_rank`` silently reads ``None`` — the exact failure that went unnoticed for weeks.
    It must FAIL LOUD, before the score is computed and long before anything is written to Neo4j.
"""


def orphan_pmids(edges: Iterable[dict], store: PaperStore) -> list[str]:
    """Every PMID cited by an edge that has no Paper in ``store``. Empty list == the invariant holds."""
    return sort_pmids({p for p in all_edge_pmids(edges) if p not in store})


def assert_paper_coverage(edges: Iterable[dict], store: PaperStore, *,
                          context: str = "spine graph", max_show: int = 12) -> int:
    """TRIPWIRE. Every edge must have a ``(:Paper)`` for EVERY pmid in its ``ev_pmids[]``. Returns the
    number of PMIDs checked; raises :class:`PaperCoverageError` naming the orphans otherwise."""
    edges = list(edges)
    orphans = orphan_pmids(edges, store)
    if orphans:
        shown = ", ".join(orphans[:max_show])
        more = f" (+{len(orphans) - max_show} more)" if len(orphans) > max_show else ""
        raise PaperCoverageError(
            f"{context}: {len(orphans)} cited PMID(s) have no (:Paper) node — the paper-fact join is "
            f"broken and study_type_rank/study_design/sample_size/assay_tier would silently read None "
            f"for their edges. Orphans: {shown}{more}. "
            f"Fix: `python scripts/migrate_paper_nodes.py --edges <the edge file>` to MERGE the missing "
            f"Paper nodes, then re-run.")
    return len(all_edge_pmids(edges))


# Cypher (idempotent; MERGE on pmid)
def paper_schema_statements() -> list[str]:
    """The ``(:Paper)`` uniqueness constraint. Deliberately SEPARATE from
    ``neo4j_load_spine.schema_constraint_statements`` (which emits one ``n.id`` constraint per spine
    ``NodeClass``): Paper is keyed on ``pmid``, not ``id``, and it is NOT a spine NodeClass — no spine
    edge may point at a Paper. Keeping the two lists apart is what encodes that boundary in code."""
    return [
        f"CREATE CONSTRAINT IF NOT EXISTS FOR (p:`{PAPER_LABEL}`) "
        f"REQUIRE p.{PAPER_KEY} IS UNIQUE"
    ]


def paper_merge_statement(paper: Paper) -> tuple[str, dict]:
    """``(cypher, params)`` — an idempotent MERGE for one Paper.

    ``coalesce($x, p.x)`` on every property: a re-run with the SAME data is a no-op, and a LATER pass
    that knows less (e.g. the STREAM-3ii labeler, which carries no MeSH) can never NULL out a field an
    earlier pass populated. A pass that knows MORE overwrites. That is what makes the migration
    re-runnable AND incrementally enrichable without an ordering constraint between the passes.
"""
    sets = ", ".join(f"p.{f} = coalesce(${f}, p.{f})" for f in PAPER_PROPS)
    cypher = (f"MERGE (p:`{PAPER_LABEL}` {{{PAPER_KEY}: ${PAPER_KEY}}}) SET {sets}")
    return cypher, paper.to_dict()


def paper_merge_statements(store: PaperStore) -> list[tuple[str, dict]]:
    """One MERGE per Paper, in deterministic PMID order."""
    return [paper_merge_statement(p) for p in store]


def orphan_pmids_query() -> str:
    """The TRIPWIRE as Cypher — run it against a LIVE graph after a load. Returns ``orphan_pmids``: the
    cited PMIDs with no ``(:Paper)``. A non-empty result must fail the load.

    ``OPTIONAL MATCH ... WHERE p IS NULL`` rather than an ``EXISTS {}`` subquery so the check runs on
    Neo4j 4.x as well as 5.x."""
    return (
        "MATCH -[e]-> WHERE e.ev_pmids IS NOT NULL "
        "UNWIND e.ev_pmids AS pmid "
        "WITH DISTINCT pmid WHERE pmid IS NOT NULL "
        f"OPTIONAL MATCH (p:`{PAPER_LABEL}` {{{PAPER_KEY}: pmid}}) "
        "WITH pmid, p WHERE p IS NULL "
        "RETURN collect(pmid) AS orphan_pmids"
    )


# Loading the store on a build/load path (fail loud — never degrade to "no papers")
_MISSING_STORE_HINT = (
    "The (:Paper) store is REQUIRED — it carries the per-PMID facts (mesh, pub_types, and the "
    "STREAM-3ii study_design/sample_size/assay_tier) that the strength scorer reads. Running without "
    "it is the exact silent failure this node was introduced to make impossible "
    "(study_type_rank was None on 100% of served edges because a mesh= kwarg was omitted).\n"
    "Build it (idempotent, seconds):\n"
    "    python scripts/migrate_paper_nodes.py --edges {edges} --out {out}"
)


def load_paper_store(path: str | Path, *, edges_hint: str = "<edge file>") -> PaperStore:
    """Load the Paper store, or FAIL LOUD with the command that builds it. There is deliberately no
    "degrade to empty store" branch: a silent empty store is the bug."""
    p = Path(path)
    if not p.exists():
        raise PaperCoverageError(
            f"paper store not found: {p}\n"
            + _MISSING_STORE_HINT.format(edges=edges_hint, out=os.fspath(p)))
    return PaperStore.from_jsonl(p)


__all__ = [
    "PAPER_LABEL", "PAPER_KEY", "PAPER_PROPS", "PAPER_FIELDS",
    "Paper", "PaperStore", "PaperCoverageError",
    "edge_pmids", "all_edge_pmids", "sort_pmids",
    "orphan_pmids", "assert_paper_coverage", "orphan_pmids_query",
    "paper_schema_statements", "paper_merge_statement", "paper_merge_statements",
    "load_paper_store",
]
